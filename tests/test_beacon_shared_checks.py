"""The beacon checks every drawing game shares (beacon audit 12-09, steps S3 and S4): one reader of a stored
signature, one way to store a round, and Bargain on the shared void / reveal / not-dealt checks with its own words.
No relay, no network: the modules' own functions under the real round rules on the test beacon
(`tests/beacon_chain.py`), with true signatures and one clock the test moves forward."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from emporia import rand, rand_game
from emporia.module_sdk import SessionAction
from emporia.modules import bargain as B
from emporia.modules import spillway as SP
from emporia.modules import tesseract as T

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


@pytest.fixture
def rnd(beacon_chain):
    """The round a test names: a hundred rounds (five minutes) ahead of the chain's clock, so every time a test reads
    around it is still ahead and can be moved to."""
    return beacon_chain.round() + 100


@pytest.fixture
def sig(beacon_chain):
    """The test beacon's true signature of a round."""
    return beacon_chain.sig


def _commit(rnd: int, seat: int, h: str = "") -> dict:
    return {"hash": h or f"{seat:02d}" * 32, "beacon_round": rnd, "seat": seat, "at": "x", "signature": "y"}


# ── S3: one reader of a stored signature, one way to store a round ───────────────────────────────────────────


def test_a_stored_signature_is_read_from_beacons_or_from_the_games_own_round(rnd, sig):
    own, turn = sig(rnd), sig(rnd + 7)
    data = {"rand": {"round": rnd, "beacon_sig": own, "beacons": {str(rnd + 7): turn}}}
    assert rand_game.stored_sig(data, rnd) == bytes.fromhex(own)           # the game's own round, from beacon_sig
    assert rand_game.stored_sig(data, rnd + 7) == bytes.fromhex(turn)      # a turn's round, from beacons
    assert rand_game.stored_sig(data, rnd + 8) == b""
    assert rand_game.stored_sig(data, None) == b""
    assert rand_game.stored_sig({}, rnd) == b""
    # a round under `beacons` wins over `beacon_sig` (they are the same signature in a stored game)
    both = {"rand": {"round": rnd, "beacon_sig": own, "beacons": {str(rnd): turn}}}
    assert rand_game.stored_sig(both, rnd) == bytes.fromhex(turn)


def test_both_turn_games_read_and_store_rounds_through_the_shared_layer(rnd, sig):
    assert SP._sig is rand_game.stored_sig and T._sig is rand_game.stored_sig
    r = {"scope": "s", "round": rnd, "beacon_sig": None, "beacons": {}}
    own = rand_game.with_beacon(r, rnd, sig(rnd))
    assert own["beacon_sig"] == sig(rnd) and own["beacons"] == {str(rnd): sig(rnd)}
    turn = rand_game.with_beacon(own, rnd + 5, sig(rnd + 5))
    assert turn["beacon_sig"] == sig(rnd)                      # a turn's round never replaces the game's own
    assert set(turn["beacons"]) == {str(rnd), str(rnd + 5)}
    assert r == {"scope": "s", "round": rnd, "beacon_sig": None, "beacons": {}}     # the block given is not changed


def test_spillway_stores_a_round_as_the_shared_layer_does(rnd, sig):
    commits = {"a": _commit(rnd, 0), "b": _commit(rnd - 3, 1)}
    mod = SP.SpillwayModule()
    st = mod.initial_state(["a", "b"], {"rand": {"scope": "s", "commits": commits}})
    st2 = mod.with_beacon(st, rnd, sig(rnd))
    assert st2.data["rand"] == rand_game.with_beacon(st.data["rand"], rnd, sig(rnd))
    assert st2.step_number == st.step_number and st2.metadata == st.metadata


# ── S4: Bargain on the shared checks, with its own words ────────────────────────────────────────────────────


@pytest.fixture
def at(beacon_chain):
    """Move the chain's clock forward to `ts` (every module reads it: `rand_game.now` and the beacon clock). It never
    goes back: a test reads its times in order."""
    def set_to(ts: float) -> None:
        beacon_chain.advance(ts - beacon_chain.true())
    return set_to


