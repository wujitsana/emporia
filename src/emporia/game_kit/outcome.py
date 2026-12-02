"""The outcome dict every game's `is_terminal` returns: a winner (or none), how the result was reached, how it ended,
and the game's own rows (points, ranks, the players left out)."""

from __future__ import annotations

from typing import Any


def counted_winner(outcome: Any) -> str | None:
    """The winner the relay's own records count (wins, streaks, quests, the sheet, settlement). It is `winner`, except
    where a module marks the result `no_win`: a game that stays declared for a previous release's recomputation
    (which compares only winner and outcome type) but that nobody may profit from, such as a forfeit forced by a
    seat other than the two it was played between."""
    if not isinstance(outcome, dict) or outcome.get("no_win"):
        return None
    return outcome.get("winner")


def final_outcome(winner: str | None, outcome_type: str, termination: str, **extra: Any) -> dict[str, Any]:
    """`{"winner", "outcome_type", "termination", **extra}`: the shape settlement and the ledgers read.
    `outcome_type` is "won" or "draw"; `termination` names how it ended ("timeout", "void", "unrevealed", ...)."""
    return {"winner": winner, "outcome_type": outcome_type, "termination": termination, **extra}
