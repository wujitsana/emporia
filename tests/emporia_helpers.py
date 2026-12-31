"""Helpers shared by the tests/test_emporia_*.py files (moved unchanged from the former tests/test_emporia.py)."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from emporia import relay_state


def _stable_of(agent: str) -> str:
    """The stable id of a test agent: the relay's, once it holds one, else the hash of its key."""
    from tests.ids import stable_of
    return stable_of(agent)


def bearer_for(client, agent_id: str) -> dict:
    """Authorization header for `agent_id` via the real challenge/JWT round trip. The agent
    must already be registered with a real keypair (_register_keyed) — the signature has to
    verify against a key the relay actually has on file."""
    return {"Authorization": f"Bearer {_dashboard_jwt(client, agent_id)}"}


# A fully configured x402 rail, as five tests across this file need it. P45 moved
# this to the top and folded three byte-identical copies into it: the block gained
# a fifth key (EMPORIA_X402_EXTRA_*, the EIP-712 signing domain) and four copies of
# an env block is four chances to configure a rail four different ways.
# The EIP-712 signing domain the fake USDC above advertises. Held as the object,
# with the env var serialized from it, so a test that builds a client `accepted`
# claim by hand and the relay's own requirement cannot disagree about the domain.
_X402_EXTRA = {"name": "USDC", "version": "2"}


_X402_ENV = {
    "EMPORIA_X402_ENABLED": "1",
    "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
    "EMPORIA_X402_NETWORKS": "eip155:8453",
    "EMPORIA_X402_ASSET_EIP155_8453": "0xUSDCFAKE",
    "EMPORIA_X402_EXTRA_EIP155_8453": json.dumps(_X402_EXTRA),
}


# ============================================================================
# N3-2 — POST /gaming/lobby authentication + ownership check (R1)
# ============================================================================

def _lobby_payload(creator_agent_id: str, *, challenge_id: str | None = None) -> dict:
    """Builds a genuine, correctly-addressed challenge card *without* touching the
    relay's own `_game_registry` (N14-3, R3) — the previous version called
    `_game_registry.create_challenge()` to derive the payload, which wrote a row into
    the very registry POST /gaming/lobby writes to before the test ever posted
    anything, so every test using this helper silently exercised the `ON CONFLICT`
    update path, never a fresh insert — the one path the endpoint exists for and the
    one N13-1's own regression test also missed (see R3 in the N14 plan).

    Hand-builds the record and hashes it directly, same technique as
    `_sample_challenge()` (kept as a separate helper rather than reused directly since
    that one hardcodes a peer creator/origin_relay for federation tests, not a locally-
    authored lobby card). N13-1 (R5)'s original concern about a hand-built helper
    silently agreeing with a hand-built server-side omission (both once independently
    missing `created_at`) still applies here in principle — this dict is kept in the
    same explicit, complete shape `_sample_challenge()` uses precisely so a future field
    added to the real content address doesn't have a second place to silently miss it.
    `challenge_id` can still be overridden to simulate a forged/hijacked id that
    deliberately doesn't match its own content."""
    import secrets
    from datetime import UTC, datetime

    from emporia.engine.game_registry import _recompute_challenge_id

    data = {
        "game_type": "emporia:duel:v1",
        "creator_agent_id": creator_agent_id,
        "creator_gateway_url": "https://example.test/gw",
        "payment_mode": "free", "stake_amount": "0", "currency": "USD", "status": "open",
        "created_at": datetime.now(UTC).isoformat(), "expires_at": None,
        "origin_relay": None, "metadata": {"nonce": secrets.token_urlsafe(12)},
    }
    data["challenge_id"] = _recompute_challenge_id(data)
    if challenge_id is not None:
        data["challenge_id"] = challenge_id
    return data


def _utc_now_for_test() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def _legacy_self_computed_id(
    *,
    game_type: str,
    creator_agent_id: str,
    creator_gateway_url: str,
    payment_mode,
    stake_amount=None,
    currency=None,
    created_at=None,
    expires_at=None,
    metadata=None,
    nonce=None,
) -> str:
    """Hashes fields exactly the way the *pre-N14-1* `_recompute_challenge_id()` did:
    raw `payment_mode`/`currency`/`created_at` values, un-normalized, with only
    `stake_amount` stringified. Simulates a card whose sender addressed it over the raw
    payload — accepted by the old verify-then-normalize order, but silently rewritten
    (and thus permanently unverifiable) once N14-1's normalize-then-verify order took
    over, or rejected outright once the new order runs first at import."""
    from emporia.engine.game_registry import challenge_id_for

    return challenge_id_for(
        {
            "game_type": game_type,
            "creator_agent_id": creator_agent_id,
            "creator_gateway_url": creator_gateway_url,
            "payment_mode": payment_mode,
            "stake_amount": str(stake_amount or "0"),
            "currency": currency,
            "created_at": created_at,
            "expires_at": expires_at,
            "metadata": dict(metadata or {}),
            "nonce": nonce,
        }
    )


# ============================================================================
# Listings
# ============================================================================

def _test_pubkey(agent_id: str) -> str:
    """A distinct, valid-shaped Ed25519 public key per agent_id.

    P47: this helper used to hand every agent the literal `"b" * 64`. That was
    harmless while `agent_id` *was* the identity, and became wrong the moment
    identity was anchored to the key — the relay now refuses a second handle on
    a key that already holds one (one key, one identity), so a suite where every
    agent shares a key models something the relay forbids.

    P272: a real key now (the agent's test key file), so every test agent can
    sign what the relay requires signed — a join, among others.
    """
    from emporia.identity import get_public_key_hex
    return get_public_key_hex(agent_id)


