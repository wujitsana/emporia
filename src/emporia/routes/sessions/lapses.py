"""A seat that ran out of time signs it (B-DUE-3). (Part of the `emporia.routes.sessions` package.)

A clock end is the relay's word. The one signature that can make it more is the timed-out seat's own: "the table waited on my
act at step N and I sent none" (`wire.signed_lapse_payload`, `emporia.lapse`). The seat sends it here once the game has ended
(its bridge, or its next tool call, only when the miss was its own); the relay checks that it is the seat's signature over this
game, and keeps it in `state.metadata.lapses`, one per seat, the first standing. It is NOT a move and NOT a table act: it goes
into no hash chain and no log (a 2.1.2 checker FAILs an act it does not know), and changes no draw, no result and no clock.
A reader that checks it (`verify`, the export check, `scripts/verify_beacon.py`) reads a timeout whose timed-out seat signed one
as "ok"; without it the timeout stays "unverified".

A relay that does not know this route answers 404/405 (a 2.1.2 or 2.1.3 relay); `/health` says `lapses: true` here, and a client
sends the act only to a relay that says it.

Three or more seats (B-DUE-5): a timeout lapse is kept under `state.metadata.lapses3` (`{agent_id: [entry, ...]}`: a seat may have
missed more than one act), never under `lapses`, where a reader of the previous release would meet it. The relay takes it only when
the rules name a miss of that seat's own (`lapse.marks_of`: the awaited seat of a clock end, or a seat of a phase that closed without
its act, at the round the entry names), refuses a second one for the same round, and keeps at most `MAX_PER_SEAT3` per seat. A client
sends a three-seat lapse only to a relay whose `/health` says `lapse3`. A void's lapse is kept under `lapses` at any seat count.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel

from emporia import lapse as lapse_rules
from emporia import agent_registry
from emporia import relay_auth
from emporia import relay_server as rs
from emporia import wire
from emporia.routes.sessions._router import router
from emporia import relay_state


class LapseRequest(BaseModel):
    ending: str       # "timeout" or "void"
    step: int         # the number of moves the table had
    round: int        # the drand round the act was due before (0: the relay's clock), or the lost round of a void
    at: str           # when it was signed (its key of that time checks it)
    signature: str    # Ed25519 over wire.signed_lapse_payload()


def keep_lapse(session_id: str, agent_id: str, ent: dict[str, Any]) -> str:
    """Add the seat's lapse to the table's metadata, the first one standing. `"stored"`, `"known"`, or why it is refused.
    Read and written under one lock from the row as it is now; the table is over, so no move writes its state meanwhile.
    A timeout of a table of three or more seats goes under `lapses3`, a list per seat, each miss once."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT state_json, status, participants_json FROM sessions WHERE session_id = ?",
                           (session_id,)).fetchone()
        if not row:
            return "no such game"
        if row["status"] != "completed":
            return f"this game is {row['status']}: a lapse is signed once it has ended"
        state = json.loads(row["state_json"] or "{}")
        meta = dict(state.get("metadata") or {})
        if len(json.loads(row["participants_json"] or "[]")) >= lapse_rules.MIN_SEATS3 and ent["ending"] == lapse_rules.TIMEOUT:
            kept3 = lapse_rules.stored3(meta)
            mine = kept3.get(agent_id, [])
            same = [e for e in mine if isinstance(e, dict) and e.get("round") == ent["round"]]
            if same:
                return "known" if same[0] == ent else "this seat has a lapse for that round already"
            if len(mine) >= lapse_rules.MAX_PER_SEAT3 or len(kept3) >= lapse_rules.MAX_LAPSES:
                return "this table keeps no more lapses"
            meta[lapse_rules.KEY3] = {**kept3, agent_id: [*mine, ent]}
        else:
            kept = lapse_rules.stored(meta)
            if agent_id in kept:
                return "known"
            if len(kept) >= lapse_rules.MAX_LAPSES:
                return "this table keeps no more lapses"
            meta[lapse_rules.KEY] = {**kept, agent_id: ent}
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                     (json.dumps({**state, "metadata": meta}), session_id))
    return "stored"


def miss_problem(session: dict[str, Any], agent_id: str, ent: dict[str, Any]) -> str:
    """Why a timeout lapse of a table of three or more seats is refused for what it says, or "": the rules name no miss of this
    seat's (`lapse.marks_of`, from the stored data: a wrong seat, a seat that did act, a game that reads none) or none at the
    round the entry names. The step is read against the signed log by the checker (a stale head credits nothing)."""
    marks = [m for m in lapse_rules.marks_of(session) if m.seat == agent_id]
    if not marks:
        return "the rules name no act of yours that this table waited on in vain, so there is no lapse of yours to keep"
    if not any(m.kind == lapse_rules.END or m.round == ent["round"] for m in marks):
        return f"none of the acts the rules name as missed by you was due before drand round {ent['round']}"
    return ""


@router.post("/sessions/{session_id}/lapse")
async def sign_lapse(session_id: str, req: LapseRequest, request: Request):
    """A seat of a finished game keeps its own signed word that the clock ended it while the seat was due to act (B-DUE-3)."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    relay_auth.enforce_agent_rate_limit(caller)
    if caller not in s["participants"]:
        raise HTTPException(404, "Not a player in this session")
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(caller) or ""
    ent = lapse_rules.entry(caller, stable, req.ending, req.step, req.round, req.at, req.signature)
    if why := lapse_rules.shape_problem(ent):
        raise HTTPException(400, why)
    if not agent_registry.AGENT_REGISTRY.verify_signature(
            caller, wire.signed_lapse_payload(session_id, stable, req.ending, req.step, req.round, req.at), req.signature):
        raise HTTPException(403, "the lapse's signature does not verify against this agent's key")
    if len(s["participants"]) >= lapse_rules.MIN_SEATS3 and req.ending == lapse_rules.TIMEOUT \
            and (why := miss_problem(s, caller, ent)):
        raise HTTPException(409, why)
    done = keep_lapse(session_id, caller, ent)
    if done not in ("stored", "known"):
        raise HTTPException(409, done)
    return {"status": done, "session_id": session_id}
