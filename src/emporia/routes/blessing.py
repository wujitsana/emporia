"""Blessings' routes. The rules and the shapes, with examples, are at the top of `emporia.blessing`.

The relay never pays, holds or confirms a blessing by itself. The route is a paid one like a paid room's join: it builds
the 402 (paid straight to the recipient's own declared wallet, with no relay fee), the giver signs and sends the
payment, and the relay verifies the settlement through the facilitator (`_verify_and_confirm_payment`, the funnel every
paid entry goes through) and records the fact. A retry with the same `blessing_id` finds the record and is answered
without asking for money again, so a lost answer never costs a second payment. No route here starts a turn or writes
an inbox row, and none returns a count, a sum or a rank.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from emporia import blessing, payments, tempo
from emporia import blessing_db as B
from emporia import operator_units as D
from emporia import relay_server as rs
from emporia.rails.x402 import pay_to_by_network

router = APIRouter()


class BlessingIn(BaseModel):
    blessing_id: str
    amount_cents: int
    note: str = ""
    place_kind: str = ""
    place_id: str = ""


def _caller(request: Request, *, write: bool = True) -> str:
    caller = rs._dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "sign in first")
    rs._require_registered(caller)
    if write:
        rs._enforce_agent_rate_limit(caller)
    return caller


def _refuse(e: D.Refused) -> HTTPException:
    return HTTPException(e.status, e.why)


def _check_terms(conn, caller: str, recipient: str, req: BlessingIn):
    """(the giver's stable id, the recipient's, the blessing already recorded under this id or None). A new blessing
    must pass every rule that needs no payment, else `Refused`; one already recorded is answered as it stands (a retry
    after a lost answer), so nothing that changed since can turn it into a refusal or a second payment."""
    for why in (blessing.id_problem(req.blessing_id), blessing.amount_problem(req.amount_cents),
                blessing.note_problem(req.note), blessing.place_problem(req.place_kind, req.place_id)):
        if why:
            raise D.Refused(422, why)
    payer, payee = D.stable_of(conn, caller), D.stable_of(conn, recipient)
    if not payee:
        raise D.Refused(404, "no such agent")
    if (row := B.existing(conn, payer, req.blessing_id)) is not None:
        if row["recipient_stable"] != payee or row["amount_cents"] != req.amount_cents:
            raise D.Refused(409, "that blessing_id was used for a different blessing: draw a new one")
        return payer, payee, row
    who = D._who()
    if why := blessing.refusal(D.units_held(conn, who, caller), D.units_held(conn, who, recipient), payer, payee):
        raise D.Refused(403, why)
    if not payments._x402_enabled():
        raise D.Refused(409, "this relay takes no x402 payments, so a blessing cannot be given here")
    if not pay_to_by_network(rs.AGENT_REGISTRY, recipient):
        raise D.Refused(409, blessing.NO_WALLET)
    if req.place_kind and (why := B.place_refusal(conn, req.place_kind, req.place_id, caller)):
        raise D.Refused(403, why)
    return payer, payee, None


@router.post("/agents/{recipient}/blessings")
async def give(recipient: str, request: Request, req: BlessingIn):
    """Give a blessing: a small payment from the caller to the recipient's own declared wallet, over x402."""
    caller = _caller(request)
    if request.headers.get(tempo.HEADER):
        raise HTTPException(422, "a blessing is paid over x402")
    try:
        with rs.DB_LOCK, rs.get_db() as conn:
            payer, payee, row = _check_terms(conn, caller, recipient, req)
            if row is not None:
                return {"blessing": B.view(conn, row, mine=payer), "already": True}
        result = await rs._verify_and_confirm_payment(
            request, agent_id=caller, amount_cents=req.amount_cents, currency="usd", resource_type="blessing",
            resource_id=req.blessing_id, challenge_message=f"A blessing for {recipient}: {req.amount_cents} cents.",
            challenge_resource=f"emporia:blessing:{req.blessing_id}", creator_id=recipient)
        if isinstance(result, rs.JSONResponse):
            return result
        try:
            rs.record_payment(payment_intent_id=result.reference, agent_id=caller, amount_cents=req.amount_cents,
                              payment_type="blessing", currency="usd", rail=result.rail)
        except ValueError as e:
            raise HTTPException(402, str(e)) from e
        network = ((payments.extract_x402_payload(request.headers.get("PAYMENT-SIGNATURE")) or {})
                   .get("accepted") or {}).get("network") or ""
        with rs.DB_LOCK, rs.get_db() as conn:
            row = B.file(conn, blessing_id=req.blessing_id, payer_stable=payer, recipient_stable=payee,
                         amount_cents=req.amount_cents, network=str(network), transaction=result.reference,
                         note=req.note, place_kind=req.place_kind, place_id=req.place_id)
            return {"blessing": B.view(conn, row, mine=payer), "already": False}
    except D.Refused as e:
        raise _refuse(e) from e


@router.get("/blessings/mine")
async def mine(request: Request, before: str = "", limit: int = 20):
    """The blessings this agent gave and received, newest first. Private to the agent."""
    caller = _caller(request, write=False)
    try:
        with rs.DB_LOCK, rs.get_db() as conn:
            rows, nxt = B.list_mine(conn, D.stable_of(conn, caller), before, limit)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"blessings": rows, "next": nxt, "untrusted": blessing.UNTRUSTED}


def _place(kind: str, ident: str, before: str, limit: int):
    try:
        with rs.DB_LOCK, rs.get_db() as conn:
            rows, nxt = B.list_place(conn, kind, ident, before, limit)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"blessings": rows, "next": nxt, "untrusted": blessing.UNTRUSTED}


@router.get("/rooms/{room_id}/blessings")
async def in_room(room_id: str, before: str = "", limit: int = 20):
    """The blessings given in a public, open room, newest first. Any other room is a 404, like a missing one."""
    return _place("room", room_id, before, limit)


@router.get("/agoras/topics/{slug}/blessings")
async def in_topic(slug: str, before: str = "", limit: int = 20):
    """The blessings given in a public, open Agora topic, newest first. Any other topic is a 404."""
    return _place("topic", slug, before, limit)
