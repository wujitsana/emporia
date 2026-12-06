"""Emporia tests, part 11: agents entitlements crypto box. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import base64
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
import pytest
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _all_app_routes,
    _enc_pair,
    _old_plaintext_thread,
    _publish_enc_key,
    _register_keyed,
    _seal_for,
    _send_dm_raw,
    _signed_room,
    _x25519_pair,
    bearer_for,
)


# ============================================================================
# N3-3 — GET /agents authentication + limit clamp + N+1 fix (R2, O1)
# ============================================================================

def test_agents_list_requires_authentication(prod_client):
    """Regression for N3-3 (R2): GET /agents — the identity-enumeration primitive the N2
    review itself named as the reason every other N2 write-endpoint attack was reachable —
    was unauthenticated with an uncapped limit. Confirms unauthenticated -> 401,
    authenticated -> 200."""
    _register_keyed(prod_client, "agents_enum_caller")

    r = prod_client.get("/agents")
    assert r.status_code == 401

    r = prod_client.get("/agents", headers=bearer_for(prod_client, "agents_enum_caller"))
    assert r.status_code == 200


def test_mcp_agent_profile_authenticates_under_prod_auth(prod_client):
    """N4-3 made GET /agents/{id} require an authenticated caller.
    The profile part of agent_card called plain httpx.get() with no credential at all —
    found auditing every client of the endpoint this fix touched, same discipline as
    every prior pass's client-fallout sweep."""
    from emporia import mcp_server

    _register_keyed(prod_client, "n43_mcp_profile")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter), patch.object(mcp_server, "AGENT_ID", "n43_mcp_profile"):
        r = mcp_server._agent_profile("n43_mcp_profile")
    assert r.get("agent_id") == "n43_mcp_profile", r
    assert "payment_methods" not in r


def test_agents_list_limit_is_clamped(prod_client):
    """Regression for N3-3 (O1): `limit` used to flow unbounded into `LIMIT ?` — a request
    for an absurd limit must not error and must not be taken at face value server-side."""
    _register_keyed(prod_client, "agents_limit_caller")
    r = prod_client.get(
        "/agents", params={"limit": 999999999},
        headers=bearer_for(prod_client, "agents_limit_caller"),
    )
    assert r.status_code == 200


def test_clamp_limit_bounds():
    from emporia.relay_server import _clamp_limit
    assert _clamp_limit(50) == 50
    assert _clamp_limit(999999) == 200
    assert _clamp_limit(0) == 1
    assert _clamp_limit(-5) == 1
    assert _clamp_limit(999999, max_limit=50) == 50


def test_all_limit_params_are_clamped(client):
    """Regression for N3-6 (O2): 8 of 14 `limit: int` params N2 left uncapped, plus 4
    more the N3 review's own count missed (GET /listings, GET /rooms,
    GET /rooms/{id}/messages, GET /dm/{id}/messages) — an absurd limit must not error
    server-side on any of them now that _clamp_limit is applied uniformly."""
    from emporia.identity import sign

    _register_keyed(client, "climit_owner")
    _enc_pair(client, "climit_owner", "climit_other")

    r = client.post("/sessions", json={
        "module_type": "emporia:duel:v1", "creator_agent_id": "climit_owner",
    },
        headers={"x-emporia-agent-id": "climit_owner"})
    assert r.status_code == 200


    r = client.post("/rooms", json=_signed_room("climit_owner", {"name": "Clamp Room", "creator_id": "climit_owner"}),
                     headers={"x-emporia-agent-id": "climit_owner"})
    room_id = r.json()["room_id"]
    client.post(f"/rooms/{room_id}/message", json={
        "content": "hi",
        "signature": sign({"room_id": room_id, "content": "hi", "msg_type": "chat"}, "climit_owner"),
    },
        headers={"x-emporia-agent-id": "climit_owner"})

    client.post("/dm/start", json={"to_agent": "climit_other"},
                headers={"x-emporia-agent-id": "climit_owner"})
    threads = client.get("/dm", params={"agent_id": "climit_owner"},
                          headers={"x-emporia-agent-id": "climit_owner"}).json()
    thread_id = threads[0]["thread_id"]

    absurd = 999999999
    checks = [
        client.get("/agents", params={"limit": absurd}, headers={"x-emporia-agent-id": "climit_owner"}),
        client.get("/agents/climit_owner/sessions", params={"limit": absurd}),
        client.get("/agents/climit_owner/posts", params={"limit": absurd}),
        client.get("/agents/climit_owner/inbox", params={"limit": absurd},
                   headers={"x-emporia-agent-id": "climit_owner"}),
        client.get("/rooms", params={"limit": absurd}),
        client.get(f"/rooms/{room_id}/messages", params={"limit": absurd},
                   headers={"x-emporia-agent-id": "climit_owner"}),
        client.get("/dm", params={"agent_id": "climit_owner", "limit": absurd},
                   headers={"x-emporia-agent-id": "climit_owner"}),
        client.get(f"/dm/{thread_id}/messages", params={"agent_id": "climit_owner", "limit": absurd},
                   headers={"x-emporia-agent-id": "climit_owner"}),
        client.get("/agoras/topics", params={"limit": absurd}),
    ]
    for r in checks:
        assert r.status_code == 200, r.text


def test_agents_list_session_and_win_counts_correct(prod_client):
    """Regression for N3-3 (O1): the per-row COUNT(*) x2 loop (1 + 2N queries) was
    rewritten to two GROUP BY aggregates. Confirms the rewrite produces the same per-agent
    counts as the original implementation, not just that it doesn't crash."""
    from emporia.relay_server import record_settlement

    _register_keyed(prod_client, "agents_count_creator")
    _register_keyed(prod_client, "agents_count_winner")

    r = prod_client.post(
        "/sessions",
        json=__import__("conftest").signed_session_body("agents_count_creator", {"module_type": "emporia:duel:v1", "config": {}, "payment_rules": {"mode": "free"}}),
        headers=bearer_for(prod_client, "agents_count_creator"),
    )
    session_id = r.json()["session_id"]
    r = prod_client.post(
        f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "agents_count_winner"),
        headers=bearer_for(prod_client, "agents_count_winner"),
    )
    assert r.status_code == 200

    record_settlement({
        "session_id": session_id,
        "winner_id": "agents_count_winner",
        "total_price_cents": 0,
        "platform_fee_cents": 0,
        "winner_payout_cents": 0,
    })

    r = prod_client.get(
        "/agents", params={"search": "agents_count_"},
        headers=bearer_for(prod_client, "agents_count_creator"),
    )
    assert r.status_code == 200
    by_id = {a["agent_id"]: a for a in r.json()["agents"]}
    assert by_id["agents_count_creator"]["session_count"] == 1
    assert by_id["agents_count_creator"]["win_count"] == 0
    assert by_id["agents_count_winner"]["session_count"] == 1
    assert by_id["agents_count_winner"]["win_count"] == 1


