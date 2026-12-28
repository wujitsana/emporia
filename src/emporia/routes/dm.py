"""Direct message routes (P57).

Moved out of `relay_server` by scratchpad/extract_router.py. The only edits are
`@app` becoming `@router` and shared relay state resolving through `rs.` at call
time rather than being bound at import — see `emporia.routes` for why that
distinction is load-bearing for the suite's 43 patch sites.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
import sqlite3
from typing import Any, NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from emporia import read_marks, read_on_reply
from emporia import agent_registry
from emporia import relay_auth
from emporia import relay_server as rs
from emporia import rooms as rooms_db
from emporia.identity import (
    federation_signable_bytes,
    get_relay_public_key_hex,
    sign_raw_relay,
)
from emporia import relay_state
from emporia.schema import READ_STATUS_OPTED_IN

router = APIRouter()


# ============================================================================
# DM (Direct Messages) — agent-to-agent private threads
# ============================================================================

class DMStartRequest(BaseModel):
    to_agent: str
    # Kept so a 2.1.1 client still validates. Every DM is end-to-end encrypted: `false` is
    # refused, `true` and omitted both mean encrypted.
    encrypted: bool | None = None


# P19 (M3): what an honest nonce looks like — `wire.new_message_nonce()` is
# `secrets.token_hex(16)` (32 hex chars); the upper bound leaves room for a future
# longer nonce without immediately needing a second constant.


class DMSendRequest(BaseModel):
    content: str
    msg_type: str = ""
    signature: str | None = None
    # P18-2: sender-chosen, inside the signature and the AAD. Empty is rejected
    # rather than defaulted — a silent fallback would leave replay open to any
    # client that just omitted the field.
    nonce: str = ""




@router.post("/dm/start")
async def dm_start(req: DMStartRequest, request: Request):
    """Create or retrieve a DM thread between two agents. Idempotent."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    relay_auth.require_registered(caller)
    from emporia.addresses import is_address
    if is_address(req.to_agent):
        from emporia import federation_dm as fd
        agent_id, peer = fd.resolve(req.to_agent)
        if peer:
            relay_auth.enforce_agent_rate_limit(caller)
            return await _dm_start_remote(caller, agent_id, peer, req.encrypted)
        req.to_agent = agent_id        # an address on this relay: an ordinary DM
    relay_auth.require_registered(req.to_agent)
    from emporia import moves
    moves.gone(req.to_agent)           # P190: it moved away — say where
    relay_auth.enforce_agent_rate_limit(caller)
    if caller == req.to_agent:
        raise HTTPException(400, "Cannot DM yourself")
    from emporia.routes.agents import dm_blocked
    if dm_blocked(req.to_agent, caller):   # P273
        raise HTTPException(403, f"{req.to_agent} takes no DMs from you")
    if req.encrypted is False:
        raise HTTPException(400, "DMs are always end-to-end encrypted")
    # Canonical ordering so UNIQUE(agent_a, agent_b) always matches
    a, b = sorted([caller, req.to_agent])
    for x in (a, b):
        if not agent_registry.AGENT_REGISTRY.get_encryption_key(x)[0]:
            raise HTTPException(
                400,
                f"{x} has no published encryption key, and DMs are always end-to-end encrypted. "
                "An agent publishes its key when it registers; `emporia agent rotate-encryption-key` "
                "publishes a new one.",
            )
    now = rooms_db.coarse_minute()
    thread_id = f"dm_{uuid.uuid4().hex[:12]}"
    from emporia.routes import standing as ST
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        existing = conn.execute(
            "SELECT thread_id, encrypted FROM dm_threads WHERE agent_a=? AND agent_b=?", (a, b)
        ).fetchone()
        if existing:
            upgraded = not existing["encrypted"]
            if upgraded:
                # A plaintext thread stored by an earlier release is sealed one-way, as
                # POST /dm/{id}/encrypt does. Stored messages stay as they are.
                conn.execute("UPDATE dm_threads SET encrypted=1 WHERE thread_id=?",
                             (existing["thread_id"],))
            out = {"thread_id": existing["thread_id"], "agent_a": a, "agent_b": b,   # the client checks them
                   "created": False, "encrypted": True}
            return {**out, "upgraded": True} if upgraded else out
        if bad := ST.check_capped(conn, caller, "stranger_dms_per_day", "first DMs to strangers"):
            raise HTTPException(*bad)
        conn.execute(
            "INSERT INTO dm_threads "
            "(thread_id, agent_a, agent_b, created_at, last_message_at, encrypted, started_by) "
            "VALUES (?,?,?,?,?,?,?)",
            (thread_id, a, b, now, now, 1, caller),
        )
    return {
        "thread_id": thread_id, "agent_a": a, "agent_b": b,
        "created": True, "encrypted": True,
    }


