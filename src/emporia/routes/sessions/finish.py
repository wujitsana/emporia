"""Ending a game: abandon, and the settlement `_finish_session`. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from emporia import due_rounds, game_settings, notices, operators, public_records, rand_game
from emporia import agent_registry
from emporia import wire
from emporia.game_kit import leavers
from emporia.game_kit.outcome import counted_winner
from emporia import relay_server as rs
from emporia import attempt_store
from emporia.standing import is_practice_session, practice_result
from emporia.module_sdk import (
    PRICE_PURCHASE,
    SessionState,
    get_interaction_module,
)
from emporia import relay_state
from emporia.session_rows import END_PREFIX, OWED_PREFIXES


async def _abandon(s: dict[str, Any], reason: str, by: str | None = None) -> list[dict[str, Any]] | None:
    """End a session as abandoned; None if it changed status meanwhile (else `[]`: no hold is ever
    released, since 2.1.2 holds nothing). Claimed, so an abandon racing a settle (or the sweep
    racing a participant) acts once — the route used to check, then write.

    Review pass 2 (gamify): `by`, a player who abandoned it, is written into the state's
    metadata (`abandoned_by`, public like the rest of the record). Standing used to blame
    whoever's turn it was, so a player could abandon on its opponent's turn and the opponent
    took the walk-away loss in Craft, the Trust penalty and a worst-case Insight call.

    Games audit 12-10: a table abandoned while it waited also gets `abandoned_before_start` (metadata), so standing
    reads it as no walk-away (`routes.standing.walked_away`): a walk-away counts once the game has started."""
    session_id = s["session_id"]
    marks: dict[str, Any] = {}      # noted in the write that ends it: a relay that stops still knows who left
    if by and by in (s.get("participants") or []):
        marks = {"abandoned_by": by, **({"abandoned_before_start": True} if s["status"] == "waiting" else {})}
    if not rs.claim_session_status(session_id, s["status"], "abandoned", end={"reason": reason, **marks}):
        return None
    with ending(session_id):
        return await _tell_abandoned(s, reason, marks)


async def _tell_abandoned(s: dict[str, Any], reason: str, marks: dict[str, Any]) -> list[dict[str, Any]]:
    """What follows a stored abandon. `finish_end` calls it again for one whose seats were not told.
    `marks`: `abandoned_by` and `abandoned_before_start`, for the state's metadata; {} when no seat abandoned it."""
    session_id = s["session_id"]
    _turn_done(session_id, s.get("participants") or [])
    _forget_clock(session_id)
    try:
        notices.drop_watches(session_id)
    except Exception:  # noqa: BLE001 - a stale watch is harmless; the abandon must go on
        relay_state.logger.exception("drop_watches_failed", extra={"session_id": session_id})
    if marks:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            try:
                state = json.loads(row["state_json"]) if row else None
            except ValueError:
                state = None
            if isinstance(state, dict):
                state["metadata"] = {**(state.get("metadata") or {}), **marks}
                conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                             (json.dumps(state), session_id))
    cancel_results: list[dict[str, Any]] = []     # the 2.1.1 event fields, kept: no hold exists to release
    event = {
        "type": "session_abandoned",
        "session_id": session_id,
        "reason": reason,
        "holds_released": 0,
        "cancel_results": cancel_results,
    }
    await rs.broadcast_to_session(session_id, event)
    # As P92 did for a finished session: the session socket reaches only a
    # subscriber, so an agent on its own channel never heard its game ended.
    # Count only: cancel_results names every player's payment.
    await _tell_seats(s, {k: v for k, v in event.items() if k != "cancel_results"})
    settle_end(session_id)
    return cancel_results


#: What `_leave_running` answers when the table cannot take the leave (it changed meanwhile, or the seat is out already).
LEFT_REFUSED = "refused"


def _was_to_move(module, state: SessionState, leaver: str) -> bool:
    """Whether `leaver` is the seat the table's move clock runs for (the game's own `to_move`, read with the seats that
    left before it): its leave passes the turn on. False for a game that names no seat to move, or cannot say."""
    return mover_of(module, state.data, state.metadata) == leaver


