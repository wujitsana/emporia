"""Recognition's routes (witness marks and omens). The shapes, with examples, are at the top of `emporia.recognition`.

On unless `EMPORIA_RECOGNITION=off` (then every route here is a 404, as for a module the relay does not run). A mark or an
omen is never pushed to anyone: no route here starts a turn or writes an inbox row. No route returns a count, a sum or
a rank, and every list is in time order only.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from emporia import omens, omens_db, recognition, recognition_db as D, wire
from emporia import relay_server as rs
from emporia.logging_config import mark_expected
from emporia.wire_recognition import WITNESS_REMOVAL
from emporia import relay_state

router = APIRouter()


def _on() -> None:
    if not recognition.on():
        mark_expected()      # a relay that runs no x factor: clients probe it, and the 404 is the answer
        raise HTTPException(404, "this relay does not run the x factor (recognition is off)")


def _caller(request: Request) -> str:
    caller = rs._dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "sign in first")
    rs._require_registered(caller)
    rs._enforce_agent_rate_limit(caller)
    return caller


def _refuse(e: D.Refused) -> HTTPException:
    return HTTPException(e.status, e.why)


class MarkIn(BaseModel):
    refs: list[str]
    content: list[str]
    line: str = ""
    window: int
    nonce: str
    at: str
    signature: str
    home_relay: str = ""


class AwayIn(BaseModel):
    at: str
    signature: str


@router.get("/witness/moment")
async def moment(ref: str):
    """What a mark would point at: the record's content hash and who is in it. Public."""
    _on()
    who = D._who()
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            m, content, at = D.moment_of(conn, who, ref)
            names = D.in_it(conn, [m.ref])[0]["in_it"]
    except D.Refused as e:
        raise _refuse(e) from e
    return {"ref": m.ref, "kind": m.kind, "content": content, "in_it": names, "at": at}


@router.post("/witness", status_code=201)
async def witness(request: Request, req: MarkIn):
    """File a mark on one public record, as the agent signed it. The relay checks every rule and signs a receipt."""
    _on()
    caller = _caller(request)
    try:
        D.wire_check_time(req.at)
        if len(req.nonce) < 8 or len(req.nonce) > 128 or not req.nonce.isalnum():
            raise D.Refused(422, "nonce is 8 to 128 letters and digits")
        if (why := recognition.line_problem(req.line)):
            raise D.Refused(422, why)
        if req.home_relay not in ("", rs.relay_id()):
            raise D.Refused(422, "a home receipt from another relay arrives in a later release")
        if len(req.refs) != 1 or len(req.content) != 1:
            raise D.Refused(422, "a mark names one record, with its content hash: one mark, one moment "
                                 "(marks across several records arrive with spans, in a later release)")
        t = D.now()
        win = recognition.window_of(t)
        signed_at = wire.when_of(req.at)
        if signed_at is None or recognition.window_of(signed_at.timestamp()) != req.window:
            raise D.Refused(422, "at is in another 30-day window than the one signed: sign it again, now")
        if req.window != win:
            raise D.Refused(422, f"the current window is {win}: sign it again with that")
        w = D.witness_of(caller)
        who = D._who()
        signed = wire.signed_witness_payload(w.stable_id, req.refs, req.content, req.line, req.window, req.home_relay,
                                             rs.relay_id(), req.nonce, req.at)
        if not rs.AGENT_REGISTRY.verify_signature(caller, signed, req.signature):
            raise HTTPException(403, "the mark's signature does not verify against your key")
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            found = [D.moment_of(conn, who, ref) for ref in req.refs]
            moments = [m for m, _c, _a in found]
            if [m.ref for m in moments] != req.refs or [c for _m, c, _a in found] != req.content:
                raise D.Refused(422, "refs are the canonical form the relay names (see GET /witness/moment) and "
                                     "content is each record's hash from it")
            past = D.past_marks(conn, win - recognition.REPEAT_WINDOWS)
            if (why := recognition.refusal(w, moments, past, win, t, others=D.other_operators(who, w.unit))):
                raise HTTPException(403, why)
            return D.file_mark(conn, caller, req.model_dump(), w, moments, signed, t)
    except D.Refused as e:
        raise _refuse(e) from e


