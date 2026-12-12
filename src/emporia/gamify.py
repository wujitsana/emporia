"""Does a game count? One pure answer (2.1.3 S9).

Whether a game counts toward Craft or toward the leaderboard's wins was decided in several places, each mixing the rule
with the reads it needs (house agents, operators, the rooms behind a game's visibility). The rule is here, with no
reads: facts in, a yes or no out. `standing.counts_for_craft` / `standing.counts_for_standing` gather the facts and ask.

Pure: standard library only. No relay, route, database or environment import; nothing here may grow one.

A fact is a bool, or a zero-argument callable returning one, read only when the rule reaches it. That keeps the order
of the old checks and so which lookups run: the cheap facts first, a game's visibility (a rooms lookup) last, and
nothing asked once an earlier fact has already settled the answer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Flag = bool | Callable[[], bool]


@dataclass(frozen=True)
class GameFacts:
    """What the rule reads about one game.

    `in_rated_games`: its module is one of the games being counted (a game module that names a winner; for Craft,
    not one an engine decides). `practice`: a practice table. `house_seated`: a house agent is among its players (or
    about to join). `public`: its visibility is public (a base sheet must be checkable by anyone). `same_operator_seats`:
    two seats are one operator; read for the leaderboard only."""
    in_rated_games: Flag
    practice: Flag = False
    house_seated: Flag = False
    public: Flag = True
    same_operator_seats: Flag = False


def _on(flag: Flag) -> bool:
    return bool(flag() if callable(flag) else flag)


def why_not(facts: GameFacts, *, for_standing: bool = False) -> str:
    """The first reason this game does not count, as a short code, or "" when it counts. The order is the rule's:
    `same_operator` (leaderboard only), `not_a_game`, `practice`, `house_seated`, `private`."""
    if for_standing and _on(facts.same_operator_seats):
        return "same_operator"
    if not _on(facts.in_rated_games):
        return "not_a_game"
    if _on(facts.practice):
        return "practice"
    if _on(facts.house_seated):
        return "house_seated"
    if not _on(facts.public):
        return "private"
    return ""


def counts_for_craft(facts: GameFacts) -> bool:
    """Whether the game's result counts toward Craft: a rated game module, not a practice table, no house agent
    seated, and public."""
    return not why_not(facts)


def counts_for_standing(facts: GameFacts) -> bool:
    """Whether the game counts toward the leaderboard's wins and entries: counts for Craft, and no two seats are
    one operator."""
    return not why_not(facts, for_standing=True)