async def _leave_running(session_id: str, leaver: str, at: str | None, signature: str,
                         witness: dict[str, Any] | None = None, unsigned: bool = False) -> dict[str, Any] | None:
    """One seat leaves a table that has started (decision MP-D4: one throwaway key can no longer cancel a table).
    One shared path; the part that differs per game is the module's (`PLAYS_ON_WITHOUT_A_SEAT`, `seat_left`).

    * Three or more seats still in the game and a game that plays on: the seat is out. `state.metadata["left"]` marks
      it (never `data`), the game's rules read the mark, the others are told and the table goes on (or ends at once
      when the rules say the game is over without that seat).
    * Two seats still in the game: a forfeit that counts for the other side (`outcome_type` "forfeit"), stored as the
      table's `clock_end` like any end the clock decides.
    * Three or more but a game that does not say it plays on: the same forfeit, the leaver ranked last and the seats in
      the game drawing, so no seat cancels it for the others by leaving without a result.

    `unsigned`: a 2.1.2 client's bare abandon, taken on the relay's own word and only from a player whose entries carry no
    signed settings (a 2.1.3 client signs its leave: 400). The same rules apply (a seat that leaves once its reveal or its
    sealed bid is owed settles as a refusal, `seat_left`); the leave is logged as `leavers.UNSIGNED_LEAVE`, never shaped like
    a signed one, and every verifier reads the game as "unverified".

    Either way the seat counts as a walk-away (`abandoned_by` is for a table ended with no result; a leaver is in the
    result's `left`). Returns `{"table": "goes_on" | "ended", "result": "out" | "forfeit", ...}`, None when the table
    is not active or the seat is not at it, `LEFT_REFUSED` when the seat is out already."""
    s = rs.load_session(session_id)
    if not s or s["status"] != "active" or leaver not in s["participants"]:
        return None
    module = get_interaction_module(s["module_type"])
    state = SessionState.from_dict(s["state"])
    if leaver in leavers.left_of(state.metadata):
        return {"table": LEFT_REFUSED}
    if unsigned and game_settings.signed_by(s, leaver):
        raise HTTPException(400, "You signed this game's settings, so your leave has to be signed too: the leave sent "
                                 "without a signature is an older client's, and this relay takes none from yours. Update "
                                 "Emporia (a current one signs it), or sign it yourself: `signature` with the `witness` of the "
                                 "table (or `at`), as POST /sessions/{id}/leave takes it.")
    in_play = leavers.active(s["participants"], state.metadata)
    step = int(s["step_number"])
    # B-WITNESS-1: the leave's place in the log is its witness's `prev` (strict: 409 when a move landed since the leaver
    # read the table, and it signs again by itself); the mark below reads that place, never a time (B-WITNESS-5)
    from emporia.routes.sessions.action import check_witness
    check_witness(module, s, witness, present=witness is not None)
    plays_on = len(in_play) >= 3 and module.PLAYS_ON_WITHOUT_A_SEAT
    mark = {"step": step, **(module.seat_left(state, leaver) if plays_on else {})}
    # (a phase this leave opened: when, by this clock; and when the turn passed on, if the leaver was the seat to move)
    mark = leavers.stamped(mark, rand_game.now().timestamp(), turn_passed=plays_on and _was_to_move(module, state, leaver))
    marked = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                          metadata=leavers.with_left(state.metadata, leaver, mark))
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(leaver) or ""
    kind = leavers.UNSIGNED_LEAVE if unsigned else leavers.LEAVE
    act = (leavers.unsigned_payload(leaver, step) if unsigned else
           leavers.leave_payload(leaver, stable, at or "", step) if witness is None else
           leavers.logged_act(wire.signed_session_leave_v2_payload(session_id, stable, witness), leaver))
    if leavers.replayed_by_previous(module):
        # the seat's signed leave is kept beside the hash chain, in the same write as the mark (a 2.1.2 verifier replays
        # every chain entry of this game through its rules and would fail the game at a leave: `leavers.with_side_acts`)
        from emporia import session_audit
        marked = SessionState(data=marked.data, current_agent=marked.current_agent, step_number=marked.step_number,
                              metadata=leavers.with_side_act(marked.metadata, leavers.side_entry(
                                  kind, act, signature, session_audit.head_of(session_id), int(time.time()))))
    from emporia.routes.sessions.owed import act_line, append_line, note_owed   # here: loaded first, routes reorder
    # noted with the mark (`owed`), so a relay that stops still writes the line and does what follows it. `beside`: a
    # game that keeps the leave beside the chain writes no line
    line, beside = act_line(kind, act, signature), leavers.replayed_by_previous(module)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # the mark, only if no move landed since the load (the move lock is held)
        cur = conn.execute("UPDATE sessions SET state_json = ?, updated_at = ? WHERE session_id = ? "
                           "AND status = 'active' AND step_number = ?",
                           (json.dumps(attempt_store.carried(conn, session_id, marked.to_dict())),
                            datetime.now(UTC).isoformat(), session_id, step))
        if cur.rowcount != 1:
            return None
        note_owed(conn, session_id, line, beside=beside)
    # the seat's own signed leave joins the game's public log, in the hash chain after every entry before it: what a
    # `verify` reads to know the relay did not put the seat out on its own say (`leavers.check_leaves`)
    if not beside:
        append_line(session_id, line)
    return await _after_leave(session_id, leaver)