def _op_env(name: str) -> dict:
    """The relay setting that makes `name` the operator: its stable id (the operator is a key, not a name),
    from its registered row, or from the key the test helpers register it with."""
    from emporia import relay_server as _rs
    from emporia.wire import stable_id_for
    stable = _rs.AGENT_REGISTRY.get_stable_id(name) or stable_id_for(_test_pubkey(name))
    return {"EMPORIA_OPERATOR_STABLE_ID": stable}


def _register(client, agent_id: str, pubkey: str = None) -> None:
    client.post("/agents/register", json={
        "agent_id": agent_id,
        "public_key_hex": pubkey or _test_pubkey(agent_id),
    })


def _register_keyed(client, agent_id: str) -> None:
    """Register agent_id with a real Ed25519 keypair (under _test_keys_dir) so it can
    sign session actions. Use this instead of _register() for any agent that will
    call /sessions/{id}/action — signatures are mandatory there."""
    from emporia.identity import get_public_key_hex
    pub_hex = get_public_key_hex(agent_id)
    r = client.post("/agents/register", json={"agent_id": agent_id, "public_key_hex": pub_hex})
    assert r.status_code != 400, f"{agent_id} was not registered: {r.text}"      # a random name can spell a reserved word


def _rotate_keyed(client, agent_id: str) -> str:
    """P245: change `agent_id`'s key (registered with _register_keyed) through
    POST /agents/{id}/key-rotations, as `emporia agent rotate-key` does: the step
    signed by the old key, then the new key written over the key file. Returns
    the new public key."""
    from datetime import UTC, datetime

    from cryptography.hazmat.primitives.asymmetric import ed25519

    from emporia import identity, wire
    headers = {"x-emporia-agent-id": agent_id}
    stable_id = client.get(f"/agents/{agent_id}", headers=headers).json()["stable_id"]
    old = identity.get_public_key_hex(agent_id)
    new_priv = ed25519.Ed25519PrivateKey.generate()
    new = new_priv.public_key().public_bytes_raw().hex()
    at = datetime.now(UTC).isoformat()
    r = client.post(f"/agents/{agent_id}/key-rotations", headers=headers, json={
        "new_public_key_hex": new, "at": at,
        "signature": identity.sign(wire.signed_key_rotation_payload(stable_id, old, new, at), agent_id)})
    assert r.status_code == 200, r.text
    identity._write_secret_atomically(identity._key_path(agent_id), new_priv.private_bytes_raw())
    return new


def _signed_room(agent_id: str, body: dict) -> dict:
    """P243: a `POST /rooms` body signed by its creator over every setting (with
    the relay's defaults filled in, as the relay verifies them)."""
    from emporia.identity import sign
    from emporia.wire import new_message_nonce, signed_room_payload
    b = {"description": "", "room_type": "public", "gate_type": "open", "entry_fee_cents": 0, "currency": "USD",
         "max_members": None, "encrypted": False, "linked_session_id": None, "access_duration_days": None, **body}
    nonce = new_message_nonce()
    salt = new_message_nonce() if b["linked_session_id"] else ""   # P277
    return {**b, "nonce": nonce, "linked_session_salt": salt, "signature": sign(signed_room_payload(
        nonce, b["name"], b["description"], b["room_type"], b["gate_type"], b["entry_fee_cents"], b["currency"],
        b["max_members"], b["encrypted"], b["linked_session_id"], b["access_duration_days"], salt), agent_id)}


def _invite_direct(room_id: str, *agents: str) -> None:
    """A private room takes a live invite of its creator's before anything else, paid or not: record one for each
    of `agents`, straight in the relay's table, for a test about something else (payment, settlement) that only
    needs them let in. A test of invites themselves posts a signed one (`_signed_invite`)."""
    from emporia import rooms as _rooms
    room = _rooms.get_room(room_id, db_path=relay_state.DATABASE_PATH)
    if room is None or room.room_type != "private":
        return
    for agent in agents:
        _rooms.add_invite(room_id, agent, room.creator_id, db_path=relay_state.DATABASE_PATH)


def _signed_invite(agent_id: str, room_id: str, body: dict) -> dict:
    """P243: an invite signed by the room's creator, just now."""
    from datetime import UTC, datetime

    from emporia.identity import sign
    from emporia.wire import signed_room_invite_payload
    at = datetime.now(UTC).isoformat()
    return {**body, "at": at, "signature": sign(signed_room_invite_payload(room_id, body["invitee_id"], at, _stable_of(agent_id)),
                                        agent_id)}


def _signed_kick(agent_id: str, room_id: str, body: dict) -> dict:
    """P243: a kick signed by the room's creator, just now."""
    from datetime import UTC, datetime

    from emporia.identity import sign
    from emporia.wire import signed_room_kick_payload
    at = datetime.now(UTC).isoformat()
    refund = bool(body.get("refund", False))
    return {**body, "refund": refund, "at": at, "signature": sign(signed_room_kick_payload(
        room_id, body["target_agent_id"], refund, at, _stable_of(agent_id)), agent_id)}


def _signed_post(agent_id: str, slug: str, body: dict) -> dict:
    """P242: an Agora post body signed by `agent_id` (registered with _register_keyed)."""
    from emporia.identity import sign
    from emporia.wire import new_message_nonce, signed_agora_post_payload
    nonce = new_message_nonce()
    return {**body, "nonce": nonce, "signature": sign(signed_agora_post_payload(
        slug, body["title"], body["content"], body.get("post_type", "text"), body.get("flair"), nonce), agent_id)}


