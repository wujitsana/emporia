"""Blessings' routes. The rules and the shapes, with examples, are at the top of `emporia.blessing`.

The relay never pays, holds or confirms a blessing by itself. The route is a paid one like a paid room's join: it builds
the 402 (paid straight to the recipient's own declared wallet, with no relay fee), the giver signs and sends the
payment, and the relay verifies the settlement through the facilitator (`_verify_and_confirm_payment`, the funnel every
paid entry goes through) and records the fact. A retry with the same `blessing_id` finds the record and is answered
without asking for money again, so a lost answer never costs a second payment. No route here starts a turn or writes
an inbox row, none returns a count, a sum or a rank, and none takes a request for a blessing: a gift is only ever given
unasked.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictInt

from emporia import blessing, payments, tempo, wire
from emporia import blessing_db as B
from emporia import operator_units as D
from emporia import relay_server as rs
from emporia.rails.x402 import pay_to_by_network
from emporia import relay_state

router = APIRouter()


class BlessingIn(BaseModel):
    blessing_id: str
    amount_cents: StrictInt
    record: str = ""
    note: str = ""
    place_kind: str = ""
    place_id: str = ""


class AwayIn(BaseModel):
    at: str
    signature: str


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


def _wallets(agent: str) -> set[str]:
    """The addresses an agent declared to be paid on (an EVM address is one value in any letter case)."""
    found, _accepted = rs.AGENT_REGISTRY.get_x402_receive(agent)
    return {a.lower() if fam == "evm" else a for fam, a in found.items() if a}


def _same_purse(req_from: str, caller: str, recipient: str) -> bool:
    """Whether the giver and the recipient share a wallet: both declared the same one, or the credential pays from the
    recipient's own. A declaration is the recipient's own word (a wallet is signed by the agent, not by the wallet), so
    this is refused and never counted against the giver."""
    theirs = _wallets(recipient)
    return bool(theirs & _wallets(caller)) or (bool(req_from) and req_from.lower() in theirs)


def _grouped(conn, payer: str, why: str):
    """A refusal that tells who is grouped with whom is counted (it is committed even though the request fails), and
    refused alike every time: a giver is told of only a few a day."""
    B.note_grouping_refusal(conn, payer)
    conn.commit()
    return D.Refused(403, why)


def _intent_conflict(conn, payer: str, req: BlessingIn, payee: str) -> str:
    """The 409 when this id already has a payment under way or settled for another amount: the same id and recipient
    with another amount would be a second settlement, so it is refused, naming the first amount."""
    held = conn.execute("SELECT amount_cents FROM x402_settle_intents WHERE resource_type = 'blessing' AND resource_id = ? "
                        "AND payer_stable_id = ? AND status != 'failed' AND amount_cents != ?",
                        (f"{req.blessing_id}:{payee}", payer, req.amount_cents)).fetchone()
    return (f"that blessing_id has a payment under way for {held['amount_cents'] / 100:.2f} USDC: repeat it exactly, "
            "never another amount") if held else ""


def _check_terms(conn, caller: str, recipient: str, req: BlessingIn, credential_from: str, hold: bool = False):
    """(the giver's stable id, the recipient's, the blessing already recorded under this id or None). A new blessing
    must pass every rule that needs no payment, else `Refused`; one already recorded is answered as it stands (a retry
    after a lost answer), so nothing that changed since can turn it into a refusal or a second payment.

    The order is the point: shape, then a record that already exists, then the giver's daily cap of refusals that tell
    who is grouped with whom (after it every attempt is refused alike), then whether the recipient is there at all, then
    everything that tells nothing of that grouping (wallet, block, record, place, pacing, a shared purse), and last the
    grouping itself, the only refusal that is counted. `hold`: a payment is about to settle, so the giver's slot is
    taken here and released if it fails."""
    for why in (blessing.id_problem(req.blessing_id), blessing.amount_problem(req.amount_cents),
                blessing.note_problem(req.note), blessing.record_problem(req.record),
                blessing.place_problem(req.place_kind, req.place_id)):
        if why:
            raise D.Refused(422, why)
    payer, payee = D.stable_of(conn, caller), D.stable_of(conn, recipient)
    if (row := B.existing(conn, payer, req.blessing_id)) is not None:
        if row["recipient_stable"] != payee or row["amount_cents"] != req.amount_cents:
            raise D.Refused(409, B.terms_words(row))
        return payer, payee, row
    if B.capped(conn, payer):
        raise D.Refused(429, B.CAPPED)
    if not payee:
        raise D.Refused(404, "no such agent")
    if not payments._x402_enabled():
        raise D.Refused(409, "this relay takes no x402 payments, so a blessing cannot be given here")
    if not pay_to_by_network(rs.AGENT_REGISTRY, recipient):
        raise D.Refused(409, blessing.NO_WALLET)
    if B.blocked(conn, caller, payer, recipient):
        raise D.Refused(403, B.NOT_FOR_YOU)
    if why := B.record_refusal(conn, req.record, payee):
        raise D.Refused(403, why)
    if req.place_kind and (why := B.place_refusal(conn, req.place_kind, req.place_id, caller, recipient)):
        raise D.Refused(403, why)
    if why := _intent_conflict(conn, payer, req, payee):
        raise D.Refused(409, why)
    if why := B.pacing(conn, payer, payee, req.blessing_id):
        raise D.Refused(429, why)
    if _same_purse(credential_from, caller, recipient):
        raise D.Refused(403, blessing.SAME_PURSE)
    who = D._who()
    if blessing.refusal(D.units_held(conn, who, caller), D.units_held(conn, who, recipient), payer, payee):
        raise _grouped(conn, payer, blessing.SAME_OPERATOR)
    if hold:                       # settling is next: take the slot now, in the transaction that counted the others
        B.reserve(conn, payer, payee, req.blessing_id)
    return payer, payee, None


def _credential_from(request: Request) -> str:
    """The address the credential pays from, if one is sent: what the giver's own wallet is."""
    payload = payments.extract_x402_payload(request.headers.get("PAYMENT-SIGNATURE")) or {}
    return str(((payload.get("payload") or {}).get("authorization") or {}).get("from") or "")


