"""Due rounds after a hold, and the ends of a marked table read from the signed data (B-DUE-1, B-DUE-2, B-HOLD-1, B-HOLD-2).

A table whose relay could not read a round it needed (`metadata.beacon_wait`, the relay's last look) counts a deadline from
the first round after that look, in ONE place (`due_rounds.counted_from`), which the relay, a client's stop and a verifier all
read. What rests on that mark is the relay's word: it reads "unverified", never "ok" and never FAIL. And an end that rests on a
move deadline is found from the signed data, under any label the relay chooses. Pure: a state, a session dict, a log."""
# ruff: noqa: F811
from __future__ import annotations

from typing import Any

from emporia import beacon_clock, due_rounds, game_settings, lapse, rand, rand_game, rand_moves
from emporia.beacon_game import FAIL, UNCHECKED
from emporia.mcp_tools.sessions import lapse_problem
from tests.test_due_rounds import (AUCTION, DICE, K, LIMIT, R, SPILLWAY, _dice_state, at, drand, entry, module,  # noqa: F401
                                   session, table_data)

#: The relay's last look at the table's round: 50 rounds after it, so a deadline counts from round R + 51.
MARK = rand.round_time(R + 50) + 1.5
BASE = R + 51
T_OLD = rand.round_time(R) - 5000.0


def held(sess: dict[str, Any], marks: dict[str, Any] | None = None) -> dict[str, Any]:
    sess["state"]["metadata"]["beacon_wait"] = marks if marks is not None else {str(R): MARK}
    return sess


# ── one reading of a hold ─────────────────────────────────────────────────────────────────────────────────────────

def test_a_hold_moves_a_due_round_to_the_release_in_one_place_and_only_a_mark_that_counts_does():
    """B-DUE-1: `max(X, round_at(mark) + 1)` for a round a deadline counts from; no mark, a mark on another round, a mark
    older than the round, one past the 72-hour give-up or a garbled one leave the schedule as it was."""
    dice, spill = module(DICE), module(SPILLWAY)
    data = table_data(bids=[])
    assert dice.due_round(data) == R + K
    assert dice.due_round(rand_game.ruled(data, {"beacon_wait": {str(R): MARK}})) == BASE + K
    for marks in ({str(R + 1): MARK}, {str(R): MARK + rand_game.BEACON_GIVE_UP_S}, {str(R): rand.round_time(R) - 5},
                  {str(R): "garbled"}, {}):
        assert dice.due_round(rand_game.ruled(data, {"beacon_wait": marks})) == R + K, marks
    # the whole bank moves with the table's round; a chained game moves only the move that counts from the held round
    banked = rand_game.ruled(table_data(bids=[{}] * 3), {"beacon_wait": {str(R): MARK}})
    assert dice.due_round(banked) == BASE + 4 * K
    named = R + 300
    mark2 = rand.round_time(named + 7) + 1.0
    after = rand_game.ruled(table_data(moves=[{"round": named}]), {"beacon_wait": {str(named): mark2}})
    assert spill.due_round(after) == named + 8 + K
    acts = [{"action": "drop", "payload": {"round": named}}, {"action": "drop", "payload": {"round": named + 40}}]
    assert spill.act_dues(rand_game.ruled(table_data(), {"beacon_wait": {str(named): mark2}}), acts) == [R + K, named + 8 + K]


def test_the_relays_clock_for_a_held_table_ends_with_the_shifted_due_round_not_the_old_one(at):
    """B-HOLD-1: the relay held the table for longer than a limit; the move clock restarted at the last look, and the due round
    counts from there too, so it is not up while the due round after the release is unpublished."""
    dice = module(DICE)
    mark = rand.round_time(R + K + 20) + 1.0              # the old due round (R + K) was published before the release
    state = _dice_state(marked=True, started=mark)
    state.metadata["beacon_wait"] = {str(R): mark}
    at(mark + LIMIT + 1.0)                                 # the relay's own clock is out; the shifted due round is not published
    assert not dice.move_time_up(state, "turn_started_at")
    at(rand.round_time(R + K + 21 + K) + 1.0)
    assert dice.move_time_up(state, "turn_started_at")


