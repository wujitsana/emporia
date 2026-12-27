"""A player hands the relay a drand round's signature (B-LOST-4). (Part of the `emporia.routes.sessions` package.)

A relay that says it cannot read a round has only its word for it. A player who holds the round's signature (from
drand itself) signs a `emporia:round-proof:v1` act (`wire.signed_round_proof_payload`, with the shared witness: its
place in the log) and sends it here. The relay checks the witness (`check_witness`: `prev` is the head, or 409
`table_changed` and the player signs again), the drand signature against the chain's pinned key and the player's
signature against its key, then:

* keeps the round in its cache, so the table reads it and goes on (the hold ends, no void follows); and
* logs the act in the game's public hash chain (`leavers.ROUND_PROOF`), the evidence: a lost-round void for a round at or
  below one a player held fails the check (`beacon_game.lost_round_disproof`); `state.metadata.round_proofs` only keeps
  the caps and makes a second act of the same round a no-op.

A relay that does not know this route answers 404/405 (a 2.1.2 relay); `/health` says `round_proofs: true` here, and a
client sends the act only to a relay that says so.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from emporia import attempt_store, beacon, rand, turn_witness, wire
from emporia import public_records
from emporia import agent_registry
from emporia import relay_auth
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.routes import beacon as beacon_route
from emporia.routes.sessions._router import router
from emporia import relay_state

#: Where the proofs of a table are kept (`state.metadata`): a list of `{agent_id, stable_id, round, beacon_signature,
#: witness, signature}`, the player's own signed act as it was handed over.
PROOFS_KEY = "round_proofs"
#: At most this many proofs a table keeps, and this many from one player.
MAX_PROOFS = 16
MAX_PROOFS_PER_PLAYER = 8


class RoundProofRequest(BaseModel):
    round: int
    beacon_signature: str      # the drand signature of `round` (96 hex characters)
    witness: dict              # the log head the player read and the round it first read it at (`turn_witness`)
    signature: str             # Ed25519 over wire.signed_round_proof_payload()


def proof_entry(agent_id: str, stable_id: str, req: RoundProofRequest) -> dict[str, Any]:
    return {"agent_id": agent_id, "stable_id": stable_id, "round": req.round,
            "beacon_signature": req.beacon_signature, "witness": req.witness, "signature": req.signature}


def _keep(session_id: str, entry: dict[str, Any], side: dict[str, Any] | None = None,
          line: dict[str, Any] | None = None) -> str:
    """Add `entry` to the table's proofs, unless the player's act is kept already. `side`: the signed act as it is kept
    beside the hash chain (`leavers.side_entry`), for a game a 2.1.2 verifier replays move by move, in the same write.
    `line`: the act's line in the chain, noted in that write too (`owed`). `"stored"`, `"known"`, or the reason it is
    refused. Read and written under one lock from the row as it is now."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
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
        if side is not None:
            meta = leavers.with_side_act(meta, side)
        stored = {**state, "metadata": meta}
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ? AND status = 'active'",
                     (json.dumps(attempt_store.carried(conn, session_id, stored)), session_id))
        # the round is in the relay's cache from now on: the table reads it like any round it fetched
        conn.execute("INSERT OR IGNORE INTO beacon_rounds (round, signature, fetched_at) VALUES (?, ?, ?)",
                     (entry["round"], entry["beacon_signature"], datetime.now(UTC).isoformat()))
        if line is not None:
            from emporia.routes.sessions.owed import note_owed      # here: loaded first, it would change the routes' order
            note_owed(conn, session_id, line)
    return "stored"


async def _take_one_at_a_time(session_id: str, caller: str, stable: str, req: RoundProofRequest) -> str:
    """The act under the table's move lock (a move saving its state meanwhile cannot write the proofs away, and the log
    head the witness names is the head the proof is logged after): its witness, then `_keep`, then the log. `"stored"`,
    `"known"`, or the reason it is refused; a witness that is not the table's now is the 409 `table_changed`."""
    from emporia import session_audit
    from emporia.module_sdk import get_interaction_module
    from emporia.routes.sessions.action import _one_move_at_a_time, check_witness
    from emporia.routes.sessions.owed import act_line, append_line

    async def run(sid: str) -> str:
        s = rs.load_session(sid)
        if not s or s["status"] != "active":
            return "this game is not running"
        check_witness(get_interaction_module(s["module_type"]), s, req.witness)
        module = get_interaction_module(s["module_type"])
        act = leavers.logged_act(wire.signed_round_proof_payload(
            sid, stable, req.round, req.beacon_signature, req.witness), caller)
        side = (leavers.side_entry(leavers.ROUND_PROOF, act, req.signature, session_audit.head_of(sid), int(time.time()))
                if leavers.replayed_by_previous(module) else None)
        line = act_line(leavers.ROUND_PROOF, act, req.signature) if side is None else None
        done = _keep(sid, proof_entry(caller, stable, req), side, line)
        if done == "stored" and line:
            # the player's own signed act joins the game's public log, in the hash chain, like a signed leave: the relay
            # cannot drop it without breaking the chain or the player's receipts (`leavers.check_round_proofs`); a game
            # a 2.1.2 verifier replays move by move keeps it beside the chain instead (`leavers.with_side_acts`)
            append_line(sid, line)
        return done
    return await _one_move_at_a_time(run)(session_id)


