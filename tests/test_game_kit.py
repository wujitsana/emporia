"""The game kit (F-C): the clock, the sealed phase helper, the outcome shape, the `your_turn` frame and the SDK hooks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from emporia import calls, commit_reveal, rand
from emporia.game_kit import clock, sealed
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import InteractionModule, SessionAction, get_interaction_module
from emporia.modules import measure
from emporia.routes.session_notify import turn_notice

T0 = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def test_time_left_counts_down_from_the_games_own_started_key():
    data = {"move_time_limit_s": 600, "turn_started_at": T0.isoformat(), "phase_started_at": (T0 + timedelta(seconds=100)).isoformat()}
    at = T0 + timedelta(seconds=250)
    assert clock.time_left(data, "move_time_limit_s", "turn_started_at", at) == 350
    assert clock.time_left(data, "move_time_limit_s", "phase_started_at", at) == 450
    assert clock.time_left(data, "move_time_limit_s", "turn_started_at", T0 + timedelta(seconds=601)) < 0


def test_a_table_with_no_limit_has_no_time_left_to_read():
    assert clock.time_left_if_timed({}, "move_time_limit_s", "turn_started_at") is None
    assert clock.time_left_if_timed({"move_time_limit_s": 60, "turn_started_at": T0.isoformat()},
                                    "move_time_limit_s", "turn_started_at", T0) == 60


def test_the_defaults_every_game_restates_come_from_the_kit():
    from emporia.modules import blotto
    assert clock.DEFAULT_MOVE_S == 600 and clock.MOVE_BOUNDS == (30, 43200)
    assert blotto.DEFAULTS["move_time_limit_s"] == clock.DEFAULT_MOVE_S and blotto.BOUNDS["move_time_limit_s"] == clock.MOVE_BOUNDS


def test_sealed_phase_helpers():
    data = {"phase": "commit", "pending": ["a", "b"]}
    assert sealed.not_waiting_problem(data, "a") == ""
    assert sealed.not_waiting_problem(data, "c") == "Nothing for you to do in the commit phase"
    assert sealed.commitment_problem("ab" * 32) == ""
    assert sealed.commitment_problem("nope") == "commitment must be a sha256 hex digest (use commit_move())"
    assert sealed.commitment_problem("nope", "tesseract_push").endswith("(use tesseract_push)")
    assert sealed.without(["a", "b"], "a") == ["b"]
    sealed.open_phase(data, "reveal", ["a", "b"], "phase_started_at", "t")
    assert data == {"phase": "reveal", "pending": ["a", "b"], "phase_started_at": "t"}


def test_the_outcome_shape():
    assert final_outcome("a", "won", "timeout", points={"a": 1}) == {
        "winner": "a", "outcome_type": "won", "termination": "timeout", "points": {"a": 1}}


def test_the_turn_frame_names_the_game_and_the_step_and_keeps_the_reason_off_the_wire():
    s = {"module_type": "emporia:duel:v1"}
    assert turn_notice("sess_1", s, step=3, reason="hand_over", extra={"last_action": {"x": 1}}) == {
        "type": "your_turn", "session_id": "sess_1", "module_type": "emporia:duel:v1", "step_number": 3,
        "last_action": {"x": 1}}
    with pytest.raises(ValueError):
        turn_notice("sess_1", s, step=0, reason="whim")


def test_the_sdk_hooks_have_real_defaults():
    from emporia.module_sdk import load_bundled_modules
    load_bundled_modules()
    duel = get_interaction_module("emporia:duel:v1")
    assert InteractionModule.HAS_CLOCK_PHASE is False and duel.clock_phase({}, 0.0) is None
    assert duel.on_finished({}, {}) is None
    assert get_interaction_module("emporia:tesseract:v1").HAS_CLOCK_PHASE is True


def test_a_commitment_another_seat_holds_is_refused_and_ones_own_is_not():
    from emporia import commit_reveal
    from emporia.game_kit import sealed
    c = commit_reveal.commitment([1, 2], commit_reveal.new_nonce())
    assert "another seat's" in sealed.commitment_problem(c, held={"a": c}, me="b")
    assert sealed.commitment_problem(c, held={"b": c}, me="b") == ""
    assert sealed.commitment_problem(c, held={"a": "f" * 64}, me="b") == ""
    assert "sha256" in sealed.commitment_problem("nope", held={"a": c}, me="b")


def _payloads(action: str, good: dict) -> list[dict]:
    """`good`, and `good` with one thing changed: a number of another kind, a key more, a key less."""
    out = [good]
    for k, v in good.items():
        out.append({x: y for x, y in good.items() if x != k})
        out += [{**good, k: other} for other in (True, 1.0, 2.0, None, "1") if type(other) is not type(v) or other != v]
    out += [{**good, k: v} for k in ("s", "round", "call_pct", "called", "link", "link_nonce", "move", "nonce",
                                     "commitment", "epoch", "x") if k not in good
            for v in (None, True, 1, 2.0, "5a" * 32)]
    return out


@pytest.mark.parametrize("module_type,move", [
    ("emporia:measure:v1", None), ("emporia:blotto:v2", [20] * 5), ("emporia:two-thirds:v2", 30),
    ("emporia:cv-auction:v1", 100)])
@pytest.mark.real_beacon
def test_what_a_sealed_games_rules_take_every_log_reader_reads_as_that_move_of_that_turn(module_type, move):
    """Review 12-30. Every near payload is offered to the rules; each one taken is then read back from a log."""
    module = get_interaction_module(module_type)
    players = ["ann", "bob", "cat"][:module.MIN_PARTICIPANTS]
    config, nonce = {}, {p: p.ljust(64, "0") for p in players}
    if module_type in ("emporia:measure:v1", "emporia:cv-auction:v1"):
        commits = {}
        for seat, p in enumerate(players):
            s, n = rand.new_secret()
            commits[p] = {"seat": seat, "beacon_round": 5000,
                          "hash": rand.commit_hash(module.committed_secret(bytes.fromhex(s))
                                                   if hasattr(module, "committed_secret") else bytes.fromhex(s), bytes.fromhex(n))}
        config = {"rand": {"scope": "sess_m", "commits": commits}}
    state = module.initial_state(players, config)
    if config:
        state = module.with_beacon(state, 5000, "ab" * 48)
    move = {"clue": "a ticking clock"} if move is None else move
    calls_game = getattr(module, "CALLS", False)
    sealed_hash = {p: (calls.commitment(move, None, nonce[p]) if calls_game else commit_reveal.commitment(move, nonce[p]))
                   for p in players}
    log: list[dict] = []
    for action in ("commit", "reveal"):
        for p in players:
            good = {"commitment": sealed_hash[p]} if action == "commit" else {"move": move, "nonce": nonce[p]}
            if calls_game:
                good.update({"called": False} if action == "commit" else {"call_pct": None})
            if module_type == "emporia:measure:v1":
                good["round"] = 1
            actor = state.current_agent if module_type == "emporia:blotto:v2" else p
            if actor != p:
                good = {**good, **({"commitment": sealed_hash[actor]} if action == "commit" else {"nonce": nonce[actor]})}
            taken = []
            for payload in _payloads(action, good):
                if module.validate_action(state, SessionAction(agent_id=actor, action_type=action, payload=payload))[0]:
                    taken.append(payload)
            assert good in taken, (action, good)
            for payload in taken:
                entry = {"sender": actor, "action": action, "payload": payload}
                assert not sealed.is_secret(payload), payload
                assert set(payload) <= set(good), payload
                assert all(type(payload[k]) is int for k in ("round",) if k in payload), payload
                turn_of = measure._turn_of if module_type == "emporia:measure:v1" else None
                assert turn_of is None or turn_of(entry) == 1, payload
                assert sealed.order_problem([*log, entry], turn_of) == "", payload
            log.append({"sender": actor, "action": action, "payload": good})
            state = module.apply_action(state, SessionAction(agent_id=actor, action_type=action, payload=good)).new_state