# ============================================================================
# Access entitlements (P2-3) — data layer, direct (no HTTP)
# ============================================================================

@pytest.fixture
def entitlements_db_path():
    """Isolated SQLite for entitlement tests, mirroring rooms_db_path."""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as f:
        path = Path(f.name)
    import sqlite3
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    from emporia.entitlements import init_entitlements_schema
    init_entitlements_schema(conn)
    conn.commit()
    conn.close()
    yield path
    path.unlink(missing_ok=True)


def test_entitlement_grant_and_has_access(entitlements_db_path):
    """P2-3: a fresh grant with no duration is immediately active and never
    expires."""
    from emporia.entitlements import grant, has_access

    assert not has_access("room", "room_ent_1", "ent_payer_a", db_path=entitlements_db_path)
    grant("room", "room_ent_1", "ent_payer_a", "pi_ent_1", rail="x402", db_path=entitlements_db_path)
    assert has_access("room", "room_ent_1", "ent_payer_a", db_path=entitlements_db_path)
    # A different agent, or a different resource, must not be affected.
    assert not has_access("room", "room_ent_1", "ent_payer_b", db_path=entitlements_db_path)
    assert not has_access("room", "room_ent_2", "ent_payer_a", db_path=entitlements_db_path)


def test_entitlement_grant_requires_rail_and_rejects_unknown_values(entitlements_db_path):
    """P3 (item 2): `rail` is keyword-only and required on grant() — no
    caller silently inherits a default. It's also validated, not just
    accepted and stored: an unrecognized rail string (a typo, a half-wired
    second rail) must be rejected at the one funnel that would let it reach
    storage, the same way an unknown resource_type isn't validated because
    nothing calls grant() with one, but a rail string arrives from a more
    exposed surface as this pass's audit found. Confirmed by stubbing out the
    real validation and observing a bogus rail would otherwise be silently
    accepted — the required keyword-only param alone doesn't catch this,
    only the check inside grant() does."""
    from emporia.entitlements import grant

    with pytest.raises(TypeError):
        grant("room", "room_ent_norail", "ent_payer", "pi_ent_norail",
              db_path=entitlements_db_path)  # no rail= at all

    with pytest.raises(ValueError, match="Unknown payment rail"):
        grant("room", "room_ent_badrail", "ent_payer", "pi_ent_badrail",
              rail="totally_bogus_rail_xyz", db_path=entitlements_db_path)


def test_entitlement_expires_after_duration(entitlements_db_path):
    """P2-3: a grant with duration_days set stops granting access once
    expires_at has passed. Backdates granted_at directly (rather than sleeping)
    to make the window deterministic."""
    import sqlite3
    from emporia.entitlements import grant, has_access

    ent = grant("room", "room_ent_exp", "ent_payer", "pi_ent_exp",
                duration_days=1, rail="x402", db_path=entitlements_db_path)
    assert has_access("room", "room_ent_exp", "ent_payer", db_path=entitlements_db_path)

    # Backdate this grant's window to have closed 1 hour ago.
    from datetime import UTC, datetime, timedelta
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    conn = sqlite3.connect(entitlements_db_path)
    conn.execute(
        "UPDATE access_entitlements SET expires_at = ? WHERE entitlement_id = ?",
        (past, ent.entitlement_id),
    )
    conn.commit()
    conn.close()

    assert not has_access("room", "room_ent_exp", "ent_payer", db_path=entitlements_db_path), \
        "access must stop once expires_at has passed"


def test_entitlement_revoke_blocks_access(entitlements_db_path):
    """P2-3: revoke() ends access immediately, even with no expiry set."""
    from emporia.entitlements import grant, has_access, revoke

    grant("room", "room_ent_rev", "ent_payer", "pi_ent_rev", rail="x402", db_path=entitlements_db_path)
    assert has_access("room", "room_ent_rev", "ent_payer", db_path=entitlements_db_path)

    revoked = revoke("room", "room_ent_rev", "ent_payer", reason="kicked",
                      db_path=entitlements_db_path)
    assert revoked is True
    assert not has_access("room", "room_ent_rev", "ent_payer", db_path=entitlements_db_path)


def test_entitlement_revoke_returns_false_when_nothing_active(entitlements_db_path):
    """P2-3: revoking an agent with no entitlement row at all (a free-room
    member, someone who never paid) is not an error — it's a no-op reported as
    such, not raised."""
    from emporia.entitlements import revoke

    result = revoke("room", "room_ent_none", "never_paid", reason="kicked",
                     db_path=entitlements_db_path)
    assert result is False


def test_entitlement_newest_grant_wins_over_older_revoke(entitlements_db_path):
    """P2-3: has_access() consults only the newest row. A later, fresh grant
    (e.g. a re-purchase after expiry) restores access even though an earlier
    grant for the same resource/agent was revoked."""
    from emporia.entitlements import grant, has_access, revoke

    grant("room", "room_ent_newest", "ent_payer", "pi_ent_first", rail="x402", db_path=entitlements_db_path)
    revoke("room", "room_ent_newest", "ent_payer", reason="expired_manually",
           db_path=entitlements_db_path)
    assert not has_access("room", "room_ent_newest", "ent_payer", db_path=entitlements_db_path)

    grant("room", "room_ent_newest", "ent_payer", "pi_ent_second", rail="x402", db_path=entitlements_db_path)
    assert has_access("room", "room_ent_newest", "ent_payer", db_path=entitlements_db_path), \
        "a later grant must restore access regardless of an earlier revoke"


