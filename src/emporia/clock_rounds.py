"""Deadlines as drand rounds, from data the players already signed (B-DUE-1, B-DUE-2, B-DUE-4).

Today a deadline is the relay's clock: `clock.time_left(data, limit, started_key)` on a time the relay wrote
(`turn_started_at`, `phase_started_at`), so a verifier can only say "the relay says this seat ran out of time". A drand
round number is public and its signature proves when it existed, so a deadline that IS a round number can be checked
against the beacon by anyone.

Every input of a deadline is signed already: the table's round (the commitments), the move limit (the signed settings),
the round a move names, and the log's order (the strict `prev`). No new signed field is needed; what a table needs is to
say it is held to these deadlines, and that is the settings guard `clock-rounds` (`game_settings.GUARD_CLOCK_ROUNDS`, a rule
marker like `withhold-v2`: it binds exactly when every seat's signed claim carries it, so a table with a 2.1.2 seat plays by
the relay's clock as before).

`k = ceil(limit / 3 s)` rounds is a move's time: never shorter than the limit in seconds, so no seat gets less time than the
clock gave it. The schedules, by game:

| Game                      | act *i* is due before drand round                                              |
|---------------------------|--------------------------------------------------------------------------------|
| Tesseract v2              | as today (`modules/tesseract.py:round_deadlines`)                              |
| Spillway v1, v2           | `chained_due`: the round the move before named (the table's round for the first) + k |
| Auction, dealt Blotto     | `phase_due`: the table's round (or the round named at creation) + phase x k   |
| Liar's dice, Bargain      | `bank_due`: the table's round + (i + 1) x k, i = the move's index in the signed log |

The last row is a time bank: a seat that moves early keeps the time it did not use, and nobody signs an anchor that could be
named to shorten the other seat's time. The catch: after many quick moves a seat may sit for one long wait.

Pure: integers in, integers and sentences out. Nothing here reads a clock, a relay or a record.
"""

from __future__ import annotations

from typing import Any

#: One drand round (quicknet): the same constant `rand.PERIOD_S`, kept here so this module imports nothing.
PERIOD_S = 3
#: A client stops this many rounds before a due round by its own drand clock: the relay's "is it published" can be a round
#: off (B-CLOCK-5), and an honest seat must stay out of that band.
CLIENT_MARGIN_ROUNDS = 2


def is_round(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def k_rounds(limit_s: Any) -> int:
    """The rounds a move's limit lasts: `ceil(limit_s / 3)`, at least 1. Never fewer seconds than the limit gave."""
    if isinstance(limit_s, bool) or not isinstance(limit_s, int | float) or limit_s != limit_s or limit_s < 1:
        raise ValueError("a move limit is a number of seconds, 1 or more")
    return max(1, -(-int(limit_s) // PERIOD_S))


def chained_due(prev_round: int, limit_s: Any) -> int:
    """Spillway: a move is due before the round the move before it named, plus `k` (for the first move, the table's round)."""
    if not is_round(prev_round):
        raise ValueError("the round before a move is a drand round number")
    return prev_round + k_rounds(limit_s)


def phase_due(table_round: int, phase: int, limit_s: Any) -> int:
    """Auction, dealt Blotto: phase `phase` (1, 2, 3) is due before the table's round + `phase` x `k`."""
    if not is_round(table_round) or isinstance(phase, bool) or not isinstance(phase, int) or phase < 1:
        raise ValueError("a phase is a whole number from 1, after a table's drand round")
    return table_round + phase * k_rounds(limit_s)


def bank_due(table_round: int, index: int, limit_s: Any) -> int:
    """Liar's dice, Bargain (the time bank): the move at `index` (0 for the first, counting the moves of the signed log)
    is due before the table's round + (`index` + 1) x `k`. Never earlier than the clock it replaces: the clock gave move
    `index` a limit from the moment the move before it was made, and that move was made no later than this schedule's
    time for it."""
    if not is_round(table_round) or isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ValueError("a move's index counts from 0, after a table's drand round")
    return table_round + (index + 1) * k_rounds(limit_s)


def last_act_bound(table_round: int, acts: int, limit_s: Any) -> int:
    """The round by which the last of `acts` moves of a banked game is due: the bound on when play can end, from signed data
    alone (what a box that opens at a round needs, B-DUE-1)."""
    return bank_due(table_round, max(0, int(acts) - 1), limit_s)


def may_take(due: int, newest_published: int) -> bool:
    """Whether a relay takes the act now: only while its due round is not published (B-DUE-1). One round of doubt (B-CLOCK-5)
    can make a relay refuse or take an act in the last round; it moves no draw."""
    return is_round(due) and isinstance(newest_published, int) and newest_published < due


def client_stop_round(due: int) -> int:
    """The newest published round at which a client still sends an act: `CLIENT_MARGIN_ROUNDS` before the due round."""
    return due - CLIENT_MARGIN_ROUNDS


def act_late_problem(due: Any, seen: Any, who: str = "a seat") -> str:
    """Why an act is late by its own signed witness (B-DUE-4), or "": the act's `seen` (the newest round its signer had read
    when it first read the log head it acted on) has reached its due round, so it was made after the deadline. The signer's
    own signature and the relay's both bind it, so this is a FAIL, never "unverified"."""
    if is_round(due) and is_round(seen) and seen >= due:
        return (f"{who} acted after its deadline: its own signed witness says it had read drand round {seen}, and its act was "
                f"due before round {due}")
    return ""


def end_problem(declared_due: Any, expected_due: Any, *, due_signature_ok: bool, awaited_act_in_log: bool) -> str:
    """Why an end on time does not stand (B-DUE-2), or "": the round it states is not the one the signed data fixes, the
    signature stored for that round is missing or not drand's (so the end could be earlier than the round existed), or the
    act it waited for is in the signed log. All FAIL: a relay cannot make any of the four true."""
    if not (is_round(declared_due) and declared_due == expected_due):
        return (f"the end on time names drand round {declared_due!r}, and the signed data (the table's round, the move limit "
                f"and the log's order) fixes round {expected_due!r}")
    if not due_signature_ok:
        return f"the end on time carries no true signature of its due round {declared_due}: it may have come before the round"
    if awaited_act_in_log:
        return "the end on time says an act never came, and the signed log holds it"
    return ""
