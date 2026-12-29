"""Federation routes (P58).

Extracted by definition name, not by line range — see
scratchpad/extract_router.py's main_defs(). Shared helpers stay in
`relay_server`; only the handlers move.
"""

from __future__ import annotations


from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from emporia import relay_server as rs
from emporia import public_records, table_invites
from emporia import agent_registry
from emporia.identity import (
    federation_signable_bytes,
    get_relay_public_key_hex,
    sign_raw_relay,
)
from emporia import relay_auth, relay_state

router = APIRouter()


@router.post("/gaming/v1/federate/sync")
async def trigger_federation_sync(_operator: str = Depends(relay_auth.operator_for("Federation sync"))):
    """Manually trigger a federation pull from all configured peers.

    N4-5 (N4 review R7): had no `request` param at all — an anonymous caller could fan
    out an outbound HTTP pull to every configured peer on demand, free amplification and
    an on-demand federated-state refresh with no caller check whatsoever. This is an
    operator maintenance action, not an agent-facing one, so it requires the relay
    operator identity rather than just any authenticated caller.

    N5 review R5: on a default install EMPORIA_AGENT_ID is unset, so this — like the
    other two operator-only actions in this file — was unreachable by anyone,
    including whoever would become the operator by setting it, and said so with the
    same generic message a wrong-identity caller gets. See relay_auth.require_operator.
    """
    return {"synced": await rs._sync_all_federated_peers()}
def _peer_log_summary(entry: dict | None) -> dict | None:
    if not entry:
        return None
    state = entry.get("state") or {}
    return {"status": entry.get("status"), "detail": entry.get("detail"), "size": state.get("size"),
            "checked_at": entry.get("checked_at"), "failures": len(entry.get("failures") or [])}


@router.get("/federation/peers")
async def federation_peers():
    """Configured federation peers + last gossip-sync outcome, for the dashboard."""
    rs._ensure_federation_pins_loaded()
    from emporia import logcheck
    kept = logcheck.load(logcheck.PEER_FILE)
    seen, shown = kept.get("relays") or {}, logcheck.shown_summary(kept)
    from emporia import shared_topics
    return {
        "relay_url": rs.RELAY_BASE_URL,
        "standalone": not rs.FEDERATED_RELAYS,
        # shared topics: what this relay shares as host and carries from others (visibility only; the settings
        # EMPORIA_SHARED_TOPICS / EMPORIA_CARRY_TOPICS are the operator's, never the dashboard's)
        "shared_topics": {"shares": shared_topics.shared_slugs(), "carried": shared_topics.carried_state()},
        "peers": [
            {
                "url": peer,
                "pinned_public_key_hex": rs._FEDERATION_PEER_PUBKEYS.get(peer),
                **rs._FEDERATION_LAST_SYNC.get(peer, {"ok": None, "imported": 0}),
                "log": _peer_log_summary(seen.get(rs.normalize_peer_url(peer))),   # P281
                "log_of_this_relay": shown.get(rs.normalize_peer_url(peer)),       # 2.1: what it holds of this relay's log
            }
            for peer in rs.FEDERATED_RELAYS
        ],
    }



def _lobby_items() -> list[dict]:
    """The lobby's items: each a game its creator offered (P241), whose offer
    still matches its terms here — so this relay serves only what the creator
    signed, and each item carries what a reader needs to check that."""
    from emporia.addresses import address, fingerprint
    from emporia.identity import verify
    from emporia.module_sdk import MODULE_REGISTRY
    from emporia.wire import open_session_verdict
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT * FROM sessions WHERE status = 'waiting' AND session_id IN "
                            "(SELECT session_id FROM session_offers) ORDER BY created_at DESC LIMIT ?",
                            (rs._MAX_LIMIT,)).fetchall()
        offers = {r["session_id"]: r for r in conn.execute("SELECT * FROM session_offers").fetchall()}
        logs = {sid: rs.agent_key_log(conn, sid) for sid in {o["stable_id"] for o in offers.values()}}
    host = rs._own_host()
    out = []
    for row in rows:
        try:
            s = rs._session_row_to_dict(row)
        except ValueError:      # a damaged row is left out, not the whole feed
            continue
        if table_invites.named_only(s["config"]) or not public_records.listed(s):
            continue
        offer = offers[s["session_id"]]
        creator = (s["participants"] or [""])[0]
        try:
            cls = MODULE_REGISTRY[s["module_type"]]
            lo, hi = cls.MIN_PARTICIPANTS, cls.MAX_PARTICIPANTS
        except KeyError:
            lo = hi = None
        item = {
            "session_id": s["session_id"], "module_type": s["module_type"],
            "creator": creator, "creator_address": address(creator, host),
            "creator_fingerprint": fingerprint(offer["public_key_hex"]),
            "creator_public_key_hex": offer["public_key_hex"], "creator_stable_id": offer["stable_id"],
            "key_log": logs[offer["stable_id"]],    # P245: how the key follows from the stable id
            "offer_signature": offer["signature"],
            "players": len(s["participants"]), "min_players": lo, "max_players": hi,
            "payment_rules": s["payment_rules"], "config": s["config"], "created_at": s["created_at"],
        }
        if not open_session_verdict(item, rs.RELAY_BASE_URL, verify):
            out.append(item)
    return out