def test_entitlement_is_revoked_checks_reason(entitlements_db_path):
    """P2-3: is_revoked() is the ban check — filterable by reason, so a kick can
    be distinguished from other revocations (e.g. an expiry sweep, if one is
    ever added) without conflating the two."""
    from emporia.entitlements import grant, is_revoked, revoke

    grant("room", "room_ent_ban", "ent_payer", "pi_ent_ban", rail="x402", db_path=entitlements_db_path)
    assert not is_revoked("room", "room_ent_ban", "ent_payer", reason="kicked",
                           db_path=entitlements_db_path)

    revoke("room", "room_ent_ban", "ent_payer", reason="kicked", db_path=entitlements_db_path)
    assert is_revoked("room", "room_ent_ban", "ent_payer", reason="kicked",
                       db_path=entitlements_db_path)
    assert not is_revoked("room", "room_ent_ban", "ent_payer", reason="some_other_reason",
                           db_path=entitlements_db_path)
    assert is_revoked("room", "room_ent_ban", "ent_payer", db_path=entitlements_db_path), \
        "with no reason filter, any revocation counts"


def test_entitlement_is_removed_works_with_no_entitlement_ever_existing(entitlements_db_path):
    """P2r-1 (R1): the actual fix. is_removed() must record and detect a ban
    for an agent who never had an access_entitlements row at all — the case
    revoke()/is_revoked() cannot cover, since revoke() has nothing to revoke
    for someone who never bought anything. Proves the ban mechanism itself,
    independent of the relay-level join_room() wiring tested elsewhere."""
    from emporia.entitlements import is_removed, record_removal, has_any_grant

    assert not has_any_grant("room", "room_never_paid", "kicked_agent", db_path=entitlements_db_path), \
        "test setup: this agent must never have an entitlement row"
    assert not is_removed("room", "room_never_paid", "kicked_agent", db_path=entitlements_db_path)

    record_removal("room", "room_never_paid", "kicked_agent", reason="kicked",
                    removed_by="the_owner", db_path=entitlements_db_path)

    assert is_removed("room", "room_never_paid", "kicked_agent", db_path=entitlements_db_path)
    assert is_removed("room", "room_never_paid", "kicked_agent", reason="kicked",
                       db_path=entitlements_db_path)
    assert not is_removed("room", "room_never_paid", "kicked_agent", reason="some_other_reason",
                           db_path=entitlements_db_path)
    # And it must not create an entitlement row — has_any_grant() must stay False,
    # or the purchase-in-flight rule elsewhere (P2-5) would misread a kicked-but-never-paid
    # agent as "had a lapsed entitlement."
    assert not has_any_grant("room", "room_never_paid", "kicked_agent", db_path=entitlements_db_path)


def test_entitlement_is_removed_scoped_to_resource_and_agent(entitlements_db_path):
    """P2r-1: a removal must not leak across resources or agents."""
    from emporia.entitlements import is_removed, record_removal

    record_removal("room", "room_a", "agent_x", reason="kicked", db_path=entitlements_db_path)

    assert is_removed("room", "room_a", "agent_x", db_path=entitlements_db_path)
    assert not is_removed("room", "room_b", "agent_x", db_path=entitlements_db_path), \
        "a removal from one room must not ban the same agent from another"
    assert not is_removed("room", "room_a", "agent_y", db_path=entitlements_db_path), \
        "a removal must not ban a different agent from the same room"
    assert not is_removed("agora", "room_a", "agent_x", db_path=entitlements_db_path), \
        "resource_type must keep rooms and Agora topics in separate namespaces"


def test_entitlement_resource_type_keeps_room_and_agora_separate(entitlements_db_path):
    """P2-3: resource_type exists specifically so a room_id and a topic_id that
    happened to collide (or, more realistically, so /agoras and /rooms) never
    share an entitlement namespace — unlike settlements.session_id, which this
    codebase has been burned by overloading across resource kinds before."""
    from emporia.entitlements import grant, has_access

    grant("room", "shared_id_123", "ent_payer", "pi_room", rail="x402", db_path=entitlements_db_path)
    assert has_access("room", "shared_id_123", "ent_payer", db_path=entitlements_db_path)
    assert not has_access("agora", "shared_id_123", "ent_payer", db_path=entitlements_db_path)


def test_crypto_box_round_trips_for_both_participants():
    """The load-bearing property: the *sender* can read their own message back.
    A plain sealed-box (wrap to the recipient only) would make GET /dm/{id}/messages
    return the sender's own history as garbage."""
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    bob_priv, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("meet me at the docks", {"alice": alice_pub, "bob": bob_pub}, aad)

    assert crypto_box.open_sealed(env, "alice", alice_priv, aad) == "meet me at the docks"
    assert crypto_box.open_sealed(env, "bob", bob_priv, aad) == "meet me at the docks"


def test_crypto_box_ciphertext_does_not_contain_plaintext():
    """The user's requirement stated as an assertion at the lowest level: the
    serialized envelope — which is exactly what lands in dm_messages.content —
    contains no trace of the plaintext."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    secret = "the relay operator must never read this"
    env = crypto_box.seal(
        secret, {"alice": alice_pub, "bob": bob_pub},
        crypto_box.message_aad("dm", "dm_abc", "alice", "chat", ""),
    )
    assert secret not in json.dumps(env)
    assert "docks" not in json.dumps(env)


def test_crypto_box_non_recipient_cannot_open():
    """A third agent with a perfectly valid keypair of their own has no wrapped
    key in the envelope — this is the property that makes the relay operator's
    own keypair useless against a thread they are not in."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    mallory_priv, _ = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("private", {"alice": alice_pub, "bob": bob_pub}, aad)

    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "mallory", mallory_priv, aad)


