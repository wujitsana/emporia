"""2.1.3 verifier review (`research/audit-2026-12-11/beacon-review-76062b91.md`), findings 1, 2, 9, 10, 12 and 13: a
relay that cannot sign for a player must never get "ok" out of a verifier by what it leaves out, declares or stores.

Three verdicts: ok, unverified, fail. The forgeries are played on honest tables under the real round rules
(`tests/beacon_chain.py`, `tests/beacon_forgery.py`); the rules that need no table are read on small stand-in games.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from emporia import beacon_game, game_export
from emporia.game_kit import leavers
from emporia.modules import tesseract as T
from emporia.verify import FAIL, UNCHECKED, clock_end_finding, rules_outcome
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

# ── finding 1: a declared result is compared with the rules, never passed by leaving the rules out ────────────────


class _Rules:
    """A game decided by `all_in` (B wins), else ended by the clock; `clock_end` is read first, as every module does."""

    def __init__(self, over: bool = True, raises: bool = False, clock: dict[str, Any] | None = None) -> None:
        self.over, self.raises, self.clock = over, raises, clock

    def is_terminal(self, state):
        if self.raises:
            raise ValueError("the stored state is not one the rules can read")
        if ce := state.metadata.get("clock_end") or state.data.get("clock_end"):
            return True, ce
        if not self.over:
            return False, {}
        if self.clock:
            return True, self.clock
        return True, {"winner": "B", "outcome_type": "won", "termination": "bid_held"}


def _state(clock_end: dict[str, Any] | None = None, participants: list[str] | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {"participants": participants} if participants is not None else {}
    if clock_end:
        meta["clock_end"] = clock_end
    return {"data": {}, "metadata": meta, "step_number": 0}


LIE = {"winner": "A", "outcome_type": "won", "termination": "timeout"}


@pytest.mark.parametrize("declared", [None, {}])
def test_a_game_with_no_declared_result_is_unchecked_never_a_silent_pass(declared):
    """B-VERIFY-9 (review 1d): with nothing declared the old code returned None and the draws read as the result."""
    status, why = clock_end_finding(_Rules(), _state(), declared)
    assert status == UNCHECKED and "no result" in why


def test_a_recompute_that_raises_or_a_state_the_rules_do_not_decide_is_unchecked_not_a_pass():
    """B-VERIFY-9 (review 1a, 1b): `is_terminal` raising, or the stored state not being over, left the declared end
    uncompared and the finding at ok; the relay's clock end then named any winner."""
    for module in (_Rules(raises=True), _Rules(over=False)):
        assert rules_outcome(module, _state(LIE)) is None
        status, _ = clock_end_finding(module, _state(LIE), LIE)
        assert status == UNCHECKED


def test_a_recomputed_clock_end_is_compared_on_its_winner_and_fails_on_a_difference():
    """B-VERIFY-9 (review 1a): a clock end the rules recompute (a timeout, a forfeit, an unrevealed secret) names who
    won; the relay declaring another winner is a FAIL, and the same winner reads unchecked (the clock is its word)."""
    clock = {"winner": "B", "outcome_type": "won", "termination": "timeout", "reason": "A did not move in time"}
    status, why = clock_end_finding(_Rules(clock=clock), _state(LIE), LIE)
    assert status == FAIL and "B" in why and "A" in why
    honest = dict(clock)
    status, why = clock_end_finding(_Rules(clock=clock), _state(honest), honest)
    assert status == UNCHECKED and "clock" in why
    drawn = {"winner": None, "outcome_type": "draw", "termination": "unrevealed"}
    assert clock_end_finding(_Rules(clock=drawn), _state(LIE), LIE)[0] == FAIL, "a draw the relay turned into a win"


def test_a_clock_end_that_names_other_refusers_fails():
    """B-VERIFY-9: the seats the rules name as having refused to reveal are the seats on the clock; another list fails."""
    rules = {"winner": "B", "outcome_type": "won", "termination": "forfeit", "refused_by": ["A"]}
    declared = {**rules, "refused_by": ["B"]}
    assert clock_end_finding(_Rules(clock=rules), _state(declared), declared)[0] == FAIL


def test_the_rules_are_run_on_the_sessions_signed_players_not_the_states_copy():
    """B-VERIFY-9 (review 1, last paragraph): `state.metadata.participants` is relay-written (Bargain reads each seat's
    index from it); the verifier builds the state from the session's own players."""

    class Reads:
        def is_terminal(self, state):
            return True, {"winner": state.metadata["participants"][0], "outcome_type": "won", "termination": "x"}

    forged = _state(participants=["B", "A"])
    assert rules_outcome(Reads(), forged)["winner"] == "B"
    assert rules_outcome(Reads(), forged, ["A", "B"])["winner"] == "A"


