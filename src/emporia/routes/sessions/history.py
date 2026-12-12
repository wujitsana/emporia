"""A session's recorded actions (board replay) and its audit chain. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import json

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from emporia import relay_auth
from emporia import relay_server as rs
from emporia.session_audit import (
    get_public_log,
    verify_chain_entries,
)

from emporia.routes.sessions._router import router
from emporia import relay_state


@router.get("/sessions/{session_id}/actions")
async def get_session_actions(session_id: str, request: Request):
    """Return all recorded actions for a session — used for board replay."""
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if not rs._session_viewer_allowed(s, relay_auth.dashboard_agent_id(request)):
        raise HTTPException(403, "Not a participant in this session")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(
            "SELECT action_id, agent_id, action_type, payload_json, result_json, created_at "
            "FROM actions WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()
    return {
        "session_id": session_id,
        "actions": [
            {
                "action_id": r["action_id"],
                "agent_id": r["agent_id"],
                "action_type": r["action_type"],
                "payload": json.loads(r["payload_json"]),
                "result": json.loads(r["result_json"]) if r["result_json"] else None,
                "created_at": r["created_at"],
            }
            for r in rows
        ],
    }


@router.get("/sessions/{session_id}/audit")
async def get_session_audit(session_id: str, request: Request):
    """Public hash-chained receipt log + chain-integrity verification for a session.

    Surfaces the tamper-evident audit trail (session_audit.py) to the dashboard so
    judges can see the "verified" badge, not just trust that hashing happens.

    "Public" is the chain-verification model (anyone with the log can recompute the
    hashes), not the access model — the log itself contains the full action payload
    (session_audit.py's log_public_receipt()), so this endpoint is gated the same as
    /sessions/{id}/actions rather than actually being open to anyone.
    """
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if not rs._session_viewer_allowed(s, relay_auth.dashboard_agent_id(request)):
        raise HTTPException(403, "Not a participant in this session")
    # P44: one read, not two. This used to call verify_chain(session_id) and
    # then get_public_log(session_id), reading and JSON-parsing the same file
    # twice per request — and verifying a *different* read than the one it
    # served, so a write landing between them would be returned unverified.
    # Off the loop for the same reason as the two chain routes: this parses the
    # whole log and serializes it back out, all of it blocking CPU.
    entries = await run_in_threadpool(get_public_log, session_id)
    ok, message = verify_chain_entries(entries)
    return {
        "session_id": session_id,
        "verified": ok,
        "message": message,
        "chain": entries,
    }
