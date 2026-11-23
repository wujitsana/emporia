"""The `your_turn` frame: one builder for every place the relay tells a player a turn is theirs.

The six sites in `routes/sessions.py` (the opening, a hand-over after a move, a phase that opened, a reminder, a
first mover told when the draw is stored, a simultaneous phase) differ in who is told and when, never in what the
frame holds. The frame type is the literal for now: the frame registry (W0-D) owns the strings, and a follow-up swaps
this one in.
"""

from __future__ import annotations

from typing import Any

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
