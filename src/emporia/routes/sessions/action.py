"""Taking a move: `submit_action` and the receipt it returns. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import asyncio
import functools
from emporia.canonical import canonical_strict
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from emporia import compat, rand_confirm
from emporia import agent_registry
from emporia import public_records, relay_auth
from emporia import relay_server as rs
from emporia import attempt_store
from emporia import model_commit as model_commit_rules
from emporia import move_attempt
from emporia import turn_witness
from emporia import wire as _wire
from emporia.game_kit import leavers
from emporia.routes.session_notify import turn_notice
from emporia.module_sdk import (
    SessionAction,
    SessionState,
    get_interaction_module,
)
from emporia.session_audit import (
    head_of,
    log_private_event,
    log_public_receipt,
)

from emporia.routes.sessions._router import router
from emporia import relay_state


_MOVE_LOCKS: dict[str, asyncio.Lock] = {}


def _one_move_at_a_time(fn):
    """One move per session at a time, from load to save (the relay is one process per database).

    A simultaneous-move game (bargain, liars_dice, cv_auction, tesseract) can suspend between load and save
    while a beacon round is fetched; two moves for the same step then both passed and the second save wiped
    the first. The second now waits, loads the new step and fails the step-bound signature as a late mover does.

    The notices a move sends to agents are stored in one transaction when it is done (`inbox_batch`), and every frame
    goes out through its socket's own queue (`ws_hub`): no socket, however slow, holds the lock.
    """
    @functools.wraps(fn)
    async def run(session_id: str, *args, **kwargs):
        lock = _MOVE_LOCKS.setdefault(session_id, asyncio.Lock())
        try:
            async with lock:
                await finish_owed(session_id)      # an earlier move's log line comes before anything this act logs
                async with rs.inbox_batch():
                    done = await fn(session_id, *args, **kwargs)
                paid_up(session_id)                # its line is logged and its notices are stored
                return done
        finally:
            if not lock.locked() and not getattr(lock, "_waiters", None):
                _MOVE_LOCKS.pop(session_id, None)
    return run


def _step_still(session_id: str, step: int) -> bool:
    """The backstop under the lock: the stored step is still the one this move was checked against, and the game is still active."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT step_number, status FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return bool(row) and row[0] == step and row[1] == "active"


def _require_step_still(session_id: str, step: int) -> None:
    if _step_still(session_id, step):
        return
    now = rs.load_session(session_id)
    if now and now["status"] != "active":   # the sweep ended it: answer as the check at the top of `submit_action`
        raise HTTPException(400, f"Session not active: {now['status']}")
    raise HTTPException(409, "Another move landed first; read the new state and move again.")


def _mover(agent_id: str) -> str:
    """Whose attempt record a move is: the mover's stable id (a renamed agent keeps its record)."""
    return agent_registry.AGENT_REGISTRY.get_stable_id(agent_id) or agent_id