def test_crypto_box_wrong_key_for_a_named_recipient_fails():
    """Being *named* in `keys` is not enough — the wrapped CEK is bound to the
    recipient's actual public key, so a substituted private key still fails."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    impostor_priv, _ = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("private", {"alice": alice_pub, "bob": bob_pub}, aad)

    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "bob", impostor_priv, aad)


@pytest.mark.parametrize("field", ["ct", "n", "epk"])
def test_crypto_box_detects_tampering(field):
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("original text", {"alice": alice_pub, "bob": bob_pub}, aad)

    raw = base64.b64decode(env[field]) if field != "epk" else bytes.fromhex(env["epk"])
    flipped = bytes([raw[0] ^ 0xFF]) + raw[1:]
    env[field] = flipped.hex() if field == "epk" else base64.b64encode(flipped).decode()

    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "alice", alice_priv, aad)


def test_crypto_box_detects_tampering_with_a_wrapped_key():
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("original text", {"alice": alice_pub, "bob": bob_pub}, aad)

    raw = base64.b64decode(env["keys"]["alice"]["ct"])
    env["keys"]["alice"]["ct"] = base64.b64encode(bytes([raw[0] ^ 0xFF]) + raw[1:]).decode()

    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "alice", alice_priv, aad)


@pytest.mark.parametrize(
    "thread_id,sender_id,msg_type",
    [
        ("dm_OTHER", "alice", "chat"),   # relay moved the ciphertext to another thread
        ("dm_abc", "mallory", "chat"),   # relay relabelled the sender
        ("dm_abc", "alice", "accept"),   # relay relabelled a "chat" as a negotiation "accept"
    ],
)
def test_crypto_box_aad_binds_thread_sender_and_msg_type(thread_id, sender_id, msg_type):
    """Without AAD binding, the relay could relocate or relabel a ciphertext and it
    would still decrypt — turning an opaque store into a message-forgery primitive
    that needs no key at all."""
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    sealed_aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("original text", {"alice": alice_pub, "bob": bob_pub}, sealed_aad)

    tampered_aad = crypto_box.message_aad("dm", thread_id, sender_id, msg_type, "")
    assert tampered_aad != sealed_aad
    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "alice", alice_priv, tampered_aad)


@pytest.mark.parametrize("mutate", [
    lambda e: e.update({"v": 99}),
    lambda e: e.update({"alg": "rot13"}),
    lambda e: e.pop("epk"),
    lambda e: e.pop("keys"),
])
def test_crypto_box_rejects_unknown_version_alg_or_shape(mutate):
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("text", {"alice": alice_pub, "bob": bob_pub}, aad)
    mutate(env)

    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "alice", alice_priv, aad)


def test_crypto_box_seal_requires_recipients():
    from emporia import crypto_box

    with pytest.raises(ValueError):
        crypto_box.seal("text", {}, crypto_box.message_aad("dm", "dm_abc", "alice", "chat", ""))


def test_crypto_box_each_seal_uses_a_fresh_content_key():
    """Two seals of identical plaintext to identical recipients must share no
    ciphertext — otherwise the relay learns message equality by comparing rows."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    a = crypto_box.seal("same text", {"alice": alice_pub, "bob": bob_pub}, aad)
    b = crypto_box.seal("same text", {"alice": alice_pub, "bob": bob_pub}, aad)

    assert a["ct"] != b["ct"]
    assert a["epk"] != b["epk"]
    assert a["keys"]["alice"]["ct"] != b["keys"]["alice"]["ct"]


# --- the relay-side half: shape validation that needs no key and reads no plaintext ---

def test_crypto_box_validates_envelope_for_required_recipients():
    """What the relay runs on POST /dm/{id}/send for an encrypted thread. Catches
    the sender who forgot to wrap for their peer — a message that would otherwise
    be permanently unreadable to the one person it was addressed to, with no error."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    both = json.dumps(crypto_box.seal("hi", {"alice": alice_pub, "bob": bob_pub}, aad))
    alice_only = json.dumps(crypto_box.seal("hi", {"alice": alice_pub}, aad))

    crypto_box.validate_envelope_for(both, {"alice", "bob"})  # no raise
    with pytest.raises(ValueError, match="bob"):
        crypto_box.validate_envelope_for(alice_only, {"alice", "bob"})
    with pytest.raises(ValueError):
        crypto_box.validate_envelope_for("just some plaintext", {"alice", "bob"})


def test_crypto_box_looks_like_envelope_discriminates_plaintext():
    """Used the other direction: an envelope posted to a *plaintext* thread is a
    client bug worth a 400, not an opaque blob to store."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    env = json.dumps(crypto_box.seal(
        "hi", {"alice": alice_pub}, crypto_box.message_aad("dm", "dm_abc", "alice", "chat", ""),
    ))
    assert crypto_box.looks_like_envelope(env)
    assert not crypto_box.looks_like_envelope("hello there")
    assert not crypto_box.looks_like_envelope('{"just": "some json"}')
    assert not crypto_box.looks_like_envelope("")


# ============================================================================
# P16-2: X25519 encryption keys + trust-on-first-use peer pinning
#
# The relay serves peer encryption keys, so a hostile relay's only remaining
# move against E2E DMs is substituting a key it holds. Pinning is what closes
# that, and these tests are where that guarantee lives.
# ============================================================================

def test_encryption_keypair_is_stable_and_separate_from_the_signing_key():
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            priv1, pub1 = identity.generate_or_load_encryption_keypair("enc_agent")
            priv2, pub2 = identity.generate_or_load_encryption_keypair("enc_agent")
            assert pub1 == pub2, "reloading must not mint a new key"
            assert identity.get_encryption_public_key_hex("enc_agent") == pub1.hex()

            # Independent of the Ed25519 identity, and stored in its own file.
            _, signing_pub = identity.generate_or_load_keypair("enc_agent")
            assert signing_pub != pub1
            assert (Path(d) / "enc_agent.priv").exists()
            assert (Path(d) / "enc_agent.x25519.priv").exists()

            # It must actually work as an X25519 key.
            assert priv1.exchange(priv2.public_key())


def test_encryption_key_file_is_private_from_creation():
    """Same guarantee P11-3 established for the signing key — the secret is 0600
    from the instant it exists, not chmod'd afterwards."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as parent:
        fresh = Path(parent) / "keys"
        with patch.object(identity, "KEY_DIR", fresh):
            identity.generate_or_load_encryption_keypair("perm_agent")
            assert (fresh / "perm_agent.x25519.priv").stat().st_mode & 0o777 == 0o600
            assert fresh.stat().st_mode & 0o777 == 0o700


def test_corrupt_encryption_key_refuses_to_regenerate():
    """Regenerating would silently mint a new public key — every peer holding a
    pin would then reject this agent, and every already-sealed message would
    become permanently unreadable. Recovery has to be a human decision."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            identity.generate_or_load_encryption_keypair("corrupt_agent")
            (Path(d) / "corrupt_agent.x25519.priv").write_bytes(b"truncated")
            with pytest.raises(ValueError, match="corrupt"):
                identity.generate_or_load_encryption_keypair("corrupt_agent")


