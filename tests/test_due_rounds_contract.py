"""Due rounds (B-DUE-1, B-DUE-2) played under the real rules: every game with a deadline schedule, entered, played and
checked through the agent's own tools on the test beacon (`tests/beacon_chain.py`, one clock the test moves).

For each of Spillway (v1, v2), Liar's dice, Bargain and the auction:

* a table whose every seat signed `clock-rounds` is marked by the relay, takes acts before their due round, refuses the
  one after it, and a client stops two rounds before it;
* its end on time stores the due round and that round's drand signature, never before it, and `verify` and the export check
  read it (a later end is fine; an earlier round, a missing or another signature each FAIL);
* a table with one seat that signed no claim (a 2.1.2 client's) is not marked and plays on the relay's clock, as before.

The 2.1.2 client playing the same game on this relay is `tests/test_beacon_contract.py::test_8_…`. The pure parts (the
schedules, the checks) are `tests/test_due_rounds.py` and `tests/test_clock_rounds.py`."""
# ruff: noqa: F811
from __future__ import annotations

import copy
import json
import os
from typing import Any

import pytest

from emporia import beacon_clock, beacon_game, clock_rounds, commit_reveal, due_rounds, rand
from emporia import relay_server as rs
from emporia.game_export import verify_line
from emporia.mcp_tools import sessions as tool_sessions
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from emporia.verify import verify_game
from tests import beacon_chain as BC
from tests import test_n1_matrix as n1
from tests.test_beacon_contract import Relay, relay  # noqa: F401  (the fixture: this tree's relay and the test beacon)

pytestmark = pytest.mark.real_beacon

BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
SPILLWAY, SPILLWAY2 = "emporia:spillway:v1", "emporia:spillway:v2"
DUE_GAMES = (BARGAIN, DICE, AUCTION, SPILLWAY, SPILLWAY2)
BANKED = (BARGAIN, DICE)
each_game = pytest.mark.parametrize("module_type", DUE_GAMES)


def _module(module_type: str):
    load_bundled_modules()
    return MODULE_REGISTRY[module_type]()


def _due(relay: Relay, t: BC.Table) -> int:
    """The round the act the table waits on is due before, as the game reads it from the served table."""
    due = _module(t.game.module_type).due_round(BC.data_of(relay.raw(t.sid, t.agents[0])))
    assert isinstance(due, int) and due > 0, "the table waits on no deadline-bound act"
    return due


def _stored(sid: str) -> dict[str, Any]:
    s = rs.load_session(sid)
    assert s is not None
    return s


def _by_hand(module_type: str) -> tuple[str, dict[str, Any]]:
    """An act of the game as a player could send it without the tools' checks: the action and a payload shaped as its
    module takes it (the time is looked at before what the payload says)."""
    named = rand.round_at(beacon_clock.now()) + 10_000
    return {
        DICE: ("bid", {"quantity": 1, "face": 2}),
        BARGAIN: ("offer", {"keep": {"silk": 2, "spice": 1, "amber": 0}}),
        AUCTION: ("commit", {"commitment": commit_reveal.commitment(10, os.urandom(32).hex())}),
        SPILLWAY: ("drop", {"channel": 1, "round": named}),
        SPILLWAY2: ("drop", {"channel": 1, "round": named, "gate": 2}),
    }[module_type]


# ── the table is marked, takes acts in time, refuses the late one; the client stops earlier ─────────────────────

