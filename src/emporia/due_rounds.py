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

from emporia import clock_rounds, rand_game, round_gate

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


def keeps_to_rounds(module: Any, metadata: Mapping[str, Any] | None) -> bool:
    """Whether the relay holds this table to due rounds: the game has a schedule (any module may be asked: most have none) and
    the table's metadata states it."""
    return bool(getattr(module, "CLOCK_ROUNDS", "")) and marked_state(metadata)


def table_round(data: Mapping[str, Any]) -> int | None:
    """The round every deadline counts from: the table's (the latest commitment's round), which dealt games name at creation."""
    rnd = (data.get("rand") or {}).get("round")
    return rnd if clock_rounds.is_round(rnd) else None


def _limit(data: Mapping[str, Any]) -> Any:
    return data.get("move_time_limit_s")


def counted_from(data: Mapping[str, Any], rnd: int) -> int:
    """The round a deadline counts from, when it is `rnd` (the table's round, or the round a move named): `rnd`, or the first
    round after the relay's last look at it when it held `rnd` unread (`metadata.beacon_wait`, read through the `data` copy
    `rand_game.ruled` makes), so a seat is never timed out for the relay's or drand's wait (B-HOLD-1, B-DUE-1). The ONE place
    a hold moves a due round: the relay, a client's stop and a verifier all read it here. The mark is the relay's word
    (B-HOLD-2): it only ever moves a deadline later, and only within `rand_game.BEACON_GIVE_UP_S`."""
    try:
        mark = rand_game.wait_mark(dict(data), rnd)
    except (TypeError, ValueError):
        return rnd
    return round_gate.held_from(rnd, mark, rand_game.BEACON_GIVE_UP_S)


def due_round(kind: str, data: Mapping[str, Any], *, index: int = 0, phase: int = 1) -> int | None:
    """The round the act the table waits on is due before, or None (no table round yet, no limit, a kind it does not know).
    `index`: how many acts the signed log holds (`BANK`); `phase`: the phase awaited (`PHASE`). `data` carrying the table's
    wait marks (`rand_game.ruled`) shifts it past a hold (`counted_from`); without them it is the plain schedule."""
    table = table_round(data)
    limit = _limit(data)
    if table is None or limit is None or kind not in KINDS:
        return None
    try:
        if kind == CHAINED:
            moves = data.get("moves") or []
            named = moves[-1].get("round") if moves and isinstance(moves[-1], Mapping) else None
            return clock_rounds.chained_due(counted_from(data, named if clock_rounds.is_round(named) else table), limit)
        if kind == PHASE:
            return clock_rounds.phase_due(counted_from(data, table), phase, limit)
        return clock_rounds.bank_due(counted_from(data, table), index, limit)
    except (ValueError, TypeError):
        return None


def counted_round(kind: str, data: Mapping[str, Any]) -> int | None:
    """The round the due round of the act the table waits on counts from (before any hold): the table's round, or for a
    chained game the round the last move named. The round a wait mark must be keyed by to move that due round."""
    table = table_round(data)
    if table is None or kind not in KINDS:
        return None
    if kind == CHAINED:
        moves = data.get("moves") or []
        named = moves[-1].get("round") if moves and isinstance(moves[-1], Mapping) else None
        return named if clock_rounds.is_round(named) else table
    return table


def restart_hold(module: Any, data: Mapping[str, Any], metadata: Mapping[str, Any] | None, started_at: float, grace_s: float,
                 ) -> tuple[int, float] | None:
    """`(round, mark)` for the wait mark that treats the relay's own downtime as a hold on a marked table found running at a
    start (B-HOLD-1), or None when nothing changes. `started_at`: when this relay process started, the release of the
    downtime. The table's due round (read with the marks it already has) falls no later than `grace_s` after the start (so the
    relay was down across it, or it falls in the grace): the deadline then counts from the first round after the start
    (`counted_from`, the same mark a hold on an unread round leaves), so the seat is not timed out for a move it could not
    deliver. Never a table that is not marked or has no due round; never a mark that would move the due round earlier (it
    must be later than the mark the table already has). `data`: the stored state data."""
    if not keeps_to_rounds(module, metadata):
        return None
    ruled = rand_game.ruled(dict(data), dict(metadata or {}))
    base = counted_round(module.CLOCK_ROUNDS, ruled)
    due = module.due_round(ruled)
    if base is None or due is None or isinstance(started_at, bool) or started_at != started_at:
        return None
    if not round_gate.published(int(due), started_at + max(float(grace_s), 0.0)):    # due falls after the grace
        return None
    had = rand_game.wait_mark(ruled, base)
    if round_gate.held_from(base, started_at, rand_game.BEACON_GIVE_UP_S) <= round_gate.held_from(
            base, had, rand_game.BEACON_GIVE_UP_S):
        return None          # the mark would not move the due round later (or the downtime is past the give-up)
    return base, max(float(started_at), had)


