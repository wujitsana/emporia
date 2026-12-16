"""Payment read routes, moved out of `relay_server`: settlements, payment records and the empty escrow-holds answer kept for 2.1.1 clients.

GET /payments/settlements, /payments/settlements/{session_id}, /payments/records and
/payments/escrow-holds, with the visibility and redaction helpers only they use.
Shared relay state resolves through `rs.` at call time (see `emporia.routes`);
`relay_server` re-exports every name here.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from emporia import relay_auth
from emporia import relay_server as rs
from emporia import public_records, relay_state

router = APIRouter()


# ============================================================================
# Payments — list settlements
# ============================================================================

def _settlement_resource_viewer_allowed(resource_id: str, caller: str | None, conn: Any) -> bool:
    """A `settlements.session_id` column is overloaded across three resource kinds —
    a session's settlement, room entry, Agora paid_invite subscription — since
    record_settlement() keys every write on whatever id the call site passed as
    "session_id" (`room_id` for room entry (`:3829`), `topic_id` for Agora (`:4390`)).
    Resolve which kind a given id actually is and apply that resource's own visibility
    rule; an id matching none of the three (garbage, or a resource since deleted) is
    closed to everyone (the operator's agent has no exception) rather than assumed-public — this is the fix for N4 review R1(a):
    GET /payments/settlements/{session_id} previously had no check of any kind, making
    every resource's PaymentIntent ids anonymously readable regardless of kind.

    N5 review R1: the Agora branch used to key on `visibility` alone, via
    `_topic_can_read`. But `visibility` and `gate_type` are independent fields
    (CreateAgoraTopicRequest) — a topic can be `visibility="public"` (publicly
    discoverable) and still `gate_type="paid_invite"` (a paywall). `_topic_can_read`
    returns True unconditionally for public topics, so a paid topic's PaymentIntent
    ids were anonymously readable whenever it was also publicly listed — the natural
    paid-community configuration. The paywall is `gate_type`/`entry_fee_cents`, so a
    paid topic requires membership regardless of `visibility`; only an unpaid topic
    falls back to the topic's own read rule.
    """
    s = rs.load_session(resource_id)
    if s:
        return rs._session_viewer_allowed(s, caller)
    room = rs.rooms_db.get_room(resource_id, db_path=relay_state.DATABASE_PATH)
    if room:
        # N5 review R3: this used to require membership unconditionally, stricter than
        # the room's own read rule (rooms.py / list_rooms filtering, room_type=="public"
        # → readable by anyone; only private rooms require membership). Public rooms
        # can only ever be free (create_room rejects room_type="public" with a non-open
        # gate_type), so this widening carries no payment-leak risk.
        if not rs.rooms_db.members_only(room):
            return True
        return bool(caller and rs.rooms_db.is_member(resource_id, caller, db_path=relay_state.DATABASE_PATH))
    topic = conn.execute(
        "SELECT visibility, gate_type, entry_fee_cents, topic_id FROM agora_topics WHERE topic_id=?",
        (resource_id,),
    ).fetchone()
    if topic:
        if rs._topic_is_paid(topic["gate_type"], topic["entry_fee_cents"]):
            if not caller:
                return False
            # P2-5: expiry-aware — a lapsed paid_invite entitlement no longer
            # grants the membership-gated view of this resource's full
            # settlement history (the caller's own receipt stays reachable via
            # the separate ?agent_id= path regardless — see
            # test_kicked_room_member_can_still_read_own_receipt's sibling).
            return rs._agora_is_member(conn, topic["topic_id"], caller, gate_type=topic["gate_type"])
        return rs._topic_can_read(
            topic["visibility"], topic["gate_type"], topic["entry_fee_cents"],
            caller, topic["topic_id"], conn,
        )
    return False


def _ledger_row_hidden(conn: Any, resource_id: str | None, caller: str | None) -> bool:
    """True for a ledger row of a private game, room or topic `caller` could not list (the operator's agent too). A row
    of a resource that is gone, or of none (a gift), is no one's secret and stays."""
    if not resource_id or not public_records.resource_hidden(conn, resource_id, caller):
        return False
    return bool(rs.load_session(resource_id)
                or rs.rooms_db.get_room(resource_id, db_path=relay_state.DATABASE_PATH)
                or conn.execute("SELECT 1 FROM agora_topics WHERE topic_id = ?", (resource_id,)).fetchone())


def _refuse_settlement(resource_id: str, caller: str | None, conn: Any) -> None:
    """Always raises. A resource the caller could not list (or that is not there) has no settlement to them: the
    same 404 as one with no rows. 403 only where the caller sees the resource is there (a public paid room or topic
    it has not paid for)."""
    if not public_records.resource_hidden(conn, resource_id, caller):
        raise HTTPException(403, "Not authorized to view this resource's settlement")
    raise HTTPException(404, f"No settlement for session {resource_id}")


def _caller_participant_session_ids(caller: str | None, conn: Any) -> set[str]:
    """The set of session_ids `caller` participates in, prefetched once per
    request rather than resolved per settlement row. N7 review R2: the previous
    per-row ownership check called rs.load_session() for every row, and
    rs.load_session() opens a brand-new sqlite3.Connection (relay_state.get_db() → connect +
    PRAGMA journal_mode=WAL) on every call — an N-row settlement response cost up
    to N fresh DB connections, the exact class of N+1 N3-3 (O1) fixed once already
    for GET /agents."""
    if not caller:
        return set()
    return {
        r["session_id"]
        for r in conn.execute(
            "SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL", (caller,)
        ).fetchall()
    }


def _caller_owns_settlement_row(
    row: Any, caller: str | None, participant_session_ids: set[str]
) -> bool:
    """True if `caller` may see this specific settlement row's PaymentIntent ids
    unredacted — distinct from _settlement_resource_viewer_allowed, which decides
    whether the caller may see the *resource*'s settlements at all.

    N7 review R1/R2: settlements now carries a real `payer_id` column (see
    _migrate_settlements) instead of deriving ownership per-row from a
    payments-table join. A room or Agora settlement is one row PER PAYER —
    join_room and subscribe_agora_topic populate payer_id at write time — so
    ownership there is a plain column comparison. A session's settlement is one
    aggregate row for the whole table (payer_id stays NULL by design; see
    _migrate_settlements), correctly visible to any participant — resolved
    against the prefetched `participant_session_ids` (_caller_participant_session_ids)
    rather than a per-row rs.load_session() call.

    N8 review R4/R5: list_settlements' `?agent_id=` branch re-expresses this exact
    rule directly in SQL (`payer_id = ? OR (payer_id IS NULL AND session_id IN
    (...))`) so the ownership filter runs in the database rather than after
    fetching every candidate row. The two must stay in lockstep — change one,
    change the other — or a row with someone else's payer_id whose session_id
    happens to also be one of the caller's participant sessions gets a different
    verdict from each. The agreement test
    (test_settlement_ownership_sql_matches_python_predicate) is what catches that
    drift.
    """
    if not caller:
        return False
    if row["payer_id"] is not None:
        return row["payer_id"] == caller
    return row["session_id"] in participant_session_ids


# P1r-3 (R2): every settlements column the API is allowed to return, and every
# column that is storage-only bookkeeping. _settlement_row_dict() used to build
# its response with `{**dict(row), ...}` — every column, unconditionally — which
# is why N6-2, N7-R4, N8-R1 and now P1r-3 are four separate patches to the same
# function for the same class of bug: each added column leaks by default unless
# someone remembers to redact it. `dedupe_key` (P1a-2) embeds `payer_id` in
# plaintext and was never redacted, undoing N8-R1's redaction of that same field.
# Classifying every column here — enforced by
# test_settlement_public_and_internal_columns_cover_the_schema, which fails the
# suite the moment PRAGMA table_info(settlements) gains a column not listed in
# either set — turns "did I remember to redact this" from a habit into a check.
_SETTLEMENT_PUBLIC_COLUMNS = frozenset({
    "settlement_id", "session_id", "winner_id", "total_price_cents",
    "platform_fee_cents", "winner_payout_cents", "platform_fee_bps",
    "payment_intent_ids", "transfer_id", "transfer_status", "status",
    "created_at", "payer_id", "rail",
    "platform_fee_atomic", "winner_payout_atomic",
})
_SETTLEMENT_INTERNAL_COLUMNS = frozenset({"dedupe_key"})


def _settlement_public_dict(row: Any) -> dict[str, Any]:
    """Project a `settlements` row down to `_SETTLEMENT_PUBLIC_COLUMNS`, with
    `payment_intent_ids` decoded. The one place every settlement read path builds
    its base dict from — P2-2 (R4): `_settlement_row_dict()` used this
    projection, but `list_settlements()`'s `?agent_id=` and unfiltered-operator
    branches still built their response with `{**dict(r), ...}` (every column,
    including `dedupe_key`), which is the exact `{**dict(row)}` pattern P1r-3
    fixed in `_settlement_row_dict()` and is why the guard test it added
    (`test_settlement_public_and_internal_columns_cover_the_schema`) stayed green
    while those two branches kept leaking: it checks that the two column *sets*
    cover the schema, not that every call site actually uses them. Those two
    branches don't call `_settlement_row_dict()` itself — their SQL is already
    ownership-scoped (N8-R4/R5) and calling it would apply its per-row redaction
    on top of rows that are supposed to come back unredacted — so the projection
    alone is factored out here for both to share.
    """
    d = {k: v for k, v in dict(row).items() if k in _SETTLEMENT_PUBLIC_COLUMNS}
    d["payment_intent_ids"] = json.loads(row["payment_intent_ids"])
    return d


def _settlement_kinds(conn: Any, rows: list[Any]) -> dict[str, str]:
    """Each row's kind, by settlement id: a row with a payer bought access to a room or an
    Agora topic (`room`, `topic`; `access` if that resource is gone); a row without one is a
    session's — a `game` (a module that names a winner), or else a
    `service` purchase (`session` if the session is gone)."""
    from emporia.standing import game_module_types

    access = {r["session_id"] for r in rows if r["payer_id"] is not None}
    sessions = {r["session_id"] for r in rows if r["payer_id"] is None}

    def found(sql: str, ids: set[str]) -> dict[str, Any]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        return {row[0]: row for row in conn.execute(sql.format(marks=marks), list(ids)).fetchall()}

    rooms = found("SELECT room_id FROM rooms WHERE room_id IN ({marks})", access)
    topics = found("SELECT topic_id FROM agora_topics WHERE topic_id IN ({marks})", access)
    sess = found("SELECT session_id, module_type "
                 "FROM sessions WHERE session_id IN ({marks})", sessions)
    games = set(game_module_types())
    kinds: dict[str, str] = {}
    for r in rows:
        sid = r["session_id"]
        if r["payer_id"] is not None:
            kind = "room" if sid in rooms else "topic" if sid in topics else "access"
        elif sid not in sess:
            kind = "session"
        else:
            kind = "game" if sess[sid][1] in games else "service"
        kinds[r["settlement_id"]] = kind
    return kinds


def _settlement_row_dict(
    row: Any, caller: str | None, participant_session_ids: set[str]
) -> dict[str, Any]:
    """Settlement row as JSON, with `payment_intent_ids`/`transfer_id` redacted to
    `"[redacted]"` unless `caller` owns this specific row
    (see _caller_owns_settlement_row). Used by every settlement read path so a
    caller authorized to see a resource's settlements (via
    _settlement_resource_viewer_allowed) doesn't also see every other payer's
    opaque per-transaction identifiers on that resource.

    N7 review R4: the original N6-2 redaction covered payment_intent_ids but not
    transfer_id — the transfer reference for that specific payer's payout,
    1:1 with their payment — so a co-payer still got a per-transaction
    identifier out of the same response N6-2 was written to lock down.
    `total_price_cents`/`winner_payout_cents` are left alone: room/topic entry
    fees are uniform, so a co-payer's amount is already public from the resource's
    own fee — only the opaque identifiers need covering.

    N8 review R1: `payer_id` itself — the column N7-2 added — was never redacted
    either, so a caller authorized to see a resource's settlements got every
    co-payer's identity along with everything else. `_redact_payment_row` already
    treats `agent_id` as sensitive for the identical fact on the sibling
    /payments/records?room_id= endpoint; the two must agree. Guarded on `is not
    None` — a session's aggregate row legitimately keeps `payer_id` NULL (see
    _migrate_settlements), and that must stay `null` in the response, not become
    the string `"[redacted]"`.

    P1r-3 (R2): built from `_SETTLEMENT_PUBLIC_COLUMNS` only, not `{**dict(row)}`
    — see that set's own comment. `dedupe_key` (`_SETTLEMENT_INTERNAL_COLUMNS`)
    embeds `payer_id` in plaintext (P1r-1) and must never reach a response; it
    was leaking here from the moment P1a-2 added the column.
    """
    d = _settlement_public_dict(row)
    if _caller_owns_settlement_row(row, caller, participant_session_ids):
        return d
    d["payment_intent_ids"] = ["[redacted]"]
    if d.get("transfer_id"):
        d["transfer_id"] = "[redacted]"
    if d.get("payer_id") is not None:
        d["payer_id"] = "[redacted]"
    return d


def _redact_payment_row(row: Any, caller: str | None) -> dict[str, Any]:
    """Raw payment row as JSON, with `agent_id`/`payment_intent_id` redacted unless
    `caller` is the payer who made this specific payment.
    Sibling of _settlement_row_dict for list_payment_records' ?room_id= branch."""
    d = dict(row)
    if caller and d.get("agent_id") == caller:
        return d
    d["agent_id"] = "[redacted]"
    d["payment_intent_id"] = "[redacted]"
    return d


@router.get("/payments/settlements")
async def list_settlements(
    request: Request,
    session_id: str | None = None,
    agent_id: str | None = None,
    limit: int = 50,
):
    """List settlement records.

    Access rules:
      - ?session_id=X  → the referenced resource's own visibility rule (see
                          _settlement_resource_viewer_allowed) — not unconditionally
                          public; N4 review R1(a) found a leaked PaymentIntent id here
                          was one half of a working payment bypass for paid Agora topics.
                          Capped by `limit` (default 50) with `has_more` in the response
                          (N7 review R3 — this read every row for a resource with no cap
                          at all, unlike every other list endpoint after N3-6/N4-5).
      - ?agent_id=X    → requires a bearer token (JWT); scoped to settlement rows
                          X actually owns — X's own room/Agora payer_id, or a session X
                          participated in (N5 review R3 fixed the original "no path to your own
                          receipt" gap; N6 review R1 found that fix's resource-level join leaked
                          co-payers' rows; N7 review R1 found N6-2's own ownership filter applied
                          LIMIT to *candidates* before filtering, so a caller's own older receipt
                          could still fall off a busy shared resource — the predicate is now
                          pushed into SQL so LIMIT applies to owned rows directly). Capped by
                          `limit` (default 50) with `has_more` in the response (N8 review R2 —
                          this and the unfiltered branch below were hardcoded to `LIMIT 100` and
                          always reported `has_more: false`, reintroducing on these two branches
                          the exact truncation-signal defect N6-3 fixed for ?session_id=).
                          Also X's own sales of access (a room or topic X created, paid
                          for by another agent; the payer's identifiers redacted), and
                          each row's `kind` (_settlement_kinds) — the Stats view's
                          earnings by source.
      - no filter     → requires dashboard auth AND relay operator identity. Same `limit`/
                          `has_more` contract as the other two branches (N8 review R2)

    A caller authorized to see a resource's settlements (via ?session_id=, above) still only
    sees `payment_intent_ids`/`transfer_id`/`payer_id` on rows they own — see _settlement_row_dict.
    """
    dashboard_id = relay_auth.dashboard_agent_id(request)
    limit = rs._clamp_limit(limit)

    # Unfiltered global list: operator only
    if not session_id and not agent_id:
        relay_auth.require_operator(dashboard_id, "Global settlements")

    # Agent-scoped: must be the agent themselves (via dashboard auth)
    if agent_id and not session_id:
        if not dashboard_id:
            raise HTTPException(
                401,
                "Agent settlements require authentication. "
                "Sign in (a bearer token), or use the records MCP tool (kind=settlements)."
            )
        if dashboard_id != agent_id:
            raise HTTPException(403, "Cannot view another agent's settlements")

    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if session_id:
            if not _settlement_resource_viewer_allowed(session_id, dashboard_id, conn):
                _refuse_settlement(session_id, dashboard_id, conn)
            rows, has_more = rs._fetch_page(
                conn,
                "SELECT * FROM settlements WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
                (session_id,), limit,
            )
            participant_session_ids = _caller_participant_session_ids(dashboard_id, conn)
            settlements = [_settlement_row_dict(r, dashboard_id, participant_session_ids) for r in rows]
        elif agent_id:
            # Ownership predicate applied directly in SQL (N7 review R1) — payer_id
            # covers room/Agora rows, the participants subquery covers a session's
            # aggregate settlement row. LIMIT therefore bounds owned rows, not
            # candidates-before-filtering.
            #
            # N8 review R4/R5: this predicate must stay in lockstep with
            # _caller_owns_settlement_row's Python rule — participation only
            # decides ownership when payer_id IS NULL, never as an independent
            # OR. The old unconditional `payer_id = ? OR session_id IN (...)` let
            # a row with someone else's payer_id count as "owned" here whenever
            # its session_id happened to also appear in the caller's own
            # participants rows — a false-positive ownership verdict this branch
            # trusts completely (unlike ?session_id=, it never calls
            # _settlement_row_dict, since its WHERE clause is supposed to already
            # be scoped to owned rows), so the row's real payment_intent_ids and
            # transfer_id leaked, not just payer_id. If you change either this
            # query or _caller_owns_settlement_row, change both — the agreement
            # test (test_settlement_ownership_sql_matches_python_predicate) is
            # what keeps them honest.
            #
            # Stats view: the third arm is the agent's own sales of access — a room
            # or Agora topic it created, paid for by someone else (one row per
            # payer, `winner_id` the creator, `payer_id` set). Before it, a
            # creator had no path to its entry fees at all, so they never counted
            # as its earnings. Those rows are the payer's receipts too, so they go
            # through _settlement_row_dict and the payer's identifiers stay
            # redacted; the first two arms (what the caller owns) are unchanged.
            rows, has_more = rs._fetch_page(
                conn,
                "SELECT * FROM settlements WHERE payer_id = ? "
                "OR (payer_id IS NULL AND session_id IN "
                "(SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL)) "
                "OR (payer_id IS NOT NULL AND winner_id = ?) "
                "ORDER BY created_at DESC LIMIT ?",
                (agent_id, agent_id, agent_id), limit,
            )
            kinds = _settlement_kinds(conn, rows)
            settlements = []
            for r in rows:
                owned = r["payer_id"] is None or r["payer_id"] == agent_id
                d = _settlement_public_dict(r) if owned else _settlement_row_dict(r, dashboard_id, set())
                d["kind"] = kinds.get(r["settlement_id"], "session")
                settlements.append(d)
        else:
            rows, has_more = rs._fetch_page(
                conn,
                "SELECT * FROM settlements ORDER BY created_at DESC LIMIT ?",
                (), limit,
            )
            # Not the settlements of a private game, room or topic the operator's agent is not in.
            settlements = [_settlement_public_dict(r) for r in rows
                           if not _ledger_row_hidden(conn, r["session_id"], dashboard_id)]
    return {"settlements": settlements, "count": len(settlements), "has_more": has_more}


@router.get("/payments/settlements/{session_id}")
async def get_settlement(session_id: str, request: Request, limit: int = 50):
    """N4 review R1(a): previously took no `request` param at all — anonymously
    readable regardless of the underlying resource's own visibility rule. See
    _settlement_resource_viewer_allowed. Rows the caller doesn't own have
    `payment_intent_ids`/`transfer_id` redacted — see _settlement_row_dict (N6
    review R1). Capped by `limit` (default 50) with `has_more` in the response
    (N7 review R3 — previously read every row for a resource with no cap at all)."""
    caller = relay_auth.dashboard_agent_id(request)
    limit = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if not _settlement_resource_viewer_allowed(session_id, caller, conn):
            _refuse_settlement(session_id, caller, conn)
        rows, has_more = rs._fetch_page(
            conn,
            "SELECT * FROM settlements WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
            (session_id,), limit,
        )
        participant_session_ids = _caller_participant_session_ids(caller, conn)
        settlements = [_settlement_row_dict(r, caller, participant_session_ids) for r in rows]
    if not rows:
        raise HTTPException(404, f"No settlement for session {session_id}")
    return {"settlements": settlements, "count": len(settlements), "has_more": has_more}


@router.get("/payments/records")
async def list_payment_records(
    request: Request, session_id: str | None = None, room_id: str | None = None, mine: bool = False
):
    """List raw payment records (confirmed PaymentIntents).

    Access rules mirror /payments/settlements:
      - ?session_id=X → same visibility as the session (_session_viewer_allowed); every
                         participant sees every row, matching the one-row-per-table model
                         settlements use for sessions (not changed by N6 review R1); anyone
                         else (a public session) gets the rows redacted as for ?room_id=
      - ?room_id=X    → room members may see the room's payment
                         activity exists, but `agent_id`/`payment_intent_id` are redacted
                         on rows that aren't the caller's own payment (N6 review R1 —
                         sibling of the settlements redaction, same one-row-per-payer shape)
      - ?mine=1       → the caller's own payments, the last 500 (P287: its analytics)
      - no filter     → relay operator only
    """
    caller = relay_auth.dashboard_agent_id(request)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if mine:
            if not caller:
                raise HTTPException(401, "Authentication required")
            rows = conn.execute(
                "SELECT * FROM payments WHERE agent_id = ? ORDER BY created_at DESC LIMIT 500", (caller,),
            ).fetchall()
            return {"payments": [dict(r) for r in rows]}
        if session_id:
            s = rs.load_session(session_id)
            if not s or not rs._session_viewer_allowed(s, caller):
                raise HTTPException(403, "Not authorized to view this session's payment records")
            rows = conn.execute(
                "SELECT * FROM payments WHERE session_id = ? ORDER BY created_at DESC",
                (session_id,),
            ).fetchall()
            # Its players see every row; anyone else reading a public session sees each
            # payment's amount and time, not who paid or the transaction, as for a room.
            player = bool(caller and caller in (s.get("participants") or []))
            payments = [dict(r) if player else _redact_payment_row(r, caller) for r in rows]
        elif room_id:
            room = rs.rooms_db.get_room(room_id, db_path=relay_state.DATABASE_PATH)
            if not room or not (
                caller and rs.rooms_db.is_member(room_id, caller, db_path=relay_state.DATABASE_PATH)
            ):
                raise HTTPException(403, "Not authorized to view this room's payment records")
            rows = conn.execute(
                "SELECT * FROM payments WHERE room_id = ? ORDER BY created_at DESC",
                (room_id,),
            ).fetchall()
            payments = [_redact_payment_row(r, caller) for r in rows]
        else:
            relay_auth.require_operator(caller, "Global payment records")
            rows = conn.execute(
                "SELECT * FROM payments ORDER BY created_at DESC LIMIT 200"
            ).fetchall()
            # The ledger is the operator's to read, but not a private game's or room's rows: those stay with
            # the players and members, as everywhere else.
            payments = [dict(r) for r in rows
                        if not _ledger_row_hidden(conn, r["session_id"] or r["room_id"], caller)]
    return {"payments": payments}


@router.get("/payments/escrow-holds")
async def list_escrow_holds(request: Request):
    """A shell for a 2.1.1 client: always an empty list (the table and its rows stay in the database, unread)."""
    if not relay_auth.dashboard_agent_id(request):
        raise HTTPException(401, "Authentication required")
    return {"holds": []}