@each_game
def test_a_table_whose_every_seat_signed_clock_rounds_is_marked_and_plays_to_a_verified_end(relay, module_type):
    """B-DUE-1: every seat's claim carries `clock-rounds`, the relay states `clock_rounds` in the table's metadata, every act
    taken is before its due round (its own witness never reaches it), and the finished game verifies "ok"; a stored flag
    that is not what the claims say is a FAIL."""
    game = BC.GAMES[module_type]
    t = relay.table(game).open().deal()
    sess = relay.raw(t.sid, t.agents[0])
    for p in t.agents:
        assert "clock-rounds" in sess["creation"]["joins"][p]["settings"]["guards"], f"{p} signed no clock-rounds guard"
    assert (_stored(t.sid)["state"].get("metadata") or {}).get("clock_rounds") is True
    assert t.play()["status"] == "completed", t.last
    record = n1._record(relay.client, t.sid, t.agents)
    report = verify_game(**record)
    assert report["verdict"] == "ok", [f for f in report["findings"] if f["status"] != "ok"]
    # the schedule against the real log: one due round per act, never before the table's round + k, none passed by the
    # act's own witness
    module = _module(module_type)
    log = [e for e in record["log"] if not e.get("genesis")]
    acts = due_rounds._acts(module, log)
    dues = module.act_dues(record["session"]["state"]["data"], acts)
    assert acts and len(dues) == len(acts) and all(isinstance(d, int) for d in dues)
    table = due_rounds.table_round(record["session"]["state"]["data"])
    assert all(d >= table + clock_rounds.k_rounds(BC.data_of(record["session"])["move_time_limit_s"]) for d in dues)
    if module.CLOCK_ROUNDS != due_rounds.PHASE:
        assert dues == sorted(dues)
    assert due_rounds.late_problem(module, record["session"], log) == ""
    forged = copy.deepcopy(record)
    forged["session"]["state"]["metadata"]["clock_rounds"] = False         # the relay un-marks a table every seat marked
    assert verify_game(**forged)["verdict"] == "fail"


@each_game
def test_a_client_stops_before_the_due_round_and_the_relay_refuses_an_act_after_it(relay, module_type):
    """B-DUE-1: a client sends nothing within `CLIENT_MARGIN_ROUNDS` of the due round (it names the round); the relay takes an
    act only while its due round is not published, and refuses the one after."""
    game = BC.GAMES[module_type]
    t = relay.table(game).open().deal()
    due = _due(relay, t)
    mover = t.waited_on()[0]
    sent = relay.wire.moves
    relay.chain.to_round(due - clock_rounds.CLIENT_MARGIN_ROUNDS, after=0.5)
    held = game.verb(t, mover)
    assert held.get("success") is not True and "due before drand round" in json.dumps(held), held
    assert relay.wire.moves == sent, "a move was sent within the client's margin"
    relay.chain.to_round(due, after=1.0)
    action, payload = _by_hand(module_type)
    late = relay.act(t.sid, mover, action, payload)
    assert late.status_code != 200, late.text[:300]
    assert any(w in late.text for w in ("time for this move ran out", "phase is over")), \
        f"refused for another reason than the due round: {late.text[:300]}"


# ── the end on time ─────────────────────────────────────────────────────────────────────────────────────────────

