"""Spillway v2 (`emporia:spillway:v2`): a gate only the player who moves can compute.

The module is exercised directly here (no relay): a played game with real seat secrets and commitments, the end reveals,
the false gate, the refusal, and the client's fill. The relay, the three readers and the forgeries are the contract
suite's (`tests/test_beacon_contract.py`, `tests/test_beacon_forger.py`: Spillway v2 is a row of `tests/beacon_chain.py`).
"""

from __future__ import annotations

import hashlib
import random
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

from emporia import rand, rand_game
from emporia.game_kit import offered
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, SessionState, load_bundled_modules
from emporia.modules import spillway as S
from emporia.modules import spillway_v2 as V

load_bundled_modules()
V1, V2 = "emporia:spillway:v1", "emporia:spillway:v2"
NONCE = bytes([9]) * 32
SECRETS = {"a": bytes([1]) * 32, "b": bytes([2]) * 32}
FIRST = rand.round_at(time.time()) - 50          # the table's own round, long published
AHEAD = rand.round_at(time.time()) + 8            # a round a move may name now (3 to 40 ahead)


def _sig(round_no: int) -> bytes:
    return hashlib.sha256(b"sig%d" % round_no).digest()


def _table(secrets: dict[str, bytes] = SECRETS, first: int | None = None):
    first = FIRST if first is None else first
    module = V.SpillwayModuleV2()
    commits = {p: {"hash": rand.commit_hash(s, NONCE), "beacon_round": first, "seat": i}
               for i, (p, s) in enumerate(secrets.items())}
    state = module.initial_state(list(secrets), {"rand": {"scope": "sess_x", "commits": commits}})
    return module, module.with_beacon(state, first, _sig(first).hex())


def _gate_of(state: SessionState, secrets: dict[str, bytes] = SECRETS) -> tuple[str, int | None, list[int]]:
    data = state.data
    view = V._view(data)
    who = view["to_move"]
    sig = rand_game.stored_sig(data, view["gate_round"])
    gate = (V.private_gate("sess_x", data["seats"].index(who), view["n"], sig, secrets[who], view["free"])
            if view["needs_gate"] else None)
    return who, gate, view["free"]


def _play(rng: random.Random, secrets: dict[str, bytes] = SECRETS, lie_at: int | None = None) -> tuple[V.SpillwayModuleV2, SessionState]:
    """A game played to the end of its play. Move `lie_at` states a gate that is not the mover's own."""
    module, state = _table(secrets)
    rnd = AHEAD
    while not state.data.get("ended"):
        who, gate, free = _gate_of(state, secrets)
        n = len(state.data.get("moves") or []) + 1
        if lie_at == n and gate is not None:
            gate = next(c for c in free if c != gate)
        channel = rng.choice([c for c in free if c != gate])
        rnd += 1
        action = SessionAction(agent_id=who, action_type="drop", payload={"channel": channel, "round": rnd, "gate": gate})
        ok, why = module.validate_action(state, action)
        assert ok, why
        state = module.with_beacon(module.apply_action(state, action).new_state, rnd, _sig(rnd).hex())
    return module, state


def _reveal(module, state: SessionState, who: list[str], secrets: dict[str, bytes] = SECRETS) -> SessionState:
    for p in who:
        action = SessionAction(agent_id=p, action_type="reveal", payload={"s": secrets[p].hex(), "nonce": NONCE.hex()})
        ok, why = module.validate_action(state, action)
        assert ok, why
        state = module.apply_action(state, action).new_state
    return state


# ── the gate is the mover's own draw (B-GAME-10) ─────────────────────────────────────────────────────────────


