"""A player hands the relay a drand round's signature (B-LOST-4). (Part of the `emporia.routes.sessions` package.)

A relay that says it cannot read a round has only its word for it. A player who holds the round's signature (from
drand itself) signs a `emporia:round-proof:v1` act (`wire.signed_round_proof_payload`) and sends it here. The relay
checks the drand signature against the chain's pinned key and the player's signature against its key, then:

* keeps the round in its cache, so the table reads it and goes on (the hold ends, no void follows); and
* logs the act in the game's public hash chain (`leavers.ROUND_PROOF`), the evidence: a lost-round void for a round at or
  below one a player held fails the check (`beacon_game.lost_round_disproof`); `state.metadata.round_proofs` only keeps
  the caps and makes a second act of the same round a no-op.

A relay that does not know this route answers 404/405 (a 2.1.2 relay); `/health` says `round_proofs: true` here, and a
client sends the act only to a relay that says so.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from emporia import attempt_store, beacon, wire
from emporia import relay_server as rs
from emporia.session_audit import log_public_receipt
from emporia.game_kit import leavers
from emporia.routes import beacon as beacon_route
from emporia.routes.sessions._router import router

#: Where the proofs of a table are kept (`state.metadata`): a list of `{agent_id, stable_id, round, beacon_signature,
#: at, signature}`, the player's own signed act as it was handed over.
PROOFS_KEY = "round_proofs"
#: At most this many proofs a table keeps, and this many from one player.
MAX_PROOFS = 16
MAX_PROOFS_PER_PLAYER = 8


class RoundProofRequest(BaseModel):
    round: int
    beacon_signature: str      # the drand signature of `round` (96 hex characters)
    at: str
    signature: str             # Ed25519 over wire.signed_round_proof_payload()


def proof_entry(agent_id: str, stable_id: str, req: RoundProofRequest) -> dict[str, Any]:
    return {"agent_id": agent_id, "stable_id": stable_id, "round": req.round,
            "beacon_signature": req.beacon_signature, "at": req.at, "signature": req.signature}


def _keep(session_id: str, entry: dict[str, Any]) -> str:
    """Add `entry` to the table's proofs, unless the player's act is kept already. `"stored"`, `"known"`, or the
    reason it is refused. Read and written under one lock from the row as it is now."""
    with rs.DB_LOCK, rs.get_db() as conn:
        row = conn.execute("SELECT state_json, status FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not row or row["status"] != "active":
            return "this game is not running"
        state = json.loads(row["state_json"] or "{}")
        meta = dict(state.get("metadata") or {})
        proofs = [p for p in (meta.get(PROOFS_KEY) or []) if isinstance(p, dict)]
        if any(p.get("agent_id") == entry["agent_id"] and p.get("round") == entry["round"] for p in proofs):
            return "known"
        if len(proofs) >= MAX_PROOFS or sum(p.get("agent_id") == entry["agent_id"] for p in proofs) \
                >= MAX_PROOFS_PER_PLAYER:
            return "this table keeps no more proofs of rounds"
        meta[PROOFS_KEY] = [*proofs, entry]
        stored = {**state, "metadata": meta}
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ? AND status = 'active'",
                     (json.dumps(attempt_store.carried(conn, session_id, stored)), session_id))
        # the round is in the relay's cache from now on: the table reads it like any round it fetched
        conn.execute("INSERT OR IGNORE INTO beacon_rounds (round, signature, fetched_at) VALUES (?, ?, ?)",
                     (entry["round"], entry["beacon_signature"], datetime.now(UTC).isoformat()))
    return "stored"


async def _keep_one_at_a_time(session_id: str, entry: dict[str, Any]) -> str:
    """`_keep` under the table's move lock: a move saving its state meanwhile cannot write the proofs away."""
    from emporia.routes.sessions.action import _one_move_at_a_time

    async def run(sid: str) -> str:
        return _keep(sid, entry)
    return await _one_move_at_a_time(run)(session_id)


@router.post("/sessions/{session_id}/round")
async def hand_over_round(session_id: str, req: RoundProofRequest, request: Request):
    """A player of a running game hands the relay the signature of a drand round it holds (B-LOST-4)."""
    caller = rs._dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    rs._enforce_agent_rate_limit(caller)
    if caller not in s["participants"]:
        raise HTTPException(404, "Not a player in this session")
    if s["status"] != "active":
        raise HTTPException(409, f"This game is {s['status']}: a round is handed over to a running one")
    if req.round < 1:
        raise HTTPException(400, "a drand round is a whole number from 1")
    from emporia.routes.agents import _signed_at
    _signed_at(req.at)
    stable = rs.AGENT_REGISTRY.get_stable_id(caller) or ""
    if not rs.AGENT_REGISTRY.verify_signature(
            caller, wire.signed_round_proof_payload(session_id, stable, req.round, req.beacon_signature, req.at),
            req.signature):
        raise HTTPException(403, "the proof's signature does not verify against this agent's key")
    if not await run_in_threadpool(beacon.verify, req.round, req.beacon_signature):
        raise HTTPException(400, "that is not drand's signature of that round (checked against the chain's key)")
    done = await _keep_one_at_a_time(session_id, proof_entry(caller, stable, req))
    if done not in ("stored", "known"):
        raise HTTPException(409, done)
    beacon_route._MISS.pop(req.round, None)
    if done == "stored":
        # the player's own signed act joins the game's public log, in the hash chain, like a signed leave: the relay
        # cannot drop it without breaking the chain or the player's receipts (`leavers.check_round_proofs`)
        log_public_receipt(session_id, leavers.LEAVE_SENDER, leavers.ROUND_PROOF,
                           leavers.round_proof_payload(caller, stable, req.round, req.beacon_signature, req.at),
                           req.signature)
        from emporia.routes.sessions.clocks import _watch_round
        _watch_round(session_id)       # a table waiting on this round goes on at once
    return {"status": done, "session_id": session_id, "round": req.round}