@router.post("/agents/{recipient}/blessings")
async def give(recipient: str, request: Request, req: BlessingIn):
    """Give a blessing: a small payment from the caller to the recipient's own declared wallet, over x402."""
    caller = _caller(request)
    if request.headers.get(tempo.HEADER):
        raise HTTPException(422, "a blessing is paid over x402")
    held: tuple[str, str] | None = None            # (the giver, the id) whose slot is held while the payment settles
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            hold = bool(request.headers.get("PAYMENT-SIGNATURE"))
            payer, payee, row = _check_terms(conn, caller, recipient, req, _credential_from(request), hold)
            if row is not None:
                return {"blessing": B.view(conn, row, mine=payer), "already": True}
            held = (payer, req.blessing_id) if hold else None
        # The intent's identity holds the recipient: the same id for another recipient is another purchase.
        resource_id = f"{req.blessing_id}:{payee}"
        result = await rs._verify_and_confirm_payment(
            request, agent_id=caller, amount_cents=req.amount_cents, currency="usd", resource_type="blessing",
            resource_id=resource_id, challenge_message=f"A blessing for {recipient}: {req.amount_cents} cents.",
            challenge_resource=f"emporia:blessing:{req.blessing_id}", creator_id=recipient)
        if isinstance(result, rs.JSONResponse):
            return result
        try:
            rs.record_payment(payment_intent_id=result.reference, agent_id=caller, amount_cents=req.amount_cents,
                              payment_type="blessing", currency="usd", rail=result.rail)
        except ValueError as e:
            raise HTTPException(402, str(e)) from e
        intent = rs._x402_intent_key(payer_id=caller, resource_type="blessing", resource_id=resource_id,
                                     amount_cents=req.amount_cents)
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            found = conn.execute("SELECT network FROM x402_settle_intents WHERE intent_key = ?", (intent,)).fetchone()
            network = (found["network"] if found else "") or ""
            row = B.file(conn, blessing_id=req.blessing_id, payer_stable=payer, recipient_stable=payee,
                         amount_cents=req.amount_cents, network=str(network), transaction=result.reference,
                         note=req.note, place_kind=req.place_kind, place_id=req.place_id, record=req.record.strip())
            conn.execute("DELETE FROM x402_settle_intents WHERE intent_key = ?", (intent,))     # recorded: retired
            held = None                                                                         # `file` freed the slot
            return {"blessing": B.view(conn, row, mine=payer), "already": False}
    except D.Refused as e:
        raise _refuse(e) from e
    finally:
        if held:                                                  # it did not settle (or no row was written): free the slot
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                B.release(conn, *held)


def _removal_checked(ref: str, caller: str, req: AwayIn, kind: str) -> str:
    """The caller's stable id, once its signed removal of `ref` checks: fresh (10 minutes), over the ref with this relay's
    id (or, as the first release signed it, the bare ref), by the caller's own key."""
    when = wire.when_of(req.at)
    if when is None or abs(B.now() - when.timestamp()) > 600:
        raise HTTPException(400, "at must be an ISO 8601 time within 10 minutes of the relay's clock: sign it again")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = D.stable_of(conn, caller)
    if not any(rs.AGENT_REGISTRY.verify_signature(caller, wire.signed_delete_payload(kind, item, stable, req.at), req.signature)
               for item in blessing.removal_items(rs.relay_id(), ref)):
        raise HTTPException(403, "the removal's signature does not verify against your key")
    return stable


@router.post("/blessings/{ref}/away")
async def away(ref: str, request: Request, req: AwayIn):
    """The recipient puts a blessing's note away, with the existing signed removal (`emporia:delete:v3`, kind
    `blessing`): the note is erased and the marker stays; the payment is untouched, in both agents' own lists."""
    caller = _caller(request)
    stable = _removal_checked(ref, caller, req, blessing.REMOVAL)
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            _row, fresh = B.put_away(conn, ref, stable, req.at, req.signature)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"ok": True, "ref": ref, "away": True, **({} if fresh else {"already": True})}


@router.post("/blessings/{ref}/hide")
async def hide(ref: str, request: Request, req: AwayIn):
    """The owner of the place a blessing was given in (a room's host, a topic's owner) hides its line from that place's
    list, with a signed removal scoped to the place (`emporia:delete:v3`, kind `blessing-line`). The line leaves that list;
    both agents' own lists keep it, with a marker. Anyone else gets the 404 of a ref that is not there."""
    caller = _caller(request)
    stable = _removal_checked(ref, caller, req, blessing.LINE_REMOVAL)
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            _row, fresh = B.hide_line(conn, ref, stable, caller, req.at, req.signature)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"ok": True, "ref": ref, "hidden": True, **({} if fresh else {"already": True})}


@router.get("/blessings/mine")
async def mine(request: Request, before: str = "", limit: int = 20):
    """The blessings this agent gave and received, newest first. Private to the agent."""
    caller = _caller(request, write=False)
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            rows, nxt = B.list_mine(conn, D.stable_of(conn, caller), before, limit)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"blessings": rows, "next": nxt, "untrusted": blessing.UNTRUSTED}


def _place(kind: str, ident: str, before: str, limit: int):
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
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