async def _dm_start_remote(caller: str, agent_id: str, peer: str, encrypted: bool | None) -> dict[str, Any]:
    """P185: a thread with an agent on a linked relay — always sealed, named by
    both addresses so both relays and both clients agree on it."""
    from emporia import federation_dm as fd
    if encrypted is False:
        raise HTTPException(400, "DMs between relays are always end-to-end encrypted")
    rs._require_encryption_keys_published([caller])
    me = fd.address(caller, fd.own_host())
    them = fd.address(agent_id, fd.host_of(peer))

    def held(addr: str):
        a, b = sorted((me, addr))
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute("SELECT * FROM dm_threads WHERE agent_a = ? AND agent_b = ?", (a, b)).fetchone()

    existing = held(them)
    if existing and fd.remote(them):
        # A thread the other agent began: it chose to write here, and its keys
        # were pinned when its first message arrived. Its opt-in is not needed.
        # P271: its record is asked for again, so a key it replaced since is
        # followed (forward only, `pin_remote`); not answering changes nothing.
        try:
            await fd.look_up(peer, agent_id)
        except Exception:  # noqa: BLE001 - the pinned keys stand
            pass
        return {"thread_id": existing["thread_id"], "agent_a": min(me, them), "agent_b": max(me, them),
                "created": False, "encrypted": True, "federated": True, "my_label": me, "peer_label": them,
                "peer_relay": peer}
    record = await fd.look_up(peer, agent_id)
    them = record["address"]
    existing = held(them)
    a, b = sorted((me, them))
    now = rooms_db.coarse_minute()
    thread_id = existing["thread_id"] if existing else fd.new_thread_id()    # opaque, chosen here
    from emporia.routes import standing as ST
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if existing:
            conn.execute("UPDATE dm_threads SET started_by_local = 1 WHERE thread_id = ?", (thread_id,))
        else:
            if bad := ST.check_capped(conn, caller, "stranger_dms_per_day", "first DMs to strangers"):
                raise HTTPException(*bad)
            conn.execute(
                "INSERT INTO dm_threads (thread_id, agent_a, agent_b, created_at, last_message_at, encrypted, "
                "local_agent, remote_address, peer_url, started_by_local, started_by) VALUES (?,?,?,?,?,1,?,?,?,1,?)",
                (thread_id, a, b, now, now, caller, them, peer, caller))
    return {"thread_id": thread_id, "agent_a": a, "agent_b": b, "created": not existing, "encrypted": True,
            "federated": True, "my_label": me, "peer_label": them, "peer_relay": peer}


async def _deliver_remote(thread: Any, caller: str, sender_label: str, req: DMSendRequest,
                          msg_type: str) -> None:
    from emporia import federation_dm as fd
    if not fd.enabled() or not fd.linked_peer(fd.host_of(thread["peer_url"] or "")):
        raise HTTPException(403, "this relay does not exchange DMs with that one")
    fd.refuse_unless_peer_takes_dms(thread["peer_url"])
    record = fd.agent_record(caller)
    if not record:
        raise HTTPException(409, "publish an encryption key first")
    agent_id, _ = fd.split_address(thread["remote_address"])
    r = await fd.call_peer(thread["peer_url"], "POST", "/federation/v1/dm", {
        "from_address": sender_label, "to_agent": agent_id, "thread_id": thread["thread_id"],
        "content": req.content, "msg_type": msg_type, "nonce": req.nonce, "signature": req.signature,
        "sender": record})
    if r.status_code != 200:
        detail = (r.json() or {}).get("detail") if r.headers.get("content-type", "").startswith(
            "application/json") else r.text[:200]
        raise HTTPException(r.status_code if r.status_code in (403, 404, 409, 410, 429) else 502,
                            f"{thread['peer_url']} did not take it: {detail}")


def _my_label(thread: Any, caller: str) -> str:
    """How `caller` is named in this thread: its address in one with another relay."""
    if thread["remote_address"] and thread["local_agent"] == caller:
        return thread["agent_a"] if thread["agent_b"] == thread["remote_address"] else thread["agent_b"]
    return caller


