"""The game kit (F-C): the clock, the sealed phase helper, the outcome shape, the `your_turn` frame and the SDK hooks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from emporia.game_kit import clock, sealed
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import InteractionModule, get_interaction_module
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