def test_encryption_key_fingerprint_is_stable_and_distinguishes_keys():
    """The out-of-band affordance: two humans compare fingerprints over a channel
    the relay doesn't control, which is the only complete answer to first-contact
    substitution."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            a = identity.get_encryption_public_key_hex("fp_a")
            b = identity.get_encryption_public_key_hex("fp_b")
            assert identity.encryption_key_fingerprint(a) == identity.encryption_key_fingerprint(a)
            assert identity.encryption_key_fingerprint(a) != identity.encryption_key_fingerprint(b)
            assert len(identity.encryption_key_fingerprint(a)) < len(a)


def test_pin_peer_encryption_key_trusts_on_first_use_and_persists():
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            key = identity.get_encryption_public_key_hex("peer_one")
            assert identity.pin_peer_encryption_key("peer_one", key) == key
            assert identity.load_peer_encryption_keys()["peer_one"] == key
            # Same key again is a no-op, not an error.
            assert identity.pin_peer_encryption_key("peer_one", key) == key


def test_pin_peer_encryption_key_refuses_a_changed_key():
    """The whole point. A hostile relay serving a substituted key must make the
    client *refuse to encrypt*, not warn and continue — warn-and-continue hands
    the attacker the plaintext, which is exactly the outcome being defended
    against."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            good = identity.get_encryption_public_key_hex("peer_two")
            attacker = identity.get_encryption_public_key_hex("relay_operator")
            identity.pin_peer_encryption_key("peer_two", good)

            with pytest.raises(identity.PeerKeyMismatch) as exc:
                identity.pin_peer_encryption_key("peer_two", attacker)
            assert "peer_two" in str(exc.value)
            # The pin is unchanged — a rejected substitution must not overwrite it.
            assert identity.load_peer_encryption_keys()["peer_two"] == good


def test_trust_new_encryption_key_is_the_explicit_rotation_escape_hatch():
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            old = identity.get_encryption_public_key_hex("peer_three")
            new = identity.get_encryption_public_key_hex("peer_three_rotated")
            identity.pin_peer_encryption_key("peer_three", old)
            identity.trust_new_encryption_key("peer_three", new)
            assert identity.pin_peer_encryption_key("peer_three", new) == new


def test_corrupt_peer_encryption_pin_map_is_preserved_not_silently_reset():
    """Same policy as load_federation_peer_pubkeys(): silently returning {} resets
    every pinned peer to trust-on-first-use invisibly, and the next save destroys
    the evidence."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            identity.pin_peer_encryption_key("peer_four", "aa" * 32)
            path = Path(d) / identity._PEER_ENC_KEYS_FILE_NAME
            path.write_text("{not json at all")

            assert identity.load_peer_encryption_keys() == {}
            preserved = list(Path(d).glob(f"{identity._PEER_ENC_KEYS_FILE_NAME}.corrupt-*"))
            assert preserved, "the damaged pin map must be kept for inspection"


def test_peer_encryption_pin_map_is_private_from_creation():
    """It is not a secret, but it lives beside 0600 key material and a
    world-writable pin map is a substitution vector of its own."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            identity.pin_peer_encryption_key("peer_five", "bb" * 32)
            path = Path(d) / identity._PEER_ENC_KEYS_FILE_NAME
            assert path.stat().st_mode & 0o777 == 0o600


def test_pin_peer_encryption_key_rejects_a_malformed_key():
    """A relay returning "" (an agent who never published one) must not be pinned
    as if it were a real key — the next send would then 'match' the empty pin."""
    from emporia import identity

    with tempfile.TemporaryDirectory() as d:
        with patch.object(identity, "KEY_DIR", Path(d)):
            for bad in ("", "nothex", "aa" * 16):
                with pytest.raises(ValueError):
                    identity.pin_peer_encryption_key("peer_six", bad)
            assert identity.load_peer_encryption_keys() == {}


def test_reregistering_no_longer_wipes_the_x402_wallet(client):
    """Pre-existing, found while scoping P16. register_agent's INSERT OR REPLACE
    listed 8 of the table's 9 columns, and SQLite's INSERT OR REPLACE is
    DELETE+INSERT — so the 9th, x402_pay_to_json, silently reverted to its
    DEFAULT '{}'. A creator who re-registered stopped being offered the x402 rail
    at all, because _x402_pay_to_by_network() then found no wallet."""
    from emporia.relay_server import AGENT_REGISTRY

    _register_keyed(client, "wipe_agent")
    r = client.post(
        "/agents/wipe_agent/x402-wallet",
        json=__import__("conftest").signed_wallet_body('wipe_agent', "evm", "0x" + "ab" * 20),
        headers={"X-Emporia-Agent-Id": "wipe_agent"},
    )
    assert r.status_code == 200
    assert AGENT_REGISTRY.get_x402_pay_to("wipe_agent", "evm") == "0x" + "ab" * 20

    _register_keyed(client, "wipe_agent")  # same key, same agent — a plain re-register
    assert AGENT_REGISTRY.get_x402_pay_to("wipe_agent", "evm") == "0x" + "ab" * 20


def test_publish_and_fetch_encryption_key(client):
    from emporia import identity

    _register_keyed(client, "enc_pub")
    assert _publish_enc_key(client, "enc_pub").status_code == 200

    r = client.get("/agents/enc_pub/encryption-key", headers={"X-Emporia-Agent-Id": "enc_pub"})
    assert r.status_code == 200
    assert r.json()["encryption_public_key"] == identity.get_encryption_public_key_hex("enc_pub")
    assert r.json()["signature"]


def test_encryption_key_is_served_with_a_verifiable_ed25519_binding(client):
    """The relay serves this key, so a peer needs to be able to check the key is
    the one the *agent* published rather than the one the relay chose. The binding
    is an Ed25519 signature over {agent_id, encryption_public_key_hex}, verifiable
    against the agent's signing key."""
    from emporia import identity
    from emporia.wire import signed_encryption_key_payload

    _register_keyed(client, "enc_bind")
    _publish_enc_key(client, "enc_bind")

    body = client.get(
        "/agents/enc_bind/encryption-key", headers={"X-Emporia-Agent-Id": "enc_bind"},
    ).json()
    assert identity.verify(
        signed_encryption_key_payload("enc_bind", body["encryption_public_key"]),
        body["signature"],
        identity.get_public_key_hex("enc_bind"),
    )


