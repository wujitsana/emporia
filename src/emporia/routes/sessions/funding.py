"""The `/fund` route. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from emporia import relay_server as rs

from emporia.routes.sessions._router import router


@router.post("/sessions/{session_id}/fund")
async def fund_session(session_id: str, request: Request):
    """The buyer funds a purchase, as a hold that pays the seller directly.

    The rail is an x402 escrow hold (`PAYMENT-ESCROW`): a Commerce Payments hold on
    chain. The payer signs a PaymentInfo naming the seller's wallet, the operator
    authorizes it, and capture pays the seller less the fee, or void returns it.
    The relay can do nothing else with it.

    No credential: a 402 offering the escrow hold this seller can be paid on. It
    needs the seller known, which is why funding waits for them to join.
    """
    caller = rs._dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if s["status"] == FUNDING:
        raise HTTPException(409, "This purchase is already being funded.")
    if s["status"] != AWAITING_FUNDING:
        raise HTTPException(409, f"Session is {s['status']}, not awaiting funding.")
    buyer, seller = s["participants"][0], s["participants"][1]
    if caller != buyer:
        raise HTTPException(403, "Only the buyer funds a purchase.")
    rs._enforce_agent_rate_limit(caller)

    amount_cents, currency = _price(s["payment_rules"])
    escrow_rail = _escrow_rail(seller) if currency == "usd" else None
    rs._assert_agent_budget(caller, amount_cents)

    if request.headers.get(ESCROW_HEADER):
        if not escrow_rail:
            raise HTTPException(409, (
                f"An x402 escrow hold cannot pay {seller}: escrow is not configured on this "
                f"relay, or they have no EVM payout wallet registered."
            ))
        return await _fund_with_escrow(request, s, session_id, caller, escrow_rail, amount_cents)

    if not escrow_rail:
        raise HTTPException(409, (
            f"{seller} cannot receive payments yet: no x402 payout wallet this relay can pay. "
            f"A purchase pays the seller directly, so it waits for one — they can register a "
            f"wallet, or abandon the session."
        ))

    offer = _escrow_offer(escrow_rail, amount_cents, payee=seller)
    return JSONResponse(status_code=402, content={
        "error": "payment_required", "amount_cents": amount_cents,
        "resource": f"emporia:session:{session_id}",
        "message": f"Fund this purchase with an x402 escrow hold paid to {seller}.",
        "escrow": offer,
    })


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.constants import AWAITING_FUNDING, FUNDING
from emporia.routes.sessions.create import _price
from emporia.routes.sessions.escrow import (
    ESCROW_HEADER,
    _escrow_offer,
    _escrow_rail,
    _fund_with_escrow,
)