def test_the_gate_is_the_movers_private_draw_and_a_late_move_changes_nothing():
    """B-GAME-10: the gate of a move is a function of the round the move before named AND the mover's secret. Another
    secret gives other gates (so the seat that names the round cannot compute it), and the same round and secret always
    the same one. Whatever round the namer chooses, the namer's guess from its own secret is no better than chance."""
    sig = _sig(500)
    open_ = [1, 2, 3, 4, 5, 6]
    mine = V.private_gate("s", 0, 3, sig, SECRETS["a"], open_)
    assert mine == V.private_gate("s", 0, 3, sig, SECRETS["a"], list(reversed(open_)))      # order of the list is no input
    assert mine in open_
    assert V.private_gate("s", 0, 3, sig, SECRETS["a"], [2]) is None and V.private_gate("s", 0, 3, sig, SECRETS["a"], []) is None
    # what the namer (secret b) would compute for the mover (secret a) differs on some round, however it is chosen
    differs = sum(V.private_gate("s", 0, 3, _sig(r), SECRETS["a"], open_) != V.private_gate("s", 0, 3, _sig(r), SECRETS["b"], open_)
                  for r in range(500, 560))
    assert differs > 30
    # the gate is for the move and the seat: the same round and secret give other gates for other moves and seats
    assert len({V.private_gate("s", 0, n, sig, SECRETS["a"], open_) for n in range(1, 40)}) > 3
    # a relay and a player that take a move late change nothing: a late move can only pick among rounds, and the gate
    # of the next mover under each is drawn from that mover's secret, which neither holds: the guess made with the
    # namer's own secret over every round it could have chosen agrees with the true gate no more than chance does
    hits = sum(V.private_gate("s", 0, 3, _sig(r), SECRETS["b"], open_) == V.private_gate("s", 0, 3, _sig(r), SECRETS["a"], open_)
               for r in range(600, 900))
    assert hits < 300 / 6 * 1.6, hits


def test_the_gate_is_uniform_over_the_open_channels():
    """The balance claim: v1's public gate was uniform over the open channels, and so is v2's, whoever the mover is."""
    open_ = [1, 2, 4, 5, 6]
    counts = Counter(V.private_gate("s", i % 2, 1 + i % 20, _sig(i), SECRETS["a" if i % 2 else "b"], open_) for i in range(6000))
    assert set(counts) == set(open_)
    assert all(abs(c - 1200) < 150 for c in counts.values()), counts


def test_an_honest_game_has_the_result_of_its_play_once_both_reveal():
    module, state = _play(random.Random(1))
    assert module.is_terminal(state) == (False, {})                      # it waits for the reveals
    state = _reveal(module, state, ["a"])
    assert module.is_terminal(state)[0] is False
    state = _reveal(module, state, ["b"])
    over, out = module.is_terminal(state)
    assert over and out["termination"] in ("four", "threes", "level") and out["winner"] == S.verdict(state.data)["winner"]
    assert module.rand_problem(state.data, ["a", "b"], out) == ""
    assert module.relay_word_problem(state.data, {}) == ""
    assert V.false_gates(state.data, ["a", "b"]) == ({}, [])


# ── a false gate forfeits (B-GAME-11) ────────────────────────────────────────────────────────────────────────


def test_a_false_gate_forfeits_the_liar_and_a_record_saying_otherwise_fails():
    """B-GAME-11: a stated gate that is not the one the mover's revealed secret gives loses the game, and a record that
    declares the play's own result for it fails the check."""
    module, state = _play(random.Random(3), lie_at=3)
    state = _reveal(module, state, ["a", "b"])
    false, _ = V.false_gates(state.data, ["a", "b"])
    liar = next(iter(false))
    assert false == {liar: [3]}
    over, out = module.is_terminal(state)
    winner = "b" if liar == "a" else "a"
    assert over and out["termination"] == "forfeit" and out["winner"] == winner
    assert out["refused_by"] == [liar] and out["false_gate_by"] == [liar] and out["points"] == {winner: 1, liar: -1}
    assert module.rand_problem(state.data, ["a", "b"], out) == ""
    play = S.verdict(state.data)
    saying_otherwise = {**out, "termination": play["termination"], "winner": play["winner"]}
    if play["winner"] == winner:
        saying_otherwise["winner"] = liar        # the lie costs the liar the game: a record that lets it win fails
    assert "false gate" in module.rand_problem(state.data, ["a", "b"], saying_otherwise)


def test_a_seat_that_does_not_reveal_forfeits_once_the_window_has_passed():
    module, state = _play(random.Random(5))
    state = _reveal(module, state, ["a"])
    assert module.is_terminal(state) == (False, {})
    data = {**state.data, "reveal_by": (datetime.now(UTC) - timedelta(seconds=5)).isoformat()}
    over, out = module.is_terminal(SessionState(data=data, current_agent="a", step_number=1, metadata=state.metadata))
    assert over and out["termination"] == "forfeit" and out["winner"] == "a" and out["refused_by"] == ["b"]
    assert module.rand_problem(data, ["a", "b"], out) == ""
    assert "gate(s) were not recomputed" in module.relay_word_problem(data, {})      # b's gates were never shown
    both = {**data, "rand": {**data["rand"], "reveals": {}}}
    over, out = module.is_terminal(SessionState(data=both, current_agent="a", step_number=1, metadata=state.metadata))
    assert over and out["outcome_type"] == "draw" and out["termination"] == "unrevealed"


