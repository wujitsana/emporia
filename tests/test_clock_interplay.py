"""Where a beacon hold, a relay restart and a lapse meet (B-DUE-1..4, B-HOLD-1, B-HOLD-2, rule zero B-ZERO-1), on the real relay and the
test beacon (`tests/beacon_chain.py`: one clock the test moves, a relay that signs and a client that reads drand's rounds).

The rule the code states, and these tests pin: the seat signs a lapse ("the miss was my own") only when nothing the relay said
moved the due round of the end. `due_rounds.held_end` is true when a wait mark (a beacon hold or a restart's, both the relay's
word, B-HOLD-2) moves the table's due round; then `mcp_tools.sessions.lapse_problem` refuses ("a hold the relay states"),
`lapse.read` credits none, and the end reads "unverified", never "ok" and never "fail". With no such mark (a restart that did not
cross the due round) the honest seat still signs, and the end reads "ok".

Also here: the cases the due-rounds review (`due-rounds-review-fable.md`, section "Tests that are missing") listed. Four are pinned
elsewhere (named in `test_every_missing_case_of_the_due_rounds_review_is_named_and_pinned`); the others are below."""
# ruff: noqa: F811
from __future__ import annotations

import copy
from typing import Any

import pytest

from emporia import clock_rounds, due_rounds, lapse, rand, rand_game, turn_witness
from emporia.mcp_tools import sessions as tool_sessions
from emporia.verify import verify_game
from tests import beacon_chain as BC
from tests import test_n1_matrix as n1
from tests.test_beacon_contract import Relay, relay  # noqa: F401  (the fixture: this tree's relay and the test beacon)
from tests.test_due_rounds_contract import BARGAIN, DICE, HELD_GAMES, _due, _hold_at, _module, _stored, _timed_out
from tests.test_lapse import _lapse_body, _post

pytestmark = pytest.mark.real_beacon

TWO_SEATS = (DICE, BARGAIN)
#: What `lapse_problem` says first when the table's due round counts from a wait mark of the relay's.
HELD_WORDS = "the table's due round counts from a hold the relay states"


def _ruled_due(sid: str, module_type: str) -> int:
    """The due round the relay's own sweep reads for the stored table (its marks included)."""
    st = _stored(sid)["state"]
    return _module(module_type).due_round(rand_game.ruled(st["data"], st.get("metadata")))


def _restart(relay: Relay, monkeypatch) -> float:
    """A relay start NOW: what the lifespan does (`restart_grace.mark_started`, then the re-arm pass that writes the downtime as
    a hold on a marked table). Returns the start (the release of the downtime)."""
    from emporia import restart_grace
    from emporia.routes.sessions import sweeps
    started = relay.chain.true()
    monkeypatch.setattr(restart_grace, "STARTED_AT", started)
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset())
    sweeps.rearm_timers()
    return started


def _hand_the_turn(relay: Relay, t: BC.Table) -> tuple[str, dict[str, Any]]:
    """The seat the table waits on is handed its turn by its bridge (`_note_head(..., turn=True)`, B-DUE-3): its machine keeps
    the round it read the head at. Returns the seat and a copy of its record of the game."""
    mover = t.waited_on()[0]
    assert t.tool(mover, "_note_head", mover, t.sid, True) == "noted"
    rec = _seat_record(mover, t.sid)
    head = turn_witness.head_of_session(relay.raw(t.sid, mover))
    assert isinstance(rec[turn_witness.TURN_DELIVERED][head], int), "the turn was not recorded as delivered"
    sent = [a for a in rec[turn_witness.ATTEMPTS] if a["kind"] in turn_witness.ACT_KINDS]
    assert sent == [], "the seat has sent no move, reveal or leave (the closed-table confirmation is an attempt of another kind)"
    return mover, rec


def _seat_record(aid: str, sid: str) -> dict[str, Any]:
    with tool_sessions._commitments(tool_sessions._rand_file(aid, sid)) as saved:
        return copy.deepcopy(saved)