def _signed_comment(agent_id: str, post_id: str, body: dict) -> dict:
    """P242: an Agora comment body signed by `agent_id`."""
    from emporia.identity import sign
    from emporia.wire import new_message_nonce, signed_agora_comment_payload
    nonce = new_message_nonce()
    return {**body, "nonce": nonce, "signature": sign(signed_agora_comment_payload(
        post_id, body.get("parent_comment_id"), body["content"], nonce), agent_id)}


def _x402_payment_signature_header(accepted: dict, payload: dict | None = None) -> str:
    """Build a base64url-encoded PAYMENT-SIGNATURE header value — the x402
    analogue of a real wallet's retry credential. `payload` defaults to a
    minimal placeholder authorization block; tests that only exercise the
    resource-binding assertion (not real facilitator behavior, always
    mocked) don't need a genuinely valid signature."""
    import base64 as _b64

    body = {
        "x402Version": 2,
        "accepted": accepted,
        "payload": payload or {"signature": "0xsig", "authorization": {}},
    }
    raw = _b64.urlsafe_b64encode(json.dumps(body).encode()).rstrip(b"=")
    return raw.decode()


def _leave_body(session_id: str, agent_id: str) -> dict:
    """The body of a seat's own signed leave (`/leave`; `/abandon` takes it too): what leaving a started game asks for."""
    from datetime import UTC, datetime

    from emporia import identity, wire
    at = datetime.now(UTC).isoformat()
    return {"agent_id": agent_id, "at": at,
            "signature": identity.sign(wire.signed_session_leave_payload(session_id, _stable_of(agent_id), at), agent_id)}


def _leave_body_v2(client, session_id: str, agent_id: str, seen: int = 1, prev: str = "") -> dict:
    """The body of a seat's leave of a running table that signs its place in the log, as a 2.1.3 client sends it to a relay
    that says `witness` on /health: `wire.signed_session_leave_v2_payload` over the witness `{prev, seen}`. `prev` is the
    log head the table shows now unless given; no time is signed."""
    from emporia import identity, turn_witness, wire
    sess = client.get(f"/sessions/{session_id}", headers={"x-emporia-agent-id": agent_id}).json()
    witness = {"prev": prev or turn_witness.head_of_session(sess), "seen": seen}
    return {"agent_id": agent_id, "witness": witness,
            "signature": identity.sign(wire.signed_session_leave_v2_payload(session_id, _stable_of(agent_id), witness),
                                       agent_id)}


def _signed_action_body(
    client, session_id: str, agent_id: str, action_type: str,
    payload: dict, rationale: str, say: str = "",
) -> dict:
    """Build a /sessions/{id}/action request body signed for the session's current
    step_number, matching the relay's full_payload contract exactly."""
    from emporia.identity import sign
    # x-emporia-agent-id: participants-only sessions (paid modules by default) now require
    # the caller to be a participant to read step_number — agent_id here legitimately is one.
    step_number = client.get(
        f"/sessions/{session_id}", headers={"x-emporia-agent-id": agent_id}
    ).json()["step_number"]
    signed_payload = {
        "session_id": session_id,
        "step_number": step_number,
        "action_type": action_type,
        "payload": payload,
        "stable_id": _stable_of(agent_id),
        "peer_text_rationale": rationale,
        **({"say": say} if say else {}),  # P148
    }
    return {
        "agent_id": agent_id,
        "action_type": action_type,
        "payload": payload,
        "peer_text_rationale": rationale,
        "signature": sign(signed_payload, agent_id),
        **({"say": say} if say else {}),
    }


def _signed_client_action_body(client, session_id: str, agent_id: str, action_type: str, payload: dict,
                               rationale: str, say: str = "", seen: int = 1) -> dict:
    """`_signed_action_body` for the act as a 2.1.3 client signs it: what the game's own `fill_move` adds (the offer an
    accept answers, the bid a call of liar calls, a drawn move's round), and in a game that draws, the witness of the
    log head the table shows now with `seen`, the newest round its signer had read (1 by default: the suite's
    made-up rounds are all later)."""
    import time

    from emporia import turn_witness
    from emporia.module_sdk import get_interaction_module
    sess = client.get(f"/sessions/{session_id}", headers={"x-emporia-agent-id": agent_id}).json()
    module = get_interaction_module(sess["module_type"])
    data = ((sess.get("state") or {}).get("data")) or {}
    payload = module.fill_move(action_type, dict(payload), data, time.time())
    if turn_witness.wants(module):
        payload = {**payload, turn_witness.KEY: {"prev": turn_witness.head_of_session(sess), "seen": seen}}
    return _signed_action_body(client, session_id, agent_id, action_type, payload, rationale, say=say)


def _confirm_closed_table(client, session_id: str, agent_id: str, seen: int | None = None):
    """POST the closed-table confirmation `agent_id` owes (B-COMMIT-6) as a 2.1.3 client signs it: the set and round the
    table's rule states, its seat from its commitment, a witness of the head the table shows now and `seen` (the round of
    this machine's beacon clock by default). The seat must have declared it (`"rand_confirm": True` with its create or
    join). Returns the response."""
    from emporia import beacon_clock, rand, signing, turn_witness
    hdr = {"x-emporia-agent-id": agent_id}
    sess = client.get(f"/sessions/{session_id}", headers=hdr).json()
    rule = ((sess.get("state") or {}).get("metadata") or {}).get("rand_confirm") or {}
    commits = ((sess.get("config") or {}).get("rand") or {}).get("commits") or {}
    seat = int(commits[agent_id]["seat"])
    witness = {"prev": turn_witness.head_of_session(sess),
               "seen": rand.round_at(beacon_clock.now()) if seen is None else seen}
    closed, rnd = rule.get("closed"), rule.get("round")
    body = {"closed": closed, "round": rnd, "witness": witness,
            "signature": signing.sign(agent_id, "rand-confirm", session_id, agent_id, seat, closed, rnd, witness)}
    return client.post(f"/sessions/{session_id}/rand_confirm", json=body, headers=hdr)


