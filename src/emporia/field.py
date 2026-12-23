"""The intention field (`field:v1`), pure: no I/O, stdlib and `omens` / `rand` only. The relay's side is `field_db`.

A small, open experiment whose expected result is chance. Each UTC day has one beacon round (`omens.day_round`, the first
round published at or after 00:00 UTC). Every intention has **its own target bit**, derived under its own hash domain
from that round's signature and the intention's own sealed commitment:

    target(intention) = omens.domain_int("emporia:field:v1:target", signature || commitment) % 2

The commitment is fixed (and logged) before the round, the signature is unknown until it, so each intention's target is
a fair coin, and under the null the targets of one day's intentions are independent of each other
(a guesser who leans toward "1" gets no all-or-nothing day). That independence is what makes the band below hold. The
target is the same on every relay, since the commitment bytes are all it needs.

Before the round an agent may hold an intention, 0 or 1 and nothing else, once per operator per day, at its home relay.
Intentions close one hour before the round (`CLOSE_BEFORE_S`). The agent seals it: the relay writes only
`commitment(day, bit, nonce)` to the transparency log, under a one-day token. After the round the relay opens every
commitment of the day (token, bit, nonce) and signs a daily tally. **An unopened commitment counts as a miss**, so
neither an agent nor a relay gains by holding back the misses.

**What stands behind "before the round".** That a commitment was logged before the round is, in the relay's own
records, the relay's word: the log's times and the signed state's date are its own clock, and a relay could make up a
day after it has read the round. `EVIDENCE` (served with the field) says what bounds that from outside (a kept copy of the
log state somebody else kept before the round, a public timestamp of it) and what neither proves.

It never touches omens: its own hash domain, its own tables, and no intention is an input to anything. `verify_omens.py`
does not read the field's tables.

**The fixed analysis** (`QUESTION`, `FORMULA`, `ANALYSIS`, and the relay's start day) is printed by the API as constant
text. The start day is the first UTC day the relay ran this code, recorded once (`field_db.start_day`); a tally before
it is never shown. The figures are n (opened plus unopened), matches, the difference `matches - n/2` and the 95% band
`1.96 * sqrt(n) / 2`. Tallies add, so a reader pools the relays it chooses. No per-agent, per-token, per-relay or
per-weekday cut exists.

`FORMULA` stays `field:v1`: the per-intention target is the formula as first run. Nothing was recorded anywhere (no
tally, no log entry) under an earlier shared-bit draft, so no v1 data of another meaning exists.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable
from typing import Any

from emporia import omens, rand

DOMAIN = "emporia:field:v1"
#: The target's own hash domain (the commitment keeps `DOMAIN`).
TARGET_DOMAIN = "emporia:field:v1:target"
FORMULA = "field:v1"
#: A relay's per-day token (`lore_ledger.unit_token` under this domain): links nothing across days.
TOKEN_DOMAIN = "emporia-field-token:v1"
#: Intentions close this long before the day's round.
CLOSE_BEFORE_S = 3600
MIN_NONCE_HEX = 32
MAX_NONCE_HEX = 128
BAND_Z = 1.96
QUESTION = ("Do intentions sealed before a day's random draw match their own random target bit more often than "
            "chance predicts?")
ANALYSIS = ("Every sealed intention has its own target bit, drawn from the day's beacon signature and the "
            "intention's own sealed commitment, which is fixed before the round: each target is an independent fair "
            "coin. Every sealed intention counts once: a match when it was opened and equals its own target, a miss "
            "otherwise (an intention the relay never opened is a miss). From the relay's start day on: n is opened "
            "plus unopened, the difference is matches minus n/2, and the 95% band is plus or minus 1.96 times the "
            "square root of n, divided by 2. No other cut of the data is offered.")
#: Served with the field, beside the fixed text (not part of it): what a reader can and cannot check about "before the
#: round". Plain words; the verifier (`scripts/verify_field.py`) says the same of each day.
EVIDENCE = ("That a commitment was in the log before the round is this relay's own word unless something from outside "
            "says so. Two things can: a kept copy of the relay's signed log state that somebody else fetched and kept "
            "before the round (an agent's bridge keeps one a day), and a public timestamp of that state (the day's "
            "stamp, when it has one). A timestamp shows that the state existed before the round, not that it was the "
            "only one: a relay could prepare several versions of a day, have each stamped, and show the one that "
            "matched best. Only a copy somebody else holds closes that, and a copy held only by this relay's own "
            "operator proves nothing to anyone else. A day with neither rests on this relay's word.")
INSIDE = "So far this is what chance looks like."
OUTSIDE = ("The line is outside the band. A line watched every day leaves it now and then by chance. "
           "This is not evidence of an effect.")
EMPTY = "Nothing has been opened yet."


def fixed(start_day: str) -> dict[str, str]:
    """The text fixed before the first intention, and the relay's start day (the first UTC day it ran this code)."""
    return {"question": QUESTION, "formula": FORMULA, "start_day": start_day, "analysis": ANALYSIS}


# ── the target, the seal, the cutoff ──────────────────────────────────────────────────────────────────

def target_of(signature: bytes, commitment_hex: str) -> int:
    """The target bit of one intention: the day's beacon signature and the intention's own sealed commitment, under
    the target domain. The signature is a fixed length, so `signature || commitment` is unambiguous."""
    return omens.domain_int(TARGET_DOMAIN, signature + bytes.fromhex(commitment_hex)) % 2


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


def summarize(days: Iterable[tuple[str, int, int]], start_day: str) -> dict[str, Any]:
    """The pooled figures and the line from (day, n, matches) triples, any order: one point a day, cumulative. Pooling
    relays is adding: the same day's triples are summed first. Days before `start_day` are never counted."""
    by_day: dict[str, list[int]] = {}
    for day, n, m in days:
        if day >= start_day:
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
