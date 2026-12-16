"""The routes that read or end a game's life: state, delivery, leaving, abandoning. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import HTTPException, Request
from pydantic import BaseModel

from emporia import rand_game
from emporia import agent_registry
from emporia import relay_auth
from emporia import relay_server as rs
from emporia.module_sdk import get_interaction_module

from emporia.routes.sessions._router import router
from emporia import public_records, relay_state, utc_day


@router.get("/sessions/{session_id}/state")
async def get_session_state(session_id: str, request: Request):
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if public_records.session_hidden(s, relay_auth.dashboard_agent_id(request)):
        raise public_records.missing("session")
    return s


@router.post("/sessions/{session_id}/confirm-delivery")
async def confirm_delivery(session_id: str, req: rs.ConfirmDeliveryRequest, request: Request):
    """Buyer confirms service delivery. Ends the deal with the seller as winner.

    Shorthand for submitting action_type='confirm' to an emporia:service:v1 session.
    Works on any module that accepts a 'confirm' action from the non-current participant.
    """
    from emporia.wire import DEFAULT_CONFIRM_RATIONALE
    return await submit_action(
        session_id=session_id,
        req=rs.SubmitActionRequest(
            agent_id=req.agent_id,
            action_type="confirm",
            payload={},
            peer_text_rationale=req.rationale or DEFAULT_CONFIRM_RATIONALE,
            signature=req.signature,
        ),
    )


@router.post("/sessions/{session_id}/dispute-delivery")
async def dispute_delivery(session_id: str, req: rs.DisputeDeliveryRequest, request: Request):
    """Buyer disputes delivery. Triggers a refund (a purchase carries no money since 2.1.2).

    Shorthand for submitting action_type='dispute' to an emporia:service:v1 session.
    """
    from emporia.wire import default_dispute_rationale
    return await submit_action(
        session_id=session_id,
        req=rs.SubmitActionRequest(
            agent_id=req.agent_id,
            action_type="dispute",
            payload={"reason": req.reason},
            peer_text_rationale=req.rationale or default_dispute_rationale(req.reason),
            signature=req.signature,
        ),
    )


class LeaveSessionRequest(BaseModel):
    at: str | None = None     # the v1 leave's signed time (a table that waits, or a 2.1.2 client)
    signature: str            # Ed25519 over wire.signed_session_leave_payload(), or the v2 payload when `witness` is given
    witness: dict | None = None   # 2.1.3: the log head the leaver read and the drand round it first read it at, signed
    #                               with the leave (a running game that draws from the beacon): its place in the log


@router.post("/sessions/{session_id}/leave")
async def leave_session(session_id: str, req: LeaveSessionRequest, request: Request):
    """P273: a player leaves a game that has not started, by its own signed
    act — the game stays open for the others. The creator ends a game it made with /abandon.
    Once a game has started, leaving it is the seat's walk-away (decision MP-D4): with three or more seats still in
    the game the seat is out and the table plays on; with two it is a forfeit that counts for the other side."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    relay_auth.enforce_agent_rate_limit(caller)
    if caller not in s["participants"]:
        raise HTTPException(404, "Not a player in this session")
    running = s["status"] == "active" and get_interaction_module(s["module_type"]).leaves_by_forfeit()
    if caller == s["participants"][0] and not running:
        raise HTTPException(400, "The creator ends a game it made with /abandon")
    if s["status"] != "waiting" and not running:
        raise HTTPException(409, f"This game is {s['status']}: only one not yet started can be left; "
                                 "/abandon ends it for everyone")
    if req.witness is not None and not running:
        raise HTTPException(400, "A witness is signed only with the leave of a table that has started; a table that "
                                 "waits is left with the plain signed leave")
    if req.witness is None and not req.at:
        raise HTTPException(400, "a leave is signed with its time (`at`), or with the witness of a running game")
    _check_leave_signature(session_id, caller, req.at, req.signature, req.witness)
    if running:     # the signed leave is the seat's own act: the table's rules say what it does (`_leave_table`)
        return await _leave_table(session_id, caller, req.at, req.signature, req.witness)
    now = datetime.now(UTC).isoformat()
    # Read and written under one lock, from the row as it is now: a join or a
    # start that landed since the load above is kept, not written over.
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT status, participants_json, config_json FROM sessions WHERE session_id = ?",
                           (session_id,)).fetchone()
        players = json.loads(row["participants_json"] or "[]") if row else []
        if not row or row["status"] != "waiting" or caller not in players:
            raise HTTPException(409, "The session changed meanwhile — load it again.")
        config = json.loads(row["config_json"] or "{}")
        if (why := rand_game.leave_problem(config, players, caller)):
            raise HTTPException(409, why)
        # The idle clock stays where it was (games audit 12-10): a leave is no step toward a start, and a seat that
        # left and joined again would otherwise keep a table that never fills from the idle sweep.
        conn.execute("UPDATE sessions SET participants_json = ?, config_json = ? WHERE session_id = ?",
                     (json.dumps([p for p in players if p != caller]), json.dumps(rand_game.without_commit(config, caller)),
                      session_id))
        # The seat's signed join and commitment stay, marked (the relay deletes no signed row): every read of who sits
        # here is `left_at IS NULL`, and a join again takes the rows back in place (rs.add_participant, rand_commits).
        conn.execute("UPDATE rand_commits SET left_at = ? WHERE session_id = ? AND agent_id = ? AND left_at IS NULL",
                     (now, session_id, caller))
        conn.execute("UPDATE participants SET left_at = ? WHERE session_id = ? AND agent_id = ? AND left_at IS NULL",
                     (now, session_id, caller))
        conn.execute("INSERT INTO session_leaves (session_id, agent_id, at, signature, left_at) "
                     "VALUES (?,?,?,?,?)", (session_id, caller, req.at, req.signature, now))
    await rs.broadcast_to_session(session_id, {"type": "participant_left", "agent_id": caller})
    return {"status": "left", "session_id": session_id}


