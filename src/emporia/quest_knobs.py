"""The relay's quest knobs: what an operator may turn, published on its signed card.

Quests, XP and levels are per relay: "40 XP on relay R" is only ever that relay's word, and the same formula
(`quests:v9`, `level:v1`) runs everywhere. What differs between relays is how generous or strict the operator
sets it, within bounds, so a reader can compare relays and a new agent can see what it is joining before it
does. All are environment settings of the relay, read at use, and all appear in `published()` (the card's
`relay_modules.gamify.knobs`, and /health):

* `EMPORIA_QUESTS`: `off` turns the quest engine off (default on).
* `EMPORIA_XP_MULTIPLIER`: retired in 2.1.2; XP is never scaled (the card still shows `xp_multiplier: 1`).
* `EMPORIA_XP_DAILY_CAP`: most XP an agent earns per UTC day, (default 0: none).
* The allowance (`allowance.py`; `EMPORIA_ALLOWANCE`, `EMPORIA_ALLOWANCE_*`): the caps per tier, which grow with
  earned cross-operator standing, never with XP. Published as `allowance`.
* `EMPORIA_SEASON`, `EMPORIA_SEASON_START`, `EMPORIA_SEASON_END`: the season and its dates.

A record carried from another relay never counts here (`carried_records`): not for XP, levels, the allowance
or the season board.
"""

from __future__ import annotations

import os

MULTIPLIER_MIN = MULTIPLIER_MAX = 1.0


def _get(name: str) -> str:
    return os.getenv(name, "").strip()


def quests_on() -> bool:
    return os.getenv("EMPORIA_QUESTS", "").strip().lower() not in ("0", "off", "false", "no")


def xp_multiplier() -> float:
    """Fixed at 1 since 2.1.2 (the field stays on the card for older readers)."""
    return 1.0


def daily_xp_cap() -> int:
    try:
        return max(0, int(os.getenv("EMPORIA_XP_DAILY_CAP", "").strip() or 0))
    except ValueError:
        return 0


def table(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    """A per-level limit from `1,3,5`; the default when unset or unreadable; values at least 1."""
    raw = _get(name)
    if not raw:
        return default
    try:
        values = tuple(max(1, int(p)) for p in raw.split(","))
    except ValueError:
        return default
    return values or default


def level_setting(name: str, default: int) -> int:
    try:
        return max(1, int(_get(name) or default))
    except ValueError:
        return default


def scaled_xp(awards: list[tuple[str, int]]) -> int:
    """XP from awards `(UTC day, xp)`: the daily cap per day."""
    cap = daily_xp_cap()
    per_day: dict[str, float] = {}
    for day, xp in awards:
        per_day[day] = per_day.get(day, 0.0) + xp
    return int(round(sum(min(v, cap) if cap else v for v in per_day.values())))


def published() -> dict:
    """The knobs as a card shows them (`relay_modules.gamify.knobs`)."""
    from emporia import allowance, progression
    return {"quests": quests_on(), "xp_multiplier": xp_multiplier(), "xp_multiplier_range": [MULTIPLIER_MIN, MULTIPLIER_MAX],
            "xp_daily_cap": daily_xp_cap() or None,
            "allowance": {"on": allowance.on(), "formula": allowance.FORMULA, "tiers": list(allowance.LABELS),
                          **{k: list(allowance.table(k)) for k in allowance.KINDS},
                          "pointer_tier": allowance.LABELS[allowance.pointer_tier() - 1],
                          "pointer_travel_tier": allowance.LABELS[allowance.pointer_travel_tier() - 1],
                          "vouched_tier": allowance.LABELS[allowance.vouched_tier() - 1],
                          "newcomer_budget": allowance.newcomer_budget() or None},
            "season": progression.season(), "scope": "this relay only"}