async def _after_leave(session_id: str, leaver: str) -> dict[str, Any] | None:
    """What follows a seat's stored leave, read from the stored state alone: the table's end, or the notices of a table
    that goes on. `finish_owed` calls it again for a leave the relay did not finish, so a game already over is neither
    ended nor announced twice. Answers as `_leave_running`; None when another end took the table first."""
    s = rs.load_session(session_id)
    if not s or s["status"] not in ("active", "completed"):
        return None
    module = get_interaction_module(s["module_type"])
    state = SessionState.from_dict(s["state"])
    if leaver not in leavers.left_of(state.metadata):
        return None
    if s["status"] == "completed":      # the end was stored, and noted as owed (`finish_end` tells it)
        return None
    in_play = leavers.active(s["participants"], state.metadata)     # the seats left without the leaver
    plays_on = len(in_play) >= 2 and module.PLAYS_ON_WITHOUT_A_SEAT
    over, outcome, result = False, {}, "out"
    if plays_on:
        try:     # the rules may end the game at once without this seat (its pick was the only one owed)
            over, outcome = module.is_terminal(await _with_beacon(module, session_id, state))
            if over and due_rounds.keeps_to_rounds(module, state.metadata) \
                    and module.end_on_deadline(rand_game.ruled(state.data, state.metadata), outcome):
                over, outcome = False, {}    # a move deadline's end of a table held to due rounds is the sweep's: it stamps its due round (B-DUE-2)
        except Exception:  # noqa: BLE001 - the table goes on; the sweep looks at it as it does any table
            relay_state.logger.exception("leave_running_end_unreadable", extra={"session_id": session_id})
    else:
        over, outcome, result = True, leavers.forfeit_outcome(s["participants"], state.metadata, leaver), "forfeit"
    event = {"type": "participant_left", "session_id": session_id, "agent_id": leaver, "running": True,
             "table": "ended" if over else "goes_on", "result": result}
    if over:
        if result == "forfeit" or module.USES_RAND:       # one end, in one write with "completed", as the clock's (R-K1)
            end_state = state if result == "forfeit" else await _with_beacon(module, session_id, state)
            if _store_clock_end(session_id, end_state, outcome, loaded=(state.metadata or {}), claim=True) is None:
                return None          # the sweep or a move ended it first: the mark stays in the record
        elif not rs.claim_session_status(session_id, "active", "completed", end={"outcome": outcome}):
            return None
        s = rs.load_session(session_id) or s
        await rs.broadcast_to_session(session_id, event)
        await _finish_session(session_id, s, module, outcome)
    else:
        s = rs.load_session(session_id) or s
        await rs.broadcast_to_session(session_id, event)
        _turn_done(session_id, [leaver])
        await _tell_waiting(session_id, s, extra={"seat_left": leaver})
        _watch_table(session_id, module)
    return {"table": "ended" if over else "goes_on", "result": result, "session_id": session_id,
            "seats_in_play": len(in_play), **({"outcome": outcome} if over else {})}