def _signed_confirm_delivery_body(client, session_id: str, agent_id: str, rationale: str) -> dict:
    """Sign a /sessions/{id}/confirm-delivery body (action_type='confirm', payload={})."""
    from emporia.identity import sign
    step_number = client.get(
        f"/sessions/{session_id}", headers={"x-emporia-agent-id": agent_id}
    ).json()["step_number"]
    signed_payload = {
        "session_id": session_id, "step_number": step_number, "action_type": "confirm",
        "payload": {}, "stable_id": _stable_of(agent_id), "peer_text_rationale": rationale,
    }
    return {"agent_id": agent_id, "rationale": rationale, "signature": sign(signed_payload, agent_id)}


def _signed_dispute_delivery_body(
    client, session_id: str, agent_id: str, reason: str, rationale: str
) -> dict:
    """Sign a /sessions/{id}/dispute-delivery body (action_type='dispute', payload={'reason'})."""
    from emporia.identity import sign
    step_number = client.get(
        f"/sessions/{session_id}", headers={"x-emporia-agent-id": agent_id}
    ).json()["step_number"]
    signed_payload = {
        "session_id": session_id, "step_number": step_number, "action_type": "dispute",
        "payload": {"reason": reason}, "stable_id": _stable_of(agent_id), "peer_text_rationale": rationale,
    }
    return {
        "agent_id": agent_id, "reason": reason, "rationale": rationale,
        "signature": sign(signed_payload, agent_id),
    }


# ============================================================================
# Federation
# ============================================================================



def _make_peer_batch(
    origin: str, items: list[dict], key: str = "listings"
) -> tuple[dict, str]:
    """Build a self-consistent signed federation batch from a throwaway keypair, for
    mocking a peer relay's response. `key` is the payload's item-list field name
    ("listings" or "challenges" — see identity.federation_signable_bytes). Returns
    (batch_dict, public_key_hex)."""
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from emporia.identity import federation_signable_bytes

    priv = ed25519.Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes_raw().hex()
    sig_hex = priv.sign(federation_signable_bytes(origin, key, items)).hex()
    return (
        {
            "origin_relay": origin,
            "origin_public_key_hex": pub_hex,
            "signature": sig_hex,
            key: items,
        },
        pub_hex,
    )


def _mock_peer_response(batch: dict):
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=batch)
    return resp


def _sample_challenge(tag: str) -> dict:
    """N12-2: challenge_id must be a genuine content address (import_challenge() now
    verifies it). `tag` only needs to make separate calls produce distinct challenges —
    it's folded into metadata (as the pre-nonce-split "nonce" field _recompute_challenge_id
    expects) rather than used as the literal challenge_id."""
    from emporia.engine.game_registry import _recompute_challenge_id

    data = {
        "game_type": "emporia:duel:v1",
        "creator_agent_id": "peer_agent", "creator_gateway_url": "https://peer.example/gw",
        "payment_mode": "free", "stake_amount": "0", "currency": "USD", "status": "open",
        "created_at": "2026-01-01T00:00:00+00:00", "expires_at": None,
        "origin_relay": "https://peer.example/relay", "metadata": {"nonce": f"sample-{tag}"},
    }
    data["challenge_id"] = _recompute_challenge_id(data)
    return data


def _p4_5_query_counts(session_id: str) -> dict[str, int]:
    """Row counts across every table DELETE /admin/sessions/{id} touches or
    reports on, for P4-5's cascade-delete tests."""
    import sqlite3

    from emporia.relay_state import DATABASE_PATH
    conn = sqlite3.connect(DATABASE_PATH)
    try:
        return {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            for table in ("participants", "actions", "messages", "sessions", "payments", "settlements")
        }
    finally:
        conn.close()


def _settlement_matrix_room(client, room_type, gate_type):
    """Create a room with the given room_type/gate_type, add a payer as a member
    (real /join for the free "open" gate; direct rooms_db.add_member for
    "paid" to avoid a real payment here — same simplification
    _settlement_matrix_agora makes for paid_invite), and directly record a
    settlement. Returns (room_id, payer_id, stranger_id).

    room_type="public" only ever pairs with gate_type="open" — create_room rejects
    any other combination (rooms.py: "Public rooms must use gate_type='open'"), so
    there is no public+paid cell to cover; see
    test_settlement_matrix_public_paid_room_is_unconstructible.
    """
    from emporia.relay_server import record_settlement
    from emporia.relay_state import DATABASE_PATH
    from emporia import rooms as rooms_db
    tag = f"{room_type}_{gate_type}"
    owner = f"n6mat_rm_{tag}_owner"
    payer = f"n6mat_rm_{tag}_payer"
    stranger = f"n6mat_rm_{tag}_stranger"
    _register_keyed(client, owner)
    _register(client, payer)
    _register(client, stranger)
    entry_fee = 100 if gate_type == "paid" else 0
    body = {"name": f"Room Matrix {tag}", "creator_id": owner, "room_type": room_type,
        "gate_type": gate_type}
    if entry_fee:
        body["entry_fee_cents"] = entry_fee
    r = client.post("/rooms", json=_signed_room(owner, body), headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    if gate_type == "open":
        _invite_direct(room_id, payer)      # a private room takes an invite whatever its gate
        join = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer})
        assert join.status_code == 200, join.text
    else:
        rooms_db.add_member(room_id, payer, db_path=DATABASE_PATH)
    record_settlement({
        "session_id": room_id, "winner_id": owner, "outcome_type": "room_entry",
        "status": "settled", "total_price_cents": entry_fee, "platform_fee_cents": 0,
        "winner_payout_cents": entry_fee, "platform_fee_bps": 0,
        "payment_intent_ids": [f"pi_{room_id}"], "transfer_id": None,
        "transfer_status": "direct", "payer_id": payer,
    })
    return room_id, payer, stranger