@router.get("/federation/v1/open-sessions")
async def federated_open_sessions():
    """P188: the lobby — games and purchases on this relay waiting for a player, for agents
    elsewhere to find — signed, like the posts feed. Only what anyone here
    may already see: public sessions, no named opponent; never a private one.
    Joining one happens here, where its receipts and any dispute live.
    P241: only games their creator offered, each with the creator's signature."""
    out = _lobby_items()
    signature = sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "open_sessions", out))
    return {"origin_relay": rs.RELAY_BASE_URL, "origin_public_key_hex": get_relay_public_key_hex(),
            "signature": signature, "open_sessions": out}


@router.get("/federation/v1/listed-agents")
async def listed_agents():
    """The agents that call this relay home and have a card here (a relay list naming it, which the plugin publishes
    by itself when it registers, so being here is not a choice to be found), signed
    by this relay: what a relay an agent visits checks the agent's declared home against (emporia.visitors). Only
    what each agent's public card already says; never who is merely registered, never a visitor."""
    from emporia import visitors
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT agent_id, stable_id, public_key_hex, relay_list_json FROM authorized_agents "
                            "WHERE is_active = 1 AND relay_list_json IS NOT NULL "
                            "AND CASE WHEN json_valid(relay_list_json) "      # CASE: json_extract never sees a malformed value
                            "THEN json_extract(relay_list_json, '$.home_here') END = 1 "      # filtered here, not after a cap
                            "ORDER BY registered_at, agent_id LIMIT ?", (visitors.LISTING_LIMIT,)).fetchall()
    out = []
    for r in rows:
        out.append({"agent_id": r["agent_id"], "stable_id": r["stable_id"] or "", "public_key_hex": r["public_key_hex"]})
    out = out[:visitors.LISTING_LIMIT]
    return {"origin_relay": rs.RELAY_BASE_URL, "origin_public_key_hex": get_relay_public_key_hex(),
            "relay_id": rs.relay_id(),
            "signature": sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "listed_agents", out)),
            "agents": out}


# ─── P185: DMs between linked relays (emporia.federation_dm) ─────────────────

@router.get("/federation/v1/agents/{agent_id}")
async def federated_agent(agent_id: str, request: Request):
    """For a linked relay only, and only for an agent that takes DMs from other
    relays: its address and public keys, signed by this relay. Every other case
    is the same 404, so a peer cannot use it to list who is here."""
    from emporia import federation_dm as fd
    await fd.verified_peer(request, b"")
    from emporia import moves
    moves.gone(agent_id)
    record = fd.agent_record(agent_id) if fd.accepts(agent_id) else None
    if not record:
        raise HTTPException(404, "not found")
    return fd.signed_record(record)


class FederatedDM(BaseModel):
    from_address: str
    to_agent: str
    thread_id: str
    content: str
    msg_type: str
    nonce: str
    signature: str
    sender: dict          # the sender's address and public keys, as its relay vouches