def test_a_marked_table_whose_due_round_cannot_be_computed_has_the_relays_clock_not_none(at):
    """B-DUE-1: `due is None` (no round stored) was "never times out"; it falls back to the relay's clock."""
    dice = module(DICE)
    state = _dice_state(marked=True, started=T_OLD)
    state.data["rand"] = {"beacon_sig": "ab" * 48}
    at(T_OLD + 2 * LIMIT)
    assert dice.move_time_up(state, "turn_started_at")


# ── the client ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_client_stops_by_the_beacon_clock_and_counts_a_hold(monkeypatch):
    """B-DUE-1: a machine whose clock runs behind still stops two rounds before the due round (the time it reads is
    corrected by the beacon), and a seat whose table was held is not stopped for the relay's wait."""
    dice = module(DICE)
    due = R + 2 * K                                         # the second bid of `session()`
    true_now = rand.round_time(due - 2) + 0.5
    monkeypatch.setattr(beacon_clock, "floor", lambda: true_now)
    slow = true_now - 20.0
    why = rand_moves.stop_problem(dice, session(), "bid", slow)
    assert why and f"round {due}" in why, "a slow clock must still stop"
    assert rand_moves.stop_problem(dice, held(session()), "bid", true_now) == "", "a hold moves the due round: nothing to stop for"
    monkeypatch.setattr(beacon_clock, "floor", lambda: rand.round_time(BASE + 2 * K - 2) + 0.5)
    assert rand_moves.stop_problem(dice, held(session()), "bid", 0.0), "the shifted due round stops it as the old one did"


# ── the verifier ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_an_end_on_time_after_a_hold_names_the_shifted_round_and_reads_unverified_never_ok(drand):
    """B-DUE-2, B-HOLD-2: the stored due round must be the shifted one with its signature (the old one is a FAIL), and an end
    that stands only on the relay's mark reads "unverified"."""
    dice = module(DICE)
    sess = held(session())
    assert due_rounds.end_due(dice, sess) == BASE + 2 * K and due_rounds.held_end(dice, sess)
    status, text = due_rounds.problem(dice, sess, [entry(0)])
    assert status == FAIL and "fixes round" in text                       # it names the old round
    sess["state"]["metadata"]["clock_end"].update(due_round=BASE + 2 * K, due_signature=f"sig{BASE + 2 * K}")
    status, text = due_rounds.problem(dice, sess, [entry(0)])
    assert status == UNCHECKED and "hold" in text
    assert not due_rounds.held_end(dice, session())


def test_an_act_in_time_only_because_of_a_hold_reads_unverified_and_one_late_by_the_shifted_schedule_fails(drand):
    """B-DUE-2, B-HOLD-2: an act whose witness reached the old due round but not the shifted one is never a FAIL and never
    "ok"; past the shifted round it is a FAIL as before."""
    dice = module(DICE)
    sess = held(session())
    on_hold = [entry(0, "bid", "a", witness={"prev": "x", "seen": R + K + 10})]
    assert due_rounds.late_problem(dice, sess, on_hold) == ""
    assert "hold" in due_rounds.held_problem(dice, sess, on_hold)
    assert due_rounds.held_problem(dice, session(), on_hold) == ""
    assert "acted after its deadline" in due_rounds.late_problem(dice, session(), on_hold)
    too_late = [entry(0, "bid", "a", witness={"prev": "x", "seen": BASE + K})]
    assert "acted after its deadline" in due_rounds.late_problem(dice, sess, too_late)


def test_no_lapse_is_signed_or_credited_for_a_table_with_a_hold_on_its_deadlines_round():
    """B-DUE-3, B-DUE-4: the miss is shown only by the relay's word for a hold, so the seat does not sign one and a reader
    credits none."""
    plain, on_hold = session(), held(session())
    for sess in (plain, on_hold):
        sess["status"] = "completed"
        sess["outcome"] = sess["state"]["metadata"]["clock_end"]
    assert "hold" in lapse_problem(on_hold, "a", R, R + 10 * K)
    assert "hold" not in lapse_problem(plain, "a", R, R + 10 * K)
    assert due_rounds.record_held(on_hold) and not due_rounds.record_held(plain)
    ent = {"agent_id": "a", "stable_id": "s", "ending": lapse.TIMEOUT, "step": 1, "round": BASE + 2 * K, "at": "x",
           "signature": "y"}
    on_hold["state"]["metadata"]["lapses"] = {"a": ent}
    _, credited = lapse.read(on_hold, [], {}, {"s": "a"}, due=BASE + 2 * K, held=True)
    assert not credited