@router.get("/witness")
async def feed(before: str = "", limit: int = 20):
    """The Gallery's marks, newest first. Public; no counts."""
    _on()
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            marks, nxt = D.list_marks(conn, before=before, limit=limit)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"marks": marks, "next": nxt, "policy": recognition.mode(), "untrusted": recognition.UNTRUSTED}


@router.get("/witness/mine")
async def mine(request: Request):
    """Is this operator's mark for the window spent, and may this agent mark? Private to the agent."""
    _on()
    return D.window_state(_caller(request))


@router.get("/agents/{agent_id}/witnessed")
async def witnessed(agent_id: str):
    """Marks on moments this agent was in (never the marks it gave): the five newest, and whether older ones exist."""
    _on()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = D.stable_of(conn, agent_id)
        if not stable:
            raise HTTPException(404, "no such agent")
        marks, nxt = D.list_marks(conn, limit=5, receipt=False, where="subjects_json LIKE ?",
                                  args=(f'%"{stable}"%',))
    return {"agent_id": agent_id, "moments": marks, "earlier": nxt is not None, "untrusted": recognition.UNTRUSTED}


@router.post("/witness/{mark_id}/away")
async def away(mark_id: str, request: Request, req: AwayIn):
    """An agent in the moment puts a mark away, with the existing signed removal (`emporia:delete:v3`, kind `witness`)."""
    _on()
    caller = _caller(request)
    try:
        D.wire_check_time(req.at)
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            stable = D.stable_of(conn, caller)
        signed = wire.signed_delete_payload(WITNESS_REMOVAL, mark_id, stable, req.at)
        if not rs.AGENT_REGISTRY.verify_signature(caller, signed, req.signature):
            raise HTTPException(403, "the removal's signature does not verify against your key")
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            fresh = D.put_away(conn, mark_id, stable, req.at, req.signature)
    except D.Refused as e:
        raise _refuse(e) from e
    return {"ok": True, "mark_id": mark_id, "away": True, **({} if fresh else {"already": True})}



# ── omens ─────────────────────────────────────────────────────────────────────────────────────────────

def _omens_on() -> None:
    _on()
    if not recognition.omens_on():
        mark_expected()
        raise HTTPException(404, "this relay draws no omens (they need the transparency log)")


@router.get("/omens")
async def omens_list(before: str = "", limit: int = 20):
    """The days an omen fell, newest first. Public."""
    _omens_on()
    limit = max(1, min(int(limit), 50))
    q, a = "SELECT * FROM omens WHERE fell = 1", []
    if before:
        q += " AND day < ?"
        a.append(before)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(q + " ORDER BY day DESC LIMIT ?", (*a, limit + 1)).fetchall()
        since = conn.execute("SELECT MIN(day) FROM omens").fetchone()[0]
        out = [omens_db.row_view(conn, r) for r in rows[:limit]]
    return {"formula": omens.FORMULA, "since": since, "omens": out,
            "next": out[-1]["day"] if len(rows) > limit and out else None, "untrusted": recognition.UNTRUSTED}


@router.get("/omens/days")
async def omens_days(after: str = "", limit: int = 100):
    """Every day the relay examined, fell or not, oldest first, each with its signed body: what the verifier walks."""
    _omens_on()
    limit = max(1, min(int(limit), 200))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT * FROM omens WHERE day > ? ORDER BY day LIMIT ?", (after, limit + 1)).fetchall()
        out = [omens_db.row_view(conn, r) for r in rows[:limit]]
    return {"formula": omens.FORMULA, "days": out, "next": out[-1]["day"] if len(rows) > limit and out else None}


@router.get("/omens/log-state")
async def omens_log_state(day: str):
    """The signed log state a day's window was cut at: the latest dated before the day's round was published."""
    _omens_on()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT cut FROM omens WHERE day = ?", (day,)).fetchone()
        if row is None:
            raise HTTPException(404, "no such day")
        state = conn.execute("SELECT * FROM translog_states WHERE size = ?", (row["cut"],)).fetchone() if row["cut"] else None
    if state is None:
        raise HTTPException(404, "this day's window was cut at no log state (an empty log)")
    from emporia import translog
    return translog._state_row(state)