def _lapse_refusal(relay: Relay, record: dict[str, Any], seat: str, rec: dict[str, Any]) -> str:
    """What the seat's own client says about signing a lapse for this finished record (`lapse_problem`, as `_sign_lapse` asks
    it: the round its model was handed the turn at, the round now, its attempts, its receipts), "" when it signs."""
    sess = record["session"]
    seen = turn_witness.kept_delivery(record["log"], sess, rec[turn_witness.TURN_DELIVERED])   # a finished table serves no `log_head`
    now_round = rand.round_at(relay.chain.true())
    return tool_sessions.lapse_problem(sess, seat, seen, now_round, rec, lapse.awaited_step(record["log"]), [])


def _fresh_lapse_state(monkeypatch) -> None:
    """What this process knows of lapses sent and of which relays take them: nothing (`_sign_lapse` asks `/health` again)."""
    monkeypatch.setattr(tool_sessions, "_LAPSES_SENT", set())
    monkeypatch.setattr(tool_sessions, "_TAKES_LAPSES", {})


def _findings(report: dict[str, Any], check: str) -> list[str]:
    return [f["status"] for f in report["findings"] if f["check"] == check]


def _no_fail(report: dict[str, Any]) -> None:
    assert [f for f in report["findings"] if f["status"] == "fail"] == []


# ── 1. a beacon hold, then a restart, then the table's end ─────────────────────────────────────────────────────

