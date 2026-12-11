"""Seats that left a running table (decision MP-D4): who is out, read from the state's `metadata`.

The relay writes `state.metadata["left"] = {agent_id: {"step": n, ...}}` when a seat leaves a table that has started
(never into `data`: a client replays the signed moves and requires the replay to equal the stored `data`). A game
that plays on without a seat (`InteractionModule.PLAYS_ON_WITHOUT_A_SEAT`) reads this in its own rules: whom a phase
waits on, who is ranked last. Pure: no relay, no clock.
"""

from __future__ import annotations

from typing import Any

KEY = "left"


def left_of(metadata: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """`{agent_id: mark}` of the seats that left, in the order they left. The mark always holds `step`, the table's
    step when it left, and may hold what the game asked to keep (`InteractionModule.seat_left`)."""
    raw = (metadata or {}).get(KEY)
    if not isinstance(raw, dict):
        return {}
    return {a: (m if isinstance(m, dict) else {}) for a, m in raw.items() if isinstance(a, str)}


def out_of(metadata: dict[str, Any] | None) -> list[str]:
    """The agents that left, in the order they left."""
    return list(left_of(metadata))


def active(participants: list[str], metadata: dict[str, Any] | None) -> list[str]:
    """The seats still in the game, in seat order."""
    gone = left_of(metadata)
    return [p for p in participants if p not in gone]


def with_left(metadata: dict[str, Any] | None, leaver: str, mark: dict[str, Any]) -> dict[str, Any]:
    """`metadata` with `leaver` marked as out (a seat already out keeps its first mark)."""
    gone = left_of(metadata)
    gone.setdefault(leaver, dict(mark))
    return {**(metadata or {}), KEY: gone}


def ranked_last(outcome: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A result of a table that played on without seats that left: those seats are named in `left` and in `out` (the
    seats that did not finish), so they are ranked last and counted as a loss and a walk-away (Craft reads `left`, the
    quests and Finish read `out`). The result of a table nobody left is returned as it was."""
    gone = out_of(metadata)
    if not gone or not isinstance(outcome, dict):
        return outcome
    return {**outcome, "left": gone, "out": list(dict.fromkeys([*(outcome.get("out") or []), *gone]))}


def forfeit_outcome(participants: list[str], metadata: dict[str, Any] | None, leaver: str) -> dict[str, Any]:
    """The result of a table that `leaver` left when it cannot play on: with one seat left in the game that seat wins
    by forfeit (`outcome_type` "forfeit"); with more (a game that does not play on without a seat) the leavers are
    ranked last, as a loss, and the seats still in the game draw (`tied`). Every seat that left is in `out` and `left`
    (Craft counts a loss, Finish a seat that did not finish, standing a walk-away), `refused_by` names them for the
    quests (the seat in play is paid). The relay stores it as the table's `clock_end`."""
    from emporia.game_kit.outcome import final_outcome
    gone = out_of(metadata)
    if leaver not in gone:
        gone.append(leaver)
    in_play = [p for p in participants if p not in gone]
    base: dict[str, Any] = {"out": gone, "left": gone, "refused_by": gone, "forfeited_by": leaver,
                            "reason": f"{', '.join(gone)} left the table"}
    if len(in_play) == 1:
        return final_outcome(in_play[0], "forfeit", "forfeit", **base)
    return final_outcome(None, "draw", "forfeit", tied=in_play, **base)


def carried(data: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A read copy of `data` that carries who left (`_left`), for a reader given the data alone; `data` itself when
    nobody left. Never stored."""
    gone = left_of(metadata)
    return {**data, "_left": gone} if gone else data


def in_data(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """`{agent_id: mark}` of the seats out, from a read copy of the game's data that carries them (`rand_game.ruled`):
    for the readers that are given the data alone (a phase's clock, a view). Iterating it gives the agents."""
    raw = data.get("_left")
    return {a: (m if isinstance(m, dict) else {}) for a, m in raw.items() if isinstance(a, str)} if isinstance(raw, dict) else {}
