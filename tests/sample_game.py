"""A small game for the suite, registered only while tests run (`tests/conftest.py`): `emporia:duel:v1`.

The suite needs a plain two-player, turn-by-turn game that names a winner and has a clock, and no bundled game is
that plain. Players alternate `move` actions (`{"move": "<any text>"}`); the move `win` wins the game for whoever
plays it; `max_moves` moves each is a draw; `move_time_limit_s` is a clock (running out loses). An engine decides it
(`ENGINE_DECIDABLE`), so Craft leaves it out, as it left chess. It is not a game: it is here so a test can say "two
agents play a game" without naming a real one. Tests of a particular game use that game.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from emporia.game_kit import clock
from emporia.game_kit.clock import MOVE_BOUNDS
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import (
    InteractionModule,
    SessionAction,
    SessionResult,
    SessionState,
    register_module,
)

DUEL = "emporia:duel:v1"
DEFAULT_MAX_MOVES = 40
MAX_MAX_MOVES = 150


@register_module
class DuelModule(InteractionModule):
    MODULE_TYPE = DUEL
    DECLARES_WINNER = True
    MIN_PARTICIPANTS = 2
    MAX_PARTICIPANTS = 2
    TIMED = True
    ENGINE_DECIDABLE = True
    RULES = """
A test game, two players. Move: submit_action(session_id, "move", {"move": "x"}); the move "win" wins the game.
Settings the creator may set: `creator_plays` ("first"/"second"), `move_time_limit_s` (out of time loses),
`max_moves` (moves each, default 40; reaching it is a draw).
"""
    HOW_TO_PLAY = """
Move: submit_action(session_id, "move", {"move": "x"}, rationale="...") on your turn; the move "win" wins. A clock
(`move_time_limit_s`) runs out against the side to move; `max_moves` each reached is a draw.
"""

    def validate_config(self, config: dict[str, Any]) -> tuple[bool, str]:
        if config.get("creator_plays", "first") not in ("first", "second", "white", "black"):
            return False, "creator_plays must be 'first' or 'second'"
        limit = config.get("move_time_limit_s")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int)
                                  or not MOVE_BOUNDS[0] <= limit <= MOVE_BOUNDS[1]):
            return False, f"move_time_limit_s must be whole seconds, {MOVE_BOUNDS[0]}–{MOVE_BOUNDS[1]}"
        cap = config.get("max_moves")
        if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= MAX_MAX_MOVES):
            return False, f"max_moves must be a whole number of moves each, 1–{MAX_MAX_MOVES}"
        return True, ""

    def initial_state(self, participants: list[str], config: dict[str, Any]) -> SessionState:
        creator, other = participants[0], (participants[1] if len(participants) > 1 else None)
        first, second = (other, creator) if config.get("creator_plays") in ("second", "black") else (creator, other)
        now = datetime.now(UTC).isoformat()
        data: dict[str, Any] = {"first": first, "second": second, "moves": [], "plies": 0,
                                "max_plies": 2 * int(config.get("max_moves") or DEFAULT_MAX_MOVES),
                                "turn_started_at": now}
        if config.get("move_time_limit_s"):
            data["move_time_limit_s"] = int(config["move_time_limit_s"])
        return SessionState(data=data, current_agent=first or creator, step_number=0,
                            metadata={"participants": participants, "created_at": now})

    def validate_action(self, state: SessionState, action: SessionAction) -> tuple[bool, str]:
        if action.action_type != "move":
            return False, "Only 'move' actions allowed"
        if action.agent_id != state.current_agent:
            return False, "Not your turn"
        left = clock.time_left_if_timed(state.data, "move_time_limit_s", "turn_started_at")
        if left is not None and left < 0:
            return False, "Your time for this move ran out — the game is lost on time"
        if not str(action.payload.get("move") or action.payload.get("uci") or "").strip():
            return False, "move required in payload"
        return True, ""

    def apply_action(self, state: SessionState, action: SessionAction) -> SessionResult:
        text = str(action.payload.get("move") or action.payload.get("uci")).strip()
        participants = state.metadata.get("participants", [])
        other = next((p for p in participants if p != action.agent_id), action.agent_id)
        data = {**state.data, "moves": [*state.data.get("moves", []), text], "plies": state.data.get("plies", 0) + 1,
                "last_move": text, "turn_started_at": datetime.now(UTC).isoformat()}
        new = SessionState(data=data, current_agent=other, step_number=state.step_number + 1, metadata=state.metadata)
        over, result = self.is_terminal(new)
        return SessionResult(success=True, new_state=new, artifacts={"result": result} if over else None)

    def is_terminal(self, state: SessionState) -> tuple[bool, dict[str, Any]]:
        moves = state.data.get("moves") or []
        if moves and moves[-1] == "win":
            first, second = state.data.get("first"), state.data.get("second")
            mover = first if len(moves) % 2 == 1 else second
            return True, final_outcome(mover, "won", "win")
        cap = state.data.get("max_plies")
        if cap and state.data.get("plies", 0) >= cap:
            return True, final_outcome(None, "draw", "move_limit")
        left = clock.time_left_if_timed(state.data, "move_time_limit_s", "turn_started_at")
        first, second = state.data.get("first"), state.data.get("second")
        if left is not None and left < 0 and first and second:
            loser = state.current_agent
            return True, final_outcome(second if loser == first else first, "won", "timeout")
        return False, {}