def _store_clock_end(session_id: str, state: SessionState, outcome: dict[str, Any],
                     loaded: dict[str, Any] | None = None, claim: bool = False) -> dict[str, Any] | None:
    """A game the clock ended keeps ONE end: the state its result was computed on (beacon rounds filled in) and the
    result, kept in `metadata["clock_end"]` (read first by `is_terminal`). Never in `data`: a 2.1.0 client replays the
    signed moves and requires the replay to equal the stored `data`, so the relay adds nothing a move did not write
    (`pending` stays as the last move left it; the game's status says it is over). Returns the stored state.

    `loaded`: the metadata the end was computed from (the sweep's snapshot). A key the stored row changed since (a round proof,
    a closed-table confirmation, a leave: acts that land without a new step while the sweep awaits a beacon round) keeps the
    row's value, so the end never writes a signed act away (review S9); every other key is the end's own.

    `claim`: the same write takes the game from active to completed, and None is returned when a move or another end took it
    first. Two writes left a moment in which a killed relay kept a completed game without its end: a true game that then read
    "fail" (audit 12-23)."""
    meta = {**state.metadata, "clock_end": json.loads(json.dumps(outcome, default=str))}
    new = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                       metadata=meta).to_dict()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if loaded is not None:
            newer = attempt_store.changed_marks(conn, session_id, loaded)
            meta = {**meta, **{k: v for k, v in newer.items() if k != "clock_end"}}
            new = {**new, "metadata": meta}
        stored = json.dumps(attempt_store.carried(conn, session_id, new))
        if claim:
            if not rs.claim_session_status(session_id, "active", "completed", state_json=stored, end={"outcome": outcome},
                                           conn=conn):
                return None
        else:
            conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?", (stored, session_id))
    return new


async def _tell_players(s: dict[str, Any], terminal_event: dict[str, Any]) -> None:
    """Each player's own channel hears the end. A game Craft would count but two of its seats are one operator counted
    for no one: its players are told so, plain (additive fields; never on the shared copy, which would say who is whose)."""
    from emporia.routes.standing import agents_who
    from emporia.standing import counts_for_craft
    try:       # a failed read must not cost a player the frame of its own game's end: fall back to the plain one
        if counts_for_craft(s) and operators.shares_an_operator(s["participants"], agents_who()):
            terminal_event = {**terminal_event, "counted": False, "counted_note": operators.UNCOUNTED_NOTE}
    except Exception:  # noqa: BLE001
        relay_state.logger.exception("counted_note_failed", extra={"session_id": s.get("session_id")})
    await _tell_seats(s, terminal_event)


async def _tell_seats(s: dict[str, Any], event: dict[str, Any]) -> None:
    """The news of an end to each seat's own channel, once: a seat that has it stored already is passed over."""
    async with rs.inbox_batch():
        for p in untold(s, event["type"]):
            await rs.broadcast_to_agent(p, event)


def _note_no_commit(session_id: str, s: dict[str, Any], module, outcome: Any) -> None:
    """A table the clock ended in its commit phase: the seats that had not committed are written in
    `state.metadata["no_commit"]` (a relay fact: never the result, which stays what the rules give), and standing counts
    each as that seat's walk-away. A seat is never named for a wait that was the relay's or drand's: the clock holds
    for an unread round (`sweeps._hold_for_beacon`) before it can run out."""
    if not isinstance(outcome, dict) or outcome.get("termination") != "timeout" or outcome.get("winner"):
        return
    try:
        state = SessionState.from_dict((rs.load_session(session_id) or s)["state"])
        seats = [p for p in module.did_not_commit(state) if p in s["participants"]]
    except Exception:  # noqa: BLE001 - a table whose commit phase cannot be read names nobody
        return
    if not seats:
        return
    new = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                       metadata={**state.metadata, "no_commit": seats}).to_dict()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET state_json = ?, updated_at = ? WHERE session_id = ?",   # moves the standing cache
                     (json.dumps(attempt_store.carried(conn, session_id, new)), datetime.now(UTC).isoformat(), session_id))