def test_a_relay_void_without_the_beacon_lost_key_is_still_the_lost_round_guard():
    """B-LOST-2 (review 1c): the guard looked for `beacon_lost`; a void the relay declared with the key left out
    escaped it. Any void no player asked for (`voided_by` absent) is the relay's word."""
    void = {"winner": None, "outcome_type": "draw", "termination": "void", "reason": "history"}
    for where in ("published", "outcome", "metadata", "data"):
        session: dict[str, Any] = {"state": {"metadata": {}, "data": {}}}
        published = None
        if where == "published":
            published = void
        elif where == "outcome":
            session["outcome"] = void
        else:
            session["state"][where]["clock_end"] = void
        assert beacon_game.lost_round_end_declared(session, published), where
    by_player = {**void, "voided_by": "A"}
    assert not beacon_game.lost_round_end_declared({"state": {"metadata": {"clock_end": by_player}}}, None)


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [F.DICE, F.BARGAIN, F.AUCTION, F.TESSERACT])
def test_a_clock_end_naming_another_winner_on_a_game_the_rules_cannot_decide_never_reads_ok(
        relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-VERIFY-9 (review 1a, 1b): the relay makes the stored state one the rules do not decide, stores a clock end
    that names another winner, and serves it as the result: no signed byte is touched. `verify_game` and `verify_line`
    must read unverified (the rules cannot say) or fail, never ok."""
    played = F.honest(relay, module_type)
    forged = F.forge(played, relay.chain, F.REVIEW_FIELDS["clock_end_winner"])
    assert F.changed(played, forged)
    got = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    for reader in ("game", "line"):
        assert got[reader].verdict in (F.UNVERIFIED, F.FAIL), (reader, got[reader].verdict, got[reader].why)


# ── finding 2: the signed step numbers run 0, 1, 2, ... ───────────────────────────────────────────────────────────


def _move(step: int | None, who: str = "a") -> dict[str, Any]:
    return {"sender": who, "action": "bid", "payload": {}, **({} if step is None else {"step_number": step})}


def _leave() -> dict[str, Any]:
    return {"sender": leavers.LEAVE_SENDER, "action": leavers.LEAVE, "payload": {"step": 1}}


def test_signed_steps_that_run_in_order_pass_and_a_leave_shares_no_step():
    """B-VERIFY-2 (review 2): moves signed 0, 1, 2 pass, a signed leave between them takes no step of its own (its
    payload names the table's step, `finish.py`), a genesis marker is skipped, and a move from before P144 (no step)
    is not read."""
    log = [{"genesis": True}, _move(0), _move(1), _leave(), _move(None), _move(2)]
    assert beacon_game.step_problem(log) == ""
    assert beacon_game.step_problem([]) == "" and beacon_game.step_problem(None) == ""


@pytest.mark.parametrize("steps", [[0, 2, 3], [0, 1, 1], [1, 0, 2], [1, 2, 3], [0, 1, "2"], [0, 1, True]])
def test_a_gap_a_repeat_a_swap_or_a_missing_start_in_the_signed_steps_fails(steps):
    """B-VERIFY-2 (review 2): a move taken out of the log (the relay re-chains), repeated or moved is a FAIL."""
    why = beacon_game.step_problem([_move(n) for n in steps])
    assert "consecutive" in why


def test_unsigned_move_fails_on_a_gap_before_it_reads_any_signature():
    """B-VERIFY-2 (review 2): the shared check the record check and `scripts/verify_beacon.py` use."""
    session = {"session_id": "s", "participants": ["a"], "creation": {}}
    status, why = beacon_game.unsigned_move(session, [_move(0), _move(2)], {})
    assert status == FAIL and "consecutive" in why


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_move_taken_out_of_the_signed_log_fails_in_every_reader(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-VERIFY-2 (review 2): one signed move removed from the log and the hash chain made again (a Tesseract open
    also from the record): the steps no longer run 0, 1, 2, ... and `verify_game` and `verify_line` fail on it by name;
    the script reads the log too (dealt Blotto names no commitments there, so the script does not)."""
    played = F.honest(relay, module_type)
    try:
        forged = F.forge(played, relay.chain, F.REVIEW_FIELDS["log_step_dropped"])
    except F.Cannot as why:
        pytest.skip(str(why))
    assert F.changed(played, forged)
    got = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    for reader in ("game", "line"):
        # the next act's strict witness (B-WITNESS-1) or the steps' order names it, whichever check reads first
        assert got[reader].verdict == F.FAIL and ("consecutive" in got[reader].why
                                                  or "taken out, moved or swapped" in got[reader].why), (reader, got[reader])
    if module_type != F.BLOTTO:
        assert got["script"].verdict == F.FAIL, got["script"].why


@pytest.mark.real_beacon
def test_a_played_game_with_fewer_players_than_its_settings_name_fails(relay):  # noqa: F811
    """B-VERIFY-2 (review 2, last bullet): a third seat taken out with its commitment, join and moves left the player
    count above MIN_PARTICIPANTS and passed; the count is compared with the game's configured seats."""
    played = F.honest(relay, F.DICE)
    session = copy.deepcopy(played.record["session"])
    module = F.module_of(F.DICE)
    keys = played.record["public_keys"]
    honest = beacon_game.check_record(module, session, keys, played.record["relay_verdict"], played.record["log"])
    assert honest is not None and honest[0] != FAIL, honest
    session["config"]["players"] = 3        # the settings name three seats; two played
    found = beacon_game.check_record(module, session, keys, played.record["relay_verdict"], played.record["log"])
    assert found[0] == FAIL and "left out" in found[1], found
    assert beacon_game.configured_seats(module, session) == 3
    assert beacon_game.configured_seats(object(), session) == 0, "a module that names no seats asks nothing more"


# ── finding 9: a sealed seat that did not open reads unverified (B-TURN-6, interim) ─────────────────────────────────


@pytest.mark.real_beacon
def test_a_tesseract_round_with_a_seat_that_sealed_and_did_not_open_is_the_relays_word(relay):  # noqa: F811
    """B-TURN-6 (review 9): `relay_word_problem` flagged only a seat that sealed nothing. An open the relay left out
    (which the log's step check now also catches) reads the same as a seat that timed out: unverified."""
    played = F.honest(relay, F.TESSERACT)
    state = played.record["session"]["state"]
    module = F.module_of(F.TESSERACT)
    assert module.relay_word_problem(state["data"], state["metadata"]) == "", "the honest table has no such round"
    data = copy.deepcopy(state["data"])
    who = sorted(data["opens"]["1"])[0]
    data["opens"]["1"].pop(who)
    assert T.flow(data, T.INF)["epochs"][0]["late"] == [who]
    why = module.relay_word_problem(data, state["metadata"])
    assert "round 1" in why and "did not open" in why


# ── finding 10: a game whose module is not installed is unverified in the script ───────────────────────────────────


@pytest.mark.real_beacon
def test_the_script_counts_a_game_whose_module_is_not_installed_as_unverified(relay, monkeypatch, capsys):  # noqa: F811
    """B-VERIFY-1 (review 10): with no module the record check was skipped and the script ended "all checks hold",
    exit 0. It must say the record check was not run, and exit 3. The module is taken out of this machine's registry,
    not renamed in the record: the signed joins name the game, so a renamed record is a forgery (FAIL)."""
    from emporia import module_sdk
    played = F.honest(relay, F.BARGAIN)
    record = copy.deepcopy(played.record)
    monkeypatch.setattr(module_sdk, "load_bundled_modules", lambda *a, **k: None)
    monkeypatch.delitem(module_sdk.MODULE_REGISTRY, F.BARGAIN)
    got = F.read_script(played.sid, record["session"], record["log"], played.docs, monkeypatch, capsys)
    assert got.verdict == F.UNVERIFIED, got
    assert "no module" in got.why or "all checks hold" not in got.why


# ── finding 12: verify_line answers a crafted seats entry, never raises ────────────────────────────────────────────


@pytest.mark.real_beacon
@pytest.mark.parametrize("crafted", [
    "no_seat", "no_agent_id", "seat_text", "agent_id_none", "not_a_list", "entry_not_a_dict", "duplicate_seat"])
def test_verify_line_answers_a_crafted_seats_entry_with_a_fail_never_a_raise(relay, crafted):  # noqa: F811
    """B-VERIFY-2 (review 12): a seats entry without `seat` or `agent_id` raised a KeyError in a direct caller."""
    line = F.honest(relay, F.DICE).line
    seats = line["seats"]
    if crafted == "no_seat":
        seats[0].pop("seat")
    elif crafted == "no_agent_id":
        seats[0].pop("agent_id")
    elif crafted == "seat_text":
        seats[0]["seat"] = "0"
    elif crafted == "agent_id_none":
        seats[0]["agent_id"] = None
    elif crafted == "not_a_list":
        line["seats"] = {"seat": 0}
    elif crafted == "entry_not_a_dict":
        seats[0] = "a"
    else:
        seats[1]["seat"] = seats[0]["seat"]
    report = game_export.verify_line(line)
    assert report["verdict"] == "fail" and any(f["status"] == "fail" for f in report["findings"])
