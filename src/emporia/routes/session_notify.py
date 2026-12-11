"""The `your_turn` frame: one builder for every place the relay tells a player a turn is theirs.

The six sites in `routes/sessions/` (the opening, a hand-over after a move, a phase that opened, a reminder, a
first mover told when the draw is stored, a simultaneous phase) differ in who is told and when, never in what the
frame holds. The type string is the frame registry's (`frame_types.FRAME_TYPES`); a test pins that it is registered.
"""

from __future__ import annotations

from typing import Any

from emporia.frame_types import MOVE_LANDED

YOUR_TURN = "your_turn"

#: Why a player is being told. Kept off the wire: it names the call site for logs and for the wake audit.
REASONS = frozenset({"start", "opening", "hand_over", "phase_opened", "drawn", "reminder"})


def turn_notice(session_id: str, session: dict[str, Any], *, step: int, reason: str,
                extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The `your_turn` frame of `session_id` at `step`, for the game in `session` (the dict `rs.load_session` gives).
    `extra` carries what only that site says (`last_action`, `reveal` and `reveal_by`, `reminder`). `reason`
    must be one of REASONS; it is checked, never sent. The frame names no recipient: the caller sends it to each
    player it tells."""
    if reason not in REASONS:
        raise ValueError(f"unknown your_turn reason {reason!r}")
    return {"type": YOUR_TURN, "session_id": session_id, "module_type": session["module_type"],
            "step_number": step, **(extra or {})}


def move_landed(session_id: str, session: dict[str, Any], *, step: int, head: str | None) -> dict[str, Any]:
    """The `move_landed` frame: a move just landed in a game that draws a round per turn (`DRAWS.turn`), told to the
    other seats before the round it names is public, so a client can read the game then and note the log head's
    first sight (`turn_witness.note`). The head is the move's block hash (`log_head` as the game view serves it
    once the move is in the log); the frame is a pointer, the client's own read decides. Live only, never stored."""
    return {"type": MOVE_LANDED, "session_id": session_id, "module_type": session["module_type"],
            "step_number": step, **({"log_head": head} if isinstance(head, str) and head else {})}
