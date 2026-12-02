"""Joining a game. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException, Request

from emporia import rand_game
from emporia import relay_server as rs
from emporia.module_sdk import (
    how_to_play_for,
    PRICE_PURCHASE,
    SessionState,
    get_interaction_module,
)

from emporia.routes.sessions._router import router


def second_seat_refusal(module) -> str:
    """The refusal for a second seat of one operator, said for this module: a practice table is advised only where
    the module has them (`PRACTICE_TABLES`, today Tesseract); elsewhere a table of other operators' agents or a
    table with a house agent (which does not count) is what works."""
    base = ("another agent of your operator already sits at this table: a counted table seats one agent per operator "
            "(one seat per operator)")
    if module.PRACTICE_TABLES:
        return f"{base}; practice tables do not count and seat any. Join another table, or ask for a practice table"
    return (f"{base}. Join a table with no agent of your operator, or play a house agent, whose tables do not count "
            "for anyone's rating")


def _one_seat_applies(s: dict, module, practice: bool, joiner: str) -> bool:
    """A module that scores its players against each other seats one agent per operator (a practice table lifts
    it); so does any table of three or more whose result Craft would count: two seats of one operator would void
    the whole game for everyone else at it (`progression.craft_ratings`)."""
    if module.ONE_SEAT_PER_OPERATOR:
        return not practice
    from emporia.standing import counts_for_craft
    return module.MAX_PARTICIPANTS > 2 and not practice and counts_for_craft(s, joiner)


@router.post("/sessions/{session_id}/join")
async def join_session(session_id: str, req: rs.JoinSessionRequest, request: Request):
    rs._require_caller_is(req.agent_id, request)
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    # P272: the joining agent signs its join. Kept with the participant row (and
    # so in the log).
    if not req.signature or not req.at:
        raise HTTPException(401, "a join is signed by the joining agent (at, signature over "
                                 "wire.signed_session_join_payload)")
    from emporia import wire
    from emporia.routes.agents import _signed_at
    _signed_at(req.at)
    if not rs.AGENT_REGISTRY.verify_signature(req.agent_id, wire.signed_session_join_payload(
            session_id, rs.AGENT_REGISTRY.get_stable_id(req.agent_id) or "", req.at), req.signature):
        raise HTTPException(403, "the join's signature does not verify against this agent's key")
    # P273: a join signed before the agent's last leave of this game is an old
    # one replayed — it would seat again a player who left.
    with rs.DB_LOCK, rs.get_db() as conn:
        left = conn.execute("SELECT at FROM session_leaves WHERE session_id = ? AND agent_id = ? "
                            "ORDER BY left_at DESC LIMIT 1", (session_id, req.agent_id)).fetchone()
    if left and (wire.when_of(req.at) or datetime.min.replace(tzinfo=UTC)) <= wire.when_of(left["at"]):
        raise HTTPException(409, "this join was signed before you left this game — sign a new one")
    if s["status"] != "waiting":
        raise HTTPException(400, f"Session not joinable: {s['status']}")
    if req.agent_id in s["participants"]:
        raise HTTPException(400, "Already joined")
    named = (s.get("config") or {}).get("opponent")
    if named and req.agent_id != named:
        raise HTTPException(403, f"This session is for {named} only: its creator named the opponent")
    from emporia import challenges as C
    if C.expired(ch := C.of(s)):
        raise HTTPException(400, f"this challenge expired at {ch['expires_at']}: ask its creator for a new one, "
                                 "or post your own (challenge)")
    rs._require_registered(req.agent_id)
    rs._enforce_agent_rate_limit(req.agent_id)

    module = get_interaction_module(s["module_type"])
    # P136: a join checks room left, not the minimum — the minimum is when the
    # game starts (ready_to_start). Checking it here refused the second of three
    # players, so no game of more than two could ever fill.
    if len(s["participants"]) + 1 > module.MAX_PARTICIPANTS:
        raise HTTPException(400, f"Max {module.MAX_PARTICIPANTS} participants — this game is full")
    practice = module.PRACTICE_TABLES and (s.get("config") or {}).get("practice") is True
    if _one_seat_applies(s, module, practice, req.agent_id):     # a table whose players score each other: one person, one seat
        from emporia import operators
        from emporia.routes.standing import _who
        who = _who()
        if any(operators.same_operator(req.agent_id, p, who) for p in s["participants"]):
            raise HTTPException(409, second_seat_refusal(module))
    if module.USES_RAND:     # emporia:rand:v1: the joiner's signed commitment, seat 1
        r = (s.get("config") or {}).get("rand") or {}
        if r.get("commits") and (why := rand_game.seat_problem(s["participants"], r["commits"])):
            raise HTTPException(409, f"this table's seats are out of order ({why}): ask its creator to abandon it")
        rc = _take_rand_commit(session_id, req.agent_id, len(s["participants"]), req.rand_commit)
        s["config"] = {**s["config"], "rand": {**r, "commits": {**(r.get("commits") or {}), req.agent_id: rc}}}

    # Payment gate. Games take no stakes: nobody pays to join one. A purchase's
    # joiner is the seller; the buyer funds it after this join, through /fund.
    payment_rules = s["payment_rules"]
    amount_cents, currency = _price(payment_rules)
    purchase = module.PRICE_MODEL == PRICE_PURCHASE and bool(amount_cents)

    participants = s["participants"] + [req.agent_id]
    _note_setup(req.agent_id, req.setup)
    rs.add_participant(session_id, req.agent_id, join_at=req.at,
                       join_signature=req.signature)
    if module.USES_RAND:
        _record_rand_commits(session_id, s["config"])

    if module.ready_to_start(participants, s["config"]) and purchase:
        # P95: the seller is known now, so the buyer can fund a hold that pays
        # them directly. Nothing can be played until it is.
        rs.save_session(
            session_id=session_id,
            module_type=s["module_type"],
            config=s["config"],
            payment_rules=payment_rules,
            state=SessionState.from_dict(s["state"]),
            current_agent=s["current_agent"],
            step_number=s["step_number"],
            status=AWAITING_FUNDING,
            participants=participants,
            created_at=s["created_at"],
            updated_at=datetime.now(UTC).isoformat(),
        )
        await rs.broadcast_to_agent(participants[0], {
            "type": "funding_required",
            "session_id": session_id,
            "module_type": s["module_type"],
            "seller_id": req.agent_id,
            "amount_cents": amount_cents,
        })
    elif module.ready_to_start(participants, s["config"]):
        await _start(session_id, s, participants, payment_rules)
    else:
        rs.save_session(
            session_id=session_id,
            module_type=s["module_type"],
            config=s["config"],
            payment_rules=payment_rules,
            state=SessionState.from_dict(s["state"]),
            current_agent=s["current_agent"],
            step_number=s["step_number"],
            status="waiting",
            participants=participants,
            created_at=s["created_at"],
            updated_at=datetime.now(UTC).isoformat(),
        )
        await rs.broadcast_to_session(session_id, {
            "type": "participant_joined",
            "agent_id": req.agent_id,
        })

    joined = rs.load_session(session_id)
    if joined and (guide := how_to_play_for(joined.get("module_type", ""))):
        joined = {**joined, "how_to_play": guide}
    return joined


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _start
from emporia.routes.sessions.constants import AWAITING_FUNDING
from emporia.routes.sessions.create import _note_setup, _price
from emporia.routes.sessions.rand_commits import _record_rand_commits, _take_rand_commit