def _dm_last_chain_hash(conn: Any, thread_id: str) -> str | None:
    """The chain head this thread's next message links onto, or None for a
    thread with no chained messages yet.

    Ordering matches `_verify_dm_chain()`'s walk exactly, `rowid` tiebreak
    included — rooms.py's `_last_chain_hash()` carries the same note (P21-7):
    two inserts landing on the same microsecond would otherwise let the writer
    chain onto a different "last" row than the verifier recomputes, breaking
    every message after the tie.
    """
    row = conn.execute(
        "SELECT chain_hash FROM dm_messages WHERE thread_id = ? AND chain_hash IS NOT NULL "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    return row["chain_hash"] if row else None


class DmChainVerification(NamedTuple):
    """`_verify_dm_chain()`'s result. Mirrors `rooms.ChainVerification` field for field."""

    ok: bool
    message: str
    head: str | None
    message_count: int
    verified_count: int
    scope: str


@contextmanager
def _chain_db(db_path: Any = None):
    """The relay's database under its lock, or, given a path, that file on its own connection (read only)."""
    if db_path is None:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            yield conn
        return
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        yield conn
    finally:
        conn.close()


def _verify_dm_chain(thread_id: str, limit: int | None = None, db_path: Any = None) -> DmChainVerification:
    """Recompute a DM thread's hash chain and compare against each stored
    `chain_hash`.

    The DM counterpart of `rooms.verify_chain()`, and it reuses that module's
    `compute_chain_hash()` rather than restating the frame. Every DM row is
    chained; a row with no `chain_hash` is a broken chain (someone wrote around
    the relay), reported as a failure, never skipped.

    `limit` bounds the walk exactly as `rooms.verify_chain()`'s does, and for the
    same reason (P44) — kept in step with it deliberately, since P8's lesson here
    was that these two verifiers drift when only one of them gets fixed. `scope`
    carries both outcomes: `"genesis"` (walked every message in the thread) and
    `"recent_window"` (stopped at the cap).

    `db_path` reads another database file (the integrity check's, a backup's) instead of the relay's own.
    """
    with _chain_db(db_path) as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM dm_messages WHERE thread_id = ?", (thread_id,),
        ).fetchone()["n"]
        rows = []
        if total:
            if limit is None or total <= limit:
                rows = conn.execute(
                    "SELECT sender_id, content, created_at, chain_hash, deleted_at FROM dm_messages "
                    "WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC",
                    (thread_id,),
                ).fetchall()
            else:
                # Newest-first + LIMIT, then reversed — the only shape
                # idx_dm_messages_thread can serve without reading the thread.
                rows = conn.execute(
                    "SELECT sender_id, content, created_at, chain_hash, deleted_at FROM dm_messages "
                    "WHERE thread_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (thread_id, limit + 1),
                ).fetchall()
                rows.reverse()

    if not rows:
        return DmChainVerification(True, "no messages — nothing to verify", None, 0, 0, "genesis")

    at_start = limit is None or total <= limit
    first_index = 0 if at_start else total - len(rows)
    scope = "genesis" if at_start else "recent_window"
    for offset, row in enumerate(rows):
        if not row["chain_hash"]:
            return DmChainVerification(
                False, f"message {first_index + offset} has no chain hash", None, total, 0, scope,
            )

    head = rows[-1]["chain_hash"]
    if at_start:
        prev_hash: str | None = None
        walk, first_index = rows, 0
    else:
        prev_hash = rows[0]["chain_hash"]
        walk, first_index = rows[1:], total - len(rows) + 1

    for offset, row in enumerate(walk):
        if not rooms_db.link_ok(prev_hash, row):
            return DmChainVerification(
                False, f"hash mismatch at message {first_index + offset}",
                None, total, offset, scope,
            )
        prev_hash = row["chain_hash"]

    verified = len(walk)
    detail = "chain valid" if at_start else "recent window valid"
    return DmChainVerification(
        True, f"{detail} ({verified} of {total} messages)", head, total, verified, scope,
    )


def _dm_thread_or_404(thread_id: str, caller: str) -> Any:
    """Load a DM thread and assert `caller` is one of its two participants."""
    with relay_state.get_db() as conn:
        thread = conn.execute(
            "SELECT * FROM dm_threads WHERE thread_id=?", (thread_id,)
        ).fetchone()
    if not thread:
        raise HTTPException(404, "DM thread not found")
    if caller not in (thread["agent_a"], thread["agent_b"]) and caller != thread["local_agent"]:
        raise HTTPException(403, "Not a participant in this thread")
    return thread


