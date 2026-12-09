"""The beacon checks every drawing game shares (beacon audit 12-09, steps S3 and S4): one reader of a stored
signature, one way to store a round, and Bargain on the shared void / reveal / not-dealt checks with its own words.
Pure: no relay, no network."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from emporia import rand, rand_game
from emporia.module_sdk import SessionAction
from emporia.modules import bargain as B
from emporia.modules import spillway as SP
from emporia.modules import tesseract as T
from conftest import fake_beacon_sig

ROUND = 5_000_000


def _commit(rnd: int, seat: int, h: str = "") -> dict:
    return {"hash": h or f"{seat:02d}" * 32, "beacon_round": rnd, "seat": seat, "at": "x", "signature": "y"}


# ── S3: one reader of a stored signature, one way to store a round ───────────────────────────────────────────


def test_a_stored_signature_is_read_from_beacons_or_from_the_games_own_round():
    own, turn = fake_beacon_sig(ROUND), fake_beacon_sig(ROUND + 7)
    data = {"rand": {"round": ROUND, "beacon_sig": own, "beacons": {str(ROUND + 7): turn}}}
    assert rand_game.stored_sig(data, ROUND) == bytes.fromhex(own)           # the game's own round, from beacon_sig
    assert rand_game.stored_sig(data, ROUND + 7) == bytes.fromhex(turn)      # a turn's round, from beacons
    assert rand_game.stored_sig(data, ROUND + 8) == b""
    assert rand_game.stored_sig(data, None) == b""
    assert rand_game.stored_sig({}, ROUND) == b""
    # a round under `beacons` wins over `beacon_sig` (they are the same signature in a stored game)
    both = {"rand": {"round": ROUND, "beacon_sig": own, "beacons": {str(ROUND): turn}}}
    assert rand_game.stored_sig(both, ROUND) == bytes.fromhex(turn)


def test_both_turn_games_read_and_store_rounds_through_the_shared_layer():
    assert SP._sig is rand_game.stored_sig and T._sig is rand_game.stored_sig
    r = {"scope": "s", "round": ROUND, "beacon_sig": None, "beacons": {}}
    own = rand_game.with_beacon(r, ROUND, fake_beacon_sig(ROUND))
    assert own["beacon_sig"] == fake_beacon_sig(ROUND) and own["beacons"] == {str(ROUND): fake_beacon_sig(ROUND)}
    turn = rand_game.with_beacon(own, ROUND + 5, fake_beacon_sig(ROUND + 5))
    assert turn["beacon_sig"] == fake_beacon_sig(ROUND)                      # a turn's round never replaces the game's own
    assert set(turn["beacons"]) == {str(ROUND), str(ROUND + 5)}
    assert r == {"scope": "s", "round": ROUND, "beacon_sig": None, "beacons": {}}     # the block given is not changed


def test_spillway_stores_a_round_as_the_shared_layer_does():
    commits = {"a": _commit(ROUND, 0), "b": _commit(ROUND - 3, 1)}
    mod = SP.SpillwayModule()
    st = mod.initial_state(["a", "b"], {"rand": {"scope": "s", "commits": commits}})
    st2 = mod.with_beacon(st, ROUND, fake_beacon_sig(ROUND))
    assert st2.data["rand"] == rand_game.with_beacon(st.data["rand"], ROUND, fake_beacon_sig(ROUND))
    assert st2.step_number == st.step_number and st2.metadata == st.metadata


# ── S4: Bargain on the shared checks, with its own words ────────────────────────────────────────────────────


@pytest.fixture
def at(monkeypatch):
    """Set the game clock (every module reads `rand_game.now`)."""
    def set_to(ts: float) -> None:
        monkeypatch.setattr(rand_game, "now", lambda: datetime.fromtimestamp(ts, UTC))
    return set_to


def _bargain(at, *, both: bool = True):
    at(rand.round_time(ROUND) - 60)
    commits = {"a": _commit(ROUND, 0)}
    if both:
        commits["b"] = _commit(ROUND - 2, 1)
    mod = B.BargainModule()
    return mod, mod.initial_state(["a", "b"], {"rand": {"scope": "s", "commits": commits}})


def _refusal(mod, state, who: str, action: str, payload: dict) -> str:
    ok, why = mod.validate_action(state, SessionAction(agent_id=who, action_type=action, payload=payload))
    assert not ok
    return why


def test_bargains_four_refusals_keep_their_words(at):
    """The text an agent reads at a Bargain table is the one it read before the checks were shared."""
    when = datetime.fromtimestamp(rand.round_time(ROUND), UTC).isoformat()
    mod, st = _bargain(at)
    assert _refusal(mod, st, "a", "offer", {"keep": {"silk": 1}}) == \
        f"The hands are not dealt yet: drand round {ROUND} is published at {when}"
    assert _refusal(mod, st, "a", "void", {"reason": "bored"}) == \
        'void takes {"reason": "late_commit"}: a commitment you did not see in time'
    at(rand.round_time(ROUND) - 2)          # inside the cutoff: the relay refuses a void from 3 s before the round
    assert _refusal(mod, st, "a", "void", {"reason": "late_commit"}) == (
        f"Too late to void: drand round {ROUND} is published or about to be, so a hand can be seen. "
        "A void is for a commitment missing before the round, and is checked then")
    st.data["ended"] = {"how": "accepted", "by": "b", "offer": 1}
    assert _refusal(mod, st, "a", "void", {"reason": "late_commit"}) == \
        "The bargain is over: reveal your secret, or let the reveal window pass"
    mod, lone = _bargain(at, both=False)
    assert _refusal(mod, lone, "a", "void", {"reason": "late_commit"}) == \
        "Nothing to void: the other player's commitment is not in yet"


def test_a_bargain_void_is_taken_before_the_cutoff_and_an_offer_after_the_round(at):
    mod, st = _bargain(at)
    at(rand.round_time(ROUND) - rand.VOID_CUTOFF_S - 1)
    assert mod.validate_action(st, SessionAction(agent_id="b", action_type="void",
                                                 payload={"reason": "late_commit"})) == (True, "")
    at(rand.round_time(ROUND) + 1)
    assert mod.validate_action(st, SessionAction(agent_id="a", action_type="offer",
                                                 payload={"keep": {"silk": 1}})) == (True, "")


def test_bargain_has_no_copy_of_the_shared_checks():
    """One body for each check: a fix to the shared one reaches Bargain."""
    assert B.reveal_problem is rand_game.reveal_problem
    assert B.BargainModule.reveal_problem is rand_game.reveal_problem
    commits = {"a": _commit(ROUND, 0), "b": _commit(ROUND + 4, 1)}
    assert B.game_round(commits) == rand_game.game_round(commits, 2) == ROUND + 4
    assert B.game_round({"a": _commit(ROUND, 0)}) is None
    s, nonce = "11" * 32, "22" * 32
    commit = {"hash": rand.commit_hash(bytes.fromhex(s), bytes.fromhex(nonce))}
    assert B.reveal_problem(commit, {"s": s, "nonce": nonce}) == ""
    assert "not what your commitment hashes" in B.reveal_problem(commit, {"s": nonce, "nonce": s})
    assert B.reveal_problem(commit, {"s": s}).startswith("a reveal is")


def test_the_other_games_keep_the_shared_words(at):
    at(rand.round_time(ROUND) - 2)
    data = {"rand": {"round": ROUND}}
    assert "so a draw can be seen" in rand_game.void_problem(data, {"reason": "late_commit"}, False)
    assert rand_game.void_problem(data, {"reason": "late_commit"}, True) == \
        "The game is over: reveal your secret, or let the reveal window pass"
    assert rand_game.void_problem({}, {"reason": "late_commit"}, False) == \
        "Nothing to void: not every player's commitment is in yet"
    assert rand_game.not_dealt_problem(data).startswith(f"Nothing is dealt yet: drand round {ROUND} is published at ")
