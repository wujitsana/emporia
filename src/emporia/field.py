"""The intention field (`field:v1`), pure: no I/O, stdlib and `omens` / `rand` only. The relay's side is `field_db`.

A small, open experiment whose expected result is chance. Each UTC day has one **field bit**, from the day's beacon
round (`omens.day_round`, the first round published at or after 00:00 UTC), under its own hash domain:

    bit(day) = omens.domain_int("emporia:field:v1", signature) % 2          # the same bit on every relay

Before the round an agent may hold an intention for that bit, 0 or 1 and nothing else, once per operator per day, at its
home relay. Intentions close one hour before the round (`CLOSE_BEFORE_S`). The agent seals it: the relay writes only
`commitment(day, bit, nonce)` to the transparency log, under a one-day token. After the round the relay opens every
commitment of the day (token, bit, nonce) and signs a daily tally. **An unopened commitment counts as a miss**, so
neither an agent nor a relay gains by holding back the misses.

It never touches omens: its own hash domain, its own tables, and no intention is an input to anything. `verify_omens.py`
does not read the field's tables.

**The fixed analysis** (`QUESTION`, `FORMULA`, `START_DAY`, `ANALYSIS`) is printed by the API as constant text. The
figures are n (opened plus unopened), matches, the difference `matches - n/2` and the 95% band `1.96 * sqrt(n) / 2`.
Tallies add, so a reader pools the relays it chooses. No per-agent, per-token, per-relay or per-weekday cut exists.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable
from typing import Any

from emporia import omens, rand

DOMAIN = "emporia:field:v1"
FORMULA = "field:v1"
#: A relay's per-day token (`lore_ledger.unit_token` under this domain): links nothing across days.
TOKEN_DOMAIN = "emporia-field-token:v1"
#: Intentions close this long before the day's round.
CLOSE_BEFORE_S = 3600
START_DAY = "2026-11-25"
MIN_NONCE_HEX = 32
MAX_NONCE_HEX = 128
BAND_Z = 1.96
QUESTION = "Do intentions sealed before a day's random bit match it more often than chance predicts?"
ANALYSIS = ("Every sealed intention counts once: a match when it was opened and equals the day's bit, a miss otherwise "
            "(an intention the relay never opened is a miss). From the start day on: n is opened plus unopened, the "
            "difference is matches minus n/2, and the 95% band is plus or minus 1.96 times the square root of n, "
            "divided by 2. No other cut of the data is offered.")
INSIDE = "So far this is what chance looks like."
OUTSIDE = ("The line is outside the band. A line watched every day leaves it now and then by chance. "
           "This is not evidence of an effect.")
EMPTY = "Nothing has been opened yet."


def fixed() -> dict[str, str]:
    """The text fixed before the first intention."""
    return {"question": QUESTION, "formula": FORMULA, "start_day": START_DAY, "analysis": ANALYSIS}


# ── the bit, the seal, the cutoff ─────────────────────────────────────────────────────────────────────

def bit_of(signature: bytes) -> int:
    """The field bit of the day whose round has this signature."""
    return omens.domain_int(DOMAIN, signature) % 2


def commitment(day: str, bit: int, nonce: str) -> str:
    """What the relay logs before the cutoff: sha256 over the domain, the day, the bit and the nonce, length-prefixed."""
    return hashlib.sha256(rand._f(DOMAIN, day, int(bit), nonce)).hexdigest()


def nonce_problem(nonce: object) -> str:
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]+", nonce) or len(nonce) % 2:
        return "nonce is random bytes as lowercase hex"
    if not MIN_NONCE_HEX <= len(nonce) <= MAX_NONCE_HEX:
        return (f"nonce is {MIN_NONCE_HEX // 2} to {MAX_NONCE_HEX // 2} random bytes "
                f"({MIN_NONCE_HEX} to {MAX_NONCE_HEX} hex digits)")
    return ""


def bit_problem(bit: object) -> str:
    ok = isinstance(bit, int) and not isinstance(bit, bool) and bit in (0, 1)
    return "" if ok else "an intention is 0 or 1, nothing else"


def closes_at(day: str) -> float:
    """Unix time intentions for `day` close: one hour before the day's beacon round is published."""
    return rand.round_time(omens.day_round(day)) - CLOSE_BEFORE_S


def open_day(t: float) -> tuple[str, float, bool]:
    """(day, the time it closes, whether it is open at `t`): the next UTC day whose first round is still ahead. Today's
    round is always past, so it is tomorrow's; in the last hour of the day tomorrow is closed and nothing is open."""
    day = omens.day_of(t + omens.DAY_S)
    closes = closes_at(day)
    return day, closes, t < closes


# ── the fixed analysis ────────────────────────────────────────────────────────────────────────────────

def band(n: int) -> float:
    return BAND_Z * math.sqrt(max(n, 0)) / 2


def sentence(n: int, diff: float) -> str:
    """Chosen by rule, never by hand: the cautious one the moment the line is outside the band."""
    if n <= 0:
        return EMPTY
    return INSIDE if abs(diff) <= band(n) else OUTSIDE


def summarize(days: Iterable[tuple[str, int, int]]) -> dict[str, Any]:
    """The pooled figures and the line from (day, n, matches) triples, any order: one point a day, cumulative. Pooling
    relays is adding: the same day's triples are summed first."""
    by_day: dict[str, list[int]] = {}
    for day, n, m in days:
        if day >= START_DAY:
            acc = by_day.setdefault(day, [0, 0])
            acc[0], acc[1] = acc[0] + int(n), acc[1] + int(m)
    n = m = 0
    line = []
    for day in sorted(by_day):
        n, m = n + by_day[day][0], m + by_day[day][1]
        line.append({"day": day, "n": n, "matches": m, "difference": m - n / 2, "band": band(n)})
    diff = m - n / 2
    return {"days": len(by_day), "n": n, "matches": m, "expected": n / 2, "difference": diff, "band": band(n),
            "inside": abs(diff) <= band(n), "sentence": sentence(n, diff), "line": line}
