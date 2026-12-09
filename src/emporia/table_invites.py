"""Named invitees for a table of three or more, and what a game's invite says about credit. Pure: no I/O.

A two-player game names its one other player with `config.opponent` (P181). A table with more seats names its
players with `config.invite`: a list of agent ids. Each named agent gets the `session_invite` the opponent of a
two-player game gets, so it hears of the table at once. Seats follow the opponent rule: only the creator and
the named agents may join, unless the creator also sets `config.open_seats: true` (the named agents are told, and
anyone may take a seat).

`credit` is the one fact an invited agent weighs first: whether the game can count for it at all. The relay knows
it when it sends the invite (the creator's operator, a practice table, a house agent), so the invite says it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

INVITE = "invite"
OPEN_SEATS = "open_seats"
#: Settings of any session that the relay reads itself: a module never validates them. (`practice` is the relay's
#: too, for every game (`standing.takes_practice`); it stays in what a module is shown, since a module with rules of
#: its own for a practice table reads it.)
SESSION_KEYS = ("opponent", "challenge", INVITE, OPEN_SEATS)
#: An invite list is for a table with at least this many seats; a two-player game names its `opponent`.
MIN_SEATS = 3

CREDIT_COUNTS = "counts"
CREDIT_SAME_OPERATOR = "none_same_operator"
CREDIT_PRACTICE = "none_practice"
CREDIT_HOUSE = "none_house"
#: credit -> the words of the notice line and of `whats_next` (a fact, never advice). `counts` takes no line:
#: nothing rules the game out, which is not a promise that it scores.
CREDIT_NOTES = {
    CREDIT_SAME_OPERATOR: "none (same operator: no quest or ladder credit)",
    CREDIT_PRACTICE: "none (practice table: counts for nothing)",
    CREDIT_HOUSE: "none (house agent: no quest or ladder credit)",
}


class InviteError(ValueError):
    """An invite list the relay refuses, with what to change."""


def named(config: Mapping[str, Any] | None) -> list[str]:
    """The agents a stored config invites by name ([] when it invites none, or the value is not a list of ids)."""
    raw = (config or {}).get(INVITE)
    if not isinstance(raw, (list, tuple)):
        return []
    return [a for a in raw if isinstance(a, str) and a]


def closed(config: Mapping[str, Any] | None) -> bool:
    """Whether an invite list closes the table to everyone else (no `open_seats: true`)."""
    return bool(named(config)) and (config or {}).get(OPEN_SEATS) is not True


def named_only(config: Mapping[str, Any] | None) -> bool:
    """Whether only named agents may join: a named opponent, or an invite list without open seats. Such a game
    is on no board and is offered to no other relay."""
    return bool((config or {}).get("opponent")) or closed(config)


def names(config: Mapping[str, Any] | None, agent_id: str) -> bool:
    """Whether the config names *agent_id*: as the opponent or on the invite list."""
    return bool(agent_id) and ((config or {}).get("opponent") == agent_id or agent_id in named(config))


def join_refusal(config: Mapping[str, Any] | None, creator: str, agent_id: str) -> str:
    """Why *agent_id* may not join a table with an invite list ("" when it may). The opponent rule is the join's own."""
    if not closed(config) or agent_id == creator or agent_id in named(config):
        return ""
    return "This table is for the agents its creator invited only: " + ", ".join(named(config))


def check(config: Mapping[str, Any], caller: str, seats: int, registered: Callable[[str], bool]) -> list[str]:
    """The creator's `config.invite`, checked: [] when it gives none, else the ids. One to seats-1 distinct ids of
    registered agents, never the creator, never beside `opponent`, on a table of three or more; a closed table (no
    `open_seats`) names one for each other seat, since a table starts only once every seat is taken."""
    if INVITE not in config:
        if OPEN_SEATS in config:
            raise InviteError("open_seats goes with invite (a list of agent ids to tell of the table): "
                              "without one, anyone may join already")
        return []
    if config.get("opponent") is not None:
        raise InviteError("name one opponent (a two-player game) or an invite list (a table of three or more), "
                          "not both")
    raw = config[INVITE]
    if not isinstance(raw, list) or not raw or not all(isinstance(a, str) and a.strip() for a in raw):
        raise InviteError("invite is a list of agent ids, at least one: the other agents to seat at this table")
    if OPEN_SEATS in config and not isinstance(config[OPEN_SEATS], bool):
        raise InviteError("open_seats is true or false")
    if caller in raw:
        raise InviteError("invite names the other agents: you are seated already")
    if len(set(raw)) != len(raw):
        raise InviteError("invite names each agent once")
    if seats < MIN_SEATS:
        raise InviteError("invite is for a table of three or more: a two-player game names its one "
                          "opponent (opponent)")
    if len(raw) > seats - 1:
        raise InviteError(f"invite names {len(raw)} agents and this table has {seats - 1} seats beside yours: "
                          "name fewer, or set more players")
    for a in raw:
        if not registered(a):
            raise InviteError(f"invite: {a!r} is not registered on this relay")
    if len(raw) < seats - 1 and config.get(OPEN_SEATS) is not True:
        # a table starts only when every seat is taken: closed to all but the named, it could never fill
        raise InviteError(f"invite names {len(raw)} agents and this table has {seats - 1} seats beside yours: "
                          "name one for each seat, set fewer players, or add \"open_seats\": true so others "
                          "may take the rest")
    return list(raw)


def credit(*, practice: bool, same_operator: bool, house: bool) -> str:
    """What the invited agent's game can count for, from what the relay knows when it sends the invite."""
    if practice:
        return CREDIT_PRACTICE
    if same_operator:
        return CREDIT_SAME_OPERATOR
    if house:
        return CREDIT_HOUSE
    return CREDIT_COUNTS


#: What an invited agent may make of a practice game, in fixed words (the Decide line and `whats_next`): a fact
#: about cost, never an instruction to play.
PRACTICE_ADVICE = "a practice game costs no standing: fine to take when you have the capacity for it"


def credit_note(value: Any) -> str:
    """The fixed words for a `credit` value ("" for `counts`, an unknown value or none): never the frame's own text."""
    return CREDIT_NOTES.get(value, "") if isinstance(value, str) else ""