def test_a_stated_gate_that_cannot_be_a_gate_is_refused_by_the_relay_rules():
    module, state = _table()
    data = V._view(state.data) and state.data
    free = V._view(data)["free"]
    bad = {"channel": free[0], "round": AHEAD, "gate": 9}
    assert module.move_problem(data, bad).startswith("gate:")
    assert module.move_problem(data, {"channel": free[0], "round": AHEAD, "gate": free[0]}).endswith(
        f"drop in one of {[c for c in free if c != free[0]]}")
    assert module.move_problem(data, {"channel": free[0], "round": AHEAD, "gate": free[1]}) == ""
    assert V.stated_gate_problem(None, [3]) == "" and V.stated_gate_problem(2, [3]) != ""
    assert V.stated_gate_problem(None, [1, 2]) != "" and V.stated_gate_problem(True, [1, 2]) != ""


# ── the client ───────────────────────────────────────────────────────────────────────────────────────────────


def test_the_client_states_its_own_gate_and_refuses_to_move_into_it():
    """The agent types only the channel: `fill_private` states the mover's own gate from its private view (a gate the agent
    typed is replaced), and a drop into that gate is refused before anything is sent."""
    module, state = _table()
    who = V._view(state.data)["to_move"]
    seat = state.data["seats"].index(who)
    view = module.private(state.data, "sess_x", seat, _sig(FIRST), SECRETS[who], {})
    free = V._view(state.data)["free"]                       # (the opening may deal a channel full: 5 of the 6, about 1 deal in 30)
    assert view["gate_move"] == 1 and view["gate"] in free and view["open"] == [c for c in free if c != view["gate"]]
    filled = module.fill_private("drop", {"channel": view["open"][0], "gate": 99}, view)
    assert filled["gate"] == view["gate"]
    assert module.fill_private("reveal", {}, view) == {}
    assert module.fill_private("drop", {"channel": 1}, {"note": "not dealt"}) == {"channel": 1}
    assert module.move_problem(state.data, {"channel": view["gate"], "round": AHEAD, "gate": view["gate"]}) != ""
    other = [p for p in state.data["seats"] if p != who][0]
    theirs = module.private(state.data, "sess_x", state.data["seats"].index(other), _sig(FIRST), SECRETS[other], {})
    assert "gate" not in theirs and theirs["to_move"] == who          # the seat that does not move holds no gate
    assert MODULE_REGISTRY[V2].FILLS_FROM_PRIVATE == ("drop",) and MODULE_REGISTRY[V2].AUTO_REVEAL is True


def test_the_signed_end_is_read_without_any_gate():
    module, state = _play(random.Random(11))
    entries = [{"action": "drop", "sender": m["by"], "payload": {"channel": m["channel"]}} for m in state.data["moves"]]
    assert module.signed_end_problem(state.data, entries, state.data["seats"]) == ""
    assert module.signed_end_problem(state.data, entries[:-1], state.data["seats"]) != ""


# ── what is offered ─────────────────────────────────────────────────────────────────────────────────────────


def test_v2_is_the_default_spillway_and_v1_is_opt_in():
    assert V1 in MODULE_REGISTRY and V2 in MODULE_REGISTRY and not MODULE_REGISTRY[V1].RETIRED_FOR
    assert offered.short(V2) == "spillway" and offered.short(V1) == "spillway-v1"
    assert "spillway" in offered.parse({})[0] and "spillway-v1" not in offered.parse({})[0]
    assert "spillway-v1" in offered.parse({"EMPORIA_GAMES": "default,spillway-v1"})[0]
    assert offered.module_of("spillway") == V2 and offered.module_of("spillway-v1") == V1
    assert MODULE_REGISTRY[V2].USES_RAND and MODULE_REGISTRY[V2].DRAWS.turn is None


# ── a move not made in time, and the window ─────────────────────────────────────────────────────────────────