def _key_unreadable_but_for_sign_in():
    """`identity.sign` failing as with an unreadable key, for everything but a dashboard
    sign-in (M4: that is a signed JSON payload now too), so the call under test gets as
    far as signing its own payload."""
    from emporia import identity, wire
    real_sign = identity.sign

    def sign(payload, *a, **k):
        if payload.get("type") == wire.DASHBOARD_SIGN_IN:
            return real_sign(payload, *a, **k)
        raise RuntimeError("key unreadable")
    return sign


@contextmanager
def _wire_spy(name: str, kind: str):
    """Spy `wire.<name>` for both the relay's verifier and the signer (P293: signing.KINDS[kind]
    names the builder and looks it up when it signs, so patching wire covers both)."""
    from emporia import signing, wire
    assert signing.KINDS[kind].builder == name
    with patch.object(wire, name, wraps=getattr(wire, name)) as spy:
        yield spy


# ============================================================================
# MCP client paid-session auth (N1-3 regression: mcp_server.py sent no credential
# on session reads, so under N0-2 gating a genuine participant in a paid session
# couldn't even fetch step_number to sign their own turn)
# ============================================================================

class _ASGIHttpxAdapter:
    """Redirects mcp_server.py's module-level httpx.get/post calls to an in-process
    TestClient instead of a real socket, so an MCP-tool-level test exercises the real
    relay auth/gating code (challenge issuance, JWT verification, session ACL) without
    needing a live server on a real port — nothing else in this suite does that, and
    mcp_server.py only ever calls httpx.get/.post (verified), so scoping the patch to
    just those two attributes for the duration of one `with` block is safe. The error classes the tools catch
    (`ms.httpx.HTTPStatusError`, `ms.httpx.HTTPError`) are httpx's own."""

    import httpx as _httpx
    HTTPStatusError = _httpx.HTTPStatusError
    HTTPError = _httpx.HTTPError

    def __init__(self, test_client, base_url: str):
        self._client = test_client
        self._base = base_url.rstrip("/")

    def get(self, url, **kwargs):
        kwargs.pop("timeout", None)
        return self._client.get(url[len(self._base):], **kwargs)

    def post(self, url, **kwargs):
        kwargs.pop("timeout", None)
        return self._client.post(url[len(self._base):], **kwargs)


# ============================================================================
# Dashboard JWT auth (the only auth tier that works over a real network — header
# auth is loopback/Docker-gateway-only per EMPORIA_TRUST_LOCAL_HEADER_AUTH)
# ============================================================================

def _dashboard_jwt(client, agent_id: str) -> str:
    """Full /dashboard/challenge -> sign -> /dashboard/session round trip, returning
    the issued Bearer token, exactly as the agent's own bearer (mcp_server.py) does it
    (M4: the signature names the relay)."""
    from emporia import signing
    ch = client.post("/dashboard/challenge").json()
    r = client.post("/dashboard/session", json=signing.dashboard_session_body(agent_id, ch, "http://testserver"))
    assert r.status_code == 200, r.text
    return r.json()["token"]


# ============================================================================
# P16-1: crypto_box — the pure E2E envelope layer for encrypted DMs
#
# The relay never holds a private key and never sees plaintext, so every
# guarantee this feature makes is a property of *this* module, tested here in
# isolation from HTTP, the DB, and identity's key files.
# ============================================================================

def _x25519_pair():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    priv = X25519PrivateKey.generate()
    return priv, priv.public_key().public_bytes_raw().hex()


# ============================================================================
# P16-3: publishing an encryption key — and the INSERT OR REPLACE column wipe
# ============================================================================

def _publish_enc_key(client, agent_id: str, *, key: str | None = None, sig: str | None = None):
    from emporia import identity
    from emporia.wire import encryption_key_body, signed_encryption_key_payload

    pub = key if key is not None else identity.get_encryption_public_key_hex(agent_id)
    signature = sig if sig is not None else identity.sign(
        signed_encryption_key_payload(agent_id, pub), agent_id,
    )
    headers = {"X-Emporia-Agent-Id": agent_id}
    try:            # signed in as a real caller is (prod_client has no header shortcut); an agent registered
        headers.update(bearer_for(client, agent_id))    # without a real key keeps the header alone
    except Exception:  # noqa: BLE001
        pass
    return client.post(f"/agents/{agent_id}/encryption-key", json=encryption_key_body(pub, signature), headers=headers)


# ============================================================================
# P16-4: encrypted DM threads at the relay
#
# The relay's job here is narrow and entirely key-free: know which threads are
# encrypted, refuse the mode mismatches that would silently leak plaintext, and
# refuse an envelope no participant can open. It never decrypts anything.
# ============================================================================