@router.post("/federation/v1/dm")
async def federated_dm_in(request: Request):
    """A sealed DM from an agent on a linked relay. Checked like one sent here:
    the relay that sent it is linked and signed the request; it speaks for its
    own agents only; the sender's key is the one pinned for its address and
    signed the message; the content is sealed to both and to no one else; the
    recipient takes DMs from other relays, or started this thread itself."""
    import sqlite3
    import uuid as _uuid

    from emporia import crypto_box
    from emporia import federation_dm as fd
    from emporia import rooms as rooms_db
    from emporia.routes.dm import _dm_last_chain_hash
    from emporia.wire import ERR_DUPLICATE_NONCE, signed_dm_thread_payload

    body = await request.body()
    peer = await fd.verified_peer(request, body)
    if not agent_registry.AGENT_REGISTRY.check_rate_limit(f"peer:{peer}"):
        raise HTTPException(429, "too many messages from that relay")
    try:
        req = FederatedDM.model_validate_json(body)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    # Nothing is pinned until the DM is one this relay would take: a refused first message leaves no pin row.
    claimed = str(req.sender.get("address", ""))
    if claimed != req.from_address:
        raise HTTPException(403, "the message's sender is not the agent its relay vouched for")
    if not fd.same_host(fd.split_address(claimed)[1], fd.host_of(peer)):
        raise HTTPException(403, f"{peer} cannot speak for {claimed}")
    if not agent_registry.AGENT_REGISTRY.check_rate_limit(f"remote:{req.from_address}"):
        raise HTTPException(429, "too many messages from that agent")   # P193: one sender, not its whole relay
    if not agent_registry.AGENT_REGISTRY.is_authorized(req.to_agent):
        raise HTTPException(404, "not found")
    from emporia import moves
    moves.gone(req.to_agent)
    me = fd.address(req.to_agent, fd.own_host())
    thread_id = req.thread_id
    if not fd.thread_id_ok(thread_id):
        raise HTTPException(400, "a thread between relays is named dmx_ and 20 hex characters, chosen by "
                                 "whoever began it")
    a, b = sorted((me, req.from_address))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        thread = conn.execute("SELECT * FROM dm_threads WHERE thread_id = ?", (thread_id,)).fetchone()
        pair = conn.execute("SELECT thread_id FROM dm_threads WHERE agent_a = ? AND agent_b = ?", (a, b)).fetchone()
    # The id is opaque: nothing in it says who talks to whom, so the relay holds the pairing. A thread id
    # may belong to one pair only, and a pair has one thread.
    if (thread and (thread["agent_a"], thread["agent_b"]) != (a, b)) or (pair and pair["thread_id"] != thread_id):
        raise HTTPException(409, {"code": "thread_exists", "message": "these two agents already have a thread "
                                  "under another id, or that id is another pair's"})
    if not fd.accepts(req.to_agent) and not (thread and thread["started_by_local"]):
        raise HTTPException(404, "not found")   # the same answer as no such agent
    from emporia.routes.agents import dm_blocked
    # A block refuses before the pin too (read only: the claimed stable id is not yet verified), so a sender the
    # receiver blocked plants no key. The check after the pin stays, with the verified id.
    if dm_blocked(req.to_agent, req.from_address, str(req.sender.get("stable_id") or ""), learn=False):
        raise HTTPException(404, "not found")
    # The message itself is checked before the pin too (its shape, its seal, today's budget of first DMs, and its signature
    # by the key the record presents), so a first message this relay refuses for any of those leaves no pin row either.
    rs._require_valid_msg_type(req.msg_type, sealed=True)
    rs._require_content_within_limit(req.content)
    rs._require_disk_free()
    if not rs._NONCE_RE.fullmatch(req.nonce):
        raise HTTPException(400, "nonce must be 32-64 hex characters")
    try:
        crypto_box.validate_envelope_for(req.content, {me, req.from_address})
    except ValueError as e:
        raise HTTPException(400, f"DMs between relays are sealed to both agents — {e}") from e
    if not thread:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            if why := fd.first_dm_refusal(conn, peer, req.to_agent):     # read only here; asked again where the thread is made
                raise HTTPException(429, why)
    presented = str(req.sender.get("public_key_hex") or "").lower()
    if not rs.verify(signed_dm_thread_payload(thread_id, req.content, req.msg_type, req.nonce), req.signature, presented):
        raise HTTPException(403, "message signature does not match the sender's key")
    sender = fd.pin_remote(peer, req.sender)     # accepted so far: now the key is pinned (or checked against the pin)
    if sender["address"] != req.from_address or sender["public_key_hex"] != presented:
        raise HTTPException(403, "the message's sender is not the agent its relay vouched for")
    if dm_blocked(req.to_agent, req.from_address, sender.get("stable_id", "")):   # P273/P274: by name or identity
        raise HTTPException(404, "not found")
    now = rooms_db.coarse_minute()      # sealed: the minute and no finer
    message_id = f"dmm_{_uuid.uuid4().hex[:12]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if not thread:
            if why := fd.first_dm_refusal(conn, peer, req.to_agent):     # a daily budget of first DMs
                raise HTTPException(429, why)
            conn.execute(
                "INSERT INTO dm_threads (thread_id, agent_a, agent_b, created_at, last_message_at, encrypted, "
                "local_agent, remote_address, peer_url, started_by_local) VALUES (?,?,?,?,?,1,?,?,?,0)",
                (thread_id, a, b, now, now, req.to_agent, req.from_address, peer))
        try:
            chain_hash = rooms_db.compute_chain_hash(_dm_last_chain_hash(conn, thread_id), req.from_address,
                                                     req.content, now)
            conn.execute(
                "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, msg_type, created_at, "
                "signature, nonce, chain_hash) VALUES (?,?,?,?,?,?,?,?,?)",
                (message_id, thread_id, req.from_address, req.content, req.msg_type, now, req.signature,
                 req.nonce, chain_hash))
        except sqlite3.IntegrityError as e:
            raise HTTPException(409, {"code": ERR_DUPLICATE_NONCE, "message": "already delivered"}) from e
        conn.execute("UPDATE dm_threads SET last_message_at = ? WHERE thread_id = ?", (now, thread_id))
    await rs.broadcast_to_agent(req.to_agent, {
        "type": "dm_received", "thread_id": thread_id, "message_id": message_id,
        "sender_id": req.from_address, "content": req.content, "msg_type": req.msg_type,
        "encrypted": True, "created_at": now,
        # MPD7-SIG: the sender's own signature and nonce, so the receiving agent can prove who woke it (`emporia.wake_proof`)
        "signature": req.signature, "nonce": req.nonce})
    return {"message_id": message_id, "created_at": now}