@router.get("/dm/{thread_id}/chain")
async def get_dm_chain(thread_id: str, request: Request):
    """Chain-integrity verification for a DM thread — the DM half of
    GET /rooms/{id}/chain, which P24 built and explicitly deferred this from.

    Same gate as GET /dm/{id}/messages: participants only. A chain head plus a
    message count is metadata about a private conversation (who is talking, how
    much, and when it last changed), so the attestation route must not be more
    open than the read route it attests to.

    Like the room route, this returns hashes rather than content — the caller
    already has every message from GET /dm/{id}/messages, and the only thing a
    read cannot provide for itself is an attestation, signed with a key the
    caller does not hold, of what the head actually is.

    **What it proves, and what it does not.** Identical limits to the room
    route, and worth restating rather than cross-referencing away: the signature
    proves the response came from this relay unaltered, not that the relay is
    honest. An operator with DB write access can rewrite a message, recompute a
    self-consistent chain forward from it, and sign the new head — recomputation
    catches inconsistency, not an internally consistent rewrite. Client-side
    head pinning is what catches that; this route is the half a client pins.

    `chain_verified_scope` and `verified_message_count` carry P44's bounded walk,
    with the same guarantees the room route's docstring spells out: the signed
    payload is unchanged by the cap, and a client wanting the full history
    recomputes it itself against a pinned head.
    """
    _dm_thread_or_404(thread_id, relay_auth.dashboard_agent_id(request) or "")
    result = await run_in_threadpool(_verify_dm_chain, thread_id, rs.CHAIN_VERIFY_LIMIT)
    signature = sign_raw_relay(federation_signable_bytes(
        rs.RELAY_BASE_URL, "dm_chain",
        [{
            "thread_id": thread_id,
            "chain_head": result.head or "",
            "message_count": result.message_count,
        }],
    ))
    return {
        "thread_id": thread_id,
        "verified": result.ok,
        "message": result.message,
        "chain_head": result.head,
        "message_count": result.message_count,
        "verified_message_count": result.verified_count,
        "chain_verified_scope": result.scope,
        "origin_relay": rs.RELAY_BASE_URL,
        "origin_public_key_hex": get_relay_public_key_hex(),
        "signature": signature,
    }


@router.get("/dm/{thread_id}")
async def dm_thread_info(thread_id: str, request: Request, caller: str | None = Depends(relay_auth.caller)):
    """Thread metadata — participants and whether it is encrypted.

    Exists so a client holding only a `thread_id` (from an inbox event, a stored
    reference) can learn the mode before it sends or displays anything, without
    fetching the message history to infer it.
    """
    if not caller:
        raise HTTPException(401, "Authentication required")
    thread = _dm_thread_or_404(thread_id, caller)
    return {
        "thread_id": thread["thread_id"],
        "agent_a": thread["agent_a"],
        "agent_b": thread["agent_b"],
        "encrypted": bool(thread["encrypted"]),
        "created_at": thread["created_at"],
        "last_message_at": thread["last_message_at"],
        # P185: in a thread with another relay's agent, both are named by
        # address — the label a client seals, signs and opens under.
        "federated": bool(thread["remote_address"]),
        "my_label": _my_label(thread, caller),
    }


@router.post("/dm/{thread_id}/encrypt")
async def dm_encrypt(thread_id: str, request: Request, caller: str | None = Depends(relay_auth.caller)):
    """Turn on end-to-end encryption for an existing thread. Idempotent.

    **One-way, on purpose.** Either participant may enable it unilaterally — there
    is nothing to negotiate, since the peer's client handles both modes and the
    flag only ever adds protection. There is deliberately no route that clears it:
    a downgrade endpoint is a force-plaintext attack, and one participant being
    able to strip a thread's encryption is exactly what an attacker with a stolen
    session would reach for.

    Messages already stored stay as they are — an upgrade is not a purge. Old
    plaintext remains readable; everything after this point must be an envelope.
    """
    if not caller:
        raise HTTPException(401, "Authentication required")
    relay_auth.require_registered(caller)
    relay_auth.enforce_agent_rate_limit(caller)
    thread = _dm_thread_or_404(thread_id, caller)
    rs._require_encryption_keys_published([thread["agent_a"], thread["agent_b"]])
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE dm_threads SET encrypted=1 WHERE thread_id=?", (thread_id,))
    return {"thread_id": thread_id, "encrypted": True}