# ── an end read from the signed data, not from its label ─────────────────────────────────────────────────────────

def _end(termination: str, **extra: Any) -> dict[str, Any]:
    return {"winner": "b", "outcome_type": "won", "termination": termination, **extra}


def test_an_early_end_of_a_marked_table_fails_under_any_label_or_none(drand):
    """B-DUE-2: the table's play is not over in the signed data, so a timeout, a forfeit or an unrevealed result must carry
    the due round and its signature, whatever label the relay chose, and also when the end is only in the outcome."""
    dice = module(DICE)
    for label in ("timeout", "forfeit", "unrevealed"):
        status, text = due_rounds.problem(dice, session(end=_end(label)), [entry(0)])
        assert status == FAIL and "fixes round" in text, label
    no_clock_end = session(end={})
    no_clock_end["outcome"] = _end("timeout")
    assert due_rounds.problem(dice, no_clock_end, [entry(0)])[0] == FAIL
    published_only = session(end={})
    assert due_rounds.problem(dice, published_only, [entry(0)], published=_end("forfeit"))[0] == FAIL


def test_the_ends_no_deadline_causes_are_not_held_to_a_due_round(drand):
    """B-DUE-2: a forfeit a signed leave caused, a rule's own end, a void, and anything after the play is over in the signed
    data say nothing here (so an honest relay's record is not a FAIL)."""
    dice = module(DICE)
    for end in (_end("forfeit", forfeited_by="a"), _end("four"), _end("void")):
        assert due_rounds.problem(dice, session(end=end), [entry(0)]) is None, end
    over = session(end=_end("forfeit"), data_extra={"ended": {"how": "bids"}})
    assert due_rounds.problem(dice, over, [entry(0)]) is None


def test_an_auctions_bid_reveal_forfeit_rests_on_the_deadline_only_while_a_seat_is_still_to_reveal(drand):
    """B-DUE-2: with nobody pending, the seats owed are the ones that left (the leave's forfeit); with a seat pending the
    clock caused it, and it carries the phase's due round."""
    auction = module(AUCTION)
    forfeit = _end("forfeit")
    owed = session(AUCTION, end=forfeit, data_extra={"phase": "reveal", "pending": []})
    assert due_rounds.problem(auction, owed, [entry(0, "commit")]) is None
    pending = session(AUCTION, end=forfeit, data_extra={"phase": "reveal", "pending": ["b"]})
    status, text = due_rounds.problem(auction, pending, [entry(0, "commit")])
    assert status == FAIL and "fixes round" in text
    pending["state"]["metadata"]["clock_end"].update(due_round=R + 2 * K, due_signature=f"sig{R + 2 * K}")
    assert due_rounds.problem(auction, pending, [entry(0, "commit")]) is None


# ── the flag, the idle sweep ──────────────────────────────────────────────────────────────────────────────────────

def test_a_relay_that_sets_clock_rounds_on_a_table_with_an_unsigned_seat_fails():
    """B-DUE-1: the stored flag is held to the signed claims even when a seat signed none (`marked` is false then)."""
    dice = module(DICE)
    sess = {"session_id": "s1", "participants": ["a", "b"], "creation": {}, "config": {"players": 2},
            "state": {"metadata": {game_settings.CLOCK_ROUNDS_KEY: True}, "data": {}}}
    found = game_settings.finding(dice, sess, None)
    assert found is not None and found[0] == FAIL and "deadlines" in found[1]
    sess["state"]["metadata"] = {}
    found = game_settings.finding(dice, sess, None)
    assert found is None or found[0] != FAIL


def test_the_idle_sweep_leaves_a_marked_table_inside_its_due_round_alone(at):
    """B-DUE-1: a time bank's deadline can lie past the 24-hour idle limit; the due round decides, never past the give-up."""
    from emporia.routes.sessions import sweeps
    state = _dice_state(marked=True, started=rand.round_time(R), bids=1)
    s = {"module_type": DICE, "state": state.to_dict()}
    at(rand.round_time(R + 2 * K) - 1.0)
    assert sweeps._due_pending(s)
    at(rand.round_time(R + 2 * K) + 1.0)
    assert not sweeps._due_pending(s)
    plain = {"module_type": DICE, "state": _dice_state(marked=False, started=rand.round_time(R), bids=1).to_dict()}
    at(rand.round_time(R + 2 * K) - 1.0)
    assert not sweeps._due_pending(plain)