def act_dues(kind: str, data: Mapping[str, Any], acts: list[Mapping[str, Any]], phase_of: Callable[[Mapping[str, Any]], int],
             ) -> list[int | None]:
    """For each act of `acts` (the log's deadline-bound acts, in order), the round it was due before (shifted past a hold as
    `due_round` is)."""
    table, limit = table_round(data), _limit(data)
    if table is None or limit is None:
        return [None] * len(acts)
    out: list[int | None] = []
    prev = table
    for i, act in enumerate(acts):
        try:
            if kind == CHAINED:
                out.append(clock_rounds.chained_due(counted_from(data, prev), limit))
                named = (act.get("payload") or {}).get("round") if isinstance(act.get("payload"), Mapping) else None
                prev = named if clock_rounds.is_round(named) else prev
            elif kind == PHASE:
                out.append(clock_rounds.phase_due(counted_from(data, table), phase_of(act), limit))
            else:
                out.append(clock_rounds.bank_due(counted_from(data, table), i, limit))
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


#: What a move deadline can end a table with: a timeout, or a forfeit/unrevealed result a late play leaves for the reveals to settle
#: (Spillway v2 after a timed-out drop, the auction's bid-reveal phase).
DEADLINE_TERMS = ("timeout", "forfeit", "unrevealed")


def deadline_term(outcome: Any) -> bool:
    """Whether a result is of a kind a move deadline can cause: a termination in `DEADLINE_TERMS`, not a forfeit a seat's own
    signed leave caused (`forfeited_by`, held to the leave by `leavers.check_leaves`). Decided from the result's data, never
    from a label the relay chooses to leave off."""
    return isinstance(outcome, Mapping) and outcome.get("termination") in DEADLINE_TERMS and "forfeited_by" not in outcome


def stored_end(session: Mapping[str, Any]) -> Mapping[str, Any]:
    """The clock end the record states in `state.metadata.clock_end` (where the due round and its signature are kept), or {}."""
    end = ((session.get("state") or {}).get("metadata") or {}).get("clock_end")
    return end if isinstance(end, Mapping) else {}


def ruled_data(session: Mapping[str, Any]) -> dict[str, Any]:
    """The record's state data as its game's deadlines read it: with the table's wait marks (`rand_game.ruled`)."""
    state = session.get("state") or {}
    return rand_game.ruled(state.get("data") or {}, state.get("metadata"))


def _due_of(module: Any, data: Mapping[str, Any]) -> int:
    try:
        return int(module.due_round(dict(data)) or 0)
    except (KeyError, TypeError, ValueError, AttributeError):
        return 0


def end_due(module: Any, session: Mapping[str, Any]) -> int:
    """The round the signed data fixes for the end on time of a marked record, counted from a hold's release when the record
    carries a wait mark (0: not marked, or no act is awaited): what a lapse of that table names (`lapse.read(due=)`) and what
    `problem` compares the stored round with."""
    return _due_of(module, ruled_data(session)) if marked_session(module, session) else 0


def held_end(module: Any, session: Mapping[str, Any]) -> bool:
    """Whether a wait mark moves the due round of the act the table waits on: the end on time is then on time only by the
    relay's word for a hold (B-HOLD-2), and a seat's lapse of it is neither signed nor credited."""
    if not marked_session(module, session):
        return False
    ruled = ruled_data(session)
    return _due_of(module, ruled) != _due_of(module, rand_game.without_waits(ruled))