def _timed_out(relay: Relay, module_type: str):
    """A table nobody moves at, swept once its first deadline is out: the table and its record."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    due = _due(relay, t)
    relay.chain.to_round(due, after=1.0)
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "completed", f"{module_type}: the table was not ended once its due round was out"
    return t, due, n1._record(relay.client, t.sid, t.agents)


@each_game
def test_the_end_on_time_of_a_marked_table_stores_its_due_round_and_signature_and_verifies(relay, module_type):
    """B-DUE-2: the end names the round the signed data fixes and stores that round's drand signature; `verify` and the
    export check read it (without the timed-out seat's lapse the end stays "unverified", never "fail"); an earlier round,
    no round, no signature and another round's signature each FAIL, in `verify` and in the export check."""
    t, due, record = _timed_out(relay, module_type)
    end = record["session"]["state"]["metadata"]["clock_end"]
    assert end["termination"] == "timeout" and end["due_round"] == due and end["due_signature"] == relay.chain.sig(due)
    assert end["due_round"] == _module(module_type).due_round(BC.data_of(record["session"]))
    report = verify_game(**record)
    assert report["verdict"] != "fail", [f for f in report["findings"] if f["status"] == "fail"]
    line = n1._exported_line(relay.client, module_type, t.sid)
    assert line is not None
    relay_key = line["referee"]["relay_public_key"]
    assert verify_line(line, relay_key)["verdict"] != "fail"
    for case, change in (("early", {"due_round": due - 1}), ("no round", {"due_round": None}),
                         ("no signature", {"due_signature": None}),
                         ("another round's signature", {"due_signature": relay.chain.sig(due + 1)})):
        forged = copy.deepcopy(record)
        forged["session"]["state"]["metadata"]["clock_end"].update(change)
        report = verify_game(**forged)
        failed = [f for f in report["findings"] if f["status"] == "fail"]
        assert report["verdict"] == "fail" and any("end on time" in str(f["detail"]) for f in failed), (case, failed)
        found = beacon_game.check_record(_module(module_type), forged["session"], None, None, forged["log"])
        assert found is not None and found[0] == "fail", f"{case}: check_record (what the script reads) passes it"
        bad = copy.deepcopy(line)
        bad["final_state"]["metadata"]["clock_end"].update(change)
        flawed = verify_line(bad, relay_key)
        assert flawed["verdict"] == "fail", f"{case}: the export check passes it"
        assert any("end on time" in str(f["detail"]) for f in flawed["findings"] if f["status"] == "fail"), \
            f"{case}: the export check fails it, but not for the end on time"


@each_game
def test_an_end_on_time_never_comes_before_its_due_round(relay, module_type):
    """B-DUE-2: the sweep ends nothing a round early; the relay's end names a round that is published, and ends when it is."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    due = _due(relay, t)
    relay.chain.to_round(due - 1, after=0.5)
    relay.sweep()
    assert _stored(t.sid)["status"] == "active", "ended a round before it was due"
    relay.chain.to_round(due, after=1.0)
    relay.sweep()
    assert _stored(t.sid)["status"] == "completed"


# ── an unmarked table plays on the relay's clock ────────────────────────────────────────────────────────────────

@pytest.fixture
def seat_without_a_claim(monkeypatch):
    """A seat that signs no settings claim (a 2.1.2 client's entry, which a relay that has not dropped 2.1.2 still takes)."""
    real = tool_sessions._settings_claim
    quiet: set[str] = set()

    def claim(aid, *args, **kwargs):
        return None if aid in quiet else real(aid, *args, **kwargs)
    monkeypatch.setattr(tool_sessions, "_settings_claim", claim)
    return quiet


@each_game
def test_a_table_with_a_seat_that_signed_no_claim_is_not_marked_and_plays_on_the_relay_clock(
        relay, seat_without_a_claim, module_type):
    """B-DUE-1, B-N1-4: one seat without the guard and the table is held to nothing new: no `clock_rounds` in its metadata, an
    end on time carries no due round, and the whole record reads as it did before (not a failure)."""
    game = BC.GAMES[module_type]
    t = relay.table(game)
    seat_without_a_claim.add(t.agents[-1])
    t.open().deal()
    assert (_stored(t.sid)["state"].get("metadata") or {}).get("clock_rounds") is not True
    module = _module(module_type)
    due = module.due_round(BC.data_of(relay.raw(t.sid, t.agents[0])))
    relay.chain.to_round(due, after=1.0)
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "completed"
    end = sess["state"]["metadata"]["clock_end"]
    assert "due_round" not in end and "due_signature" not in end
    record = n1._record(relay.client, t.sid, t.agents)
    assert verify_game(**record)["verdict"] != "fail"


@pytest.mark.parametrize("module_type", BANKED)
@pytest.mark.parametrize("marked", [True, False])
def test_a_marked_table_keeps_a_banked_seat_its_unused_time_where_an_unmarked_one_runs_out(
        relay, seat_without_a_claim, module_type, marked):
    """B-DUE-1: the first mover moved at once, so the second move is due at the table's round + 2k rounds. The relay's own
    clock (the first move's time + the limit) is long out a minute after the limit: a marked table is still waiting, an
    unmarked one (one seat signed no claim) ended on the clock; the marked one ends at the second due round, naming it."""
    game = BC.GAMES[module_type]
    t = relay.table(game)
    if not marked:
        seat_without_a_claim.add(t.agents[-1])
    t.open().deal()
    first = _due(relay, t)
    assert t.step() is True, t.last                                         # the first mover moves at once
    second = _due(relay, t)
    limit = int(BC.data_of(relay.raw(t.sid, t.agents[0]))["move_time_limit_s"])
    assert second - first == clock_rounds.k_rounds(limit)
    relay.chain.advance(limit + 60.0)
    relay.sweep()
    status = _stored(t.sid)["status"]
    assert status == ("active" if marked else "completed"), f"marked={marked}: {status} a minute after the relay's clock"
    if marked:
        relay.chain.to_round(second, after=1.0)
        relay.sweep()
        sess = _stored(t.sid)
        assert sess["status"] == "completed" and sess["state"]["metadata"]["clock_end"]["due_round"] == second


# ── a hold, a signature that cannot be read, a leave after the due round ────────────────────────────────────────

HELD_GAMES = (DICE, BARGAIN, AUCTION)


def _hold_at(sid: str, table_round: int, mark: float) -> None:
    """The relay's own record of a wait it held until `mark` (`sweeps._hold_for_beacon`: the wait mark in the metadata and the
    move clock started again at that time), written as the sweep writes it."""
    from datetime import UTC, datetime

    from emporia import relay_state
    st = _stored(sid)["state"]
    key = "turn_started_at" if st["data"].get("turn_started_at") else "phase_started_at"
    data = {**st["data"], key: datetime.fromtimestamp(mark, UTC).isoformat()}
    meta = {**(st.get("metadata") or {}), "beacon_wait": {str(table_round): mark}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                     (json.dumps({**st, "data": data, "metadata": meta}), sid))


@pytest.mark.parametrize("module_type", HELD_GAMES)
def test_a_table_held_past_its_due_round_is_ended_at_the_due_round_counted_from_the_release(relay, module_type):
    """B-DUE-1, B-HOLD-1: the relay held the table for longer than a limit. Its own clock is out a limit after the release, one
    round before the due round counted from the release is published: the table is not ended then, and the end it makes
    after names the shifted round and reads "unverified" (the mark is the relay's word), never "ok", never "fail"."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    data = BC.data_of(relay.raw(t.sid, t.agents[0]))
    plain = _due(relay, t)
    table = due_rounds.table_round(data)
    limit = int(data["move_time_limit_s"])
    mark = rand.round_time(plain + 20) + 1.0              # the old due round was published 20 rounds before the release
    shifted = plain + 21 + clock_rounds.k_rounds(limit)
    _hold_at(t.sid, table, mark)
    relay.chain.advance(max(0.0, mark + limit + 1.0 - relay.chain.true()))      # the relay's clock is out, the shifted round not
    relay.sweep()
    assert _stored(t.sid)["status"] == "active", "ended for the relay's wait: the due round counts from the release"
    relay.chain.to_round(shifted, after=1.0)
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "completed"
    assert sess["state"]["metadata"]["clock_end"]["due_round"] == shifted
    report = verify_game(**n1._record(relay.client, t.sid, t.agents))
    assert report["verdict"] == "unverified", [f for f in report["findings"] if f["status"] != "ok"]
    assert any("hold" in str(f["detail"]) for f in report["findings"] if f["status"] != "ok")


@pytest.mark.parametrize("module_type", HELD_GAMES)
def test_an_end_whose_due_round_signature_cannot_be_read_neither_restarts_the_clock_nor_reopens_play(relay, module_type):
    """B-DUE-2: the due round is published and the relay cannot fetch its signature. The table is not ended and its move
    clock is NOT started again (so no seat gets a new limit and no act is taken); the next sweep, with the signature, ends it."""
    t = relay.table(BC.GAMES[module_type]).open().deal()
    due = _due(relay, t)
    relay.chain.to_round(due, after=1.0)
    relay.chain.withhold(due)

    def clocks() -> dict[str, Any]:
        st = _stored(t.sid)["state"]
        return {k: st["data"].get(k) for k in ("turn_started_at", "phase_started_at")}
    before = clocks()
    relay.sweep()
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "active" and clocks() == before, "the move clock was started again for the relay's wait"
    assert str(due) not in ((sess["state"].get("metadata") or {}).get("beacon_wait") or {})
    action, payload = _by_hand(module_type)
    late = relay.act(t.sid, t.waited_on()[0], action, payload)
    assert late.status_code != 200 and any(w in late.text for w in ("time for this move ran out", "phase is over")), late.text[:300]
    relay.chain.release()
    from emporia.routes import beacon as beacon_route
    beacon_route._MISS.clear()           # (the relay remembers a failed lookup for a while)
    relay.sweep()
    done = _stored(t.sid)
    assert done["status"] == "completed" and done["state"]["metadata"]["clock_end"]["due_round"] == due


def test_a_seat_that_leaves_a_marked_table_after_its_due_round_leaves_the_end_to_the_sweep(relay):
    """B-DUE-2: a table of three plays on without a seat, and the leave asks the rules whether the move clock is up. That end is
    the sweep's (it stamps the due round); ended in the leave it would carry none and FAIL an honest relay."""
    from tests.emporia_helpers import _leave_body_v2
    t = relay.table(BC.GAMES[AUCTION]).open().deal()
    due = _due(relay, t)
    relay.chain.to_round(due, after=1.0)
    leaver = t.agents[-1]
    done = relay.client.post(f"/sessions/{t.sid}/abandon", json=_leave_body_v2(relay.client, t.sid, leaver),
                             headers={"x-emporia-agent-id": leaver})
    assert done.status_code == 200, done.text
    assert _stored(t.sid)["status"] == "active" and done.json()["table"] == "goes_on"
    relay.sweep()
    sess = _stored(t.sid)
    assert sess["status"] == "completed" and sess["state"]["metadata"]["clock_end"]["due_round"] == due


@pytest.mark.parametrize("module_type", HELD_GAMES)
def test_a_restart_across_the_due_round_holds_the_table_and_its_end_reads_unverified(relay, module_type, monkeypatch):
    """B-HOLD-1 (restart): the relay was down across a marked table's due round. At start the re-arm pass records the downtime
    as a hold (the stored wait mark), the first sweep does not end the seat, and the end it makes later names a later round
    and reads "unverified", never "ok"."""
    from emporia import restart_grace
    from emporia.routes.sessions import sweeps
    t = relay.table(BC.GAMES[module_type]).open().deal()
    plain = _due(relay, t)
    relay.chain.to_round(plain + 5, after=1.0)                      # the relay was down: its due round went by
    monkeypatch.setattr(restart_grace, "STARTED_AT", relay.chain.true())
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset())
    sweeps.rearm_timers()
    assert t.sid in restart_grace.RUNNING_AT_START
    assert (_stored(t.sid)["state"].get("metadata") or {}).get("beacon_wait"), "the restart recorded no hold"
    relay.sweep()
    assert _stored(t.sid)["status"] == "active", "a seat was timed out for the relay's own downtime"
    for _ in range(400):                                            # the shifted due round, a round at a time
        relay.chain.advance(3.0)
        relay.sweep()
        if _stored(t.sid)["status"] == "completed":
            break
    sess = _stored(t.sid)
    assert sess["status"] == "completed", "the held table never ended"
    assert sess["state"]["metadata"]["clock_end"]["due_round"] > plain
    report = verify_game(**n1._record(relay.client, t.sid, t.agents))
    assert report["verdict"] == "unverified", [f for f in report["findings"] if f["status"] != "ok"]


# ── S9: a sweep that awaited a beacon round never writes its stale snapshot over a signed act that landed meanwhile ──

@pytest.mark.parametrize("module_type", HELD_GAMES)
def test_a_sweep_never_writes_a_stale_table_over_a_round_proof_that_landed_while_it_waited(relay, module_type):
    """The sweep loads the table, awaits a beacon round, and writes. A round proof lands in the metadata in that wait (no
    new step): the hold mark and the clock's end are written from the row as it is now, so the proof stays."""
    from emporia.module_sdk import SessionState
    from emporia.routes.sessions import round_proofs, sweeps
    from emporia.routes.sessions.finish import _store_clock_end
    t = relay.table(BC.GAMES[module_type]).open().deal()
    read = _stored(t.sid)                                             # what the sweep read before it awaited
    state = SessionState.from_dict(read["state"])
    proof = {"agent_id": t.agents[0], "stable_id": "stable", "round": 7, "beacon_signature": "ab" * 48, "witness": {}, "signature": "cd" * 32}
    assert round_proofs._keep(t.sid, proof) == "stored"
    sweeps._hold_for_beacon(_module(module_type), read, state, 9, 1.0)
    meta = _stored(t.sid)["state"]["metadata"]
    assert meta[round_proofs.PROOFS_KEY] == [proof] and sweeps.HOLD_KEY in meta
    _store_clock_end(t.sid, state, {"outcome_type": "draw"}, loaded=read["state"].get("metadata") or {})
    meta = _stored(t.sid)["state"]["metadata"]
    assert meta[round_proofs.PROOFS_KEY] == [proof] and meta["clock_end"] == {"outcome_type": "draw"}
