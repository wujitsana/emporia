"""Due rounds wired into the games: the schedules of `clock_rounds` read from a table's state and its signed log (B-DUE-1,
B-DUE-2).

`clock_rounds` holds the arithmetic (integers in, integers out). This module is the one place that reads a game's data and
log to say WHICH act is awaited and WHICH round it is due before, for a table held to rounds, and what a record of such a
table must show:

* `due_round`: the round the act a table waits on now is due before (the relay's clock, a client's stop, the end's expected
  round), from the table's round, the move limit and the moves so far. `kind` is the game's schedule (`CHAINED`, `PHASE`,
  `BANK`), which a game module declares (`BeaconGame.CLOCK_ROUNDS`).
* `act_dues`: the same for every act of a signed log (what an act's own witness is read against).
* `marked_session`, `end_due`, `problem`, `late_problem`: the verifier's side. A table is held to its due rounds exactly when
  every seat's signed claim carries the guard `clock-rounds` (`game_settings.GUARD_CLOCK_ROUNDS`); a record that is not marked
  is read as it always was. `beacon_game.check_record` calls them, so `verify`, the export check and
  `scripts/verify_beacon.py` read one verdict.

A drand round is compared with a clock only in `round_gate` (B-CLOCK-1): nothing here does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from emporia import clock_rounds

CHAINED, PHASE, BANK = "chained", "phase", "bank"
KINDS = (CHAINED, PHASE, BANK)
#: `state.metadata` key the relay states at a table's start when every seat signed the guard (`game_settings.finding` holds
#: the stored value to the signed claims, as it does for `withhold_v2`).
KEY = "clock_rounds"
#: What a clock end of a marked table stores beside its result (B-DUE-2): the due round and that round's drand signature.
END_ROUND, END_SIGNATURE = "due_round", "due_signature"


def marked_state(metadata: Mapping[str, Any] | None) -> bool:
    """Whether the relay states that this table is held to due rounds."""
    return (metadata or {}).get(KEY) is True


def table_round(data: Mapping[str, Any]) -> int | None:
    """The round every deadline counts from: the table's (the latest commitment's round), which dealt games name at creation."""
    rnd = (data.get("rand") or {}).get("round")
    return rnd if clock_rounds.is_round(rnd) else None


def _limit(data: Mapping[str, Any]) -> Any:
    return data.get("move_time_limit_s")


def due_round(kind: str, data: Mapping[str, Any], *, index: int = 0, phase: int = 1) -> int | None:
    """The round the act the table waits on is due before, or None (no table round yet, no limit, a kind it does not know).
    `index`: how many acts the signed log holds (`BANK`); `phase`: the phase awaited (`PHASE`)."""
    table = table_round(data)
    limit = _limit(data)
    if table is None or limit is None or kind not in KINDS:
        return None
    try:
        if kind == CHAINED:
            moves = data.get("moves") or []
            named = moves[-1].get("round") if moves and isinstance(moves[-1], Mapping) else None
            return clock_rounds.chained_due(named if clock_rounds.is_round(named) else table, limit)
        if kind == PHASE:
            return clock_rounds.phase_due(table, phase, limit)
        return clock_rounds.bank_due(table, index, limit)
    except (ValueError, TypeError):
        return None


def act_dues(kind: str, data: Mapping[str, Any], acts: list[Mapping[str, Any]], phase_of: Callable[[Mapping[str, Any]], int],
             ) -> list[int | None]:
    """For each act of `acts` (the log's deadline-bound acts, in order), the round it was due before."""
    table, limit = table_round(data), _limit(data)
    if table is None or limit is None:
        return [None] * len(acts)
    out: list[int | None] = []
    prev = table
    for i, act in enumerate(acts):
        try:
            if kind == CHAINED:
                out.append(clock_rounds.chained_due(prev, limit))
                named = (act.get("payload") or {}).get("round") if isinstance(act.get("payload"), Mapping) else None
                prev = named if clock_rounds.is_round(named) else prev
            elif kind == PHASE:
                out.append(clock_rounds.phase_due(table, phase_of(act), limit))
            else:
                out.append(clock_rounds.bank_due(table, i, limit))
        except (ValueError, TypeError):
            out.append(None)
    return out


# ── a record: is it a marked table, and does its end and its acts hold to the rounds ───────────────────────────────

def marked_session(module: Any, session: Mapping[str, Any]) -> bool:
    """Whether the record is of a table held to due rounds: its game has a schedule and EVERY seat's signed claim carries
    `clock-rounds`. Read from the signed claims (the relay's stored flag is checked against them by
    `game_settings.finding`), so a relay cannot mark or unmark a table."""
    from emporia import game_settings
    if not getattr(module, "CLOCK_ROUNDS", ""):
        return False
    players = list(session.get("participants") or [])
    joins = (session.get("creation") or {}).get("joins") or {}
    return game_settings.marked({p: (joins.get(p) or {}).get("settings") for p in players}, players,
                                game_settings.GUARD_CLOCK_ROUNDS)


def declared_end(session: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The clock end of the move limit (`termination` "timeout") the record states in `state.metadata.clock_end`, or None."""
    meta = (session.get("state") or {}).get("metadata") or {}
    end = meta.get("clock_end")
    return end if isinstance(end, Mapping) and end.get("termination") == "timeout" else None


def end_due(module: Any, session: Mapping[str, Any]) -> int:
    """The round the signed data fixes for the end on time of a marked record (0: not marked, or no act is awaited): what a
    lapse of that table names (`lapse.read(due=)`) and what `problem` compares the stored round with."""
    if not marked_session(module, session):
        return 0
    data = (session.get("state") or {}).get("data") or {}
    try:
        return int(module.due_round(data) or 0)
    except (KeyError, TypeError, ValueError, AttributeError):
        return 0


def record_end_due(session: Mapping[str, Any]) -> int:
    """`end_due` for a record, finding its game's module by the record's `module_type` (0 for a game this install does not
    run): what `verify`, the export check and the lapse's client read, one reading."""
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(str(session.get("module_type") or ""))
    return end_due(cls(), session) if cls is not None else 0


def _acts(module: Any, log: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The log's entries that carry a deadline: the game's own acts (`DEADLINE_ACTIONS`), in log order. A secret's reveal,
    a leave, a round proof and a confirmation are not."""
    from emporia.game_kit import leavers
    want = tuple(getattr(module, "DEADLINE_ACTIONS", ()))
    return [e for e in log if isinstance(e, Mapping) and not e.get("genesis") and not leavers.not_a_move(e)
            and e.get("action") in want and module.deadline_bound(e)]


def awaited_in_log(session: Mapping[str, Any], log: list[Mapping[str, Any]]) -> bool:
    """Whether the signed log holds a move at or after the step the stored state ends at: the act the table says it waited
    on in vain (a leave, a round proof and a confirmation are not moves)."""
    from emporia.game_kit import leavers
    end = (session.get("state") or {}).get("step_number")
    if not isinstance(end, int) or isinstance(end, bool):
        return False
    return any(isinstance(e, Mapping) and not e.get("genesis") and not leavers.not_a_move(e)
               and isinstance(e.get("step_number"), int) and not isinstance(e.get("step_number"), bool)
               and e["step_number"] >= end for e in log)


def problem(module: Any, session: Mapping[str, Any], log: list[Mapping[str, Any]] | None) -> tuple[str, str] | None:
    """`(status, why)` for the end on time of a marked record (B-DUE-2), or None when there is nothing to say (not a marked
    table, or no end on time). FAIL: the end names another round than the signed data fixes, stores no drand signature of it
    (`clock_rounds.end_problem`), or the act it waited for is in the signed log. "unchecked": the check could not run (no
    `py_ecc` to check the signature, or no log to look for the act in). A later end than the due round is never a finding."""
    if not marked_session(module, session) or (declared := declared_end(session)) is None:
        return None
    from emporia import beacon, beacon_game
    expected = end_due(module, session) or None
    got = declared.get(END_ROUND)
    if not beacon.bls_available():
        return beacon_game.UNCHECKED, ("the end on time of this table is held to a drand round, and its signature cannot be "
                                       "checked here: " + beacon.BLS_MISSING)
    sig_ok = clock_rounds.is_round(got) and beacon_game.drand_signed(got, declared.get(END_SIGNATURE))
    why = clock_rounds.end_problem(got, expected, due_signature_ok=sig_ok,
                                   awaited_act_in_log=log is not None and awaited_in_log(session, log))
    if why:
        return beacon_game.FAIL, why
    if log is None:
        return beacon_game.UNCHECKED, ("the end on time names its due round and carries that round's signature, but no signed "
                                       "log was given, so it was not checked that the act it waited for is missing")
    return None


def late_problem(module: Any, session: Mapping[str, Any], log: list[Mapping[str, Any]]) -> str:
    """Why an act of a marked record was made after its due round by its own signed witness (B-DUE-2,
    `clock_rounds.act_late_problem`: the witness's `seen` reached the round the act was due before), or "". An act with no
    witness reads as it always did."""
    if not marked_session(module, session):
        return ""
    data = (session.get("state") or {}).get("data") or {}
    acts = _acts(module, log)
    for act, due in zip(acts, module.act_dues(data, acts), strict=True):
        witness = (act.get("payload") or {}).get("witness") if isinstance(act.get("payload"), Mapping) else None
        seen = witness.get("seen") if isinstance(witness, Mapping) else None
        if why := clock_rounds.act_late_problem(due, seen, f"{act.get('sender') or 'a seat'}'s {act.get('action')}"):
            return why
    return ""
