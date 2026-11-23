"""The commit -> reveal phase the sealed-move games share: who is still to act, the commitment check, the next phase."""

from __future__ import annotations

from typing import Any

from emporia import commit_reveal


def not_waiting_problem(data: dict[str, Any], agent: str) -> str:
    """Why `agent` has nothing to do in the current phase (it is not in `data["pending"]`), or ""."""
    if agent in data["pending"]:
        return ""
    return f"Nothing for you to do in the {data['phase']} phase"


def commitment_problem(value: Any, tool: str = "commit_move()") -> str:
    """Why `value` is not a commitment, or ""."""
    return "" if commit_reveal.is_commitment(value) else f"commitment must be a sha256 hex digest (use {tool})"


def without(pending: list[str], agent: str) -> list[str]:
    """`pending` once `agent` has acted."""
    return [p for p in pending if p != agent]


def open_phase(data: dict[str, Any], phase: str, seats: list[str], started_key: str, started_at: str,
               **extra: Any) -> None:
    """Move `data` into `phase`, waiting on every seat, with the game's own started-at key set (in place)."""
    data.update(phase=phase, pending=list(seats), **{started_key: started_at}, **extra)