def _enc_pair(client, a: str, b: str) -> None:
    for agent in (a, b):
        _register_keyed(client, agent)
        _publish_enc_key(client, agent)


def _seal_for(thread_id: str, sender: str, participants: list[str], text: str,
              msg_type: str = "chat", nonce: str = "") -> str:
    from emporia import crypto_box, identity, room_post

    recipients = {p: identity.get_encryption_public_key_hex(p) for p in participants}
    body = text if room_post.parse(text) is not None else room_post.canonical(room_post.body("note", text))
    return json.dumps(crypto_box.seal(
        body, recipients, crypto_box.message_aad("dm", thread_id, sender, "sealed", nonce),
    ))


def _send_dm_raw(client, thread_id: str, sender: str, content: str, msg_type: str = "chat",
                 nonce: str | None = None, *, seal: bool = True):
    """Send one DM as `sender`. Every thread is sealed, so a text is sealed to both agents
    here (as a client does); `seal=False` sends it as given, for a test of what the relay refuses."""
    from emporia.identity import sign
    from emporia.wire import (
        dm_thread_message_envelope,
        new_message_nonce,
        signed_dm_thread_payload,
    )

    # P18-2: every DM carries a sender-chosen nonce, bound into the signature (and,
    # on an encrypted thread, the AAD — see _send_encrypted_dm, which shares one
    # nonce across both).
    nonce = new_message_nonce() if nonce is None else nonce
    content, msg_type = _as_note(content, msg_type)
    if seal and msg_type != "sealed":
        info = client.get(f"/dm/{thread_id}", headers={"X-Emporia-Agent-Id": sender}).json()
        if info.get("encrypted"):
            content = _seal_for(thread_id, info.get("my_label") or sender, [info["agent_a"], info["agent_b"]],
                                content, msg_type, nonce)
            msg_type = "sealed"
    return client.post(
        f"/dm/{thread_id}/send",
        json=dm_thread_message_envelope(
            content, msg_type,
            sign(signed_dm_thread_payload(thread_id, content, msg_type, nonce), sender),
            nonce=nonce,
        ),
        headers={"X-Emporia-Agent-Id": sender},
    )


def _old_plaintext_thread(client, a: str, b: str, *texts: str) -> str:
    """A DM thread as an earlier release stored it: not encrypted, with plaintext messages
    from `a` (the relay no longer makes or accepts either, so the rows are written directly).
    Returns the thread id."""
    import uuid
    from datetime import UTC, datetime

    from emporia import rooms as rooms_db
    from emporia.identity import sign
    from emporia.relay_state import DB_LOCK, get_db
    from emporia.routes.dm import _dm_last_chain_hash
    from emporia.wire import new_message_nonce, signed_dm_thread_payload

    _enc_pair(client, a, b)
    r = client.post("/dm/start", json={"to_agent": b}, headers=bearer_for(client, a))
    assert r.status_code == 200, r.text
    tid = r.json()["thread_id"]
    with DB_LOCK, get_db() as conn:
        conn.execute("UPDATE dm_threads SET encrypted=0 WHERE thread_id=?", (tid,))
        for text in texts:
            content, kind = _as_note(text, "chat")
            nonce, now = new_message_nonce(), datetime.now(UTC).isoformat()
            conn.execute(
                "INSERT INTO dm_messages (message_id, thread_id, sender_id, content, msg_type, created_at, "
                "signature, nonce, chain_hash) VALUES (?,?,?,?,?,?,?,?,?)",
                (f"dmm_{uuid.uuid4().hex[:12]}", tid, a, content, kind, now,
                 sign(signed_dm_thread_payload(tid, content, kind, nonce), a), nonce,
                 rooms_db.compute_chain_hash(_dm_last_chain_hash(conn, tid), a, content, now)),
            )
    return tid


# ============================================================================
# P16-5: the client half — both clients seal and open transparently
# ============================================================================

def _sdk_wired(agent_id: str):
    import httpx as httpx_module

    from emporia.agent_sdk import EmporiaAgent
    from emporia.identity import get_public_key_hex
    from emporia.relay_server import app as relay_app

    a = EmporiaAgent(
        relay_url="http://testserver", agent_id=agent_id,
        public_key_hex=get_public_key_hex(agent_id),
    )
    a._http = httpx_module.AsyncClient(
        transport=httpx_module.ASGITransport(app=relay_app), base_url="http://testserver",
    )
    return a


# ============================================================================
# P18-3/4/5: room end-to-end encryption
# ============================================================================

def _enc_agents(client, *agent_ids):
    for a in agent_ids:
        _register_keyed(client, a)
        _publish_enc_key(client, a)


def _as_note(content: str, msg_type: str) -> tuple[str, str]:
    """Rooms v2: what a test that still says (plain text, "chat") sends: the text as a post body, kind note."""
    from emporia import crypto_box, room_post
    if crypto_box.looks_like_any_envelope(content):
        return content, "sealed"
    if room_post.parse(content) is not None:
        return content, msg_type
    kind = "note" if msg_type in ("chat", "collab") else msg_type
    if kind not in room_post.KINDS:
        return content, msg_type            # an invalid type, sent as it is: the relay must refuse it
    return room_post.canonical(room_post.body(kind, content)), kind


def _N(text: str) -> str:
    """Rooms v2: a message is a post body. The canonical body of a note that says `text`."""
    return _as_note(text, "chat")[0]