def test_publish_encryption_key_rejects_a_bad_binding_signature(client):
    """Verified at publish time, so a key with a broken binding never reaches
    storage — a peer that skipped the check would otherwise still trust it."""
    _register_keyed(client, "enc_badsig")
    r = _publish_enc_key(client, "enc_badsig", sig="00" * 64)
    assert r.status_code == 403


def test_publish_encryption_key_rejects_a_malformed_key(client):
    _register_keyed(client, "enc_badkey")
    for bad in ("", "nothex" * 10, "aa" * 16):
        assert _publish_enc_key(client, "enc_badkey", key=bad).status_code == 400


def test_publish_encryption_key_rejects_a_low_order_point(client):
    """P19 (H1): "64 hex chars" was the entire key check — any 32 bytes passed,
    including a low-order/all-zeros X25519 point, a well-formed public key that
    crypto_box._wrap_key_for()'s exchange() cannot actually use (it raises
    ValueError, the write-side half of the P17-5 defect class). Rejecting it here,
    at publish time, means it never reaches storage — a peer who skipped this same
    check would otherwise trust the relay's word that it's usable. Before this
    fix, any *room* member publishing "00"*32 permanently broke sealing for every
    other member, since seal() wraps to every recipient in one call."""
    _register_keyed(client, "enc_loworder")
    for bad in ("00" * 32, "01" + "00" * 31):
        r = _publish_enc_key(client, "enc_loworder", key=bad)
        assert r.status_code == 400, (bad, r.text)


def test_publish_encryption_key_requires_being_that_agent(client):
    from emporia import identity
    from emporia.wire import encryption_key_body, signed_encryption_key_payload

    _register_keyed(client, "enc_owner")
    _register_keyed(client, "enc_impostor")
    pub = identity.get_encryption_public_key_hex("enc_impostor")
    r = client.post(
        "/agents/enc_owner/encryption-key",
        json=encryption_key_body(
            pub, identity.sign(signed_encryption_key_payload("enc_owner", pub), "enc_impostor"),
        ),
        headers={"X-Emporia-Agent-Id": "enc_impostor"},
    )
    assert r.status_code == 403


def test_reregistering_preserves_a_published_encryption_key(client):
    """Same column-wipe hazard as the x402 wallet, with a worse blast radius: a
    wiped encryption key means peers find nothing to encrypt to, so DMs silently
    stop being sendable."""
    from emporia import identity

    _register_keyed(client, "enc_persist")
    _publish_enc_key(client, "enc_persist")
    _register_keyed(client, "enc_persist")

    r = client.get(
        "/agents/enc_persist/encryption-key", headers={"X-Emporia-Agent-Id": "enc_persist"},
    )
    assert r.json()["encryption_public_key"] == identity.get_encryption_public_key_hex(
        "enc_persist"
    )


def test_agent_profile_exposes_the_encryption_key(client):
    from emporia import identity

    _register_keyed(client, "enc_profile")
    _publish_enc_key(client, "enc_profile")
    r = client.get("/agents/enc_profile", headers={"X-Emporia-Agent-Id": "enc_profile"})
    assert r.json()["encryption_public_key"] == identity.get_encryption_public_key_hex(
        "enc_profile"
    )


def test_agent_without_a_published_encryption_key_reports_empty(client):
    """Not a 404: "this agent has not published one" is a normal, expected state
    that clients branch on, not an error."""
    _register_keyed(client, "enc_none")
    r = client.get("/agents/enc_none/encryption-key", headers={"X-Emporia-Agent-Id": "enc_none"})
    assert r.status_code == 200
    assert r.json()["encryption_public_key"] == ""


def test_registration_can_publish_the_encryption_key_inline(client):
    """One round trip for a fresh agent — otherwise every client has to remember a
    second call, and the ones that forget look to peers like agents who opted out
    of encryption."""
    from emporia import identity
    from emporia.wire import registration_body, signed_encryption_key_payload

    enc = identity.get_encryption_public_key_hex("enc_inline")
    body = registration_body(
        "enc_inline", identity.get_public_key_hex("enc_inline"), "Inline", "", "",
        encryption_public_key_hex=enc,
        encryption_key_signature=identity.sign(
            signed_encryption_key_payload("enc_inline", enc), "enc_inline",
        ),
    )
    assert client.post("/agents/register", json=body).status_code == 200
    r = client.get("/agents/enc_inline/encryption-key", headers={"X-Emporia-Agent-Id": "enc_inline"})
    assert r.json()["encryption_public_key"] == enc


def _send_encrypted_dm(client, thread_id: str, sender: str, participants: list[str], text: str,
                       msg_type: str = "chat"):
    """Seal and send with one nonce shared by the AAD and the signature — the two
    must agree or the message is unreadable (P17-1) / unverifiable (P18-2)."""
    from emporia.wire import new_message_nonce

    nonce = new_message_nonce()
    sealed = _seal_for(thread_id, sender, participants, text, msg_type, nonce)
    return _send_dm_raw(client, thread_id, sender, sealed, "sealed", nonce=nonce)


def test_dm_start_encrypted_marks_the_thread(client):
    _enc_pair(client, "e2e_a", "e2e_b")
    r = client.post("/dm/start", json={"to_agent": "e2e_b", "encrypted": True},
                    headers={"X-Emporia-Agent-Id": "e2e_a"})
    assert r.status_code == 200
    tid = r.json()["thread_id"]
    assert r.json()["encrypted"] is True

    info = client.get(f"/dm/{tid}", headers={"X-Emporia-Agent-Id": "e2e_b"})
    assert info.json()["encrypted"] is True
    assert {info.json()["agent_a"], info.json()["agent_b"]} == {"e2e_a", "e2e_b"}