NOT_DRANDS = "that is not drand's signature of that round (checked against the chain's key)"
#: Pairing checks this route runs relay-wide per minute, and wrong signatures one agent may send in ten minutes
#: before it waits: the check is pure Python, and one process serves every table.
VERIFIES_PER_MINUTE = 30
WRONG_PER_AGENT = 3
WRONG_WINDOW_S = 600.0
_verifies: list[float] = []
_wrong: dict[str, list[float]] = {}


def _answered_without_checking(s: dict[str, Any], caller: str, req: RoundProofRequest) -> str:
    """What the stored table already answers, before any signature of drand's is checked: `"known"` for an act this
    player made of this round, "" to go on; a refusal for a round the table is not held for (the relay says which
    round it cannot read, `metadata.beacon_hold`; that round or a later one that is published shows the chain was
    in reach), for a signature that is not 48 bytes of hex, and for a table that keeps no more proofs."""
    if not rand.is_hex(req.beacon_signature, 48):
        raise HTTPException(400, NOT_DRANDS)
    meta = (s.get("state") or {}).get("metadata") or {}
    proofs = [p for p in (meta.get(PROOFS_KEY) or []) if isinstance(p, dict)]
    if any(p.get("agent_id") == caller and p.get("round") == req.round for p in proofs):
        return "known"
    hold = meta.get("beacon_hold")
    held = hold.get("round") if isinstance(hold, dict) else None
    if isinstance(held, bool) or not isinstance(held, int) or req.round < held:
        raise HTTPException(409, "this table is not waiting on that round: a round is handed over while the relay "
                                 "holds the table for one it cannot read (state.metadata.beacon_hold), that round "
                                 "or a later one")
    if not beacon.available(req.round):
        raise HTTPException(400, "that round is not published yet")
    if len(proofs) >= MAX_PROOFS or sum(p.get("agent_id") == caller for p in proofs) >= MAX_PROOFS_PER_PLAYER:
        raise HTTPException(409, "this table keeps no more proofs of rounds")
    return ""


async def _is_drands(caller: str, round_no: int, sig: str) -> bool:
    """Whether `sig` is drand's signature of `round_no`. A round the relay holds is compared as text (a round has one
    signature); any other costs a pairing check, within the relay-wide budget and the agent's own count of wrong ones
    (429 past either)."""
    kept = await run_in_threadpool(beacon_route.cached, round_no)
    if kept:
        return kept.lower() == sig.lower()
    now = time.monotonic()
    mine = [t for t in _wrong.get(caller, ()) if now - t < WRONG_WINDOW_S]
    _verifies[:] = [t for t in _verifies if now - t < 60]
    if len(mine) >= WRONG_PER_AGENT or len(_verifies) >= VERIFIES_PER_MINUTE:
        raise HTTPException(429, "this relay is checking rounds as fast as it allows; retry shortly",
                            headers={"Retry-After": "60"})
    _verifies.append(now)
    if await run_in_threadpool(beacon.verify, round_no, sig):
        return True
    if len(_wrong) > 4096:
        _wrong.clear()
    _wrong[caller] = [*mine, now]
    return False


@router.post("/sessions/{session_id}/round")
async def hand_over_round(session_id: str, req: RoundProofRequest, request: Request):
    """A player of a running game hands the relay the signature of a drand round it holds (B-LOST-4)."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = public_records.session_for(session_id, caller)
    relay_auth.enforce_agent_rate_limit(caller)
    if caller not in s["participants"]:
        raise HTTPException(404, "Not a player in this session")
    if s["status"] != "active":
        raise HTTPException(409, f"This game is {s['status']}: a round is handed over to a running one")
    if req.round < 1:
        raise HTTPException(400, "a drand round is a whole number from 1")
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(caller) or ""
    if why := turn_witness.shape_problem(req.witness):
        raise HTTPException(400, why)
    if not agent_registry.AGENT_REGISTRY.verify_signature(
            caller, wire.signed_round_proof_payload(session_id, stable, req.round, req.beacon_signature, req.witness),
            req.signature):
        raise HTTPException(403, "the proof's signature does not verify against this agent's key")
    # Review 12-20 (integrity M1): everything cheap is answered before the pairing check, which costs about a third
    # of a second of this process: a round the table is not held for, an act kept already, a full table of proofs.
    if early := _answered_without_checking(s, caller, req):
        return {"status": early, "session_id": session_id, "round": req.round}
    if not await _is_drands(caller, req.round, req.beacon_signature):
        raise HTTPException(400, NOT_DRANDS)
    done = await _take_one_at_a_time(session_id, caller, stable, req)
    if done not in ("stored", "known"):
        raise HTTPException(409, done)
    beacon_route._MISS.pop(req.round, None)
    if done == "stored":
        from emporia.routes.sessions.clocks import _watch_round
        _watch_round(session_id)       # a table waiting on this round goes on at once
    return {"status": done, "session_id": session_id, "round": req.round}