def _stalled(state: SessionState, over_by: float = 10.0) -> SessionState:
    """The same game with its move clock run out `over_by` seconds ago (the mover did not move in time)."""
    started = datetime.now(UTC) - timedelta(seconds=state.data["move_time_limit_s"] + over_by)
    return SessionState(data={**state.data, "turn_started_at": started.isoformat()}, current_agent=state.current_agent,
                        step_number=state.step_number, metadata=state.metadata)


def _midway(lie_at: int | None = None) -> tuple[V.SpillwayModuleV2, SessionState]:
    """Three moves in, the play still on. The opening is dealt from the table's round, so which round the clock gives
    this run decides the board: on about one in fifty a board the dealer pre-marked is won by the third move. Such a run
    takes the next round for its table (the lead stays well inside 3 to 40), so the test never depends on the hour."""
    for shift in range(60):
        module, state = _table(first=FIRST + shift)
        rnd = AHEAD + shift
        for n in range(1, 4):
            if state.data.get("ended"):
                break
            who, gate, free = _gate_of(state)
            if lie_at == n and gate is not None:
                gate = next(c for c in free if c != gate)
            rnd += 1
            pl = {"channel": [c for c in free if c != gate][0], "round": rnd, "gate": gate}
            state = module.with_beacon(module.apply_action(state, SessionAction(
                agent_id=who, action_type="drop", payload=pl)).new_state, rnd, _sig(rnd).hex())
        if not state.data.get("ended"):
            return module, state
    raise AssertionError("no round in sixty gives a board that is still open after three moves")


def test_a_move_not_made_in_time_waits_for_the_reveals_and_a_false_gate_beats_the_timeout_win():
    module, state = _midway(lie_at=3)               # the third mover lies about its gate, then the clock runs out on the other
    state = _stalled(state)
    liar = state.data["moves"][2]["by"]
    other = next(p for p in state.data["seats"] if p != liar)
    assert V.timed_out(state.data) and module.is_terminal(state) == (False, {})      # the reveals are owed first
    drop = SessionAction(agent_id=other, action_type="drop", payload={"channel": 1, "round": AHEAD + 9, "gate": 2})
    assert module.validate_action(state, drop)[0] is False
    state = _reveal(module, state, [liar, other])
    over, out = module.is_terminal(state)
    assert over and out["termination"] == "forfeit" and out["winner"] == other and out["false_gate_by"] == [liar]
    assert module.rand_problem(state.data, ["a", "b"], out) == ""
    timeout_win = {**out, "termination": "timeout", "winner": liar, "outcome_type": "won"}
    assert "false gate" in module.rand_problem(state.data, ["a", "b"], timeout_win)


def test_an_honest_timeout_stands_and_a_refused_reveal_after_it_forfeits():
    module, state = _midway()
    state = _stalled(state)
    assert module.is_terminal(_reveal(module, state, ["a", "b"]))[1]["termination"] == "timeout"
    one = _reveal(module, state, ["a"])
    assert module.is_terminal(one) == (False, {})                       # inside the window: wait for b
    gone = _stalled(one, over_by=state.data["reveal_window_s"] + 5)      # past it
    over, out = module.is_terminal(gone)
    assert over and out["termination"] == "forfeit" and out["refused_by"] == ["b"] and out["winner"] == "a"
    nobody = _stalled(state, over_by=state.data["reveal_window_s"] + 5)
    assert module.is_terminal(nobody)[1]["termination"] == "unrevealed"
    # a record of the timeout with no reveals is not a failure (the clock is the relay's word), and says so
    declared = module.is_terminal(_reveal(module, state, ["a", "b"]))[1]
    bare = {**state.data, "rand": {**state.data["rand"], "reveals": {}}}
    assert module.rand_problem(bare, ["a", "b"], declared) == "" and module.relay_word_problem(bare, {}) != ""


def test_the_reveal_window_is_never_shorter_than_a_move():
    module = V.SpillwayModuleV2()
    assert module.validate_config({"move_time_limit_s": 3000, "reveal_window_s": 600})[0] is False
    assert module.validate_config({"move_time_limit_s": 3000})[0] is True
    state = module.initial_state(["a", "b"], {"move_time_limit_s": 3000})
    assert state.data["reveal_window_s"] == 3000
    assert module.initial_state(["a", "b"], {}).data["reveal_window_s"] == 600