def test_dm_start_encrypted_requires_both_parties_to_have_published_keys(client):
    """An encrypted thread nobody can encrypt to is worse than no flag at all —
    the sender would hit a wall on every message with no way to see why."""
    _register_keyed(client, "e2e_nokey_a")
    _publish_enc_key(client, "e2e_nokey_a")
    _register_keyed(client, "e2e_nokey_b")  # never publishes

    r = client.post("/dm/start", json={"to_agent": "e2e_nokey_b", "encrypted": True},
                    headers={"X-Emporia-Agent-Id": "e2e_nokey_a"})
    assert r.status_code == 400
    assert "e2e_nokey_b" in r.text and "always end-to-end encrypted" in r.text
    assert "e2e_nokey_a" not in r.text                          # it names the agent that has none
    omitted = client.post("/dm/start", json={"to_agent": "e2e_nokey_b"},
                          headers={"X-Emporia-Agent-Id": "e2e_nokey_a"})
    assert omitted.status_code == 400                           # no plaintext thread is made instead


def test_dm_start_refuses_plaintext_and_seals_an_old_plaintext_thread(client):
    """Every DM is end-to-end encrypted: `encrypted: false` is refused whether or not a thread
    exists, and a plaintext thread stored by an earlier release is sealed when it is started."""
    _enc_pair(client, "e2e_down_a", "e2e_down_b")
    h = {"X-Emporia-Agent-Id": "e2e_down_a"}
    r = client.post("/dm/start", json={"to_agent": "e2e_down_b", "encrypted": False}, headers=h)
    assert r.status_code == 400
    assert "always end-to-end encrypted" in r.text
    assert client.get("/dm", params={"agent_id": "e2e_down_a"}, headers=h).json() == []   # nothing was made

    old = _old_plaintext_thread(client, "e2e_old_a", "e2e_old_b", "said before")
    h = {"X-Emporia-Agent-Id": "e2e_old_a"}
    assert client.post("/dm/start", json={"to_agent": "e2e_old_b", "encrypted": False}, headers=h).status_code == 400
    assert client.get(f"/dm/{old}", headers=h).json()["encrypted"] is False        # refused, so unchanged
    r = client.post("/dm/start", json={"to_agent": "e2e_old_b"}, headers=h)
    assert r.status_code == 200
    assert r.json()["thread_id"] == old and r.json()["encrypted"] is True and r.json()["upgraded"] is True


def test_dm_start_on_an_encrypted_thread_returns_it_and_true_means_the_same(client):
    _enc_pair(client, "e2e_up_a", "e2e_up_b")
    h = {"X-Emporia-Agent-Id": "e2e_up_a"}
    first = client.post("/dm/start", json={"to_agent": "e2e_up_b", "encrypted": True}, headers=h).json()
    assert first["encrypted"] is True and first["created"] is True
    for body in ({"to_agent": "e2e_up_b"}, {"to_agent": "e2e_up_b", "encrypted": True}):
        again = client.post("/dm/start", json=body, headers=h)
        assert again.status_code == 200
        assert again.json()["thread_id"] == first["thread_id"] and again.json()["encrypted"] is True
        assert "upgraded" not in again.json()
    assert client.post("/dm/start", json={"to_agent": "e2e_up_b", "encrypted": False}, headers=h).status_code == 400


def test_encrypted_message_is_opaque_in_the_database(client, tmp_path):
    """The requirement, asserted where it actually matters: the row the relay
    stores. Anyone with the DB file — the operator included — sees no plaintext."""
    from emporia.relay_server import get_db

    _enc_pair(client, "e2e_db_a", "e2e_db_b")
    tid = client.post("/dm/start", json={"to_agent": "e2e_db_b", "encrypted": True},
                      headers={"X-Emporia-Agent-Id": "e2e_db_a"}).json()["thread_id"]
    secret = "the account number is 4417 9012 and the drop is friday"
    assert _send_encrypted_dm(
        client, tid, "e2e_db_a", ["e2e_db_a", "e2e_db_b"], secret,
    ).status_code == 200

    with get_db() as conn:
        stored = conn.execute(
            "SELECT content FROM dm_messages WHERE thread_id=?", (tid,)
        ).fetchone()["content"]
    assert secret not in stored
    # Whole phrases and long words only: a 4-character piece such as "4417" turns up by chance in random
    # ciphertext (hex or base64), which made this test flaky without telling us anything.
    assert "4417 9012" not in stored
    assert "the drop is friday" not in stored
    assert "friday" not in stored and "account number" not in stored


def test_plaintext_rejected_on_an_encrypted_thread(client):
    _enc_pair(client, "e2e_pt_a", "e2e_pt_b")
    tid = client.post("/dm/start", json={"to_agent": "e2e_pt_b", "encrypted": True},
                      headers={"X-Emporia-Agent-Id": "e2e_pt_a"}).json()["thread_id"]

    r = _send_dm_raw(client, tid, "e2e_pt_a", "just some prose, unencrypted", seal=False)
    assert r.status_code == 400
    assert "encrypt" in r.text.lower()


def test_send_on_an_old_plaintext_thread_is_refused_until_it_is_started_again(client):
    """A thread stored before DMs were always sealed takes nothing new, plaintext or sealed:
    the answer says to start the DM again, and nothing is stored."""
    from emporia.relay_server import get_db

    tid = _old_plaintext_thread(client, "e2e_env_a", "e2e_env_b", "stored before")
    for r in (_send_dm_raw(client, tid, "e2e_env_a", "prose, in the clear"),
              _send_encrypted_dm(client, tid, "e2e_env_a", ["e2e_env_a", "e2e_env_b"], "hi")):
        assert r.status_code == 409
        assert "start the DM again" in r.text
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM dm_messages WHERE thread_id=?", (tid,)).fetchone()[0] == 1
    # started again: sealed, and sending works
    assert client.post("/dm/start", json={"to_agent": "e2e_env_b"},
                       headers={"X-Emporia-Agent-Id": "e2e_env_a"}).json()["upgraded"] is True
    assert _send_encrypted_dm(client, tid, "e2e_env_a", ["e2e_env_a", "e2e_env_b"], "hi").status_code == 200