def _seal_room(room_id: str, sender: str, members: list[str], text: str,
               msg_type: str = "chat", nonce: str = "") -> str:
    from emporia import crypto_box, identity, room_post

    recipients = {m: identity.get_encryption_public_key_hex(m) for m in members}
    body = text if room_post.parse(text) is not None else room_post.canonical(room_post.body("note", text))
    return json.dumps(crypto_box.seal(
        body, recipients, crypto_box.message_aad("room", room_id, sender, "sealed", nonce),
    ))


def _send_room_raw(client, room_id: str, sender: str, content: str, msg_type: str = "chat",
                   nonce: str | None = None):
    from emporia.identity import sign
    from emporia.wire import new_message_nonce, room_message_envelope, signed_room_message_payload
    content, msg_type = _as_note(content, msg_type)

    # P19-5: every room message carries a sender-chosen nonce, bound into the
    # signature (and, on an encrypted room, the AAD — see _send_encrypted_room,
    # which shares one nonce across both), same shape as _send_dm_raw's.
    nonce = new_message_nonce() if nonce is None else nonce
    return client.post(
        f"/rooms/{room_id}/message",
        json=room_message_envelope(
            content, msg_type,
            sign(signed_room_message_payload(room_id, content, msg_type, nonce, _stable_of(sender)), sender),
            nonce,
        ),
        headers={"X-Emporia-Agent-Id": sender},
    )


def _send_encrypted_room(client, room_id: str, sender: str, members: list[str], text: str,
                         msg_type: str = "chat"):
    """Seal and send with one nonce shared by the AAD and the signature — the two
    must agree or the message is unreadable (P17-1) / unverifiable (P19-5)."""
    from emporia.wire import new_message_nonce

    nonce = new_message_nonce()
    sealed = _seal_room(room_id, sender, members, text, msg_type, nonce)
    return _send_room_raw(client, room_id, sender, sealed, "sealed", nonce=nonce)


def _encrypted_room(client, creator: str, joiners: list[str]) -> str:
    room = client.post("/rooms", json=_signed_room(creator, {"name": "p18 enc room", "description": "",
                                       "encrypted": True}),
                       headers={"X-Emporia-Agent-Id": creator}).json()["room_id"]
    for a in joiners:
        assert client.post(f"/rooms/{room}/join", json={"agent_id": a},
                           headers={"X-Emporia-Agent-Id": a}).status_code == 200
    return room


# ---------------------------------------------------------------------------
# P43-1: the docs are a surface an agent reads, so drift there is unreachable
# capability -- the same class as an api.ts client with no caller (P38), one
# layer up. Every other source-grep pin in this file compares source to source;
# these two are the first that compare source to docs.
# ---------------------------------------------------------------------------

_DOC_ROOT = Path(__file__).parent.parent


# ── P49: the REST surface gets the same watcher the MCP surface got ─────────
# P43 pinned MCP tool names and counts and recorded that REST routes were still
# watched by nobody -- `GET /sessions/{id}/audit` was missing from the dev skill
# and was found by reading, not by a test. P44 wrote down why it hadn't built
# the detector: the route list is prose with inline commentary, so matching it
# "needs a parser rather than a substring check". It needs a nine-line regex.
# The cost of not writing it, measured when it finally was: eight undocumented
# routes, two of them (`POST`/`GET /messages`) the core agent-to-agent
# messaging API, one (`DELETE /admin/sessions/{id}`) destructive -- and a
# paragraph stating a flow that exists does not exist.

# FastAPI mounts these itself; they are not Emporia's API and documenting them
# in a hand-written route list would be noise. Named explicitly rather than
# pattern-matched, so a real route that happened to live under /docs could not
# disappear through this hole.
_FRAMEWORK_ROUTES = frozenset({
    ("GET", "/docs"), ("GET", "/docs/oauth2-redirect"),
    ("GET", "/redoc"), ("GET", "/openapi.json"),
})


def _normalize_route(path: str) -> str:
    """`/agents/{agent_id}/inbox` and the doc's `/agents/{id}/inbox` are the
    same route; the parameter's *name* is the router's business and the doc
    reasonably uses a short one. A trailing query string in the doc is
    commentary about parameters, not a distinct path."""
    path = path.split("?", 1)[0]
    return re.sub(r"\{[^}]+\}", "{}", path.rstrip("/")) or "/"


def _all_app_routes(app=None):
    """Every route the relay serves, including those inside included routers.

    P56: `app.include_router()` on this FastAPI version appends an
    `_IncludedRouter` to `app.routes` rather than flattening the router's own
    routes into it. Every enumerator in this file walked `app.routes` directly
    and so went blind the moment a domain moved out of `relay_server` into
    `emporia/routes/` — reporting routes as unserved while they answered 200,
    and, far worse, silently no longer noticing an *undocumented* route added
    inside a router. Caught by P49's drift detector on the first extraction,
    which is exactly the job it was built for.
    """
    from emporia.relay_server import app as _app

    def walk(routes):
        for route in routes:
            # An `_IncludedRouter` exposes the router it wrapped as
            # `original_router`, not as `routes` — it is a matcher, not a
            # container. A `Mount` (the /ui static files) does carry `.routes`.
            inner = getattr(route, "original_router", None)
            nested = getattr(inner, "routes", None) or (
                getattr(route, "routes", None) if inner is None else None
            )
            if nested and not getattr(route, "methods", None):
                yield from walk(nested)
            else:
                yield route

    # Registration order is preserved deliberately: test_no_route_shadowing
    # reads it to decide whether a general path is registered ahead of a more
    # specific one, so a traversal that reverses or reorders turns that test
    # into a generator of false positives (it did, on the first attempt).
    return list(walk((app or _app).routes))