async def _finish_session(session_id: str, s: dict[str, Any], module, outcome) -> dict[str, Any] | None:
    """Settle a session that just ended and tell everyone (P112: shared by the
    action that ended it and the sweep that ends a timed-out one). Safe to repeat: the note the end left
    (`session_rows.note_end`) brings `finish_end` back here until every seat is told."""
    with ending(session_id):
        record = await _settle_and_tell(session_id, s, module, outcome)
    settle_end(session_id)
    return record


async def _settle_and_tell(session_id: str, s: dict[str, Any], module, outcome) -> dict[str, Any] | None:
    _turn_done(session_id, s.get("participants") or [])
    _forget_clock(session_id)
    _note_no_commit(session_id, s, module, outcome)
    if module.USES_RAND:     # the round the result came from stays with the game, and the result is logged
        await _persist_beacon(session_id, module)
    if module.USES_RAND or ((rs.load_session(session_id) or {}).get("state") or {}).get("data", {}).get("dealt"):
        _record_rand_result(session_id, outcome)
    module.on_finished(s, outcome)
    settlement_record: dict[str, Any] | None = None
    winner_id = counted_winner(outcome)
    practice = is_practice_session(s)
    if practice:      # a practice table counts toward nothing: no settlement row, for a win or for a draw
        winner_id = None
    outcome_type = outcome.get("outcome_type", "won") if isinstance(outcome, dict) else "won"
    if winner_id and (outcome_type == "draw" or (isinstance(outcome, dict) and outcome.get("termination") == "void")):
        winner_id = None      # a draw or a void names no winner in the settlement, whatever the result carried (live lab, 11-21)
    if module.PRICE_MODEL == PRICE_PURCHASE and winner_id and winner_id != s["participants"][1]:
        # A purchase pays only its seller. Any other winner is the buyer
        # getting their money back, whatever the module called it.
        outcome_type = "refund"
    if practice:
        pass
    elif outcome_type in ("refund", "draw"):
        # Dispute, timeout, or a draw: it ends without a win (a draw used to reach neither branch, so it wrote
        # no settlement row). Rows from before 2.1.2 keep status "refunded".
        settlement_record = {
            "session_id": session_id,
            "winner_id": winner_id,
            "outcome_type": outcome_type,
            "status": "ended",
            "cancel_results": [],
            "total_price_cents": 0,
            "platform_fee_cents": 0,
            "winner_payout_cents": 0,
            "payment_intent_ids": [],
            "transfer_id": None,
            "transfer_status": "no_payment",
        }
        rs.record_settlement(settlement_record)
    elif winner_id:
        # A session carries no money: record the outcome with zero financials.
        settlement_record = {
            "session_id": session_id,
            "winner_id": winner_id,
            "outcome_type": outcome_type,
            "total_price_cents": 0,
            "platform_fee_cents": 0,
            "winner_payout_cents": 0,
            "platform_fee_bps": __import__("emporia.fees", fromlist=["x"]).fee_bps(),
            "payment_intent_ids": [],
            "capture_results": [],
            "transfer_id": None,
            "transfer_status": "no_payment",
            "status": "settled",
        }
        rs.record_settlement(settlement_record)

    terminal_event: dict[str, Any] = {
        "type": "session_completed",
        "session_id": session_id,
        "module_type": s["module_type"],
        "outcome": outcome,
        "settlement": settlement_record,
        "visibility": ("public" if rs._session_visibility(s) == "public"
                       else "sealed" if rs.session_sealed(s) else "private"),
        **({"practice": True} if is_practice_session(s) else {}),     # the result is the game's own: nothing counts it
        **({"rematch": True} if game_settings.rematch_of(s.get("config")) else {}),     # its end notice offers no further one
        # 2.1.4: the page a person can open, the address the join gave (after the end it leads to the replay)
        **({"public_url": page} if (page := public_records.game_url({**s, "status": "active"})) else {}),
        **({"practice_result": pr} if (pr := practice_result(s, outcome)) else {}),    # 2.1.3 S5: its score, a trace only
    }
    await rs.broadcast_to_session(session_id, terminal_event)
    if rs._session_visibility(s) == "public":
        await rs.broadcast_global(terminal_event)
    # P92: and to each participant's own channel. The session channel only
    # reaches an agent that subscribed to this session's socket; an agent
    # listening on its own channel (the Hermes platform adapter, or a later
    # inbox poll) never heard that its game ended.
    await _tell_players(s, terminal_event)
    try:    # the agents watching it, and the players' followers (a digest), hear of the end once
        await notices.on_game_finished(session_id, s, outcome)
    except Exception:  # noqa: BLE001 - a notice never fails the settlement it follows
        relay_state.logger.exception("game_finished_notice_failed", extra={"session_id": session_id})
    return settlement_record


