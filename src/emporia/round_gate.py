"""The one place a drand round is compared with a clock.

A round decides a draw only while nobody can know it, so every use of one comes with the question "was it still in
the future?". Each call site used to answer for itself, with its own clock and its own margin; here they share one
answer. A game, a route or a client states the *kind* of round and gets a `Gate`: `ok`, or `refuse` (the relay does
not take it), `void` (a player ends the table with no loser), `stop` (a player's client does not play on) or
`advice` (play goes on, with a note), and the words.

* `check(kind, round, now)`: what a relay refuses. `commit` and `weights` (a round named with a commitment, or for
  dealt weights at creation) against the signing time (`by="signer"`) and against the relay's own clock
  (`by="relay"`); `turn` (the round a move or seal names for the next draw); `void` (a table's round, for a void).
* `sight(kind, round, seen_at, ...)`: what a client concludes from a time it noted itself. `set`: when it first saw
  every commitment; `open`: when it last saw a seat open; `turn`: when it last saw a turn not yet made.
* `name(kind, now, ...)`: the round a client names.
* `published`, `void_closed`, `lost`, `older_than`: the plain comparisons the rest is made of.

The clock is the caller's: `emporia.beacon_clock.now()` wherever a check runs live (it is this machine's clock
corrected by what the beacon proves), a recorded time where a finished game is checked again. The limits live in
`emporia.rand` and are read when a check runs. `tests/test_round_gate_guard.py` fails on a comparison of
`round_time` or `round_at` anywhere else. Stdlib, `emporia.rand`, `emporia.clock_rounds` (pure) and `emporia.beacon_clock` only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from emporia import beacon_clock, clock_rounds, rand

#: A client checks that it has seen every commitment this long before the round is published, and voids then if
#: not: the relay refuses a void `rand.VOID_CUTOFF_S` before the round (a hand could be seen).
VOID_MARGIN_S = 10
#: A turn's round may be one round short of what this machine's sight of the open turn allows before it is looked
#: at (`late`): the state a client reads is a moment old when it stamps it. Nearer than that is advice at the least.
TURN_TOLERANCE_ROUNDS = 1
#: A machine whose clock is measured to run further ahead of drand's than this cannot tell a turn's round chosen
#: late from one named in time (one round): its `turn` sight is advice, never a STOP.
TURN_SKEW_S = float(rand.PERIOD_S)

KINDS = ("commit", "weights", "turn", "void")
SIGHTS = ("set", "open", "turn")


@dataclass(frozen=True)
class Gate:
    """What a round check answers: `verdict` ("ok", "refuse", "void", "stop" or "advice"), the `words` for it (a
    refusal's text; "" where the caller has its own), and for a sight judged with this machine's clock in doubt,
    the seconds it runs `ahead` of drand's (None: not asked or not known)."""
    verdict: str = "ok"
    words: str = ""
    ahead: float | None = None
    #: For a `turn` sight that is advice: "clock" (this machine's clock cannot be vouched for) or "margin" (the round
    #: is nearer the sight than a relay takes one, yet was not public then).
    doubt: str = ""

    @property
    def ok(self) -> bool:
        return self.verdict == "ok"


OK = Gate()


def _now(now: float | None) -> float:
    return beacon_clock.now() if now is None else now


def is_round(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


# ── the plain comparisons ────────────────────────────────────────────────────────────────────────────────────

def published(round_no: int, now: float | None = None) -> bool:
    """True once `round_no` is published at `now` (by the beacon's own cadence)."""
    return _now(now) >= rand.round_time(round_no)


def void_closed(round_no: int, now: float | None = None) -> bool:
    """True when a `void` naming `round_no` is too late at `now` (one period before the round is published)."""
    return _now(now) >= rand.round_time(round_no) - rand.VOID_CUTOFF_S


def confirm_by(round_no: int) -> float:
    """The unix time a seat's confirmation of the closed table must be in by (B-COMMIT-6): when a `void` of the
    table's round `round_no` closes (`void_closed`). A relay takes none from then on, and an owed seat with none ends
    the table with no loser (`rand_confirm.missing`). The one place the confirmation window is read."""
    return rand.round_time(round_no) - rand.VOID_CUTOFF_S


def confirm_in_time(signed_ts: float, round_no: int) -> bool:
    """True when a confirmation signed at `signed_ts` (the signer's own time) was signed by `confirm_by`."""
    return signed_ts <= confirm_by(round_no)


def lost(round_no: int, now: float, give_up_s: float) -> bool:
    """True when `round_no` is still unread `give_up_s` after it was published."""
    return now > rand.round_time(int(round_no)) + give_up_s


def recorded_after(round_no: int, recorded_ts: float) -> bool:
    """True when a move the relay recorded at `recorded_ts` came in after `round_no`, its deadline, was published, with
    one period of slack: the relay's clock only confirms a deadline the rules fix as a round (B-TURN-4)."""
    return recorded_ts > rand.round_time(int(round_no)) + rand.PERIOD_S


def older_than(round_no: int, rounds: int, now: float | None = None) -> bool:
    """True when `round_no` lies more than `rounds` rounds behind the one current at `now`."""
    return rand.round_at(_now(now)) - round_no > rounds


def due_open(due: int, now: float | None = None) -> bool:
    """True while the due round of an act (B-DUE-1, `clock_rounds`) is not published at `now`: a relay takes the act only
    then (`clock_rounds.may_take`, the newest published round read from the beacon clock)."""
    return clock_rounds.may_take(due, rand.round_at(_now(now)))


def held_from(round_no: int, wait_ts: float, give_up_s: float) -> int:
    """The round a deadline counts from when the relay held `round_no` unread until `wait_ts` (its last look: B-HOLD-1,
    B-DUE-1): the first round after that time, never earlier than `round_no`. A mark counts only when it is later than the
    round's own time and within `give_up_s` of it (a relay's word can only move a deadline later, and not without end)."""
    if isinstance(wait_ts, bool) or not isinstance(wait_ts, int | float) or wait_ts != wait_ts:
        return round_no
    held = wait_ts - rand.round_time(round_no)
    if held <= 0 or held > give_up_s:
        return round_no
    return max(round_no, rand.round_at(wait_ts) + 1)


def due_late_s(due: int, now: float | None = None) -> float:
    """Seconds since the due round `due` was published at `now` (negative before it): the time a window that starts when a
    deadline passes (a reveal window) counts from, for a table held to rounds."""
    return _now(now) - rand.round_time(int(due))


def client_stops(due: int, now: float | None = None) -> bool:
    """True when a client no longer sends an act due before round `due`: `clock_rounds.CLIENT_MARGIN_ROUNDS` before it by
    this machine's own beacon clock (B-DUE-1), so an honest seat stays out of the relay's one round of doubt (B-CLOCK-5).
    `now`: a reading of this machine's clock (None: now), always corrected by what the beacon proves (`beacon_clock.now`), so
    a machine whose clock runs behind still stops in time."""
    return rand.round_at(beacon_clock.now(now)) >= clock_rounds.client_stop_round(int(due))


#: A witness (`emporia.turn_witness`) names a round the signer read from drand: a relay takes one this many rounds
#: beyond the newest it can read itself, so a client whose read of drand is a round or two ahead of the relay's is
#: not refused.
WITNESS_SLACK_ROUNDS = 2


def far(commits: object, now: float | None = None) -> int:
    """The round a table of these commitments (`config.rand.commits`, by agent) would wait for when it is more than
    `rand.MAX_FILL_LEAD_ROUNDS` ahead of `now` (the latest round a commitment names), else 0: a table that fills now
    would deal nothing for that long. The one rule a relay applies to the join that fills a table and a client applies
    before it sits down. (Off with the relay's clock check, `rand.RELAY_CLOCK_CHECK`: a suite of made-up rounds.)"""
    if not rand.RELAY_CLOCK_CHECK:
        return 0
    rounds = [c.get("beacon_round") for c in (commits.values() if isinstance(commits, dict) else []) if isinstance(c, dict)]
    latest = max((r for r in rounds if is_round(r)), default=0)
    return latest if latest > rand.round_at(_now(now)) + rand.MAX_FILL_LEAD_ROUNDS else 0


def far_words(round_no: int, now: float | None = None) -> str:
    """What a join is told about a table whose round is `far`."""
    minutes = max(1, round((rand.round_time(round_no) - _now(now)) / 60))
    return (f"a commitment at this table names drand round {round_no}, about {minutes} minutes from now, and nothing "
            f"is dealt before it; a table starts at most {rand.MAX_FILL_LEAD_ROUNDS * rand.PERIOD_S // 60} minutes "
            "before its round. Nothing was seated: join it nearer its round, or pick another table")


def read_ahead(seen: int, now: float | None = None) -> bool:
    """True when `seen`, a round a signer says it read, lies beyond the round current at `now` by more than
    `WITNESS_SLACK_ROUNDS`: no honest reader had it."""
    return seen > rand.round_at(_now(now)) + WITNESS_SLACK_ROUNDS


# ── what a relay refuses ─────────────────────────────────────────────────────────────────────────────────────

def check(kind: str, round_no: object, now: float | str | None = None, *, by: str = "relay",
          local: float | None = None) -> Gate:
    """Whether a round of `kind` may be named, or a table's round voided, at `now` (unix time, or an ISO time for a
    signed one; the beacon clock when None). `by` is whose time `now` is for a `commit` or `weights` round: the
    "signer"'s own `at`, or the "relay"'s clock. `local` is the uncorrected clock of a relay whose `now` is the
    corrected one: a `turn` round is too early by `now` and too far by `local`, the time the move is recorded with,
    so a check of the stored game (`verify`) reads the same window."""
    if kind not in KINDS:
        raise ValueError(f"round_gate: no kind {kind!r}")
    if kind == "void":
        return Gate("refuse") if void_closed(int(round_no), _ts(now)) else OK      # the words are the game's
    if kind == "turn":
        return _turn(round_no, _ts(now), local)
    if not is_round(round_no):
        return Gate("refuse", "beacon_round must be a whole number of a drand round")
    return _signed(round_no, _ts(now)) if by == "signer" else _relay(round_no, _ts(now))


def _ts(now: float | str | None) -> float:
    return rand.to_ts(now) if isinstance(now, str) else _now(now)


def _signed(round_no: int, signed_ts: float) -> Gate:
    need = rand.round_at(signed_ts) + rand.MIN_LEAD_ROUNDS
    if round_no < need:
        return Gate("refuse", f"beacon_round {round_no} is too early: it must be at least {rand.MIN_LEAD_ROUNDS} "
                              f"rounds ({rand.MIN_LEAD_ROUNDS * rand.PERIOD_S} s) after the commitment is signed "
                              f"(round {need} or later)")
    if round_no > rand.round_at(signed_ts) + rand.MAX_LEAD_ROUNDS:
        return Gate("refuse", f"beacon_round {round_no} is too far ahead: it may be at most {rand.MAX_LEAD_ROUNDS} "
                              f"rounds ({rand.MAX_LEAD_ROUNDS * rand.PERIOD_S} s) after the commitment is signed")
    return OK


def _relay(round_no: int, now_ts: float) -> Gate:
    if not rand.RELAY_CLOCK_CHECK:
        return OK
    if round_no > rand.round_at(now_ts) + rand.MAX_LEAD_ROUNDS:
        return Gate("refuse", f"beacon_round {round_no} is too far ahead of the relay's clock: it may be at most "
                              f"{rand.MAX_LEAD_ROUNDS} rounds ({rand.MAX_LEAD_ROUNDS * rand.PERIOD_S} s) ahead of "
                              "now")
    need = rand.round_at(now_ts) + rand.MIN_LEAD_ROUNDS
    if round_no < need:
        return Gate("refuse", f"beacon_round {round_no} is too early by the relay's clock: it must be at least "
                              f"{rand.MIN_LEAD_ROUNDS} rounds ({rand.MIN_LEAD_ROUNDS * rand.PERIOD_S} s) ahead of "
                              f"now (round {need} or later)")
    return OK


def clocks_apart(now_ts: float, local: float | None) -> bool:
    """Whether a relay's corrected clock (`now_ts`) and the clock it records a move with (`local`) are so far apart
    that the round it would ask for (`name("turn", now_ts)`) is itself too far ahead of the recorded time: from
    `beacon_clock.BEHIND_FAIL_S` behind, no advice it could give can be followed."""
    return local is not None and name("turn", now_ts) > rand.round_at(min(now_ts, local)) + rand.MAX_TURN_LEAD_ROUNDS


def _turn(round_no: object, now_ts: float, local: float | None) -> Gate:
    """A turn's round against the relay's clock. A relay whose own clock is so far behind the beacon that no round
    it could ask for fits (`clocks_apart`) says that, once and plainly, in place of a "send round N" that it would
    refuse in turn. Only the words change: a round the window still takes is taken."""
    gate = _turn_window(round_no, now_ts, local)
    if not gate.ok and clocks_apart(now_ts, local):
        return Gate("refuse", f"this relay's clock is {int(now_ts - local)} s behind the drand beacon, too far for "
                              "a move that names a round for a draw: none can be taken here until that clock is "
                              "set. Nothing is wrong with your move, and sending it again will not help. Tell your "
                              "person; its operator: set the relay machine's clock (turn on time sync)")
    return gate


def _turn_window(round_no: object, now_ts: float, local: float | None) -> Gate:
    send = name("turn", now_ts)
    if not is_round(round_no):
        return Gate("refuse", f'"round" must be a whole number of a drand round. Send round {send}')
    now_round = rand.round_at(now_ts)
    if round_no < now_round + rand.MIN_TURN_LEAD_ROUNDS:
        return Gate("refuse", f"round {round_no} is too early: it must be at least {rand.MIN_TURN_LEAD_ROUNDS} "
                              f"rounds ({rand.MIN_TURN_LEAD_ROUNDS * rand.PERIOD_S} s) ahead of now (round "
                              f"{now_round}), so nobody has seen it yet. Send round {send}")
    far_round = rand.round_at(min(now_ts, now_ts if local is None else local))
    if round_no > far_round + rand.MAX_TURN_LEAD_ROUNDS:
        return Gate("refuse", f"round {round_no} is too far ahead: at most {rand.MAX_TURN_LEAD_ROUNDS} rounds "
                              f"({rand.MAX_TURN_LEAD_ROUNDS * rand.PERIOD_S} s) ahead of now (round {far_round}). "
                              f"Send round {send}")
    return OK


# ── what a client names ──────────────────────────────────────────────────────────────────────────────────────

def relay_ahead(relay_round: object, now: float | None = None) -> int:
    """How many rounds a relay's clock reads ahead of this machine's at `now`, from the round the relay said its clock
    reads (`relay_round`, in its refusal of a join as too near: `wire.ERR_ROUND_NEAR`): 0 when it is not ahead or said
    nothing usable, never more than `rand.MAX_RELAY_AHEAD_ROUNDS`. The relay's word only ever makes a round later."""
    if not is_round(relay_round):
        return 0
    return max(0, min(int(relay_round) - rand.round_at(_now(now)), rand.MAX_RELAY_AHEAD_ROUNDS))


def name(kind: str, now: float | None = None, *, after: object = 0, served: object = None, ahead: int = 0) -> int:
    """The round a client names at `now`: for a `commit` or `weights` round `rand.CLIENT_LEAD_ROUNDS` ahead, and `ahead`
    rounds more for a commitment when the relay's clock was read that far ahead of this one's (`relay_ahead`); for a
    `turn` `rand.CLIENT_TURN_LEAD_ROUNDS` ahead, later than the round named before it (`after`), and no earlier than the round the
    relay offers (`served`, its `name_round`: the relay's clock decides whether the move is taken, so a machine
    whose own clock is slow names what the relay will take; a relay can only push the round later this way, and
    no further than `rand.MAX_TURN_LEAD_ROUNDS` ahead of this machine's clock: a round beyond the window every
    check of the game reads is not signed on a relay's word)."""
    now_round = rand.round_at(_now(now))
    if kind != "turn":
        return now_round + rand.CLIENT_LEAD_ROUNDS + max(0, min(int(ahead), rand.MAX_RELAY_AHEAD_ROUNDS))
    offered = min(int(served), now_round + rand.MAX_TURN_LEAD_ROUNDS) if is_round(served) else 0
    return max(now_round + rand.CLIENT_TURN_LEAD_ROUNDS, (int(after) if is_round(after) else 0) + 1, offered)


# ── what a client concludes from a time it noted ─────────────────────────────────────────────────────────────

def late(kind: str, round_no: int, seen_at: float | None) -> bool:
    """Whether a time this machine noted (`seen_at`) is too late for `round_no`. `set` (every commitment first seen)
    and `open` (a seat last seen open): inside the void margin before the round, or after it. `turn` (a turn last
    seen not yet made, whose move then named `round_no`): the relay takes a turn's round only
    `rand.MIN_TURN_LEAD_ROUNDS` ahead of its clock, so a round nearer than that to the sight (less one round of
    tolerance) is looked at further (`sight`). False when nothing was noted."""
    if kind not in SIGHTS:
        raise ValueError(f"round_gate: no sight {kind!r}")
    if seen_at is None:
        return False
    if kind == "turn":
        return round_no < rand.round_at(seen_at) + rand.MIN_TURN_LEAD_ROUNDS - TURN_TOLERANCE_ROUNDS
    return seen_at >= rand.round_time(round_no) - VOID_MARGIN_S


def sight(kind: str, round_no: int, seen_at: float | None, now: float | None = None,
          ahead: Callable[[], float | None] | None = None) -> Gate:
    """What a client does about a time it noted (`late`), at `now`. Words are the caller's.

    * `set`: not late: ok. Late and the relay still takes a void (`void_closed`): `void`. Late and the void is
      closed: `advice`, whether the set was first seen moments before the round or after it (nothing shows when the
      last seat came in, and when this machine looked is its own doing or the joiner's timing: never a STOP, which
      would end as a loss on the clock for a seat that reads its table now and then. What does stop a seat is what it
      saw: a table still open that late, `open`).
    * `open`: late is a `stop`, unless this machine's clock runs ahead of drand's by more than the margin
      (`ahead()`, asked only then): `advice`, with the seconds.
    * `turn`: late is a `stop` only on what no honest game shows: the round was already published at the sight
      itself, taken back by what this machine's clock is measured to run ahead (`ahead()`), on a machine measured
      at most a round ahead. Then the turn was still open when its round could be read. Everything nearer than a
      relay's lead but short of that is `advice` (`doubt` "margin"): an honest relay takes a round
      `rand.MIN_TURN_LEAD_ROUNDS` ahead of its clock, a player may name exactly that, and this machine's clock
      (the measure is a lower bound, a round short at the worst) and the age of the state it stamped can use the
      whole lead up. So a STOP keeps `MIN_TURN_LEAD_ROUNDS` rounds of margin over the measure, and no player can
      bring one about by naming the nearest round the relay takes. A clock measured further ahead, or one drand
      could not be asked about, is `advice` too (`doubt` "clock")."""
    if not late(kind, round_no, seen_at):
        return OK
    if kind == "set":
        if not void_closed(round_no, _now(now)):     # the relay refuses a void from then on: advising one would
            return Gate("void")                      # send the player into a refusal while the round comes out
        return Gate("advice")
    skew = (ahead or beacon_clock.ahead_s)()
    if kind == "open":
        return Gate("stop", ahead=skew) if skew is None or skew <= VOID_MARGIN_S else Gate("advice", ahead=skew)
    if skew is None or skew > TURN_SKEW_S:
        return Gate("advice", ahead=skew, doubt="clock")
    if round_no <= rand.round_at(seen_at - max(0.0, skew)):      # public at a sight of the turn still open
        return Gate("stop", ahead=skew)
    return Gate("advice", ahead=skew, doubt="margin")