@pytest.mark.parametrize("module_type", TWO_SEATS)
def test_a_beacon_hold_then_a_restart_shifts_the_due_round_and_the_end_reads_unverified_with_no_lapse(
        relay, module_type, monkeypatch):
    """B-HOLD-1, B-DUE-1, B-DUE-3, B-DUE-4: the relay held the table 20 rounds past its due round (a beacon hold, released at
    `mark`), then was down across the shifted due round and restarted. The restart's mark replaces the earlier one (the later
    release counts, B-HOLD-1): the due round is `round_at(start) + 1 + k`, the table is not ended at the first sweep nor at
    any round before it, and the end stores exactly that round and its signature. The record reads "unverified" (never "ok",
    never a FAIL); the seat that was handed its turn at the start signs no lapse (`lapse_problem` names the hold), and a lapse
    signed by hand anyway credits nothing (the lapse finding stays "unchecked", the verdict "unverified")."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    mover, rec = _hand_the_turn(relay, t)
    data = BC.data_of(relay.raw(t.sid, mover))
    plain, table = _due(relay, t), due_rounds.table_round(data)
    k = clock_rounds.k_rounds(int(data["move_time_limit_s"]))
    assert plain == table + k
    mark = rand.round_time(plain + 20) + 1.0
    _hold_at(t.sid, table, mark)
    held = plain + 21 + k
    assert _ruled_due(t.sid, module_type) == held
    relay.chain.to_round(held + 3, after=1.0)                       # the relay was down: the shifted round went by
    started = _restart(relay, monkeypatch)
    final = rand.round_at(started) + 1 + k
    assert final == held + 4 + k
    assert _stored(t.sid)["state"]["metadata"]["beacon_wait"] == {str(table): started}, "the later release replaces the hold's"
    assert _ruled_due(t.sid, module_type) == final
    relay.sweep()
    assert _stored(t.sid)["status"] == "active", "a seat was timed out for the relay's own downtime"
    relay.chain.to_round(final - 1, after=1.0)
    relay.sweep()
    assert _stored(t.sid)["status"] == "active", "ended a round before the shifted due round"
    relay.chain.to_round(final, after=1.0)
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "completed"
    assert sess["state"]["metadata"]["clock_end"]["due_round"] == final
    assert sess["state"]["metadata"]["clock_end"]["due_signature"] == relay.chain.sig(final)
    record = n1._record(relay.client, t.sid, t.agents)
    report = verify_game(**record)
    assert report["verdict"] == "unverified", [f for f in report["findings"] if f["status"] != "ok"]
    _no_fail(report)
    assert due_rounds.record_held(record["session"]) and due_rounds.record_end_due(record["session"]) == final
    loser = lapse.timed_out_seat(record["session"]["participants"], record["session"]["state"]["metadata"]["clock_end"])
    assert loser == mover, "the seat the table waited on is the one the clock ended against"
    assert _lapse_refusal(relay, record, loser, rec).startswith(HELD_WORDS)
    unheld = copy.deepcopy(record)
    unheld["session"]["state"]["metadata"].pop("beacon_wait")
    assert _lapse_refusal(relay, unheld, loser, rec) == "", "without the hold the same seat would sign: only the hold refuses it"
    _fresh_lapse_state(monkeypatch)
    assert t.tool(loser, "_sign_lapse", loser, t.sid) == "nothing", "the seat's own bridge signed a lapse for a held end"
    assert not (relay.raw(t.sid, loser)["state"]["metadata"] or {}).get(lapse.KEY), "a lapse was stored"
    done = _post(relay, t, loser, _lapse_body(relay, t, loser))     # a lapse signed anyway (a bridge that is not ours)
    assert done.status_code == 409 and "hold" in done.text, done.text      # the relay keeps nothing the reader would credit no more than it
    assert not (relay.raw(t.sid, loser)["state"]["metadata"] or {}).get(lapse.KEY), "a lapse was stored"
    again = verify_game(**n1._record(relay.client, t.sid, t.agents))
    assert again["verdict"] == "unverified" and _findings(again, "lapse") == [], again["findings"]


# ── 2. a turn delivered before the hold, then a restart past the due round ─────────────────────────────────────

@pytest.mark.parametrize("module_type", TWO_SEATS)
def test_a_turn_delivered_then_a_restart_past_the_due_round_signs_no_lapse_for_an_end_the_relays_downtime_caused(
        relay, module_type, monkeypatch):
    """B-DUE-3, B-DUE-4, B-HOLD-1, B-ZERO-1: the model was handed its turn early (so by its own record the miss would be its
    own) and sent nothing; then the relay was down across the due round. The end the relay makes later is on time only by the
    relay's own word (the restart's mark), so rule zero says the seat must not sign it away: `lapse_problem` refuses on the hold
    for exactly this seat, whose record is otherwise a complete case for a lapse. The rule in the code: a lapse is signed only
    when `due_rounds.record_held` is false for the finished record, whatever else the seat's record shows."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    mover, rec = _hand_the_turn(relay, t)
    plain = _due(relay, t)
    k = clock_rounds.k_rounds(int(BC.data_of(relay.raw(t.sid, mover))["move_time_limit_s"]))
    relay.chain.to_round(plain + 5, after=1.0)                      # the relay was down: its due round went by unseen
    started = _restart(relay, monkeypatch)
    assert _stored(t.sid)["state"]["metadata"]["beacon_wait"], "the restart recorded no hold"
    final = rand.round_at(started) + 1 + k
    assert final == plain + 6 + k
    relay.sweep()
    assert _stored(t.sid)["status"] == "active"
    relay.chain.to_round(final, after=1.0)
    relay.sweep()
    assert _stored(t.sid)["status"] == "completed"
    record = n1._record(relay.client, t.sid, t.agents)
    assert record["session"]["state"]["metadata"]["clock_end"]["due_round"] == final
    assert lapse.timed_out_seat(record["session"]["participants"], record["session"]["state"]["metadata"]["clock_end"]) == mover
    assert _lapse_refusal(relay, record, mover, rec).startswith(HELD_WORDS)
    assert verify_game(**record)["verdict"] == "unverified"
    # the same record with no mark: the seat's own case for a lapse is complete, so only the relay's word held it back
    clean = copy.deepcopy(record)
    clean["session"]["state"]["metadata"].pop("beacon_wait")
    assert _lapse_refusal(relay, clean, mover, rec) == ""