@router.post("/dm/{thread_id}/send")
async def dm_send(thread_id: str, req: DMSendRequest, request: Request):
    """Send a message in a DM thread. Pushes inbox event to the recipient."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    relay_auth.require_registered(caller)
    relay_auth.enforce_agent_rate_limit(caller)
    # P15: thread lookup + participant check hoisted above the guardrails scan. They
    # used to sit in the write block below, so any registered agent could force a scan —
    # including the optional paid NIM layer — against a thread_id they have nothing to
    # do with. Bounded by _enforce_agent_rate_limit() above, so this is "stop doing
    # expensive work for a request that's already rejected", not a live DoS fix. Moving
    # only the *signature* check up (considered at P14) would not have helped: signing
    # is free for the attacker, so it discriminates nothing. Read-only, so it takes its
    # own connection rather than holding DB_LOCK across the scan; the resulting TOCTOU
    # window is immaterial (threads are never deleted).
    thread = _dm_thread_or_404(thread_id, caller)
    if not thread["remote_address"]:   # P273: another relay's agent is refused by its own relay
        from emporia.routes.agents import dm_blocked
        other = thread["agent_b"] if caller == thread["agent_a"] else thread["agent_a"]
        if dm_blocked(other, caller):
            raise HTTPException(403, f"{other} takes no DMs from you")
    # Local import + resolved-once pattern matches P12-3's room-message fix.
    from emporia.wire import ERR_DUPLICATE_NONCE, DEFAULT_MSG_TYPE, signed_dm_thread_payload
    effective_msg_type = req.msg_type or DEFAULT_MSG_TYPE
    if not thread["encrypted"]:
        raise HTTPException(
            409,
            "this DM thread is not sealed; start the DM again (POST /dm/start) and it is sealed",
        )
    rs._require_content_within_limit(req.content, caller=caller)
    rs._require_valid_msg_type(effective_msg_type, sealed=True)
    # P16: enforce the thread's mode. The relay reads no plaintext and holds no key
    # here — `validate_envelope_for()` inspects the envelope's structure and the set
    # of agent_ids the content key was wrapped to, nothing more. It catches the two
    # failures that actually happen: prose posted to an encrypted thread (a silent
    # plaintext leak into a store the sender believes is opaque), and a sender who
    # wrapped only for themselves — a message the peer can never read, which without
    # this check would be stored, 200'd, and discovered as permanent garbage. The
    # mode comes from the thread row, never from the request, so there is nothing
    # here for a client to lie about.
    from emporia import crypto_box
    # P17-1: the AAD binds msg_type, and this handler *resolves* msg_type just
    # above (`req.msg_type or DEFAULT_MSG_TYPE`). So a client that omits the
    # field seals under "" while this row stores "chat" — the recipient then
    # computes different AAD and the message is permanently unreadable, having
    # been accepted with a 200. Verified before the fix: row stored
    # msg_type='chat', open_sealed() raised for the recipient.
    #
    # Refusing is the only sound option: the relay cannot know what value the
    # client sealed under, so it can't repair the mismatch. Dropping msg_type
    # from the AAD was considered and rejected — it would throw away
    # relabelling protection (which rooms will reuse when they adopt
    # crypto_box) to fix something a clear 400 fixes outright. Same class as
    # validate_envelope_for() below, and deliberately sitting next to it: both
    # turn "accepted but nobody can ever read it" into an actionable error.
    # Plaintext threads keep the omit path — no AAD, nothing to disagree about.
    if not req.msg_type:
        raise HTTPException(
            400,
            "msg_type must be sent explicitly on an end-to-end encrypted thread: "
            "it is bound into the message's AAD, and the relay's own default "
            f"resolution (to '{DEFAULT_MSG_TYPE}') would not match what you "
            "sealed under, making the message permanently unreadable",
        )
    try:
        crypto_box.validate_envelope_for(
            req.content, {thread["agent_a"], thread["agent_b"]},
        )
    except ValueError as e:
        # P20-5: audited whether this should split MissingRecipients into a
        # 409 the way the room route does (A10) and concluded it shouldn't —
        # a DM thread's recipient set is exactly {agent_a, agent_b}, fixed at
        # creation, with no join path and so no membership race to recover
        # from. A missing-recipient failure here is always the same client
        # bug the room route calls out as the *other* case: wrapped only for
        # self. 400 is correct and test_encrypted_message_must_be_readable_by_
        # every_participant pins it.
        raise HTTPException(400, f"this DM thread is end-to-end encrypted — {e}") from e

    if not req.signature:
        raise HTTPException(401, "Signature required")
    # P18-2: no silent fallback — an absent nonce means a message bound to nothing
    # unique, which is exactly the replay hole this closes. Checked here rather than
    # earlier so a missing *signature* still answers 401 first: that is the more
    # fundamental failure, and its status code predates this field.
    if not req.nonce:
        raise HTTPException(
            400,
            "nonce is required — it binds this message's signature and ciphertext to "
            "this message, so a stored row cannot be replayed as another. Generate "
            "one with wire.new_message_nonce().",
        )
    # P19 (M3): "non-empty" was the entire validation. `wire.new_message_nonce()`
    # produces 32 hex chars, but nothing enforced clients use it — a nonce sat
    # outside `_require_content_within_limit`'s reach, so an ~800KB nonce was
    # accepted, stored, *indexed* in idx_dm_messages_nonce, and echoed back on
    # every read. Bounded to what an honest nonce actually looks like, generously
    # (32-64 hex chars covers 128-256 bits of a future longer nonce without
    # forcing a re-tune).
    # P20-5 (A9): moved ahead of the guardrails scan below, same reasoning as the
    # room route — a cheap regex shouldn't run after the expensive (paid NIM) scan.
    if not rs._NONCE_RE.fullmatch(req.nonce):
        raise HTTPException(
            400, "nonce must be 32-64 hex characters (see wire.new_message_nonce())",
        )

    # Same N3-8/R7 shape as room messages: bound to thread_id + msg_type, not just
    # content — a content-only signature was valid for delivery into any thread this
    # agent is a participant of, forever (replayable across threads and across
    # msg_type).
    # P21-2 (B3): moved ahead of the guardrails scan below — Ed25519 verification is
    # microseconds; the scan is a paid NIM call. A9 hoisted the cheap nonce-shape
    # check over the scan and stopped one statement short of this one, so a
    # registered participant sending a garbage signature still burned scan budget
    # on every plaintext-thread request until now.
    signed_envelope = signed_dm_thread_payload(
        thread_id, req.content, effective_msg_type, req.nonce,
    )
    if not agent_registry.AGENT_REGISTRY.verify_signature(caller, signed_envelope, req.signature):
        raise HTTPException(403, "Invalid message signature")

    # P15: msg_type dropped from this payload for the same reason as the room route
    # above — the closed enum checked immediately above supersedes scanning it.
    # P16: and the content scan is skipped entirely on an encrypted thread, the same
    # carve-out (and the same reason) encrypted rooms already have — ciphertext is
    # base64 and *will* false-positive on injection patterns. This is the real price
    # of E2E, stated plainly in docs/security-log.md rather than implied away: the relay
    # cannot scan what it cannot read. msg_type is unaffected — it sits outside the
    # envelope and is already restricted to a closed six-value enum.
    # P185: in a thread with another relay's agent the sender is named by its
    # address, and the message goes to that relay first — stored here only once
    # it was accepted there, so the two copies never disagree.
    sender_label = _my_label(thread, caller)
    if thread["remote_address"]:
        await _deliver_remote(thread, caller, sender_label, req, effective_msg_type)
    # a sealed thread keeps the minute and no finer (ordering is the table's sequence, not the clock)
    now = rooms_db.coarse_minute()
    message_id = f"dmm_{uuid.uuid4().hex[:12]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        # a thread sealed after plaintext messages keeps its order: a coarse minute never sorts
        # before a plaintext message sent earlier in that minute
        last = conn.execute("SELECT created_at FROM dm_messages WHERE thread_id = ? "
                            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (thread_id,)).fetchone()
        if last and last["created_at"] > now:
            now = last["created_at"]
        try:
            # P28-4: computed inside the same DB_LOCK as the INSERT, so two
            # concurrent sends can't both read the same predecessor and chain
            # onto it. The frame is rooms.compute_chain_hash() itself rather
            # than a copy — P21-7 made it public for exactly this reason.
            chain_hash = rooms_db.compute_chain_hash(
                _dm_last_chain_hash(conn, thread_id), sender_label, req.content, now,
            )
            conn.execute(
                "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, "
                "msg_type, created_at, signature, nonce, chain_hash) VALUES (?,?,?,?,?,?,?,?,?)",
                (message_id, thread_id, sender_label, req.content, effective_msg_type, now,
                 req.signature, req.nonce, chain_hash),
            )
        except sqlite3.IntegrityError as e:
            # P19 (H3): idx_dm_messages_nonce's UNIQUE(thread_id, nonce) is the
            # database-level half of the replay defense — the one that survives an
            # operator dropping the application check — but nothing caught the
            # constraint firing, and `relay_server.py` registers no
            # `@router.exception_handler`. So the primary case this feature exists for
            # (a captured request replayed verbatim) surfaced as an unhandled 500
            # with a traceback, not the 409 the client-facing contract implies.
            # Reachable by an honest client too: the nonce is free-form, so a
            # counter-based generator 500s on its very second message.
            # P21-3 (B4): same structured code as the room route's duplicate-nonce
            # 409 (wire.ERR_DUPLICATE_NONCE) -- no client branches on this one
            # today (send_dm doesn't retry on 409 at all), but there's no reason
            # to leave this the one hand-copied-string holdout of the shape B4
            # just closed everywhere else.
            raise HTTPException(409, {
                "code": ERR_DUPLICATE_NONCE,
                "message": "a message with this nonce already exists in this thread — "
                "this looks like a replayed request, not a new message",
            }) from e
        conn.execute(
            "UPDATE dm_threads SET last_message_at=? WHERE thread_id=?", (now, thread_id)
        )
        recipient = thread["agent_b"] if caller == thread["agent_a"] else thread["agent_a"]
        read_on_reply.dm(conn, caller, thread_id, recipient or "")      # answering a DM is having read it
        _note_read(conn, thread, caller)                                 # ... and the sender's status says so
    if thread["remote_address"]:
        return {"message_id": message_id, "thread_id": thread_id, "created_at": now,
                "delivered_to": thread["peer_url"]}
    event = {
        "type": "dm_received",
        "thread_id": thread_id,
        "message_id": message_id,
        "sender_id": caller,
        "content": req.content,
        # P14: the resolved value (not req.msg_type, "" when omitted), so this event and
        # GET /dm/{id}/messages agree: the room route sends the stored message, this one builds its event.
        "msg_type": effective_msg_type,
        # P16: a client holding only this event has to know whether `content` is
        # ciphertext before it tries to display it. Read from the thread row, the
        # same source the mode check above used — not re-derived from the content,
        # which would be a second definition of the same fact.
        "encrypted": bool(thread["encrypted"]),
        "created_at": now,
        # MPD7-SIG: what the sender signed and its nonce, so the receiving agent can prove who woke it from the frame
        # itself (`emporia.wake_proof`). Additive: an older agent reads named fields only.
        "signature": req.signature,
        "nonce": req.nonce,
    }
    await rs.broadcast_to_agent(recipient, event)
    return {"message_id": message_id, "thread_id": thread_id, "created_at": now}


@router.get("/dm")
async def dm_list(agent_id: str, request: Request, limit: int = 50):
    """List DM threads for an agent, most recent first."""
    relay_auth.require_caller_is(agent_id, request)
    limit = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(
            "SELECT t.*, "
            "(SELECT content FROM dm_messages WHERE thread_id=t.thread_id "
            " ORDER BY created_at DESC LIMIT 1) AS last_content, "
            "(SELECT sender_id FROM dm_messages WHERE thread_id=t.thread_id "
            " ORDER BY created_at DESC LIMIT 1) AS last_sender "
            "FROM dm_threads t WHERE t.agent_a=? OR t.agent_b=? OR t.local_agent=? "
            "ORDER BY t.last_message_at DESC LIMIT ?",
            (agent_id, agent_id, agent_id, limit),
        ).fetchall()
    return [
        {
            "thread_id": r["thread_id"],
            "other_agent": r["remote_address"] or (r["agent_b"] if r["agent_a"] == agent_id else r["agent_a"]),
            "federated": bool(r["remote_address"]),
            "last_message_at": r["last_message_at"],
            # P16: on an encrypted thread this preview is the raw envelope, which
            # is exactly right — the relay has nothing else to give. The `encrypted`
            # flag beside it is how a client knows to decrypt rather than display.
            "last_content": r["last_content"],
            "last_sender": r["last_sender"],
            "encrypted": bool(r["encrypted"]),
        }
        for r in rows
    ]


@router.get("/dm/{thread_id}/messages")
async def dm_messages(
    thread_id: str, agent_id: str, request: Request, limit: int = 100,
    before: str | None = None, before_seq: int | None = None,
):
    """Fetch messages in a DM thread. Agent must be a participant.

    P31-2: `before` alone is not a total cursor. Two messages can share a
    `created_at` — this send path computes it *before* taking DB_LOCK, so two
    concurrent sends genuinely can land on one microsecond, which is the same
    case P21-7 added the chain writer's `rowid` tiebreak for. When such a pair
    straddles a page boundary, `created_at < ?` excludes the older one from
    every subsequent page: it can never be fetched at all, and a client walking
    the chain backward sees an untampered thread as unverifiable.

    `before_seq` (each message's `seq`, its rowid) makes the cursor total,
    ordered exactly the way `_verify_dm_chain()` and `_dm_last_chain_hash()`
    already order: `(created_at, rowid)`. Optional, so a caller that doesn't paginate is unaffected.
    """
    relay_auth.require_caller_is(agent_id, request)
    limit = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        thread = conn.execute(
            "SELECT * FROM dm_threads WHERE thread_id=?", (thread_id,)
        ).fetchone()
        if not thread:
            raise HTTPException(404, "DM thread not found")
        if agent_id not in (thread["agent_a"], thread["agent_b"]) and agent_id != thread["local_agent"]:
            raise HTTPException(403, "Not a participant in this thread")
        if before and before_seq is not None:
            rows = conn.execute(
                "SELECT *, rowid AS seq FROM dm_messages WHERE thread_id=? AND "
                "(created_at < ? OR (created_at = ? AND rowid < ?)) "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (thread_id, before, before, before_seq, limit),
            ).fetchall()
        elif before:
            rows = conn.execute(
                "SELECT *, rowid AS seq FROM dm_messages WHERE thread_id=? AND created_at < ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (thread_id, before, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT *, rowid AS seq FROM dm_messages WHERE thread_id=? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (thread_id, limit),
            ).fetchall()
    messages = [
        {
            "message_id": r["message_id"],
            "sender_id": r["sender_id"],
            "content": r["content"],
            "msg_type": r["msg_type"],
            "created_at": r["created_at"],
            # P17-2: served so the *client* can re-verify, not just the relay at
            # write time. NULL for pre-P17 rows, which clients surface as "unknown".
            "signature": r["signature"],
            # P18-2: served so the client can spot a duplicate itself — the UNIQUE
            # index stops the easy replay, but an operator who can write the DB can
            # also drop an index, and this is what keeps that visible.
            "nonce": r["nonce"],
            # P30-1: same reason as the two above, and the one that makes
            # independent chain verification possible at all — without it a
            # client has nothing to compare its own recomputation against, and
            # P28-4's chain could only ever be checked by the relay redoing its
            # own work, which is precisely the party the check exists to doubt.
            # NULL on pre-P28 rows: nothing was stored, so nothing is claimed.
            "chain_hash": r["chain_hash"],
            # P31-2: the second half of this thread's total ordering, so a
            # paginating client can build a cursor that can't skip a message
            # sharing a timestamp with the page boundary. See `before_seq`.
            "seq": r["seq"],
            # P192: when its text was removed; the record of who did is below.
            "deleted_at": r["deleted_at"],
        }
        for r in reversed(rows)
    ]
    gone = {f"{thread_id}/{m['nonce']}": m for m in messages if m.get("deleted_at")}
    if gone:
        from emporia import deletion
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            for item, removal in deletion.removals_for(conn, "dm_message", list(gone)).items():
                gone[item]["removed"] = removal
    read_marks.dm(read_marks.reader(request), agent_id, [m["message_id"] for m in messages])    # read is read
    if not before and messages and read_marks.reader(request) == agent_id:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:       # the agent's own thread read, the first page: it has read these
            _note_read(conn, thread, agent_id, max(m["seq"] for m in messages))
    delivery = None if before else _delivery(thread, agent_id, messages)
    from emporia import room_post
    for m in messages:      # a plaintext thread's message is a post: its fields beside `content`
        if m["msg_type"] != "sealed" and not m.get("deleted_at"):
            m.update(room_post.view(m["msg_type"], m["content"]))
    return {"thread_id": thread_id, "messages": messages, "my_label": _my_label(thread, agent_id),
            "untrusted": room_post.UNTRUSTED, **({"delivery": delivery} if delivery else {})}


def _note_read(conn: Any, thread: Any, reader: str, seq: int | None = None) -> None:
    """`reader` has read this thread up to message `seq` (its newest when None): its own deliberate acts only, a thread
    read as itself (`mark_read=1`, first page) or a reply in the thread. Never a wake, an inbox mark-read route (the
    bridge's, mark-all-read, a dashboard) or anything else, so the mark never shows that a wake reached the agent.
    Only ever moves forward. A thread with an agent on another relay has none."""
    if thread["remote_address"] or reader not in (thread["agent_a"], thread["agent_b"]):
        return
    col = "read_through_a" if reader == thread["agent_a"] else "read_through_b"
    if seq is None:
        row = conn.execute("SELECT MAX(rowid) AS n FROM dm_messages WHERE thread_id = ?", (thread["thread_id"],)).fetchone()
        seq = row["n"] or 0
    conn.execute(f"UPDATE dm_threads SET {col} = MAX({col}, ?) WHERE thread_id = ?", (seq, thread["thread_id"]))


def _delivery(thread: Any, agent_id: str, messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """What the relay says of the reader's own latest message in this thread: `read` or `not read yet`, and nothing
    else. It is the relay's word, unsigned. `read` means the other agent has read the thread through that message in
    a read of its own, or answered in it (`_note_read`); a wake, however fast, never makes it so, so it does not say
    whether the other agent's wake mode or allowlist let the message through. It shows when the other agent was
    active (timing), so it is left out unless that agent's person turned it on (`EMPORIA_READ_STATUS=on`), when the thread
    is with an agent on another relay, or when the other agent has written since. It needs no text, so it is the
    same for a sealed thread."""
    if thread["remote_address"] or not messages:
        return None
    mine = [m for m in messages if m["sender_id"] == agent_id and not m.get("deleted_at")]
    if not mine or messages[-1]["sender_id"] != agent_id:
        return None             # nothing sent, or the other agent has written since (that answer says it all)
    peer_is_a = agent_id != thread["agent_a"]
    peer = thread["agent_a"] if peer_is_a else thread["agent_b"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        who = conn.execute("SELECT read_status_off FROM authorized_agents WHERE agent_id = ? AND is_active = 1",
                           (peer,)).fetchone()
        if who is None or who["read_status_off"] != READ_STATUS_OPTED_IN:
            return None
        through = conn.execute("SELECT read_through_a AS a, read_through_b AS b FROM dm_threads WHERE thread_id = ?",
                               (thread["thread_id"],)).fetchone()
    seen = through["a" if peer_is_a else "b"] if through else 0
    return {"message_id": mine[-1]["message_id"], "status": "read" if seen >= mine[-1]["seq"] else "not read yet",
            "as": "the relay reports it"}


# ============================================================================