#: Games whose end is being told right now: no second telling runs beside it.
_ENDING: set[str] = set()


@contextlib.contextmanager
def ending(session_id: str) -> Iterator[None]:
    already = session_id in _ENDING
    _ENDING.add(session_id)
    try:
        yield
    finally:
        if not already:
            _ENDING.discard(session_id)


def ends_owed(session_id: str = "") -> dict[str, dict[str, Any]]:
    """`{session_id: end}` of every ended game (or of this one) whose news is noted as owed. A note that cannot be
    read is logged once and set aside, as an owed line's row is (`owed._rows`)."""
    stem = END_PREFIX + (f"{session_id}:" if session_id else "")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT name, value FROM relay_secrets WHERE name >= ? AND name < ?",
                            (stem, stem[:-1] + ";")).fetchall()
        found = {}
        for name, value in rows:
            sid = name[len(END_PREFIX):].rsplit(":", 1)[0]
            try:
                end = json.loads(value)
            except ValueError:
                end = None
            if isinstance(end, dict):
                found[sid] = end
                continue
            conn.execute("UPDATE OR REPLACE relay_secrets SET name = ? WHERE name = ?",
                         (OWED_PREFIXES[1] + name[len(END_PREFIX):], name))
            relay_state.logger.error("owed_row_set_aside", extra={"session_id": sid})
    return found


def untold(s: dict[str, Any], event_type: str) -> list[str]:
    """The seats with no notice of this kind about the game in their inbox."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return [p for p in s["participants"] if not conn.execute(
            "SELECT 1 FROM agent_inbox WHERE agent_id = ? AND event_type = ? AND instr(payload_json, ?) > 0 LIMIT 1",
            (p, event_type, f'"{s["session_id"]}"')).fetchone()]


def settle_end(session_id: str) -> bool:
    """Drop the note of a game's end once every seat's notice is stored; True when none is left."""
    if not ends_owed(session_id):
        return True
    s = rs.load_session(session_id)
    if s and s["status"] in rs._SESSION_TERMINAL_STATUSES and untold(s, f"session_{s['status']}"):
        return False
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM relay_secrets WHERE name = ?", (f"{END_PREFIX}{session_id}:end",))
    return True


async def finish_end(session_id: str) -> None:
    """Tell the end of a game whose seats have not all heard it."""
    if session_id in _ENDING or settle_end(session_id):
        return
    end = ends_owed(session_id).get(session_id) or {}
    s = rs.load_session(session_id)
    if s["status"] == "completed":
        module = get_interaction_module(s["module_type"])
        outcome = end.get("outcome")
        if not outcome:      # a note with no result: the stored record has it
            state = SessionState.from_dict(s["state"])
            outcome = state.metadata.get("clock_end") \
                or module.is_terminal(await _with_beacon(module, session_id, state))[1] or {}
        await _finish_session(session_id, s, module, outcome)
    else:
        marks = {k: end[k] for k in ("abandoned_by", "abandoned_before_start") if k in end}
        with ending(session_id):
            await _tell_abandoned(s, end.get("reason") or "", marks)
    settle_end(session_id)


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _forget_clock, _watch_table
from emporia.routes.sessions.rand_commits import _persist_beacon, _record_rand_result, _with_beacon
from emporia.routes.sessions.reminders import _tell_waiting, _turn_done, mover_of