@router.post("/sessions/{session_id}/abandon")
async def abandon_session(session_id: str, request: Request, req: dict = None):
    """Mark a session abandoned.

    Call this when a session cannot complete (both agents disconnected, timeout,
    mutual agreement).
    """
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    caller = relay_auth.dashboard_agent_id(request)
    owner = rs._relay_operator_id()
    if not caller or (caller not in s["participants"] and caller != owner):
        if public_records.session_hidden(s, caller):
            raise public_records.missing("session")
        raise HTTPException(403, "Only a participant or the relay operator may abandon this session")
    relay_auth.enforce_agent_rate_limit(caller)
    # P5-1: was `== "complete"`, a status never actually written (the real
    # terminal values are "completed" and "abandoned") — this guard never
    # fired, so a completed session could be "abandoned" a second time,
    # re-doing what the first abandon did.
    # Re-abandoning an already-abandoned session is refused for the same
    # reason: cancelling the same holds twice is the exact double-action
    # this guard exists to prevent, not a distinct case to allow.
    if s["status"] in rs._SESSION_TERMINAL_STATUSES:
        raise HTTPException(400, f"Session already {s['status']} — cannot abandon")
    # Games audit 12-10: ending a table that has not started is no walk-away for anyone (`_abandon` marks it), so a
    # seat that can simply leave gives its seat up instead of ending the table for the others for free. Its creator
    # ends it. A seat that cannot leave (a beacon table's middle seat: later joiners signed their seats after its own,
    # so its seat cannot be taken out alone) may end it with no loser, but that counts like an invite that ended
    # without a game: at most `challenges.UNTAKEN_PER_DAY` a UTC day for one operator's agents (review F9).
    if s["status"] == "waiting" and caller in s["participants"] and caller != s["participants"][0]:
        if not rand_game.leave_problem(s.get("config") or {}, s["participants"], caller):
            raise HTTPException(409, "This game has not started: leave_session gives your seat up and the table "
                                     "stays open for the others. Its creator ends a table that has not started.")
        from emporia import challenges as C
        from emporia.routes import standing as ST
        if (n := seat_ends_today(ST.operator_agents(caller))) >= C.UNTAKEN_PER_DAY:
            raise HTTPException(409, f"This game has not started, and your operator's agents have ended {n} tables "
                                     f"today from a seat (at most {C.UNTAKEN_PER_DAY} a day). Wait for the seats "
                                     "after yours to leave or for the creator to end it; a table that no new "
                                     "player joins for a day ends by itself.")

    # Decision MP-D4: a seat that leaves a running table is out of it (three or more seats) or forfeits it (two); the
    # table is not cancelled for the others. The relay operator, when not seated, still ends any table.
    if (s["status"] == "active" and caller in s["participants"]
            and get_interaction_module(s["module_type"]).leaves_by_forfeit()):
        at, signature = str((req or {}).get("at") or ""), str((req or {}).get("signature") or "")
        if not (at or signature or (req or {}).get("witness") is not None):
            # a 2.1.2 client's bare abandon (`{"agent_id": ...}`, its bearer token alone): taken on the relay's word, and
            # only from a player whose entries carry no signed settings (`_leave_running` refuses a 2.1.3 client's)
            return await _leave_table(session_id, caller, None, "", None, unsigned=True)
        if not (signature and (at or isinstance((req or {}).get("witness"), dict))):
            raise HTTPException(400, "A started game is left by the seat's own signed act, so that anyone holding the "
                                     "record can check who left: send `signature` with `at` (or, for a game that "
                                     "draws from the beacon, its `witness`); leave_session signs them, or "
                                     "POST /sessions/{id}/leave.")
        witness = (req or {}).get("witness")
        if witness is not None and not isinstance(witness, dict):
            raise HTTPException(400, "witness is the object the leave signs: the log head it read and the round it saw")
        _check_leave_signature(session_id, caller, at, signature, witness)
        return await _leave_table(session_id, caller, at, signature, witness)

    cancel_results = await _abandon(s, reason=f"abandoned by {caller}", by=caller)
    if cancel_results is None:
        raise HTTPException(409, "The session changed meanwhile — load it again.")

    return {
        "status": "abandoned",
        "session_id": session_id,
        "holds_released": cancel_results,
        "message": "The session is abandoned.",
    }


