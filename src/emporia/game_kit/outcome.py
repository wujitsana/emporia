"""The outcome dict every game's `is_terminal` returns: a winner (or none), how the result was reached, how it ended,
and the game's own rows (points, ranks, the players left out)."""

from __future__ import annotations

from typing import Any


def final_outcome(winner: str | None, outcome_type: str, termination: str, **extra: Any) -> dict[str, Any]:
    """`{"winner", "outcome_type", "termination", **extra}`: the shape settlement and the ledgers read.
    `outcome_type` is "won" or "draw"; `termination` names how it ended ("timeout", "void", "unrevealed", ...)."""
    return {"winner": winner, "outcome_type": outcome_type, "termination": termination, **extra}
