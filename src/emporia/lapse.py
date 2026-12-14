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
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

KEY = "lapses"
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
    a round or step the signed data does not fix, or a step after one of the seat's own moves. A seat can then never turn a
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
    status, detail = timeout_reading(ent, who, log, seats, list(session.get("participants") or []), due=due, held=held)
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
    nothing then, since the miss is shown only by the relay's word for a hold."""
    from emporia import beacon_game
    players = list(session.get("participants") or [])
    sid = str(session.get("session_id") or "")
    meta = (session.get("state") or {}).get("metadata") if isinstance(session.get("state"), Mapping) else None
    out: list[tuple[str, str, str]] = []
    credited: dict[str, dict[str, Any]] = {}
    for who, ent in stored(meta).items():
        if why := shape_problem(ent):
            out.append(("lapse", "fail", f"the lapse kept for {who!r} is malformed ({why})"))
            continue
        if why := seat_problem(ent, who, players, seats):
            out.append(("lapse", "fail", why))
            continue
        key = (public_keys or {}).get(who)
        if not key:
            out.append(("lapse", "unchecked", f"lapse of {who}: no public key to check it with"))
            continue
        if why := signature_problem(sid, who, ent, key, started=beacon_game.creation_time(dict(session)), now=now):
            out.append(("lapse", "fail", why))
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
    """Whether the timed-out seat of this timeout signed its lapse (`read` credited it): the end on time then reads "ok"."""
    seat = timed_out_seat(participants, declared)
    ent = (credited or {}).get(seat) if seat else None
    return bool(isinstance(ent, Mapping) and ent.get("ending") == TIMEOUT)


def void_agreed(participants: list[str] | None, credited: Mapping[str, Any] | None, lost_rounds: list[int]) -> bool:
    """Whether every seat signed the void of this game for a lost round the record states."""
    players = list(participants or [])
    return bool(players and lost_rounds) and all(
        isinstance((credited or {}).get(p), Mapping) and credited[p].get("ending") == VOID
        and credited[p].get("round") in lost_rounds for p in players)