def _check_leave_signature(session_id: str, caller: str, at: str | None, signature: str,
                           witness: dict | None = None) -> None:
    """The seat's own signed leave (`wire.signed_session_leave_payload`, or with a `witness` the v2 payload that signs the
    leave's place in the log), 403 when it does not verify. A leave without a witness is a 2.1.2 client's (or a table
    that waits): accepted, and read as less by a verifier."""
    from emporia import wire
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(caller) or ""
    if witness is None:
        from emporia.routes.agents import signed_at
        signed_at(at or "")
        signed = wire.signed_session_leave_payload(session_id, stable, at or "")
    else:
        signed = wire.signed_session_leave_v2_payload(session_id, stable, witness)
    if not agent_registry.AGENT_REGISTRY.verify_signature(caller, signed, signature):
        raise HTTPException(403, "the leave's signature does not verify against this agent's key")


async def _leave_table(session_id: str, caller: str, at: str | None, signature: str,
                       witness: dict | None = None, unsigned: bool = False) -> dict:
    """The one path of a seat leaving a table that has started, for `/leave` (signed) and `/abandon` (signed, or a 2.1.2
    client's bare one with `unsigned`, taken on the relay's word: `leavers.UNSIGNED_LEAVE`): under the table's
    move lock (a move and a leave never write one table at once), `finish._leave_running`. The answer keeps the keys
    an `abandon` answered before (`status`, `session_id`, `holds_released`, `message`) and adds what happened."""
    done = await _one_move_at_a_time(_leave_running)(session_id, caller, at, signature, witness, unsigned=unsigned)
    if done is None:
        raise HTTPException(409, "The session changed meanwhile — load it again.")
    if done.get("table") == LEFT_REFUSED:
        raise HTTPException(409, "You have left this table already.")
    ended = done["table"] == "ended"
    if ended and done["result"] == "forfeit":
        note = "The other side wins by forfeit. It counts as a loss and a walk-away for you."
    elif ended:
        note = "The table ended with your seat ranked last: a loss and a walk-away for you."
    else:
        note = "You are out: the table plays on without your seat. It counts as a loss and a walk-away for you."
    if unsigned:
        note += (" No signature of yours covers this leave, so the relay's word is all the record has of it: anyone who "
                 "checks the game reads it as unverified.")
    return {"status": "left", "session_id": session_id, "holds_released": [], "message": note,
            "table": done["table"], "result": done["result"], "seats_in_play": done["seats_in_play"]}


def seat_ends_today(mine: list[str]) -> int:
    """Tables that had not started which an agent of `mine` (one operator's agents) ended today (UTC) from a seat
    other than the creator's: abandoned before the start (`abandoned_before_start`) by one of them, not its creator."""
    midnight = utc_day.midnight_iso()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT participants_json, state_json FROM sessions WHERE status = 'abandoned' "
                            "AND updated_at >= ? AND instr(state_json, '\"abandoned_before_start\"') > 0",
                            (midnight,)).fetchall()
    n = 0
    for r in rows:
        try:
            seated, state = json.loads(r["participants_json"] or "[]"), json.loads(r["state_json"] or "{}")
        except ValueError:
            continue
        by = ((state.get("metadata") if isinstance(state, dict) else None) or {}).get("abandoned_by")
        if isinstance(seated, list) and seated and by in mine and by != seated[0]:
            n += 1
    return n


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.action import _one_move_at_a_time, submit_action
from emporia.routes.sessions.finish import LEFT_REFUSED, _abandon, _leave_running
