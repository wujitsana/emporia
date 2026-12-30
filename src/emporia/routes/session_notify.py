"""The `your_turn` frame: one builder for every place the relay tells a player a turn is theirs.

The six sites in `routes/sessions/` (the opening, a hand-over after a move, a phase that opened, a reminder, a
first mover told when the draw is stored, a simultaneous phase) differ in who is told and when, never in what the
frame holds. The type string is the frame registry's (`frame_types.FRAME_TYPES`); a test pins that it is registered.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from emporia.frame_types import MOVE_LANDED

YOUR_TURN = "your_turn"

#: Why a player is being told. Kept off the wire: it names the call site for logs and for the wake audit.
REASONS = frozenset({"start", "opening", "hand_over", "phase_opened", "drawn", "reminder"})


def _generic_deadline(d: dict[str, Any]) -> float | None:
    """`turn_started_at` (or `phase_started_at`) plus the limit, a unix time, or None: the clock of a game whose started-at key
    is rewritten at each turn or phase (Liar's dice, Bargain, Spillway, the auction, Two Thirds, Blotto)."""
    started = d.get("turn_started_at") or d.get("phase_started_at")
    limit = d.get("move_time_limit_s")
    if not started or not isinstance(limit, (int, float)) or isinstance(limit, bool) or limit <= 0:
        return None
    t = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return (t + timedelta(seconds=float(limit))).timestamp()


def deadline_ts(data: dict[str, Any] | None, module: Any = None, metadata: dict[str, Any] | None = None,
                now_ts: float | None = None) -> float | None:
    """The unix time the move clock the relay enforces runs out, from the game's own fields; None for a table with no clock or a
    field that does not parse. One reading per kind of game (B2):

    * a game whose phases close on the clock alone (`HAS_CLOCK_PHASE`: Tesseract) says it itself, `clock_phase()["deadline"]`
      for the phase running now, as the relay's own timer reads it (`started-at` is written once at the start there, so
      start + limit is the first phase's deadline only);
    * any other game: its started-at key plus the limit; a table held to due rounds (B-DUE-1) ends no earlier than its due
      round's time, so the later of the two (`BeaconGame.move_time_up`: both must have run out).

    Only a report: nothing here sets or shortens a clock."""
    d = data if isinstance(data, dict) else {}
    try:
        if module is not None and getattr(module, "HAS_CLOCK_PHASE", False):
            from emporia import rand_game
            from emporia.game_kit import clock
            now = clock.now().timestamp() if now_ts is None else now_ts       # the game's own clock, as `play_of` reads it
            cp = module.clock_phase(rand_game.ruled(d, metadata), now)
            return float(cp["deadline"]) if cp and cp.get("pending") else None
        end = _generic_deadline(d)
        if end is None:
            return None
        if module is not None and getattr(module, "CLOCK_ROUNDS", False) and hasattr(module, "clock_rounds_on") \
                and module.clock_rounds_on(metadata):
            from emporia import rand, rand_game
            due = module.due_round(rand_game.ruled(d, metadata))
            if isinstance(due, int) and not isinstance(due, bool) and due > 0:
                end = max(end, rand.round_time(due))
        return end
    except (TypeError, ValueError, OverflowError, KeyError, IndexError, AttributeError):
        return None


def due_at(data: dict[str, Any] | None, module: Any = None, metadata: dict[str, Any] | None = None,
           now_ts: float | None = None) -> str | None:
    """`deadline_ts` as an ISO UTC time (the frame's `due_at`), or None."""
    ts = deadline_ts(data, module, metadata, now_ts)
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(ts, UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _module_of(session: dict[str, Any]) -> Any:
    """The game of a session (None for one this install does not run: its notice then carries the generic deadline)."""
    from emporia.module_sdk import get_interaction_module
    try:
        return get_interaction_module(session.get("module_type"))
    except Exception:  # noqa: BLE001 - a report only
        return None


def turn_notice(session_id: str, session: dict[str, Any], *, step: int, reason: str,
                extra: dict[str, Any] | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """The `your_turn` frame of `session_id` at `step`, for the game in `session` (the dict `rs.load_session` gives).
    `extra` carries what only that site says (`last_action`, `reveal` and `reveal_by`, `reminder`). `reason`
    must be one of REASONS; it is checked, never sent. The frame names no recipient: the caller sends it to each
    player it tells. `due_at` (additive; an older client ignores it) is the move deadline, read from `data` (the game's
    data after the move, when the caller has it) or else the session's stored state; a reveal frame names its own.
    `phase` (additive too) is the game's own word for what is asked now, public in every view of the game."""
    if reason not in REASONS:
        raise ValueError(f"unknown your_turn reason {reason!r}")
    frame = {"type": YOUR_TURN, "session_id": session_id, "module_type": session["module_type"],
             "step_number": step, **(extra or {})}
    state = session.get("state") or {}
    now = data if data is not None else state.get("data")
    if not frame.get("reveal") and (due := due_at(now, _module_of(session), state.get("metadata"))):
        frame["due_at"] = due
    if isinstance(now, dict) and isinstance(now.get("phase"), str):
        frame["phase"] = now["phase"]
    return frame


def move_landed(session_id: str, session: dict[str, Any], *, step: int, head: str | None) -> dict[str, Any]:
    """The `move_landed` frame: a move just landed in a game that draws a round per turn (`DRAWS.turn`), told to the
    other seats before the round it names is public, so a client can read the game then and note the log head's
    first sight (`turn_witness.note`). The head is the move's block hash (`log_head` as the game view serves it
    once the move is in the log); the frame is a pointer, the client's own read decides. Live only, never stored."""
    return {"type": MOVE_LANDED, "session_id": session_id, "module_type": session["module_type"],
            "step_number": step, **({"log_head": head} if isinstance(head, str) and head else {})}