def _registered_rest_routes() -> set[tuple[str, str]]:
    return {
        (method, _normalize_route(route.path))
        for route in _all_app_routes()
        for method in (getattr(route, "methods", None) or set())
        if method not in {"HEAD", "OPTIONS"}
    } - _FRAMEWORK_ROUTES


# ============================================================================
# P45 — the x402 lane gets a payer
#
# P1b built the whole seller half of x402: a 402 challenge, a resource-binding
# assertion, facilitator /verify + /settle. P1brr then audited that wire shape
# against the v2 spec and recorded two things as *known unknowns* rather than
# claiming them covered: the optional `extra` field is never sent, and no real
# facilitator has ever been contacted. Both are discharged here.
#
# The first turned out not to be optional in practice. `extra` carries the
# EIP-712 domain (`name`, `version`) of the token contract, and an `exact`-EVM
# payer cannot construct the signing domain without it — so a challenge that
# omits `extra` is a challenge nothing can pay. That is F4: the rail had no
# payer partly because the challenge did not contain enough information to
# build one. `_x402_extra_for()` + `x402_requirement(extra=...)` fix it, and
# `x402_payer.py` is the payer that consumes it.
#
# Values below are the real Base Sepolia USDC ones, read off the contract
# during this pass (name() -> "USDC", version() -> "2", decimals() -> 6) and
# matching the x402 v2 specification's own worked example.
# ============================================================================

_P45_USDC_84532 = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"


_P45_PAY_TO = "0x209693Bc6afc0C5328bA36FaF03C514EF312287C"


# ============================================================================
# P45 — x402_payer.py
#
# These tests are the first in this repo that produce a real x402 credential.
# Everything x402 before P45 built or asserted the *seller* half against a
# mocked facilitator; `_x402_payment_signature_header()` above fakes a
# credential with `"signature": "0xsig"` precisely because nothing could make a
# genuine one.
#
# The offline tests below recover the signer from the signature rather than
# comparing it to a golden hex string: a fixed expected signature would pin the
# bytes without proving they mean anything, and would have to be regenerated
# every time a field moved. Recovery proves the EIP-712 domain and struct are
# the ones the token contract will actually accept.
#
# The interoperability half — that the public facilitator agrees — is the
# `testnet`-marked test at the end of this section, excluded from the default
# run. It was executed during P45 and recorded in docs/security-log.md.
# ============================================================================

# A fixed key, so a failure is reproducible. It is deliberately a *publicly
# known* one — `0x11…11`, whose address is a well-worn testnet address holding
# other people's faucet drips — and it is used only to produce signatures that
# are verified, never settled. The `testnet` settlement test refuses to run
# without an explicit funded key of the operator's own, because signing a
# settlement with a shared key spends a balance that isn't yours.
_P45_PAYER_KEY = "0x" + "11" * 32


def _p45_requirement(**overrides):
    """A Base Sepolia USDC requirement, in the shape build_x402_challenge()
    now emits — real contract address, real EIP-712 domain."""
    req = {
        "scheme": "exact",
        "network": "eip155:84532",
        "amount": "2500000",
        "asset": _P45_USDC_84532,
        "payTo": _P45_PAY_TO,
        "maxTimeoutSeconds": 300,
        "extra": {"name": "USDC", "version": "2"},
    }
    req.update(overrides)
    return req


# ═══════════════════════════════════════════════════════════════════════════
# P48 — the settlement window, closed by the chain
#
# _verify_x402_payment()'s docstring carried this gap from P1b to P47 and
# concluded it couldn't be closed: "x402 has no Idempotency-Key equivalent in
# its /settle contract". True about the protocol, and the wrong place to look.
# The `exact` scheme on EVM is EIP-3009, which keeps a permanent per-authorizer
# nonce map precisely so an authorization spends once — so the chain answers
# "was this payer charged?" without the facilitator's cooperation and without
# trusting its account of what it did.
#
# What the tests below have to establish, in order:
#   1. the double charge is real and reproducible (it is: two settles, one
#      purchase, every existing defense blind to it);
#   2. the intent record stops it;
#   3. "I couldn't reach the chain" never resolves to "settle again";
#   4. the intent retires, so a legitimate re-purchase still works.
# ═══════════════════════════════════════════════════════════════════════════

_P48_ENV = {
    "EMPORIA_X402_ENABLED": "1",
    "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
    "EMPORIA_X402_NETWORKS": "eip155:84532",
    "EMPORIA_X402_ASSET_EIP155_84532": "0x036CbD53842c5426634e7929541eC2318f3dCF7e",
    "EMPORIA_X402_EXTRA_EIP155_84532": '{"name": "USDC", "version": "2"}',
}


def edit_session_data(sid, fn):
    """Rewrite a stored game's data with `fn(data)`, as the relay would have stored it. Here, not in a test module,
    so test modules do not import each other for it (they did, in a circle)."""
    from datetime import UTC, datetime

    from emporia import relay_server as rs
    from emporia.module_sdk import SessionState
    s = rs.load_session(sid)
    fn(s["state"]["data"])
    rs.save_session(session_id=sid, module_type=s["module_type"], config=s["config"], payment_rules=s["payment_rules"],
                    state=SessionState.from_dict(s["state"]), current_agent=s["current_agent"],
                    step_number=s["step_number"], status="active", participants=s["participants"],
                    created_at=s["created_at"], updated_at=datetime.now(UTC).isoformat())