def test_a_restart_that_did_not_cross_the_due_round_leaves_the_end_the_seats_own_and_its_lapse_reads_ok(relay, monkeypatch):
    """B-HOLD-1, B-DUE-3, B-DUE-4: the converse of the two above. A restart far before the due round (more than the grace
    away) writes no mark, the end is at the plain due round, the handed-its-turn seat that never acted signs a lapse and the end
    reads "unverified" without it and "ok" with it. The refusal above is the hold's doing, not a blanket refusal after a restart."""
    t = relay.table(BC.GAMES[BARGAIN]).open().deal()
    mover, rec = _hand_the_turn(relay, t)
    plain = _due(relay, t)
    _restart(relay, monkeypatch)
    assert not (_stored(t.sid)["state"].get("metadata") or {}).get("beacon_wait"), "a restart far from the due round held it"
    relay.chain.to_round(plain, after=1.0)
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "completed" and sess["state"]["metadata"]["clock_end"]["due_round"] == plain
    record = n1._record(relay.client, t.sid, t.agents)
    assert not due_rounds.record_held(record["session"])
    assert _lapse_refusal(relay, record, mover, rec) == ""
    assert verify_game(**record)["verdict"] == "unverified"
    _fresh_lapse_state(monkeypatch)
    assert t.tool(mover, "_sign_lapse", mover, t.sid) == "nothing", "no first sight of the end is kept: nothing is signed"
    assert t.tool(mover, "_note_end", mover, t.sid) == "noted"      # the bridge's first `session_completed` frame
    assert t.tool(mover, "_sign_lapse", mover, t.sid) == "sent", "the seat's own bridge did not sign its lapse"
    assert list(relay.raw(t.sid, mover)["state"]["metadata"][lapse.KEY]) == [mover]
    assert verify_game(**n1._record(relay.client, t.sid, t.agents))["verdict"] == "ok"
    assert t.tool(mover, "_sign_lapse", mover, t.sid) == "nothing", "a lapse is sent once"


# ── 3. the cases the due-rounds review listed as missing ───────────────────────────────────────────────────────

@pytest.mark.parametrize("module_type", HELD_GAMES)
def test_a_seat_of_a_table_held_past_its_old_due_round_and_released_can_still_move_and_nobody_is_ended(relay, module_type):
    """Review case 1 ("a marked table held past its due round and then released ... the seat can still move and nobody signs a
    lapse"); B-HOLD-1, B-DUE-1, B-DUE-4. The relay held the table until `mark`, 20 rounds past the old due round; the seat's
    client (reading the shifted due round from the served table) is not stopped, the relay takes the move, and the game goes on
    to a finish that is not a timeout: there is no clock end, so no seat is blamed and there is nothing to sign a lapse for."""
    game = BC.GAMES[module_type]
    t = relay.table(game).open().deal()
    data = BC.data_of(relay.raw(t.sid, t.agents[0]))
    plain, table = _due(relay, t), due_rounds.table_round(data)
    k = clock_rounds.k_rounds(int(data["move_time_limit_s"]))
    mark = rand.round_time(plain + 20) + 1.0
    _hold_at(t.sid, table, mark)
    assert _ruled_due(t.sid, module_type) == plain + 21 + k
    relay.chain.to_round(plain + 22, after=1.0)                     # past the old due round and its client margin
    mover, sent = t.waited_on()[0], relay.wire.moves
    answer = game.verb(t, mover)
    assert answer.get("success") is True, f"the seat was stopped for the relay's wait: {answer}"
    assert relay.wire.moves == sent + 1
    assert _stored(t.sid)["status"] == "active"
    assert t.play()["status"] == "completed", t.last
    record = n1._record(relay.client, t.sid, t.agents)
    end = (record["session"]["state"]["metadata"] or {}).get("clock_end") or {}
    assert end.get("termination") != "timeout" and not end.get("due_round"), end
    assert lapse.timed_out_seat(record["session"]["participants"], end) == ""
    _no_fail(verify_game(**record))