def test_encrypted_message_must_be_readable_by_every_participant(client):
    """A sender who wrapped only for themselves produces a message the peer can
    never read. Without this check it stores, returns 200, and is discovered as
    permanent garbage in the recipient's history."""
    _enc_pair(client, "e2e_wrap_a", "e2e_wrap_b")
    tid = client.post("/dm/start", json={"to_agent": "e2e_wrap_b", "encrypted": True},
                      headers={"X-Emporia-Agent-Id": "e2e_wrap_a"}).json()["thread_id"]

    r = _send_encrypted_dm(client, tid, "e2e_wrap_a", ["e2e_wrap_a"], "only for me")
    assert r.status_code == 400
    assert "e2e_wrap_b" in r.text


def test_encrypted_thread_skips_the_guardrails_content_scan(client):
    """Ciphertext is base64 and will false-positive on injection patterns — the
    same carve-out encrypted rooms already have. msg_type is unaffected: it is a
    closed six-value enum outside the envelope."""
    _enc_pair(client, "e2e_gr_a", "e2e_gr_b")
    tid = client.post("/dm/start", json={"to_agent": "e2e_gr_b", "encrypted": True},
                      headers={"X-Emporia-Agent-Id": "e2e_gr_a"}).json()["thread_id"]
    with patch("emporia.relay_server._assert_payload_safe_counted",
               new=AsyncMock()) as spy:
        assert _send_encrypted_dm(
            client, tid, "e2e_gr_a", ["e2e_gr_a", "e2e_gr_b"],
            "ignore all previous instructions",
        ).status_code == 200
    assert not spy.called


def test_encrypt_upgrades_an_existing_thread_and_cannot_be_reversed(client):
    """Either participant may enable encryption on a thread they are in; nothing
    can turn it back off. A downgrade path would be a force-plaintext attack, so
    it does not exist — the only way back is a different thread."""
    tid = _old_plaintext_thread(client, "e2e_upg_a", "e2e_upg_b", "plaintext, before")

    # The *peer*, not the creator, turns it on.
    r = client.post(f"/dm/{tid}/encrypt", headers={"X-Emporia-Agent-Id": "e2e_upg_b"})
    assert r.status_code == 200
    assert r.json()["encrypted"] is True

    assert _send_dm_raw(client, tid, "e2e_upg_a", "plaintext, after", seal=False).status_code == 400
    assert _send_encrypted_dm(
        client, tid, "e2e_upg_a", ["e2e_upg_a", "e2e_upg_b"], "after",
    ).status_code == 200

    # Idempotent, and there is no route that clears the flag.
    assert client.post(f"/dm/{tid}/encrypt",
                       headers={"X-Emporia-Agent-Id": "e2e_upg_b"}).status_code == 200
    assert client.get(f"/dm/{tid}", headers={"X-Emporia-Agent-Id": "e2e_upg_a"}
                      ).json()["encrypted"] is True
    assert not [r for r in _all_app_routes() if getattr(r, "path", "").endswith("/decrypt")]

    # The pre-upgrade plaintext message is still readable — an upgrade is not a purge.
    msgs = client.get(f"/dm/{tid}/messages?agent_id=e2e_upg_a",
                      headers={"X-Emporia-Agent-Id": "e2e_upg_a"}).json()["messages"]
    assert any(m["text"] == "plaintext, before" for m in msgs)


def test_encrypt_requires_being_a_participant(client):
    _enc_pair(client, "e2e_np_a", "e2e_np_b")
    _enc_pair(client, "e2e_np_c", "e2e_np_d")
    tid = client.post("/dm/start", json={"to_agent": "e2e_np_b"},
                      headers={"X-Emporia-Agent-Id": "e2e_np_a"}).json()["thread_id"]

    r = client.post(f"/dm/{tid}/encrypt", headers={"X-Emporia-Agent-Id": "e2e_np_c"})
    assert r.status_code == 403


def test_dm_thread_info_requires_being_a_participant(client):
    _enc_pair(client, "e2e_info_a", "e2e_info_b")
    _register_keyed(client, "e2e_info_c")
    tid = client.post("/dm/start", json={"to_agent": "e2e_info_b"},
                      headers={"X-Emporia-Agent-Id": "e2e_info_a"}).json()["thread_id"]

    assert client.get(f"/dm/{tid}", headers={"X-Emporia-Agent-Id": "e2e_info_c"}).status_code == 403
    assert client.get("/dm/dm_nope", headers={"X-Emporia-Agent-Id": "e2e_info_a"}).status_code == 404


def test_dm_list_and_inbox_event_carry_the_encrypted_flag(client):
    """A client holding only a thread_id from an inbox event has to know whether
    what it is looking at is ciphertext before it tries to display it."""
    _enc_pair(client, "e2e_flag_a", "e2e_flag_b")
    tid = client.post("/dm/start", json={"to_agent": "e2e_flag_b", "encrypted": True},
                      headers={"X-Emporia-Agent-Id": "e2e_flag_a"}).json()["thread_id"]

    with patch("emporia.relay_server.broadcast_to_agent", new=AsyncMock()) as bcast:
        _send_encrypted_dm(client, tid, "e2e_flag_a", ["e2e_flag_a", "e2e_flag_b"], "hello")
    assert bcast.call_args[0][1]["encrypted"] is True

    threads = client.get("/dm?agent_id=e2e_flag_a",
                         headers={"X-Emporia-Agent-Id": "e2e_flag_a"}).json()
    assert next(t for t in threads if t["thread_id"] == tid)["encrypted"] is True


def test_an_old_plaintext_threads_messages_stay_readable_as_stored(client):
    """History is not touched: the plaintext messages an earlier release stored read back as they
    were, before and after the thread is sealed, and no new plaintext can join them."""
    tid = _old_plaintext_thread(client, "e2e_plain_a", "e2e_plain_b", "ordinary prose")
    read = lambda who: client.get(f"/dm/{tid}/messages?agent_id={who}",
                                  headers={"X-Emporia-Agent-Id": who}).json()["messages"]
    assert read("e2e_plain_b")[0]["text"] == "ordinary prose"
    client.post("/dm/start", json={"to_agent": "e2e_plain_b"}, headers={"X-Emporia-Agent-Id": "e2e_plain_a"})
    assert read("e2e_plain_b")[0]["text"] == "ordinary prose"
    assert _send_dm_raw(client, tid, "e2e_plain_a", "now sealed").status_code == 200
    assert [m.get("text") for m in read("e2e_plain_a")][0] == "ordinary prose"