def _bargain(at, rnd: int, *, both: bool = True):
    at(rand.round_time(rnd) - 60)
    commits = {"a": _commit(rnd, 0)}
    if both:
        commits["b"] = _commit(rnd - 2, 1)
    mod = B.BargainModule()
    return mod, mod.initial_state(["a", "b"], {"rand": {"scope": "s", "commits": commits}})


def _refusal(mod, state, who: str, action: str, payload: dict) -> str:
    ok, why = mod.validate_action(state, SessionAction(agent_id=who, action_type=action, payload=payload))
    assert not ok
    return why


def test_bargains_four_refusals_keep_their_words(at, rnd):
    """The text an agent reads at a Bargain table is the one it read before the checks were shared."""
    when = datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat()
    mod, st = _bargain(at, rnd)
    _, lone = _bargain(at, rnd, both=False)           # made now, a minute before the round: the clock only moves on
    assert _refusal(mod, st, "a", "offer", {"keep": {"silk": 1}}) == \
        f"The hands are not dealt yet: drand round {rnd} is published at {when}"
    assert _refusal(mod, st, "a", "void", {"reason": "bored"}) == \
        'void takes {"reason": "late_commit"}: a commitment you did not see in time'
    assert _refusal(mod, lone, "a", "void", {"reason": "late_commit"}) == \
        "Nothing to void: the other player's commitment is not in yet"
    at(rand.round_time(rnd) - 2)          # inside the cutoff: the relay refuses a void from 3 s before the round
    assert _refusal(mod, st, "a", "void", {"reason": "late_commit"}) == (
        f"Too late to void: drand round {rnd} is published or about to be, so a hand can be seen. "
        "A void is for a commitment missing before the round, and is checked then")
    st.data["ended"] = {"how": "accepted", "by": "b", "offer": 1}
    assert _refusal(mod, st, "a", "void", {"reason": "late_commit"}) == \
        "The bargain is over: reveal your secret, or let the reveal window pass"


def test_a_bargain_void_is_taken_before_the_cutoff_and_an_offer_after_the_round(at, rnd):
    mod, st = _bargain(at, rnd)
    at(rand.round_time(rnd) - rand.VOID_CUTOFF_S - 1)
    assert mod.validate_action(st, SessionAction(agent_id="b", action_type="void",
                                                 payload={"reason": "late_commit"})) == (True, "")
    at(rand.round_time(rnd) + 1)
    assert mod.validate_action(st, SessionAction(agent_id="a", action_type="offer",
                                                 payload={"keep": {"silk": 1}})) == (True, "")


def test_bargain_has_no_copy_of_the_shared_checks(rnd):
    """One body for each check: a fix to the shared one reaches Bargain."""
    assert B.reveal_problem is rand_game.reveal_problem
    assert B.BargainModule.reveal_problem is rand_game.reveal_problem
    commits = {"a": _commit(rnd, 0), "b": _commit(rnd + 4, 1)}
    assert B.game_round(commits) == rand_game.game_round(commits, 2) == rnd + 4
    assert B.game_round({"a": _commit(rnd, 0)}) is None
    s, nonce = "11" * 32, "22" * 32
    commit = {"hash": rand.commit_hash(bytes.fromhex(s), bytes.fromhex(nonce))}
    assert B.reveal_problem(commit, {"s": s, "nonce": nonce}) == ""
    assert "not what your commitment hashes" in B.reveal_problem(commit, {"s": nonce, "nonce": s})
    assert B.reveal_problem(commit, {"s": s}).startswith("a reveal is")


def test_the_other_games_keep_the_shared_words(at, rnd):
    at(rand.round_time(rnd) - 2)
    data = {"rand": {"round": rnd}}
    assert "so a draw can be seen" in rand_game.void_problem(data, {"reason": "late_commit"}, False)
    assert rand_game.void_problem(data, {"reason": "late_commit"}, True) == \
        "The game is over: reveal your secret, or let the reveal window pass"
    assert rand_game.void_problem({}, {"reason": "late_commit"}, False) == \
        "Nothing to void: not every player's commitment is in yet"
    assert rand_game.not_dealt_problem(data).startswith(f"Nothing is dealt yet: drand round {rnd} is published at ")