@pytest.mark.parametrize("module_type", HELD_GAMES)
def test_an_end_of_a_marked_table_never_reads_ok_under_any_label_or_none(relay, module_type):
    """Review case 4 ("an early end labeled forfeit or with no `clock_end`"); B-DUE-2, B-ZERO-1, on a real record. A marked
    table's clock end with the label a deadline causes ("timeout", "forfeit", "unrevealed") and no due round or signature is a
    FAIL for the end on time, whatever the label; a label no deadline causes, or none, is never "ok" either (the rules do not
    decide it), and a record with no `clock_end` at all, its result left as it was, is not "ok" for the clock."""
    t, due, record = _timed_out(relay, module_type)
    end = record["session"]["state"]["metadata"]["clock_end"]
    assert end["due_round"] == due and verify_game(**record)["verdict"] != "fail"
    for label in ("timeout", "forfeit", "unrevealed"):
        forged = copy.deepcopy(record)
        early = {**end, "termination": label, "due_round": None, "due_signature": None}
        forged["session"]["state"]["metadata"]["clock_end"] = early
        if isinstance(forged["session"].get("outcome"), dict):
            forged["session"]["outcome"] = {**forged["session"]["outcome"], "termination": label}
        report = verify_game(**forged)
        failed = [f for f in report["findings"] if f["status"] == "fail"]
        assert report["verdict"] == "fail" and any("end on time" in str(f["detail"]) for f in failed), (label, failed)
    for case, change in (("another label", {"termination": "walkover"}), ("no label", {"termination": None})):
        forged = copy.deepcopy(record)
        forged["session"]["state"]["metadata"]["clock_end"] = {**end, **change, "due_round": None, "due_signature": None}
        if isinstance(forged["session"].get("outcome"), dict):
            forged["session"]["outcome"] = {**forged["session"]["outcome"], **change}
        assert verify_game(**forged)["verdict"] != "ok", case
    gone = copy.deepcopy(record)
    gone["session"]["state"]["metadata"].pop("clock_end")
    assert verify_game(**gone)["verdict"] != "ok", "no clock end stated: nothing says why the game ended"


def test_every_missing_case_of_the_due_rounds_review_is_named_and_pinned():
    """The due-rounds review's list of missing tests, each against the test that pins it on this tree (a name that is gone or
    renamed fails here, so the list cannot go stale): (1) a held-and-released table whose seat can still move:
    `test_a_seat_of_a_table_held_past_its_old_due_round_and_released_can_still_move_and_nobody_is_ended` (this file);
    (2) `_stamp_due` with the due signature withheld never restarts the move clock:
    `test_an_end_whose_due_round_signature_cannot_be_read_neither_restarts_the_clock_nor_reopens_play`
    (Spillway v2 with reveals in is NOT covered: no real-relay table of it is played to the end on a withheld round here);
    (3) a leave at a three-seat marked table after the due round and before the sweep:
    `test_a_seat_that_leaves_a_marked_table_after_its_due_round_leaves_the_end_to_the_sweep`;
    (4) an early end under any label or none: `test_an_end_of_a_marked_table_never_reads_ok_under_any_label_or_none` (this file) and
    `test_an_early_end_of_a_marked_table_fails_under_any_label_or_none` (pure);
    (5) a client whose clock is behind: `test_a_client_stops_by_the_beacon_clock_and_counts_a_hold`."""
    from tests import test_due_rounds_contract as contract
    from tests import test_due_rounds_holds as holds
    for mod, name in (
            (contract, "test_an_end_whose_due_round_signature_cannot_be_read_neither_restarts_the_clock_nor_reopens_play"),
            (contract, "test_a_seat_that_leaves_a_marked_table_after_its_due_round_leaves_the_end_to_the_sweep"),
            (holds, "test_an_early_end_of_a_marked_table_fails_under_any_label_or_none"),
            (holds, "test_a_client_stops_by_the_beacon_clock_and_counts_a_hold")):
        assert callable(getattr(mod, name, None)), f"{mod.__name__}.{name} is gone: the review's case is no longer pinned"
