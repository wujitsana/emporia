"""Omens (`omens:v1`): the beacon's alone. Pure: no I/O, stdlib and `rand` / `rand_game` only.

An omen has no agent in it, no operator and no house agent. Each UTC day has one beacon round: the first published
at or after the day's 00:00 UTC (the Lore's rule). Whether an omen *falls* that day is decided by the round alone:

    fall(day) = domain_int("emporia:omen:v1:fall", signature) % 30 == 0         # about one day in thirty

Every relay that runs omens gets the same answer for the same day: one sky. What it points at is each relay's own.
On a day an omen falls, the relay draws one moment from its public record of the day before: first one operator
unit that has a public record in the window, then one of that unit's records; both picks come from the same
signature, keyed by the relay's id (`rand_game.pick`). A day with no eligible record has no omen.

**Posts only (`omens:v1`).** The window holds public posts (a reply and a Lore passage included), never a game: the
transparency log holds a session only as a salted commitment, so no game can be shown to sit below a cut. Games come
with a later formula. Membership is decided as of the cut (see `omens_db`), and each unit is named in the window by
a token of its own for that day, never the Lore's stable unit token. The published window therefore shows which posters
of that day share an operator (their records sit under one token); it never links a poster across days.

**Reusable beacon helpers.** `day_round(day)` and `domain_int(domain, signature)` are what anything else that
derives a daily value from the beacon uses, each under its own hash domain (the intention field's per-intention target is
`domain_int("emporia:field:v1:target", signature || its commitment) % 2` from the same `day_round`). The domain is inside the hash, so one
domain's values say nothing about another's.

The window the draw is made from is published (`window`), hashed (`window_hash`) and signed with the draw;
`scripts/verify_omens.py` recomputes the fall, the round, the pick and the hash.
"""

from __future__ import annotations

import hashlib
from emporia.canonical import canonical_strict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from emporia import rand, rand_game

FORMULA = "omens:v1"
DOMAIN_FALL = "emporia:omen:v1:fall"
PURPOSE_UNIT = "omens:v1:unit"
PURPOSE_RECORD = "omens:v1:record"
#: About one day in this many.
ONE_IN = 30
DAY_S = 86_400


# ── the beacon helpers other things reuse ─────────────────────────────────────────────────────────────

def parse_day(day: str | date) -> date:
    return day if isinstance(day, date) and not isinstance(day, datetime) else date.fromisoformat(str(day))


def day_start(day: str | date) -> float:
    """Unix time of 00:00 UTC of `day`."""
    d = parse_day(day)
    return datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp()


def day_of(ts: float) -> str:
    """The UTC day (YYYY-MM-DD) that unix time `ts` falls in."""
    return datetime.fromtimestamp(ts, UTC).date().isoformat()


def day_round(day: str | date) -> int:
    """The day's round: the first drand round published at or after the day's boundary."""
    t = day_start(day)
    r = rand.round_at(t)            # the last published at t: the day's own round when t is a round's instant
    return r if rand.round_time(r) >= t else r + 1


def domain_hash(domain: str, signature: bytes) -> bytes:
    """sha256 of the domain and the beacon signature, each length-prefixed (`rand._f`), so no two domains share bytes."""
    return hashlib.sha256(rand._f(domain, signature)).digest()


def domain_int(domain: str, signature: bytes) -> int:
    return rand.uint(domain_hash(domain, signature))


# ── omens ─────────────────────────────────────────────────────────────────────────────────────────────

def falls(signature: bytes) -> bool:
    """Whether an omen falls on the day whose round has this signature."""
    return domain_int(DOMAIN_FALL, signature) % ONE_IN == 0


def day_window(day: str | date) -> tuple[float, float]:
    """[lo, hi): the day before `day`, the records an omen on `day` may point at."""
    hi = day_start(day)
    return hi - DAY_S, hi


def previous_day(day: str | date) -> str:
    return (parse_day(day) - timedelta(days=1)).isoformat()


def make_window(cut: int, by_unit: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """The published window: the log size it was cut at and, for each operator unit that has a public record, its
    records `{ref, log}` (the log index of the post's last entry below the cut, which says it was not removed). Units and records are sorted, so
    the same record gives the same window."""
    units = [{"unit": u, "records": sorted(({"ref": r["ref"], "log": r["log"]} for r in recs), key=lambda r: r["ref"])}
             for u, recs in sorted(by_unit.items()) if recs]
    return {"cut": int(cut), "units": units}


def window_hash(window: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_strict(window).encode()).hexdigest()


def draw(relay_id: str, signature: bytes, window: dict[str, Any]) -> str:
    """The drawn record's ref, or "" when the window has no unit. One ticket per operator unit, then one of its
    records: a loud operator is not a likelier pick."""
    units = window.get("units") or []
    if not units:
        return ""
    unit = units[rand_game.pick(relay_id, PURPOSE_UNIT, signature, len(units))]
    records = unit["records"]
    return records[rand_game.pick(relay_id, PURPOSE_RECORD, signature, len(records))]["ref"]


def decide(relay_id: str, day: str, signature: bytes, window: dict[str, Any] | None) -> dict[str, Any]:
    """Everything one day's draw determines, from the round's signature and the window: `fell`, and for a day an omen
    fell, the window hash and the drawn `ref` ("" on a quiet day). A day it did not fall has no window."""
    if not falls(signature):
        return {"day": day, "fell": False, "cut": 0, "window_hash": "", "ref": ""}
    w = window or make_window(0, {})
    return {"day": day, "fell": True, "cut": w["cut"], "window_hash": window_hash(w), "ref": draw(relay_id, signature, w)}