def _replayed(session_id: str, s: dict[str, Any], req: rs.SubmitActionRequest) -> dict[str, Any] | None:
    """The first answer to this agent's latest move here, when it was made under this attempt key, marked `replay`;
    None for any other key (a new one, or one older than the agent's latest move), which is a move like any other.
    Nothing is written, applied or told. The caller proves the agent's key as for any move: the signature is good
    for the step the move was made at (the same request sent again) or for the step the game is at now (the move
    signed again). The same key with another move is refused."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        made = attempt_store.stored(conn, session_id).get(_mover(req.agent_id))
    if not made or made.get("key") != req.attempt_key:
        return None
    if not req.signature:
        rs.SAFETY_STATS["unsigned_actions_rejected"] += 1
        raise HTTPException(401, "Signature required for session actions")
    from emporia.wire import signed_action_payload
    mover = agent_registry.AGENT_REGISTRY.get_stable_id(req.agent_id) or ""
    reply = made.get("reply") or {}
    steps = [s["step_number"]]
    if isinstance(made.get("step"), int) and made["step"] not in steps:
        steps.append(made["step"])
    if not any(agent_registry.AGENT_REGISTRY.verify_signature(req.agent_id, signed_action_payload(
            mover, req.action_type, req.payload, req.peer_text_rationale, session_id, step,
            say=req.say, model_commit=req.model_commit, say_tags=req.say_tags), req.signature) for step in steps):
        rs.SAFETY_STATS["unsigned_actions_rejected"] += 1
        relay_state.logger.warning("unsigned_action_rejected", extra={"reason": "invalid_signature"})
        raise HTTPException(403, "Invalid signature")
    relay_auth.enforce_agent_rate_limit(req.agent_id)
    if req.action_type != made.get("action_type") or attempt_store.digest(req.payload) != made.get("payload_digest"):
        raise HTTPException(409, move_attempt.MISMATCH)
    # The game's result is in the session's record; a replay names the move's own answer only.
    return {
        "success": True,
        "session_id": session_id,
        "step_number": reply.get("step_number"),
        "is_terminal": bool(reply.get("is_terminal")),
        "outcome": reply.get("outcome"),
        "settlement": None,
        "artifacts": _artifacts_of(session_id, req),
        "receipt": reply.get("receipt"),
        **{k: reply[k] for k in ("say_dropped", "say_note") if k in reply},
        "replay": True,
    }


def _artifacts_of(session_id: str, req: rs.SubmitActionRequest) -> Any:
    """What the agent's latest move of this kind produced, from its own row (kept out of the attempt record, which
    stays small). None when the row is not this move's."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute(
            "SELECT payload_json, result_json FROM actions WHERE session_id = ? AND agent_id = ? AND action_type = ? "
            "ORDER BY created_at DESC LIMIT 1", (session_id, req.agent_id, req.action_type)).fetchone()
    if not row or not row["result_json"] or json.loads(row["payload_json"]) != req.payload:
        return None
    return json.loads(row["result_json"]).get("artifacts")


def check_witness(module: Any, session: dict[str, Any], witness: Any, *, present: bool = True) -> None:
    """THE relay check of a witness (B-WITNESS-1): every route that takes a signed act of a game that draws calls it,
    under the table's move lock (the move, a seat's secret reveal, a leave, a closed-table confirmation, a round proof),
    so what it reads of the log's head is the head the act is logged after. Only a game that declares what it draws
    takes a witness (400 otherwise). `prev` must be the head now (the table's start for a log with no act yet): 409
    `table_changed` when the log moved since the signer read it (its client reads again and signs again by itself);
    `seen` no round beyond the newest this relay can read, with a round or two of slack. An act with no witness (a 2.1.2
    client's) is taken, except in a game that takes none from an older client (`WITNESS_REQUIRED`), and, once no supported
    client lacks one (`compat.witness_required`, B-WITNESS-9), in every game that draws. `present` False: the act carries
    none."""
    drawing = turn_witness.wants(module)
    if not present:
        if drawing and getattr(module, "WITNESS_REQUIRED", False):
            raise HTTPException(400, compat.NO_WITNESS)
        if why := compat.witness_refusal(drawing, False):       # B-WITNESS-9: once no supported client lacks one
            raise HTTPException(400, why)
        return
    if not drawing:
        raise HTTPException(400, "this game takes no witness: it draws nothing from the beacon")
    prev = turn_witness.prev_for(head_of(session["session_id"]), session)
    kind, why = turn_witness.relay_problem(witness, prev)
    if kind == "changed":
        raise HTTPException(409, {"code": _wire.ERR_TABLE_CHANGED, "message": why})
    if kind:
        raise HTTPException(400, why)


#: How many steps back a hidden game's seat proof reaches. In a simultaneous game the second of two players acting
#: together signs a step that has just passed; its move must still get 403 "Invalid signature", which every client
#: (2.1.2's included) answers by signing the new step, not a "not found" that ends its turn.
SEAT_PROOF_STEPS = 4


