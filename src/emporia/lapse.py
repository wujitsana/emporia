"""The lapse: the seat that ran out of time signs it (B-DUE-3, B-DUE-4).

A clock end is the relay's word: "this seat did not move in time" cannot be proved by the relay, nor by the seat that wins
by it (a relay and the waiting seat can refuse the other's move and sign any claim). Only the seat the ending costs can say
it, so that is the one signature that makes a timeout read "ok": the timed-out seat's own `emporia:lapse:v1`
(`wire.signed_lapse_payload`): "the table waited on my act at step N and I sent none". It adds no trust a signed leave does
not carry already (a leave is a signed forfeit and reads "ok"); it is a leave the client signs by itself for one deadline.

Where it lives: `state.metadata.lapses`, `{agent_id: entry}`, one per seat. NOT in the hash chain and NOT in the log: a 2.1.2
checker FAILs an act it does not know, and it never reads `metadata.lapses` at all. A relay that drops one only turns "ok"
into "unverified"; a relay cannot make one (the signature is the seat's). It changes no draw and no result; the rules give the
same timeout with or without it.

An entry is `{agent_id, stable_id, ending, step, round, at, signature}`:

* `ending` "timeout": the table was waiting on the seat's act at `step` (the number of moves in the signed log), `round` is
  the drand round the act was due before (0 for a table held to the relay's clock, B-DUE-1; for a marked table the one
  `clock_rounds` fixes). Read "ok" for the end when it is the timed-out seat's, in a game of two seats, the signature is its
  own, `step` is where the log ends, the seat has no move at or after `step`, and `round` is the expected one.
* `ending` "void": "I agree to the void of this game for lost round `round`". Every seat's, naming the lost round the record
  states, makes that void read "ok" (nobody is harmed by a void everyone agreed to): `void_agreed`.

A forged lapse FAILs: another key, a round the signed data does not fix, a seat that did move at or after its step, a seat
that is not at the table, a shape that is not one. An honest one that bears on nothing (the game ended another way) is read as
"ok, bears on nothing". A lapse with no key to check it under is "unchecked": it credits nothing.

Pure: the caller hands over the record, the log, the keys and the seats (`beacon_game.seats_by_stable_id`).

Three or more seats (LAPSE-3, B-DUE-5): which seat the clock cost is not "the one that did not win" there, so the rules name it.
A game says so with `lapse_marks` (below): one `Mark` for each act a seat missed that the signed data shows (`END`: the act the
table was waiting on when the clock ended it; `PHASE`: a seal or open a round of play closed without, while the game went on).
A seat's lapse is credited only against a mark of its own: its seat, its round, its step. Those entries live in their own key,
`state.metadata.lapses3` (`{agent_id: [entry, ...]}`), never in `lapses`: a seat may have missed more than one act, and a reader
of the previous release, which reads `lapses` as one entry per seat, never sees them (it reads such a record as it always did:
"unverified"). The signature, the shape and the payload are the two-seat lapse's own; nothing new is signed.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, NamedTuple

KEY = "lapses"
#: Where a table of three or more seats keeps its timeout lapses (`{agent_id: [entry, ...]}`), apart from `KEY` (B-DUE-5).
KEY3 = "lapses3"
#: The fewest seats a table has for the LAPSE-3 reading.
MIN_SEATS3 = 3
#: Most timeout lapses one seat keeps in a table of three or more seats (one per missed act; a game has five rounds of two phases).
MAX_PER_SEAT3 = 16
#: `credited`'s reserved key for "every seat the clock cost signed its lapse" (never an agent id): a table of three or more seats.
QUORUM = "*"
END, PHASE = "end", "phase"
TIMEOUT, VOID = "timeout", "void"
ENDINGS = (TIMEOUT, VOID)
FIELDS = frozenset({"agent_id", "stable_id", "ending", "step", "round", "at", "signature"})
#: At most this many entries a table keeps (one per seat; a table seats at most 8).
MAX_LAPSES = 8
#: How far past the checker's clock a lapse's `at` may lie (clock skew between a seat and a checker).
AT_SKEW = timedelta(minutes=5)


def entry(agent_id: str, stable_id: str, ending: str, step: int, round_no: int, at: str, signature: str) -> dict[str, Any]:
    """The entry the relay keeps for a lapse a seat sent, as it was signed."""
    return {"agent_id": agent_id, "stable_id": stable_id, "ending": ending, "step": step, "round": round_no, "at": at,
            "signature": signature}


def stored(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """`{agent_id: entry}` a table keeps (whatever shape; `shape_problem` says which are not entries)."""
    raw = (metadata or {}).get(KEY)
    return dict(raw) if isinstance(raw, dict) else {}


def _int(value: Any, low: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def shape_problem(ent: Any) -> str:
    """Why `ent` is not a lapse entry, or ""."""
    ok = (isinstance(ent, dict) and set(ent) == FIELDS and all(isinstance(ent[k], str) for k in
                                                                ("agent_id", "stable_id", "ending", "at", "signature"))
          and ent["ending"] in ENDINGS and _int(ent["step"], 0) and _int(ent["round"], 0)
          and 0 < len(ent["at"]) <= 64 and 16 <= len(ent["signature"]) <= 512 and 0 < len(ent["stable_id"]) <= 128)
    return "" if ok else ("a lapse is {agent_id, stable_id, ending (timeout or void), step, round, at, signature}")


def awaited_step(log: list[dict[str, Any]] | None) -> int:
    """The step the table waits on at the end of `log`: the number of its moves (each signs the step it was made at, counting
    from 0, `beacon_game.step_problem`). A leave, a confirmation or a round proof is not a move."""
    from emporia.game_kit import leavers
    n = 0
    for e in log or []:
        if not isinstance(e, dict) or e.get("genesis") or leavers.not_a_move(e):
            continue
        step = e.get("step_number")
        if _int(step, 0):
            n = max(n, step + 1)
    return n


def _moved_at_or_after(log: list[dict[str, Any]] | None, who: str, step: int, seats: Mapping[str, str],
                       players: list[str]) -> bool:
    from emporia.game_kit import leavers
    for e in log or []:
        if not isinstance(e, dict) or e.get("genesis") or leavers.not_a_move(e):
            continue
        by = str(e.get("sender") or "")
        if by not in players:
            by = seats.get(str(e.get("stable_id") or ""), by)
        s = e.get("step_number")
        if by == who and _int(s, 0) and s >= step:
            return True
    return False


class Mark(NamedTuple):
    """One act a seat missed that the signed data shows (a game's `lapse_marks`), which only that seat's own lapse can turn into
    its word. `kind` `END`: the act the table waited on when the clock ended it (`round` 0: the end's own due round is read,
    `step` -1: the step the log ends at). `kind` `PHASE`: a seal or open a round of play closed without while the game went on:
    `round` the drand round it was due before, `step` the number of moves the signed log held once the phase's last act was in
    (-1 when no log was given), `after` that act's place in the log (a cover must come after it), `draw` the drand round the
    phase's draw is read from (the cover must show the log head was read before it), `epoch` the round of play and `act` the
    phase (`seal` or `open`) a client tags what it was handed and what it tried to send with (B-DUE-5: a seat's own client
    signs a phase lapse only against its own record of exactly that round of play and phase)."""
    seat: str
    kind: str
    round: int = 0
    step: int = -1
    after: int = -1
    draw: int = 0
    epoch: int = 0
    act: str = ""


def stored3(metadata: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    """`{agent_id: [entry, ...]}` a table of three or more seats keeps (whatever shape; `read3` says which are not entries)."""
    raw = (metadata or {}).get(KEY3)
    if not isinstance(raw, dict):
        return {}
    return {str(k): list(v) if isinstance(v, list) else [v] for k, v in raw.items()}


def marks_of(session: Mapping[str, Any], log: list[dict[str, Any]] | None = None) -> list[Mark]:
    """The misses the rules name for a table of three or more seats, from its game (`lapse_marks`), or [] (fewer seats, a game
    that names none, a record the game cannot read). A game that names none leaves every one of its timeouts the relay's word."""
    players = list(session.get("participants") or [])
    state = session.get("state")
    if len(players) < MIN_SEATS3 or not isinstance(state, Mapping):
        return []
    from emporia import due_rounds
    module = due_rounds._module_of(session)
    hook = getattr(module, "lapse_marks", None)
    if hook is None:
        return []
    try:
        data = state.get("data") if isinstance(state.get("data"), Mapping) else {}
        return [m for m in hook(dict(data), players, log) if isinstance(m, Mark) and m.seat in players]
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return []


def cover_problem(log: list[dict[str, Any]], mark: Mark, seat_of: Mapping[str, str], players: list[str],
                  also_missed: frozenset[str]) -> str:
    """Why the absence a `PHASE` mark names is not shown before its draw, or "": some seat other than the missing one (and
    other than any seat that missed the same round) signed an act AFTER the phase's last act whose witness read a log head that
    holds that act at a round that precedes the draw (`turn_witness.covers`): so the log, as it was, had no act of the missing
    seat's when the draw was still unknown, and a relay and that seat cannot take a seal out after the draw and sign a lapse
    instead. The same cover B-WITNESS-3 asks of an open, read on the same entries."""
    from emporia import turn_witness
    from emporia.game_kit import leavers
    block_at = {e["block_hash"]: i for i, e in enumerate(log) if isinstance(e, dict) and isinstance(e.get("block_hash"), str)}
    for j in range(mark.after + 1, len(log)):
        e = log[j]
        if not isinstance(e, dict) or e.get("genesis") or e.get("side") is True or leavers.is_unknown_act(e):
            continue
        by = str(e.get("sender") or "")
        if by not in players:
            by = seat_of.get(str(e.get("stable_id") or ""), by)
        w = turn_witness.of(e)
        if by not in players or by == mark.seat or by in also_missed or not isinstance(w, dict) or turn_witness.shape_problem(w):
            continue
        if any(block_at.get(h, -1) >= mark.after and turn_witness.covers(seen, mark.draw)
               for h, seen in turn_witness.readings(w)):
            return ""
    return (f"no other seat's signed act after the phase's last act shows it read the log before drand round {mark.draw}, "
            "so nothing but the relay's word says the seat's act was missing before the draw was known")


def seat_problem(ent: Mapping[str, Any], who: str, players: list[str], seats: Mapping[str, str]) -> str:
    """Why `ent` is not the lapse of seat `who`, or "": it is kept under that name, the seat is at the table, and the stable id
    it names is the one the record maps to that seat. The one reading the reader (`read`) and the relay's route (`refusal`) share."""
    if ent.get("agent_id") != who or who not in players or seats.get(str(ent.get("stable_id"))) != who:
        return f"lapse of {ent.get('agent_id')}: not a seat of this table under that stable id"
    return ""


def signature_problem(session_id: str, who: str, ent: Mapping[str, Any], key: Any, *, started: str = "",
                      now: datetime | None = None) -> str:
    """Why the lapse's signature does not stand, or "": its `at` must parse, lie no later than the checker's clock (`now`, handed in: this module reads no clock; None leaves the future unchecked) plus a skew,
    and not precede the game (the creator's signed creation, `started`); and the signature must verify under the key the seat
    held at `at` (`identity.signing_key_for`: a key with a key log answers for that time, "" for a time before the log). The
    one function the reader (`read`) and the relay's route (`refusal`) share, so a seat cannot get the relay to keep a lapse
    the reader FAILs (B-DUE-3)."""
    from emporia import beacon_game, wire
    when = wire.when_of(ent.get("at"))
    if when is None:
        return f"lapse of {who}: its time ({ent.get('at')!r}) is not a time"
    if now is not None and when > now + AT_SKEW:
        return f"lapse of {who}: it is dated in the future"
    began = wire.when_of(started)
    if began is not None and when < began:
        return f"lapse of {who}: it is dated before this game began"
    identity = beacon_game.signatures()
    at_key = identity.signing_key_for(key, ent["at"])
    payload = wire.signed_lapse_payload(session_id, ent["stable_id"], ent["ending"], ent["step"], ent["round"], ent["at"])
    if not (at_key and identity.verify(payload, ent["signature"], at_key)):
        return f"lapse of {who}: its signature is not that seat's over this game's lapse"
    return ""


def _entry_problem(who: str, ent: Any, players: list[str], seats: Mapping[str, str], public_keys: Mapping[str, Any] | None,
                   sid: str, started: str = "", now: datetime | None = None) -> tuple[str, str] | None:
    """`(status, detail)` for an entry that is not a sound signed lapse of its seat (`fail`, or `unchecked` with no key to check
    it under), or None: the one reading of the shape, the seat and the signature, for both keys."""
    if why := shape_problem(ent):
        return "fail", f"the lapse kept for {who!r} is malformed ({why})"
    if why := seat_problem(ent, who, players, seats):
        return "fail", why
    key = (public_keys or {}).get(who)
    if not key:
        return "unchecked", f"lapse of {who}: no public key to check it with"
    if why := signature_problem(sid, who, ent, key, started=started, now=now):
        return "fail", why
    return None


class _Ctx3(NamedTuple):
    """What a table's marks and log say, read once for every entry (`reading3`)."""
    marks: list[Mark]              # the rules' misses, read with the signed log (a phase nobody acted in is not one)
    dropped: list[Mark]            # the misses read WITHOUT the log, which the log's reading no longer names
    mine: dict[str, list[Mark]]
    missed_at: dict[int, frozenset[str]]
    log: list[dict[str, Any]] | None
    seats: Mapping[str, str]
    players: list[str]
    due: int
    held: bool


def _context3(session: Mapping[str, Any], log: list[dict[str, Any]] | None, seats: Mapping[str, str], due: int, held: bool) -> _Ctx3:
    marks = marks_of(session, log)
    mine: dict[str, list[Mark]] = {}
    missed_at: dict[int, frozenset[str]] = {}
    for m in marks:
        mine.setdefault(m.seat, []).append(m)
        if m.kind == PHASE:
            missed_at[m.round] = missed_at.get(m.round, frozenset()) | {m.seat}
    named = {(m.seat, m.kind, m.round) for m in marks}
    dropped = [m for m in marks_of(session) if (m.seat, m.kind, m.round) not in named] if log is not None else []
    return _Ctx3(marks, dropped, mine, missed_at, log, seats, list(session.get("participants") or []), due, held)


def reading3(who: str, ent: Mapping[str, Any], c: _Ctx3) -> tuple[str, str, int]:
    """`(status, detail, phase_round)` for one signed timeout lapse of `who` at a table of three or more seats (shape, seat and
    signature already read): "ok", "fail" or "unchecked", and for an "ok" phase miss the round it clears (else 0). The one reading
    `read3` (the verifier) and `refusal` (the relay's route) share (B-DUE-5)."""
    phase = next((m for m in c.mine.get(who, []) if m.kind == PHASE and m.round == ent["round"]), None)
    if phase is not None:
        if phase.step >= 0 and ent["step"] != phase.step:
            return "unchecked", (f"lapse of {who}: it names step {ent['step']}, and the signed log holds {phase.step} moves when "
                                 "that round's phase closed: it credits nothing"), 0
        if c.log is None:
            return "unchecked", (f"lapse of {who}: no signed log was given, so it was not checked that another seat saw the log "
                                 "before the draw"), 0
        if why := cover_problem(c.log, phase, c.seats, c.players, c.missed_at.get(phase.round, frozenset())):
            return "unchecked", f"lapse of {who}: {why}: it credits nothing", 0
        return "ok", (f"lapse of {who}: signed by that seat for the act due before drand round {phase.round} (step {ent['step']}), "
                      "and another seat read the log before the draw"), phase.round
    if any(m.seat == who and m.kind == PHASE and m.round == ent["round"] for m in c.dropped):
        return "unchecked", (f"lapse of {who}: the signed log shows no act of any seat in that phase, so nothing shows the table "
                             f"waited on this seat's act before drand round {ent['round']}: it credits nothing"), 0
    if not c.marks:
        return "ok", f"lapse of {who}: signed by that seat, and bears on nothing here (the game names no act any seat missed)", 0
    if not any(m.seat == who and m.kind == END for m in c.marks):
        return "fail", (f"lapse of {who}: the rules name no act of that seat's as missed"
                        + (f" at drand round {ent['round']}" if c.mine.get(who) else "")), 0
    status, detail = timeout_reading(ent, who, c.log, c.seats, c.players, due=c.due, held=c.held)
    if status != "ok":
        return status, detail, 0
    return "ok", (f"lapse of {who}: signed by that seat (timeout, step {ent['step']}"
                  + (f", round {ent['round']})" if ent["round"] else ")")), 0


def read3(session: Mapping[str, Any], log: list[dict[str, Any]] | None, public_keys: Mapping[str, Any] | None,
          seats: Mapping[str, str], *, due: int = 0, held: bool = False,
          now: datetime | None = None) -> tuple[list[tuple[str, str, str]], dict[str, dict[str, Any]], frozenset[tuple[str, int]]]:
    """`(findings, credited, cleared)` for a table of three or more seats' timeout lapses (`KEY3`, B-DUE-5); `([], {}, frozenset())`
    for fewer seats or none kept. A lapse is credited only against a mark of its own seat (`marks_of`):

    * the seat is not at the table, the entry is not its signed lapse, it names a miss that is not this seat's (while the rules
      name misses at all), it repeats a miss it already signed, or the seat has an act in the awaited slot: FAIL. Never a quiet
      pass: a lapse that names the wrong seat is that seat's own false statement.
    * a `step` that is not the one the signed log shows (a head read stale), no key, a hold the relay states, or no cover for
      a `PHASE` miss: "unchecked", credits nothing.
    * an `END` mark: credited under the seat. The table's timeout reads "ok" (`owns_timeout`) only when EVERY seat the rules
      name as awaited signed one: `credited[QUORUM]` then holds `{"seats": [...]}`. A phase mark: its `(seat, round)` is in
      `cleared`, which the game's `relay_word_problem` subtracts from what it says is the relay's word.

    A table whose game names no miss reads every entry "ok, bears on nothing" and credits nothing."""
    players = list(session.get("participants") or [])
    meta = (session.get("state") or {}).get("metadata") if isinstance(session.get("state"), Mapping) else None
    kept = stored3(meta)
    if len(players) < MIN_SEATS3 or not kept:
        return [], {}, frozenset()
    sid = str(session.get("session_id") or "")
    from emporia import beacon_game
    started = beacon_game.creation_time(dict(session))
    ctx = _context3(session, log, seats, due, held)
    marks = ctx.marks
    out: list[tuple[str, str, str]] = []
    credited: dict[str, dict[str, Any]] = {}
    cleared: set[tuple[str, int]] = set()
    for who, ents in kept.items():
        if len(ents) > MAX_PER_SEAT3:
            out.append(("lapse", "fail", f"lapses of {who}: more than the {MAX_PER_SEAT3} a seat can have missed acts for"))
            continue
        seen_rounds: set[int] = set()
        for ent in ents:
            if (bad := _entry_problem(who, ent, players, seats, public_keys, sid, started, now)) is not None:
                out.append(("lapse", *bad))
                continue
            if ent["ending"] != TIMEOUT:
                out.append(("lapse", "fail", f"lapse of {who}: a table of three or more seats keeps its timeouts apart from a void's"))
                continue
            if ent["round"] in seen_rounds:
                out.append(("lapse", "fail", f"lapse of {who}: two lapses for one miss (drand round {ent['round']})"))
                continue
            seen_rounds.add(ent["round"])
            status, detail, phase_round = reading3(who, ent, ctx)
            out.append(("lapse", status, detail))
            if status == "ok" and phase_round:
                cleared.add((who, phase_round))
            elif status == "ok" and any(m.seat == who and m.kind == END for m in marks):
                credited[who] = ent
    waited = sorted({m.seat for m in marks if m.kind == END})
    if waited and all(s in credited for s in waited):
        credited[QUORUM] = {"ending": TIMEOUT, "seats": waited}
    return out, credited, frozenset(cleared)


def cleared_marks(session: Mapping[str, Any], log: list[dict[str, Any]] | None, public_keys: Mapping[str, Any] | None,
                  now: datetime | None = None) -> frozenset[tuple[str, int]]:
    """The `(seat, round)` of each phase miss a seat's own lapse clears (`read3`), for a game's `relay_word_problem`: the one
    reading `check_record` hands every game (`verify`, the export check and `scripts/verify_beacon.py` share it)."""
    from emporia import beacon_game, due_rounds
    if len(session.get("participants") or []) < MIN_SEATS3:
        return frozenset()
    return read3(session, log, public_keys, beacon_game.seats_by_stable_id(dict(session)),
                 due=due_rounds.record_end_due(session), held=due_rounds.record_held(session), now=now)[2]


def timeout_reading(ent: Mapping[str, Any], who: str, log: list[dict[str, Any]] | None, seats: Mapping[str, str],
                    players: list[str], *, due: int = 0, held: bool = False) -> tuple[str, str]:
    """`(status, detail)`: what a TIMEOUT lapse of `who` (shape, signature and seat already checked) says against the table's
    signed data: "ok" (credited), "fail" (the data contradicts it) or "unchecked" (it credits nothing). The one reading the
    reader (`read`) and the relay's route (`refusal`) share, so the relay keeps nothing the reader would FAIL or leave
    unchecked (B-DUE-3)."""
    if held:
        return "unchecked", (f"lapse of {who}: the table's due round counts from a hold the relay states, so the miss is not "
                             "shown to be that seat's own: it credits nothing")
    if ent["round"] != due:
        return "fail", (f"lapse of {who}: it names drand round {ent['round']}, and the signed data of this table fixes round "
                        f"{due}" if due else f"lapse of {who}: it names drand round {ent['round']}, and this table's "
                        "deadlines are the relay's clock")
    if _moved_at_or_after(log, who, ent["step"], seats, players):
        return "fail", (f"lapse of {who}: it says no act was sent at step {ent['step']}, and the signed log holds one from "
                        "that seat")
    end = awaited_step(log)
    if ent["step"] != end:
        return "unchecked", (f"lapse of {who}: it names step {ent['step']}, and the log ends waiting at step {end}: it "
                             "credits nothing")
    return "ok", ""


def refusal(session: Mapping[str, Any], log: list[dict[str, Any]] | None, ent: Mapping[str, Any], seats: Mapping[str, str], *,
            due: int = 0, held: bool = False, key: Any = None, now: datetime | None = None) -> str:
    """Why a relay does not keep this lapse (""= it keeps it): a timeout lapse the reader would not credit, because it names
    a round or step the signed data does not fix, a step after one of the seat's own moves, and (three or more seats) an act the
    rules, read with the log, do not name as that seat's missed, or a phase nothing covers. A seat can then never turn a
    finished record to FAIL, or lock itself out with a stale step, by a lapse the relay took (B-DUE-3). A void's lapse is
    read by `read` against the record's lost rounds, apart. With `key` (the seat's key with its key log) the seat, the stable
    id and the signature's time and key are read too, as `read` reads them."""
    who = str(ent.get("agent_id") or "")
    if key is not None:
        from emporia import beacon_game
        why = (seat_problem(ent, who, list(session.get("participants") or []), seats)
               or signature_problem(str(session.get("session_id") or ""), who, ent, key,
                                    started=beacon_game.creation_time(dict(session)), now=now))
        if why:
            return f"a lapse the table's signed record would not credit: {why}"
    if ent.get("ending") != TIMEOUT:
        return ""
    players = list(session.get("participants") or [])
    if len(players) >= MIN_SEATS3:
        ctx = _context3(session, log, seats, due, held)
        if not ctx.marks:
            return "the rules name no act of any seat that this table waited on in vain, so there is no lapse to keep"
        status, detail, _ = reading3(who, ent, ctx)
    else:
        status, detail = timeout_reading(ent, who, log, seats, players, due=due, held=held)
    return "" if status == "ok" else f"a lapse the table's signed record would not credit: {detail}"


def read(session: Mapping[str, Any], log: list[dict[str, Any]] | None, public_keys: Mapping[str, Any] | None,
         seats: Mapping[str, str], *, due: int = 0, held: bool = False, lost_rounds: list[int] | None = None,
         now: datetime | None = None) -> tuple[list[tuple[str, str, str]],
                                                                                             dict[str, dict[str, Any]]]:
    """`(findings, credited)`: what each lapse the table keeps says, and the ones that count.

    `findings`: `(check, status, detail)` with check `lapse`; nothing for a table that keeps none. `credited`: `{seat:
    entry}` for each lapse whose signature is its seat's, whose seat is at the table and has no move at or after its
    step, whose step is where the log ends (timeout) and whose round is the expected one (`due` for a timeout, one of
    `lost_rounds` for a void). `due`: the round the signed data fixes for the end on time, 0 for a table held to the
    relay's clock. `held`: a wait mark of the relay moves that round (`due_rounds.held_end`): a lapse of the timeout credits
    nothing then, since the miss is shown only by the relay's word for a hold. Three or more seats: `read3` adds the timeout
    lapses of `KEY3` (and `credited[QUORUM]` when every seat the rules name signed)."""
    from emporia import beacon_game
    players = list(session.get("participants") or [])
    sid = str(session.get("session_id") or "")
    started = beacon_game.creation_time(dict(session))
    meta = (session.get("state") or {}).get("metadata") if isinstance(session.get("state"), Mapping) else None
    out: list[tuple[str, str, str]] = []
    credited: dict[str, dict[str, Any]] = {}
    for who, ent in stored(meta).items():
        if (bad := _entry_problem(who, ent, players, seats, public_keys, sid, started, now)) is not None:
            out.append(("lapse", *bad))
            continue
        if ent["ending"] == TIMEOUT:
            status, detail = timeout_reading(ent, who, log, seats, players, due=due, held=held)
            if status != "ok":
                out.append(("lapse", status, detail))
                continue
        elif ent["round"] not in (lost_rounds or []):
            out.append(("lapse", "ok", f"lapse of {who}: a signed agreement to a void for round {ent['round']}, which "
                                       "bears on nothing here (the game's end names no such round)"))
            continue
        credited[who] = ent
        out.append(("lapse", "ok", f"lapse of {who}: signed by that seat ({ent['ending']}, step {ent['step']}"
                                   + (f", round {ent['round']})" if ent["round"] else ")")))
    found3, credited3, _ = read3(session, log, public_keys, seats, due=due, held=held, now=now)
    out += found3
    for seat, ent in credited3.items():
        credited.setdefault(seat, ent)
    return out, credited


def timed_out_seat(participants: list[str] | None, declared: Mapping[str, Any] | None) -> str:
    """The seat a two-seat game's timeout cost: the one that is not the winner ("" for any other game or result: with three
    or more seats a lapse is not read, the relay's word stays for the late seat)."""
    players = list(participants or [])
    if len(players) != 2 or not isinstance(declared, Mapping) or declared.get("termination") != "timeout":
        return ""
    winner = declared.get("winner")
    if declared.get("outcome_type") != "won" or winner not in players:
        return ""
    return next(p for p in players if p != winner)


def owns_timeout(participants: list[str] | None, declared: Mapping[str, Any] | None,
                 credited: Mapping[str, Any] | None) -> bool:
    """Whether the timed-out seat of this timeout signed its lapse (`read` credited it): the end on time then
    reads "ok". Three or more seats: every seat the rules name as awaited signed (`credited[QUORUM]`) and the declared winner is
    not one of them."""
    players = list(participants or [])
    if len(players) >= MIN_SEATS3:
        quorum = (credited or {}).get(QUORUM)
        if not (isinstance(quorum, Mapping) and isinstance(declared, Mapping) and declared.get("termination") == "timeout"
                and declared.get("outcome_type") == "won"):
            return False
        return declared.get("winner") in players and declared.get("winner") not in (quorum.get("seats") or [])
    seat = timed_out_seat(participants, declared)
    ent = (credited or {}).get(seat) if seat else None
    return bool(isinstance(ent, Mapping) and ent.get("ending") == TIMEOUT)


def void_agreed(participants: list[str] | None, credited: Mapping[str, Any] | None, lost_rounds: list[int]) -> bool:
    """Whether every seat signed the void of this game for a lost round the record states."""
    players = list(participants or [])
    return bool(players and lost_rounds) and all(
        isinstance((credited or {}).get(p), Mapping) and credited[p].get("ending") == VOID
        and credited[p].get("round") in lost_rounds for p in players)
