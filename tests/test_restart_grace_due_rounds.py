"""B-HOLD-1: the relay's own downtime is a hold on a table held to due rounds. A marked table found running at a start whose
due round fell while the relay was down (or falls inside the grace after start) gets the wait mark a hold on an unread round
leaves, written at the start; its due round then counts from the first round after it, and an end that rests on that shift
reads "unverified", never "ok". Pure: a state, a session dict and a log (the relay's restart sweep calls the same
`due_rounds.restart_hold`), in the style of `tests/test_restart_grace.py` and `tests/test_due_rounds_holds.py`."""
# ruff: noqa: F811
from __future__ import annotations

from typing import Any

from emporia import due_rounds, rand, rand_game, relay_server, restart_grace  # noqa: F401  (the hub before the routes: the import cycle)
from emporia.beacon_game import FAIL, UNCHECKED
from emporia.routes.sessions import sweeps
from tests.test_due_rounds import DICE, K, R, drand, entry, module, session, table_data  # noqa: F401

OLD_DUE = R + 2 * K                                 # the second bid of `session()`: due before this round
META = {"clock_rounds": True}
GRACE = restart_grace.grace_s(600)
#: The relay came back 5 rounds' worth of time after the old due round (it was down across it).
STARTED = rand.round_time(OLD_DUE) + 150.0


def _marks(found: tuple[int, float] | None) -> dict[str, Any]:
    assert found is not None
    return {str(found[0]): found[1]}


def test_a_marked_table_running_at_start_whose_due_round_passed_in_the_downtime_counts_it_from_the_start_and_reads_unverified(drand):
    """B-HOLD-1: down across the due round: not ended at start (its due round is later than the start), the due round moves
    later by the downtime, and the later end on time reads "unverified" (never "ok"; the old round is a FAIL)."""
    dice = module(DICE)
    data = table_data(bids=[{"n": 1}])
    assert dice.due_round(data) == OLD_DUE and rand.round_time(OLD_DUE) < STARTED
    found = due_rounds.restart_hold(dice, data, META, STARTED, GRACE)
    assert found == (R, STARTED)
    marks = _marks(found)
    new_due = dice.due_round(rand_game.ruled(data, {**META, "beacon_wait": marks}))
    assert new_due == rand.round_at(STARTED) + 1 + (OLD_DUE - R), "the deadline counts from the first round after the start"
    assert new_due - OLD_DUE == rand.round_at(STARTED) + 1 - R and rand.round_time(new_due) > STARTED, \
        "shifted later by the downtime, and not yet published at the start: nothing ends the seat"
    sess = session()
    sess["state"]["metadata"]["beacon_wait"] = marks
    assert due_rounds.held_end(dice, sess) and due_rounds.end_due(dice, sess) == new_due
    on_old = due_rounds.problem(dice, sess, [entry(0)])
    assert on_old is not None and on_old[0] == FAIL, "an end naming the old round still fails"
    sess["state"]["metadata"]["clock_end"].update(due_round=new_due, due_signature=f"sig{new_due}")
    status, text = due_rounds.problem(dice, sess, [entry(0)])
    assert status == UNCHECKED and "hold" in text, "on time only by the relay's downtime hold: unverified, never ok"
    on_hold = [entry(0, "bid", "a", witness={"prev": "x", "seen": OLD_DUE + 1})]
    assert "hold" in due_rounds.held_problem(dice, sess, on_hold), "an act that reached the old round reads unverified too"
    # a due round that falls inside the grace after the start is held too
    soon = rand.round_time(OLD_DUE) - GRACE / 2
    assert due_rounds.restart_hold(dice, data, META, soon, GRACE) is not None


def test_a_hold_never_moves_a_due_round_earlier_and_a_table_not_due_by_then_is_left_alone():
    """B-HOLD-1: a table made after the start (its due round is far after the start), one whose mark is already later, and a
    table with no due round are unchanged; the mark only ever moves a deadline later."""
    dice = module(DICE)
    data = table_data(bids=[{"n": 1}])
    assert due_rounds.restart_hold(dice, data, META, rand.round_time(R) - 5000.0, GRACE) is None, "due long after the start"
    later = rand.round_time(OLD_DUE + 400) + 1.0
    assert due_rounds.restart_hold(dice, data, {**META, "beacon_wait": {str(R): later}}, STARTED, GRACE) is None, \
        "an earlier release never replaces a later one"
    older = rand.round_time(R + 10) + 1.0
    found = due_rounds.restart_hold(dice, data, {**META, "beacon_wait": {str(R): older}}, STARTED, GRACE)
    assert found == (R, STARTED), "a later release replaces an older mark"
    assert due_rounds.restart_hold(dice, {**data, "ended": {"winner": "a"}}, META, STARTED, GRACE) is None
    assert due_rounds.restart_hold(dice, {**data, "rand": {}}, META, STARTED, GRACE) is None
    assert due_rounds.restart_hold(dice, data, META, STARTED + rand_game.BEACON_GIVE_UP_S, GRACE) is None, \
        "past the 72-hour give-up a mark does not count (as for any hold)"


def test_an_unmarked_table_keeps_the_existing_grace_and_gets_no_hold(monkeypatch):
    """B-HOLD-1: a table not held to due rounds is read as before: no mark, and the relay-clock grace (`restart_grace`) spares
    its deadline end after a start."""
    dice = module(DICE)
    data = table_data(bids=[{"n": 1}])
    assert due_rounds.restart_hold(dice, data, {}, STARTED, GRACE) is None
    assert due_rounds.restart_hold(dice, data, {"clock_rounds": False}, STARTED, GRACE) is None
    monkeypatch.setattr(restart_grace, "STARTED_AT", 1000.0)
    monkeypatch.setattr(restart_grace, "RUNNING_AT_START", frozenset({"s1"}))
    state = sweeps.SessionState(data={"move_time_limit_s": 600}, current_agent="a", step_number=1, metadata={})
    assert sweeps._spared_for_restart(dice, "s1", state, {"termination": "timeout"}) is False, "outside the grace window"
    monkeypatch.setattr(restart_grace, "STARTED_AT", __import__("time").time() - 5)
    assert sweeps._spared_for_restart(dice, "s1", state, {"termination": "timeout"}) is True, "the existing grace spares it"


def test_a_hold_that_claims_a_downtime_with_no_restart_reads_unverified_and_is_never_ok(drand):
    """B-HOLD-1, B-HOLD-2: the mark is the relay's word, whatever it stands for. A record that states one over a late end
    reads "unverified" (not "ok", and not a FAIL for a seat); with no mark the same end on the old round reads as it did, and
    with the mark an end naming the old round fails: a relay cannot launder a late end into "ok" with a mark."""
    dice = module(DICE)
    fake = session()
    fake["state"]["metadata"]["beacon_wait"] = {str(R): STARTED}      # a downtime nobody can show: no restart is recorded
    new_due = due_rounds.end_due(dice, fake)
    assert new_due > OLD_DUE and due_rounds.held_end(dice, fake)
    fake["state"]["metadata"]["clock_end"].update(due_round=new_due, due_signature=f"sig{new_due}")
    status, _ = due_rounds.problem(dice, fake, [entry(0)])
    assert status == UNCHECKED
    plain = session()
    assert not due_rounds.held_end(dice, plain) and due_rounds.problem(dice, plain, [entry(0)]) is None
    fake["state"]["metadata"]["clock_end"].update(due_round=OLD_DUE, due_signature=f"sig{OLD_DUE}")
    status, _ = due_rounds.problem(dice, fake, [entry(0)])
    assert status == FAIL