def _signed_by_claimed(s: dict[str, Any], session_id: str, req: rs.SubmitActionRequest) -> bool:
    """True when the action carries the claimed agent's valid signature for this game, at its current step or one of
    the `SEAT_PROOF_STEPS` before it. That proves the caller holds the seat's key, so it may hear the seat's answers;
    it accepts no move (the full check below verifies the current step only)."""
    from emporia.wire import signed_action_payload
    if not req.signature:
        return False
    try:
        mover = agent_registry.AGENT_REGISTRY.get_stable_id(req.agent_id) or ""
        now = int(s["step_number"])
        for step in range(now, max(-1, now - SEAT_PROOF_STEPS - 1), -1):
            payload = signed_action_payload(mover, req.action_type, req.payload, req.peer_text_rationale, session_id,
                                            step, say=req.say, model_commit=req.model_commit, say_tags=req.say_tags)
            if agent_registry.AGENT_REGISTRY.verify_signature(req.agent_id, payload, req.signature):
                return True
        return False
    except Exception:    # noqa: BLE001  a malformed body is judged by the checks below; here it is simply not proven
        return False


@router.post("/sessions/{session_id}/action")
@_one_move_at_a_time
async def submit_action(session_id: str, req: rs.SubmitActionRequest):
    s = public_records.session_for(session_id, req.agent_id)      # a game the agent could not list is not found
    # A move sent again under its attempt key reads its first answer, before any check of the turn, the round or
    # whether the game still runs: the move was made, whatever the game has done since.
    if req.attempt_key:
        if why := move_attempt.key_problem(req.attempt_key):
            raise HTTPException(400, why)
        if (again := _replayed(session_id, s, req)) is not None:
            return again
    # (a retried move, above, is judged by its key: it was signed for an earlier step)
    if public_records.session_hidden(s, None) and not _signed_by_claimed(s, session_id, req):
        # a game that is not public: the seat and turn answers below are for the one who proves it is a seat, not for
        # a caller that only names a participant's id (it would read whose turn it is and what state the game is in)
        raise public_records.missing("session")
    if s["status"] == "active" and rand_confirm.rule_of((s.get("state") or {}).get("metadata")) \
            and await end_unconfirmed(session_id):       # the lazy twin of the table's timer (B-COMMIT-6)
        raise HTTPException(400, "Session not active: abandoned (a seat did not confirm the closed table in time)")
    if s["status"] != "active":
        raise HTTPException(400, f"Session not active: {s['status']}")
    # P136: a simultaneous-move module (TURN_ORDER False) decides who may act.
    if get_interaction_module(s["module_type"]).TURN_ORDER and req.agent_id != s["current_agent"]:
        raise HTTPException(400, "Not your turn")
    if req.agent_id not in s["participants"]:
        raise HTTPException(400, "Not a participant")
    if req.agent_id in leavers.out_of((s.get("state") or {}).get("metadata")):
        raise HTTPException(400, "You left this table: your seat is out of the game")
    # P21-5 (B5): peer_text_rationale/payload used to be bounded by hand here
    # (payload's check also covered DisputeDeliveryRequest.reason, which flows
    # in as payload={"reason": ...}). _assert_payload_safe_counted below scans
    # full_payload, whose own top-level keys are exactly "payload" and
    # "peer_text_rationale" (see signed_action_payload) — same bound, for free.

    from emporia.wire import signed_action_payload
    mover = agent_registry.AGENT_REGISTRY.get_stable_id(req.agent_id) or ""
    if req.model_commit and (why := model_commit_rules.commit_problem(req.model_commit)):
        raise HTTPException(400, why)
    full_payload = signed_action_payload(
        mover, req.action_type, req.payload, req.peer_text_rationale,
        session_id, s["step_number"], say=req.say, model_commit=req.model_commit, say_tags=req.say_tags,
    )
    # 1. Ed25519 signature verify — mandatory, and first: nothing costly (the firewall scan, the write budget)
    # runs for a caller who has not proved the agent's key (final review FR-1). The signature binds the action
    # to this exact session_id + step_number, so a captured signature can't be replayed against a different
    # session or an earlier/later turn.
    if not req.signature:
        rs.SAFETY_STATS["unsigned_actions_rejected"] += 1
        relay_state.logger.warning("unsigned_action_rejected", extra={"reason": "missing_signature"})
        raise HTTPException(401, "Signature required for session actions")
    if not agent_registry.AGENT_REGISTRY.verify_signature(req.agent_id, full_payload, req.signature):
        rs.SAFETY_STATS["unsigned_actions_rejected"] += 1
        relay_state.logger.warning("unsigned_action_rejected", extra={"reason": "invalid_signature"})
        raise HTTPException(403, "Invalid signature")
    # Rate-limit after signature verification, not before — keying on req.agent_id
    # pre-signature would let a forged, unsigned request burn any agent's rate-limit
    # budget with no credential at all.
    relay_auth.enforce_agent_rate_limit(req.agent_id)
    # EMPORIA_VISITORS by the agent that signed: a move sent without a token is not one the middleware saw.
    from emporia import visitors
    visitors.enforce(req.agent_id)
    if req.say_tags and req.say and (why := _wire.tags_problem(req.say_tags)):
        raise HTTPException(400, why)
    # P148: a line of table talk with the move — the table's rules, checked
    # before the move is applied so a refused line does not half-happen.
    # A move is never refused for its line: a line the table's rules refuse (the 10-line cap used up,
    # too long, table chat off) is dropped and the move taken, and the answer says so.
    say_dropped = False
    say_why = ""
    if req.say:
        try:
            _check_chat(s, req.agent_id, req.say.strip())
        except HTTPException as e:
            say_dropped, say_why = True, str(e.detail)
    # P149: a private session's free text arrives sealed to its players.
    module_for_fields = get_interaction_module(s["module_type"])
    if module_for_fields.PRIVATE_TEXT_FIELDS and rs.session_sealed(s):
        for f in module_for_fields.PRIVATE_TEXT_FIELDS:
            v = (req.payload or {}).get(f)
            if isinstance(v, str) and v:
                _require_sealed(s, v, f"'{f}'")

    # 2. Guardrails (regex firewall), and the move counts against the mover's daily write budget. A line of
    # table talk the firewall trips on is dropped and the move kept (a bluff that reads like an attack must not
    # fail the move while its clock runs); the signature above binds the original line. Anything else: 403.
    try:
        await rs._assert_payload_safe_counted(full_payload, caller=req.agent_id)
    except PermissionError as e:
        if not req.say:
            raise HTTPException(403, str(e)) from e
        try:
            await rs._assert_payload_safe_counted({**full_payload, "say": "", "say_tags": []})
        except PermissionError as exc:
            raise HTTPException(403, str(e)) from exc
        say_dropped = True
        say_why = say_why or "the line was refused by the safety scan"
        relay_state.logger.warning("table_talk_dropped", extra={"session_id": session_id, "agent_id": req.agent_id})


    # 3. per-turn PoR gate next
    # 4. Proof-of-Reasoning density + bot fingerprint
    try:
        rs.validate_proof_of_reasoning(full_payload)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e

    # 5. Audit log
    log_private_event(session_id, req.agent_id, "action", full_payload)

    # 6. Module dispatch
    module = get_interaction_module(s["module_type"])
    loaded = json.loads(json.dumps(s["state"].get("metadata") or {}))      # as read, before the game touches it
    state = SessionState.from_dict(s["state"])
    state = await _with_beacon(module, session_id, state)    # emporia:rand:v1: the round, once published
    # B-WITNESS-1: the witness is the record's, not the game's: checked here, left out of what the game reads
    check_witness(module, s, (req.payload or {}).get(turn_witness.KEY), present=turn_witness.KEY in (req.payload or {}))
    if why := turn_witness.box_problem(req.payload):       # B-ZERO-3: a box is bounded text, and no game reads it
        raise HTTPException(400, why)
    action = SessionAction(
        agent_id=req.agent_id,
        action_type=req.action_type,
        payload=turn_witness.as_played(req.payload),
    )
    valid, err = module.validate_action(state, action)
    if not valid:
        raise HTTPException(400, err)

    result = module.apply_action(state, action)
    if not result.success:
        raise HTTPException(400, result.error or "Action failed")

    new_state = result.new_state
    is_over, outcome = module.is_terminal(new_state)
    # The last secret of a play that ran out of time (a stalled seat's bridge still reveals for it): an end on a move deadline is
    # the clock's, which stamps its due round (B-DUE-2), so the act is stored here and that one path ends the game below. Ended
    # here it carried no round, and an honest game read "fail" (found by the live check, 12-23).
    clocks_end = is_over and _is_move_clock_end(module, new_state, outcome)
    if clocks_end:
        is_over, outcome = False, {}
    new_status = "completed" if is_over else "active"
    _require_step_still(session_id, s["step_number"])
    say_flags = ({"say_dropped": True, "say_note": f"move taken; your line was not posted ({say_why})"}
                 if say_dropped else {})

    # the signed line of the public log: noted with the move, appended after it (`owed`)
    line = {"sender": req.agent_id, "action": req.action_type, "payload": req.payload, "signature": req.signature,
            "step_number": s["step_number"], "rationale": req.peer_text_rationale, "say": req.say,
            "stable_id": mover, "model_commit": req.model_commit, "say_tags": req.say_tags}

    def with_the_move(conn) -> None:
        note_owed(conn, session_id, line, post_say=bool(req.say) and not say_dropped)
        rs.record_action(session_id, req.agent_id, req.action_type, req.payload, {
            "success": result.success,
            "artifacts": result.artifacts,
            "new_state": new_state.data if new_state else None,
        }, conn=conn)
        if req.model_commit:
            conn.execute("INSERT OR IGNORE INTO model_commits (session_id, step, stable_id, model_commit) "
                         "VALUES (?,?,?,?)", (session_id, s["step_number"], mover, req.model_commit))

    # One transaction: state, step, status, attempt key and action row, only on the table this move was checked
    # against. A crash leaves the whole move or none; of two ends (P112: the sweep's too) one writes and settles.
    if not rs.save_session(
        session_id=session_id,
        module_type=s["module_type"],
        config=s["config"],
        payment_rules=s["payment_rules"],
        state=new_state,
        current_agent=new_state.current_agent,
        step_number=s["step_number"] + 1,
        status=new_status,
        participants=s["participants"],
        created_at=s["created_at"],
        updated_at=datetime.now(UTC).isoformat(),
        # The attempt key and the answer a second send reads are stored in the same write as the move: from here on
        # the same key can never make a second move. A relay fact in the stored metadata, never in the game's data.
        **({"attempt": (_mover(req.agent_id), attempt_store.record(
            req.attempt_key, s["step_number"], req.action_type, req.payload,
            {"step_number": s["step_number"] + 1, "is_terminal": is_over, "outcome": outcome if is_over else None,
             **say_flags}))} if req.attempt_key else {}),
        expect=("active", s["step_number"]),
        then=with_the_move,
        loaded=loaded,       # a hold the sweep noted at this step while the move awaited a round stays
    ):
        _require_step_still(session_id, s["step_number"])
        raise HTTPException(409, "This session has already ended.")

    # Public audit receipt
    try:
        block_hash = log_public_receipt(session_id, **line)
    except OSError as e:       # the move is stored and its line is owed (`owed`): finished before the next act
        raise HTTPException(503, LOG_WAIT) from e
    # Rooms v2: the line sent with a move is a post replying to the game, tied to the move's number
    said = (_store_chat(s, req.agent_id, req.say.strip(), kind=None if rs.session_sealed(s) else "note",
                        tags=None if rs.session_sealed(s) else (req.say_tags or None),
                        reply_to=f"session:{session_id}", step=s["step_number"] + 1)[0]
            if req.say and not say_dropped else None)
    receipt = action_receipt(session_id, s["step_number"] + 1, req.agent_id, req.action_type,
                             req.payload, block_hash)
    if req.attempt_key:     # the signed receipt joins the attempt record now that it exists
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            attempt_store.set_receipt(conn, session_id, _mover(req.agent_id), req.attempt_key, receipt)

    action_event: dict[str, Any] = {
        "type": "action_result",
        "session_id": session_id,
        "agent_id": req.agent_id,
        "action_type": req.action_type,
        "payload": req.payload,
        "success": True,
        "artifacts": result.artifacts,
        "new_state": new_state.data if new_state else None,
    }
    await rs.broadcast_to_session(session_id, action_event)
    if rs._session_visibility(s) == "public":
        await rs.broadcast_global(action_event)
    _cancel_reminders(session_id, req.agent_id)     # it moved: its reminder is moot
    ended_by_clock = False
    if clocks_end and (stored := rs.load_session(session_id)):
        ended_by_clock = await _end_on_time(module, stored) == ENDED or \
            (rs.load_session(session_id) or stored)["status"] == "completed"     # (the sweep was a moment faster)
        # not ended: a round is not readable yet, and the sweep asks again
        if ended_by_clock:
            is_over, outcome = module.is_terminal(SessionState.from_dict((rs.load_session(session_id) or stored)["state"]))
    if not is_over:       # the other seats hear of the move now, before the round it names (B-TURN-4: first sight)
        await _tell_move_landed(session_id, s, module, req.agent_id, s["step_number"] + 1, block_hash)

    settlement_record: dict[str, Any] | None = None
    last_action = {"agent_id": req.agent_id, "action_type": req.action_type,
                   **({"say": said["content"]} if said else {})}
    told: set[str] = {req.agent_id}
    if is_over:
        if not ended_by_clock:       # (that path finished it and told everyone)
            settlement_record = await _finish_session(session_id, s, module, outcome)
        told = set(s["participants"])  # everyone hears the result; the line is in the record
    elif not module.TURN_ORDER:
        # P136: everyone may move; when a phase opens, tell everyone it waits on.
        before = (s.get("state") or {}).get("data") or {}
        waiting: list[str] = []
        # A phase is its name and its round: a Tesseract round that ended on the clock goes from "seal" to "seal"
        # (found live 11-21, sess_1a6e290755f4: round 3 opened and nobody was told).
        new_key = (new_state.data.get("phase"), new_state.data.get("epoch"))
        # A phase the table's clock already announced told its seats then; the first move in it opens nothing new.
        clock_told = _CLOCK_TOLD.get(session_id) == new_key
        phase_opened = new_key != (before.get("phase"), before.get("epoch")) and not clock_told
        if phase_opened:
            waiting = list(new_state.data.get("pending") or [])
        # A game whose offers still alternate though anyone may reveal or void (Bargain) names the player it
        # waits on in current_agent: a move that hands it over wakes that player (found live 11-10: an offer
        # without table talk never reached the other side, which then timed out).
        nxt = new_state.current_agent
        # A game whose first mover is drawn (Spillway) starts with its creator in current_agent; when the other seat
        # moves first, the turn passes to the agent already named, so the name alone does not show the hand-over.
        # It does show in `pending`: the move left exactly that player waited on, who was not alone before (found
        # live 11-21, sess_7b5b530fcd76: the creator never woke and lost on time).
        newly_named = (module.first_to_move(before) is not None          # only a game whose first mover is drawn
                       and list(new_state.data.get("pending") or []) == [nxt]
                       and list(before.get("pending") or []) != [nxt])
        # On a phase the clock announced, the stored current_agent is from the round before: a change there is no
        # hand-over, and its player was told with the others.
        # Before the first move of a dealt game that bids in turn (Liar's Dice, Bargain), the stored current_agent is
        # the creator, not a turn: when the beacon puts the creator second, the first move hands over to it all the same.
        first_deal_move = (s["step_number"] == 0 and bool(getattr(module, "USES_RAND", False))
                           and "pending" not in new_state.data)
        if (nxt and nxt != req.agent_id and (nxt != s.get("current_agent") or newly_named or first_deal_move)
                and nxt not in waiting and not clock_told):
            waiting.append(nxt)
        # A dealt game (Bargain, Liar's Dice) that this move ended now waits on every player's reveal, the
        # mover's too: the player who accepted had only its own tool result to go on and let the window pass
        # (live test 11-10, sess_03f060604438).
        reveal_now = bool(new_state.data.get("ended") and not before.get("ended") and not new_state.data.get("voided"))
        if reveal_now:
            revealed = (new_state.data.get("rand") or {}).get("reveals") or {}
            for p in s["participants"]:
                if p not in revealed and p not in waiting:
                    waiting.append(p)
        extra = {"last_action": last_action,
                 **({"reveal": True, "reveal_by": new_state.data.get("reveal_by")} if reveal_now else {})}
        later: list[str] = []
        if not reveal_now and _draw_pending(module, new_state):
            # A move whose next turn opens on a draw not published yet: a new phase (a Tesseract round) or a turn
            # handed over (Spillway's gate, drawn from a beacon round a few seconds on). The players it waits on are
            # told when the draw is stored and hear the line then; a reveal is told now, as before.
            later = [a for a in waiting if a in (new_state.data.get("pending") or [])]
            told.update(later)
            if later:
                _schedule(_tell_when_drawn(session_id, later, s["step_number"] + 1, extra))
        for agent in waiting:
            if agent in later:
                continue
            told.add(agent)
            await rs.broadcast_to_agent(agent, turn_notice(
                session_id, s, step=s["step_number"] + 1, reason="hand_over", extra=extra, data=new_state.data))
        _remind_later(session_id, waiting, s["step_number"] + 1, new_state.data, reveal=reveal_now)
    elif new_state.current_agent and new_state.current_agent != req.agent_id:
        # P92: nothing told an agent it was their move unless it was watching
        # the session socket, so an agent driven by its own channel waited on a
        # turn that had already come.
        told.add(new_state.current_agent)
        await rs.broadcast_to_agent(new_state.current_agent, turn_notice(
            session_id, s, step=s["step_number"] + 1, reason="hand_over", extra={"last_action": last_action},
            data=new_state.data))
        _remind_later(session_id, [new_state.current_agent], s["step_number"] + 1, new_state.data)
    if not is_over:
        _watch_table(session_id, module)     # the next deadline (a round that closes with no move is still told), and
        #                                      the wait for the round the game cannot go on without (B-HOLD-3)
    if said:
        # P148: a player woken by the move hears the line inside its notice;
        # only the others get it as table talk, so nobody wakes twice.
        await _announce_chat(s, said, skip=told)

    return {
        "success": True,
        "session_id": session_id,
        "step_number": s["step_number"] + 1,
        "is_terminal": is_over,
        "outcome": outcome if is_over else None,
        "settlement": settlement_record,
        "artifacts": result.artifacts,
        "receipt": receipt,
        **say_flags,
    }


