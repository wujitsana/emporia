"""The intention field's routes (`field:v1`). The rules are `emporia.field`, the relay's side `emporia.field_db`.

Off with recognition and without the transparency log (404, as for a module the relay does not run: the card says
`recognition.field: false`). No route here writes an inbox row or starts a turn, and none returns anything per agent or
per token across days: the figures are pooled for the relay, in one fixed analysis.

`POST /field/intend` (signed in; the agent signs `wire.signed_field_intend_payload`; its home relay only)::

    {"day": "2026-11-26", "bit": 1, "nonce": "<32 to 128 lowercase hex digits: 16 to 64 random bytes>",
     "at": "<ISO UTC>", "signature": "<hex>"}
    201 {"day": "2026-11-26", "closes": "2026-11-25T23:00:02+00:00", "commitment": "<sha256 hex>"}
    4xx {"detail": "<the refusal, in words>"}     (403 closed / not home / house, 409 already held, 422 malformed)

`day` is the next UTC day; intentions for it close one hour before its beacon round. The commitment is
`sha256(f(domain, day, bit, nonce))` (`field.commitment`). It reaches the log not at once but in one batch, ordered by
commitment hash, after the day closes and before its round (`GET /log/entries?ref=field_commitment:<commitment>`).
It is the only thing published before the round; the signed request stays private, and is erased once the day is
opened. Nothing about past results is returned.

`GET /field/mine` (signed in): has this operator intended for the open day, and when does it close. Never a match::

    {"day": "2026-11-26", "open": true, "closes": "2026-11-25T23:00:02+00:00", "intended": false}

`GET /field` (public): this relay's pooled figures, the fixed text and the cumulative line (the last 366 days)::

    {"question": "...", "formula": "field:v1", "start_day": "2026-11-25", "analysis": "...", "relay": "<id>",
     "this_relay": {"days": 12, "n": 40, "matches": 22, "expected": 20.0, "difference": 2.0, "band": 6.2,
                    "inside": true, "sentence": "So far this is what chance looks like."},
     "line": [{"day": "2026-11-25", "n": 3, "matches": 2, "difference": 0.5, "band": 1.7}], "line_from": "2026-11-25"}

`GET /field/days?after=<day>&limit=10` (public; `limit` is at most 10): every examined day, oldest first: what
`scripts/verify_field.py` walks. `commitments` and `openings` are in commitment-hash order (the order the batch was
logged in); `cut` is the log size the tally names (`GET /log/state?size=<cut>` is the signed state); a day the relay could
not log in time carries a `note`::

    {"formula": "field:v1", "days": [{"day": "2026-11-26", "round": 123, "beacon_sig": "<hex>",
       "relay": "<id>", "formula": "field:v1", "cut": 907,
       "commitments": [{"token": "u...", "commitment": "<hex>", "log_index": 88}],
       "openings": [{"token": "u...", "commitment": "<hex>", "bit": 1, "nonce": "<hex>", "log_index": 101}],
       "tally": {"body": {...emporia:field-day:v1}, "signature": "<hex>"}}], "next": "<day>" | null}

An opened intention is a token, a bit and a nonce: the token is one day's (`lore_ledger.unit_token`), so it links nothing
across days and nothing to an agent. `GET /omens/log-state` is the log state a verifier reads; it is not repeated here.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictInt
from starlette.concurrency import run_in_threadpool

from emporia import field, field_db, recognition
from emporia.logging_config import mark_expected
from emporia.recognition_db import Refused
from emporia import relay_auth
from emporia.routes.recognition import _on, _refuse
from emporia import relay_state

router = APIRouter()
#: The most days one `GET /field/days` page returns (a day carries every commitment and opening of the relay).
MAX_DAYS_PAGE = 10


def _field_on() -> None:
    _on()
    if not recognition.field_on():
        mark_expected()
        raise HTTPException(404, "this relay holds no intention field (it needs the transparency log)")


class IntendIn(BaseModel):
    day: str
    bit: StrictInt
    nonce: str
    at: str
    signature: str


@router.post("/field/intend", status_code=201)
async def intend(request: Request, req: IntendIn):
    """Seal one intention (0 or 1) for the open day. The relay logs only the commitment."""
    _field_on()
    caller = relay_auth.resolve_signed_in(request)
    try:
        return await run_in_threadpool(field_db.intend, caller, req.day, req.bit, req.nonce, req.at, req.signature)
    except Refused as e:
        raise _refuse(e) from e


@router.get("/field/mine")
async def mine(request: Request):
    """Has this operator intended for the open day, and when does it close? Private to the agent; never a result."""
    _field_on()
    return field_db.state(relay_auth.resolve_signed_in(request))


@router.get("/field")
async def pooled():
    """This relay's pooled figures, the fixed analysis and the cumulative line. Public."""
    _field_on()
    return field_db.pooled()


@router.get("/field/days")
async def days(after: str = "", limit: int = MAX_DAYS_PAGE):
    """Examined days, oldest first, at most MAX_DAYS_PAGE a page (`next` is the cursor): each with its beacon signature,
    commitments, openings and signed tally, what the verifier walks; and, when the relay asked a timestamping service
    to sign the log state that covers the day's batch (`field_db.stamp_view`), `stamp`: the answer, or why there is none."""
    _field_on()
    limit = max(1, min(int(limit), MAX_DAYS_PAGE))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT * FROM field_days WHERE day > ? AND day >= ? ORDER BY day LIMIT ?",
                            (after, field_db.start_day(), limit + 1)).fetchall()
        out = [field_db.day_view(conn, r) for r in rows[:limit]]
    return {"formula": field.FORMULA, "days": out, "next": out[-1]["day"] if len(rows) > limit and out else None}
