"""The `/fund` route, a shell for 2.1.1 clients. (Part of the `emporia.routes.sessions` package.)

A priced deal is refused when it is created, so nothing is ever funded. The route stays for one release so a 2.1.1
client that calls it gets an answer in plain words, not a 404 (which it reads as an older relay)."""

from __future__ import annotations

from fastapi import HTTPException, Request

from emporia import relay_auth
from emporia import public_records

from emporia.routes.sessions._router import router

FUNDING_GONE = "Funding a deal is not offered on this relay: it does not take priced deals. Nothing was signed or paid."


@router.post("/sessions/{session_id}/fund")
async def fund_session(session_id: str, request: Request):
    """Answers 409 in plain words (a 2.1.1 client's route). Authentication and the session are checked as before."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    public_records.session_for(session_id, caller)
    raise HTTPException(409, FUNDING_GONE)