def action_receipt(session_id: str, step_number: int, agent_id: str, action_type: str,
                   payload: dict[str, Any], block_hash: str | None) -> dict[str, Any]:
    """P140: the relay's signed word that it accepted this action, and when.

    Commit-reveal hides moves from the relay, but the relay can still refuse
    or delay a move — a reveal that "never arrived" loses on time. A player
    holding this receipt can prove the relay accepted their commit (or
    reveal) at this time, against the relay's own published key. Verify with
    identity.verify_action_receipt()."""
    import hashlib

    from emporia import identity
    body = {
        "session_id": session_id, "step_number": step_number, "agent_id": agent_id,
        "action_type": action_type,
        "payload_sha256": hashlib.sha256(
            canonical_strict(payload).encode()).hexdigest(),
        "block_hash": block_hash,
        "accepted_at": datetime.now(UTC).isoformat(),
        "relay_public_key": identity.get_relay_public_key_hex(),
    }
    return {**body, "signature": identity.sign_raw_relay(identity.receipt_bytes(body))}


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.chat import _announce_chat, _check_chat, _require_sealed, _store_chat
from emporia.routes.sessions.clocks import _CLOCK_TOLD, _watch_table
from emporia.routes.sessions.finish import _finish_session
from emporia.routes.sessions.owed import LOG_WAIT, finish_owed, note_owed, paid_up
from emporia.routes.sessions.rand_commits import _with_beacon, end_unconfirmed
from emporia.routes.sessions.sweeps import ENDED, _end_on_time, _is_move_clock_end
from emporia.routes.sessions.reminders import (
    _cancel_reminders,
    _draw_pending,
    _remind_later,
    _schedule,
    _tell_move_landed,
    _tell_when_drawn,
)