def _module_of(session: Mapping[str, Any]) -> Any:
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(str(session.get("module_type") or ""))
    return cls() if cls is not None else None


def record_end_due(session: Mapping[str, Any]) -> int:
    """`end_due` for a record, finding its game's module by the record's `module_type` (0 for a game this install does not
    run): what `verify`, the export check and the lapse's client read, one reading."""
    module = _module_of(session)
    return end_due(module, session) if module is not None else 0


def record_held(session: Mapping[str, Any]) -> bool:
    """`held_end` for a record, finding its game's module by the record's `module_type`."""
    module = _module_of(session)
    return held_end(module, session) if module is not None else False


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


def problem(module: Any, session: Mapping[str, Any], log: list[Mapping[str, Any]] | None,
            published: Mapping[str, Any] | None = None) -> tuple[str, str] | None:
    """`(status, why)` for the end on a move deadline of a marked record (B-DUE-2), or None when there is nothing to say (not a
    marked table, or no such end). Which ends: decided from the signed data, not from a label: the play is not over in the
    signed data (`module.due_round`) and a result the record states (its clock end, its outcome, the published result) is of a
    kind a deadline causes and no leave explains (`BeaconGame.end_on_deadline`). FAIL: the clock end names another round than
    the signed data fixes, stores no drand signature of it (`clock_rounds.end_problem`), or the act it waited for is in the
    signed log: a relay that ends such a table before the round, under any label or none, fails here. "unchecked": the check
    could not run (no `py_ecc`, or no log), or the end is on time only by a hold the relay states (B-HOLD-2). A later end than
    the due round is never a finding."""
    if not marked_session(module, session):
        return None
    data = ruled_data(session)
    ends = [x for x in (published, session.get("outcome"), stored_end(session)) if isinstance(x, Mapping)]
    if not any(module.end_on_deadline(data, e) for e in ends):
        return None
    from emporia import beacon, beacon_game
    declared = stored_end(session)
    expected = _due_of(module, data) or None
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
    if held_end(module, session):
        return beacon_game.UNCHECKED, ("the end on time is on time only by a hold the relay states (it could not read a round "
                                       "and started the clock again): the due round counts from the end of that wait, which is "
                                       "the relay's word")
    return None


def _seen_of(act: Mapping[str, Any]) -> Any:
    witness = (act.get("payload") or {}).get("witness") if isinstance(act.get("payload"), Mapping) else None
    return witness.get("seen") if isinstance(witness, Mapping) else None


def late_problem(module: Any, session: Mapping[str, Any], log: list[Mapping[str, Any]]) -> str:
    """Why an act of a marked record was made after its due round by its own signed witness (B-DUE-2,
    `clock_rounds.act_late_problem`: the witness's `seen` reached the round the act was due before, counted from a hold's
    release), or "". An act with no witness reads as it always did."""
    if not marked_session(module, session):
        return ""
    acts = _acts(module, log)
    for act, due in zip(acts, module.act_dues(ruled_data(session), acts), strict=True):
        if why := clock_rounds.act_late_problem(due, _seen_of(act), f"{act.get('sender') or 'a seat'}'s {act.get('action')}"):
            return why
    return ""


def held_problem(module: Any, session: Mapping[str, Any], log: list[Mapping[str, Any]]) -> str:
    """Why an act of a marked record reads "unverified" and not "ok": it was in time only because a wait mark (the relay's word,
    B-HOLD-2) moved its due round, or "". Without the mark its own witness would show it late."""
    if not marked_session(module, session):
        return ""
    ruled = ruled_data(session)
    plain = rand_game.without_waits(ruled)
    if plain is ruled:
        return ""
    acts = _acts(module, log)
    for act, due, base in zip(acts, module.act_dues(ruled, acts), module.act_dues(plain, acts), strict=True):
        if due != base and clock_rounds.act_late_problem(base, _seen_of(act)):
            return (f"{act.get('sender') or 'a seat'}'s {act.get('action')} is in time only by a hold the relay states: "
                    "the due round counts from the end of a wait the relay could not read a round, which is its word")
    return ""
