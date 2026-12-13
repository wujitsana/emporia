"""Emporia tests, part 1: relay basics. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from emporia.relay_server import app
from tests.emporia_helpers import (
    _X402_ENV,
    _dashboard_jwt,
    _op_env,
    _register,
    _register_keyed,
    _test_pubkey,
)


# ============================================================================
# Health + Relay Descriptor
# ============================================================================

def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["service"] == "Emporia"
    assert "modules" in data


def test_health_advertises_x402_config(client):
    """P1b-7: /health gains x402_enabled/x402_networks/x402_facilitator —
    disabled by default (matches the byte-identical-402 contract from
    P1b-4), and reflects live config once enabled."""
    r_off = client.get("/health")
    assert r_off.status_code == 200
    assert r_off.json()["x402_enabled"] is False
    assert r_off.json()["x402_networks"] == []
    assert r_off.json()["x402_facilitator"] == ""

    with patch.dict(os.environ, {
        **_X402_ENV,
    }, clear=False):
        r_on = client.get("/health")
    assert r_on.status_code == 200
    assert r_on.json()["x402_enabled"] is True
    assert r_on.json()["x402_networks"] == ["eip155:8453"]
    assert r_on.json()["x402_facilitator"] == "https://facilitator.example.test"
    assert "x402" in r_on.json()["payment_rails"]


def test_health_and_agent_profile_route_through_the_shared_payment_rails_helper(client):
    """P3 (item 5): HTTP-level confirmation that both endpoints actually call
    _payment_rails() rather than each keeping its own inline copy: patches the
    helper to a spy and confirms both routes invoke it."""
    from emporia import relay_server

    _register(client, "p3_rails_spy_agent")
    calls = []
    real = relay_server._payment_rails

    def spy():
        calls.append(1)
        return real()

    with patch.object(relay_server, "_payment_rails", spy):
        r1 = client.get("/health")
        r2 = client.get("/agents/p3_rails_spy_agent",
            headers={"x-emporia-agent-id": "p3_rails_spy_agent"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert len(calls) == 2, f"both /health and /agents/{{id}} must call _payment_rails() — got {len(calls)}"
    assert r1.json()["payment_rails"] == r2.json()["payment_rails"]


def test_relay_card_well_formed(client):
    # Register the test owner agent and expose it via env so the descriptor endpoint serves it.
    _register(client, "test_relay_owner")
    with patch.dict(os.environ, {**_op_env("test_relay_owner")}):
        r = client.get("/relay-card")
    assert r.status_code == 200
    card = r.json()
    assert "agent_id" in card
    assert "capabilities" in card
    assert "publicKey" in card or "public_key" in card.get("security", {})


def test_relay_card_uses_shared_builder(client):
    """N10-2 (R2): the endpoint's response must equal identity.build_relay_descriptor()'s
    output for the same inputs — a single definition, not two hand-written copies that can
    drift (same class of gap as N8-5/R4). P1b-7 adds payment_rails on top of the shared
    builder's own output (identity.py stays payments-independent), so that key is merged
    in separately here rather than expected to come from the builder."""
    from emporia.identity import build_relay_descriptor
    from emporia.relay_server import _payment_rails

    pub_hex = "c" * 64
    _register(client, "test_relay_owner_2", pubkey=pub_hex)
    with patch.dict(os.environ, {**_op_env("test_relay_owner_2")}):
        r = client.get("/relay-card")
    assert r.status_code == 200
    expected = build_relay_descriptor(
        agent_id="test_relay_owner_2",
        base_url=r.json()["base_url"],
        public_key_hex=pub_hex,
        display_name=r.json()["display_name"],
        capabilities=r.json()["capabilities"],
    )
    expected["payment_rails"] = _payment_rails()
    assert r.json() == expected


def test_relay_card_advertises_payment_rails(client):
    """P1b-7: /relay-card advertised capabilities but no payment info at all —
    a peer had no way to learn what this relay accepts without a separate
    /health call. Reuses the same _payment_rails() seam as /health and
    GET /agents/{id}, confirmed here by comparing against a direct call
    rather than just checking the keys exist."""
    from emporia.relay_server import _payment_rails

    _register(client, "p1b7_relay_card_owner")
    with patch.dict(os.environ, {**_op_env("p1b7_relay_card_owner")}):
        r = client.get("/relay-card")
    assert r.status_code == 200
    card = r.json()
    assert card["payment_rails"] == _payment_rails()
    assert "payment_methods" not in card


@pytest.mark.parametrize("path", ["/.well-known/agent.json", "/.well-known/agent-card.json"])
def test_a2a_well_known_paths_404_in_owner_mode(client, path):
    """N10-1 (R1): Emporia squatted A2A's reserved discovery path with a non-conformant
    document, which is worse than not answering — a real A2A client's discovery fallback
    (agent-card.json -> agent.json, see Hermes's tools.py:_fetch_card) would accept the 200
    at face value instead of correctly concluding 'not an A2A peer'. Both paths must 404
    even when an owner agent is configured (i.e. even when /relay-card serves 200)."""
    _register(client, "test_relay_owner_404")
    with patch.dict(os.environ, {**_op_env("test_relay_owner_404")}):
        r = client.get(path)
    assert r.status_code == 404
    assert "/relay-card" in r.json()["detail"]


@pytest.mark.parametrize("path", ["/.well-known/agent.json", "/.well-known/agent-card.json"])
def test_a2a_well_known_paths_404_in_relay_only_mode(client, path):
    r = client.get(path)
    assert r.status_code == 404
    assert "/relay-card" in r.json()["detail"]


def test_modules_endpoint(client):
    r = client.get("/modules")
    assert r.status_code == 200
    assert "modules" in r.json()


# ============================================================================
# Ed25519 Identity
# ============================================================================

def test_ed25519_sign_verify_roundtrip():
    from emporia.identity import generate_or_load_keypair, sign, verify
    with tempfile.TemporaryDirectory() as d:
        with patch("emporia.identity.KEY_DIR", Path(d)):
            _, pub_bytes = generate_or_load_keypair("test_agent")
            pub_hex = pub_bytes.hex()
            payload = {"action": "test", "value": 42}
            sig = sign(payload, "test_agent")
            assert verify(payload, sig, pub_hex)


def test_ed25519_verify_rejects_tampered():
    from emporia.identity import generate_or_load_keypair, sign, verify
    with tempfile.TemporaryDirectory() as d:
        with patch("emporia.identity.KEY_DIR", Path(d)):
            _, pub_bytes = generate_or_load_keypair("test_agent2")
            pub_hex = pub_bytes.hex()
            payload = {"action": "test"}
            sig = sign(payload, "test_agent2")
            tampered = {"action": "TAMPERED"}
            assert not verify(tampered, sig, pub_hex)


def test_identity_generated_key_and_dir_are_private_from_creation():
    """P11-3: the previous write_bytes()-then-chmod() pattern created the key
    file at the umask default (typically 0o644) and only narrowed it to 0o600
    on the *next* syscall — a brief world-readable window, permanent if the
    process died in between. KEY_DIR itself was created with no mode at all
    (0o755, traversable). _write_secret_atomically() uses O_CREAT with the
    0o600 mode baked into the open() call, so there's no window; KEY_DIR is
    now created 0o700. Uses a nested subdirectory that doesn't exist yet, so
    KEY_DIR.mkdir() actually creates it fresh — the session-wide _test_keys_dir
    fixture's KEY_DIR was already created earlier in the run."""
    import stat

    from emporia.identity import generate_or_load_keypair
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "fresh_key_dir"
        with patch("emporia.identity.KEY_DIR", fresh_dir):
            generate_or_load_keypair("p11_3_perms_agent")
            dir_mode = stat.S_IMODE(fresh_dir.stat().st_mode)
            assert dir_mode == 0o700, oct(dir_mode)
            key_file = fresh_dir / "p11_3_perms_agent.priv"
            file_mode = stat.S_IMODE(key_file.stat().st_mode)
            assert file_mode == 0o600, oct(file_mode)


def test_identity_atomic_write_leaves_no_residue_on_failure():
    """P11-3: a failed write (disk full, permissions) must never leave a
    truncated file at the real key path — every caller branches on
    path.exists(), so a truncated file there would never self-heal. The
    previous write_bytes() call wrote directly to the final path; this
    asserts the new temp-then-rename write leaves neither the final path
    nor a stray .tmp file behind when os.replace() fails partway through."""
    from emporia.identity import generate_or_load_keypair
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "fresh_key_dir_2"
        with patch("emporia.identity.KEY_DIR", fresh_dir):
            with patch("os.replace", side_effect=OSError("disk full")):
                with pytest.raises(OSError):
                    generate_or_load_keypair("p11_3_atomic_agent")
            key_file = fresh_dir / "p11_3_atomic_agent.priv"
            assert not key_file.exists()
            leftovers = list(fresh_dir.glob("*.tmp")) if fresh_dir.exists() else []
            assert leftovers == [], leftovers


def test_identity_corrupt_private_key_fails_loud_and_is_left_untouched():
    """P11-4: a truncated key file (crash, disk-full mid-write — the exact
    failure _write_secret_atomically() (P11-3) prevents going forward, but
    not for a file that was already truncated before this pass) used to
    raise a bare `ValueError: An Ed25519 private key is 32 bytes long` out
    of cryptography's own code — no mention of which file, why, or what to
    do. Deliberately does NOT regenerate: a new key would silently mint a
    different public key and break this identity's existing relay
    registration, so recovery has to be a human decision. Asserts the
    corrupt file is left byte-for-byte untouched, since recovery (restore
    from backup) depends on it."""
    from emporia.identity import generate_or_load_keypair
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "corrupt_key_dir"
        fresh_dir.mkdir()
        key_file = fresh_dir / "p11_4_corrupt_agent.priv"
        key_file.write_bytes(b"\x01\x02\x03\x04\x05")
        with patch("emporia.identity.KEY_DIR", fresh_dir):
            with pytest.raises(ValueError) as exc_info:
                generate_or_load_keypair("p11_4_corrupt_agent")
        msg = str(exc_info.value)
        assert "corrupt" in msg.lower()
        assert "5 bytes" in msg
        assert str(key_file) in msg
        assert key_file.read_bytes() == b"\x01\x02\x03\x04\x05"


def test_identity_corrupt_relay_key_error_names_federation_not_reregistration():
    """P12: _load_or_generate_at() serves two very different callers —
    generate_or_load_keypair() (an agent's key, where "delete it to
    register as a new identity" is correct, local advice) and
    generate_or_load_relay_keypair() (the relay's own federation-signing
    identity, which every peer has TOFU-pinned — deleting it doesn't
    register anything locally, it makes every peer reject the replacement
    outright as a `peer key mismatch` that each peer operator must then
    clear on their own box). P11-4 shipped only the agent-key wording for
    both callers, so the relay-key error actively told operators to do the
    one thing that turns a local file problem into a multi-party outage.
    Writes a truncated relay key file and asserts the error mentions
    federation/peer pinning and does NOT say "register as a new identity"."""
    from emporia import identity
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "corrupt_relay_key_dir"
        fresh_dir.mkdir()
        key_file = fresh_dir / identity._RELAY_KEY_PATH_NAME
        key_file.write_bytes(b"\x01\x02\x03\x04\x05")
        with patch("emporia.identity.KEY_DIR", fresh_dir), \
             patch("emporia.identity._RELAY_KEYPAIR_CACHE", None):
            with pytest.raises(ValueError) as exc_info:
                identity.generate_or_load_relay_keypair()
        msg = str(exc_info.value)
        assert "corrupt" in msg.lower()
        assert "federation" in msg.lower() or "peer" in msg.lower()
        assert "register as a new identity" not in msg
        assert key_file.read_bytes() == b"\x01\x02\x03\x04\x05"


def test_identity_truncated_jwt_secret_self_heals():
    """P11-4: unlike a corrupt private key, a truncated JWT secret is safe to
    regenerate — the blast radius is only invalidating outstanding bearer
    tokens (an availability blip), versus silently continuing to HMAC-sign
    every dashboard/agent token with a shorter, weaker key (the read path had
    no length check at all before this). Writes a 7-byte file at the JWT
    secret path and asserts it self-heals to a fresh 32-byte secret rather
    than being used as-is or raising."""
    from emporia import identity
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "truncated_jwt_dir"
        fresh_dir.mkdir()
        secret_path = fresh_dir / identity._JWT_SECRET_FILE_NAME
        secret_path.write_bytes(b"\x01\x02\x03\x04\x05\x06\x07")
        with patch.object(identity, "KEY_DIR", fresh_dir), \
             patch.object(identity, "_RELAY_JWT_SECRET_CACHE", None):
            secret = identity.load_or_generate_relay_jwt_secret()
        assert len(secret) == 32
        assert secret != b"\x01\x02\x03\x04\x05\x06\x07"
        assert secret_path.read_bytes() == secret


def test_identity_save_federation_peer_pubkeys_is_actually_best_effort():
    """P12: save_federation_peer_pubkeys()'s docstring promises a write
    failure "degrades to in-memory-only pinning for this process's
    lifetime rather than raising — pinning is a hardening measure, not a
    correctness dependency the relay should crash over." But
    KEY_DIR.mkdir() sat *outside* the try that wraps the actual write, so
    a KEY_DIR whose parent is read-only raised OSError straight through
    the documented guarantee — exactly the read-only-container scenario
    the contract exists for, and exactly what fires mid federation pull in
    relay_server.py's _pull_federated_lobby(). Patches identity.KEY_DIR to
    a path under a directory made read-only (0o500 — no write bit, so
    mkdir() on the child fails), and asserts the call returns normally
    rather than raising."""
    from emporia import identity
    with tempfile.TemporaryDirectory() as d:
        readonly_parent = Path(d) / "readonly_parent"
        readonly_parent.mkdir(mode=0o500)
        try:
            unreachable_key_dir = readonly_parent / "keys"
            with patch.object(identity, "KEY_DIR", unreachable_key_dir):
                identity.save_federation_peer_pubkeys({"https://peer.example": "ab" * 32})
        finally:
            readonly_parent.chmod(0o700)


def test_identity_load_federation_peer_pubkeys_corrupt_file_logs_and_preserves_evidence(caplog):
    """P13-3: load_federation_peer_pubkeys() used to collapse "no file yet" and "file
    is corrupt" into the same silent {} — a corrupt pin file invisibly reset every
    previously-pinned peer back to trust-on-first-use, and the next successful
    federation sync would overwrite the corrupt file with a fresh one, destroying the
    evidence. Writes malformed JSON at the pin-map path and asserts: still returns {}
    (control flow unchanged — raising isn't safe here, see the function's docstring);
    a WARNING is logged naming the path; the malformed content survives byte-for-byte
    under a renamed *.corrupt-* sibling; nothing is written back to the original path."""
    import logging

    from emporia import identity
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "corrupt_pins_dir"
        fresh_dir.mkdir()
        pin_path = fresh_dir / identity._PEER_PUBKEYS_FILE_NAME
        garbage = b"{not valid json"
        pin_path.write_bytes(garbage)
        with patch.object(identity, "KEY_DIR", fresh_dir):
            with caplog.at_level(logging.WARNING, logger="emporia.identity"):
                result = identity.load_federation_peer_pubkeys()
        assert result == {}
        assert any("corrupt" in rec.message.lower() and str(pin_path) in rec.message for rec in caplog.records)
        assert all(rec.name == "emporia.identity" for rec in caplog.records)
        assert not pin_path.exists()
        preserved = list(fresh_dir.glob(f"{identity._PEER_PUBKEYS_FILE_NAME}.corrupt-*"))
        assert len(preserved) == 1, preserved
        assert preserved[0].read_bytes() == garbage


def test_identity_load_federation_peer_pubkeys_missing_file_returns_empty_silently(caplog):
    """P13-3: guards the FileNotFoundError branch — the ordinary first-run case —
    stays silent (no log, no renamed file), so a future edit can't collapse the two
    branches back together without a test noticing."""
    import logging

    from emporia import identity
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "no_pins_yet_dir"
        fresh_dir.mkdir()
        with patch.object(identity, "KEY_DIR", fresh_dir):
            with caplog.at_level(logging.WARNING, logger="emporia.identity"):
                result = identity.load_federation_peer_pubkeys()
        assert result == {}
        assert caplog.records == []
        assert list(fresh_dir.iterdir()) == []


def test_identity_load_room_chain_heads_corrupt_file_logs_under_identity_logger(caplog):
    """P22: load_room_chain_heads() used to log its corrupt-file warning under
    "emporia.relay" despite living in identity.py — a mislabeling that would have
    misdirected anyone grepping/filtering logs by module. Mirrors
    test_identity_load_federation_peer_pubkeys_corrupt_file_logs_and_preserves_evidence
    for the room-chain-heads analogue, asserting the logger name is "emporia.identity"."""
    import logging

    from emporia import identity
    with tempfile.TemporaryDirectory() as d:
        fresh_dir = Path(d) / "corrupt_room_heads_dir"
        fresh_dir.mkdir()
        heads_path = fresh_dir / identity._ROOM_CHAIN_HEADS_FILE_NAME
        garbage = b"{not valid json"
        heads_path.write_bytes(garbage)
        with patch.object(identity, "KEY_DIR", fresh_dir):
            with caplog.at_level(logging.WARNING, logger="emporia.identity"):
                result = identity.load_room_chain_heads()
        assert result == {}
        assert any("corrupt" in rec.message.lower() and str(heads_path) in rec.message for rec in caplog.records)
        assert all(rec.name == "emporia.identity" for rec in caplog.records)
        assert not heads_path.exists()
        preserved = list(fresh_dir.glob(f"{identity._ROOM_CHAIN_HEADS_FILE_NAME}.corrupt-*"))
        assert len(preserved) == 1, preserved
        assert preserved[0].read_bytes() == garbage


def test_build_relay_descriptor():
    from emporia.identity import build_relay_descriptor
    card = build_relay_descriptor(
        agent_id="test_agent",
        base_url="http://localhost:8088",
        public_key_hex="a" * 64,
        capabilities=["emporia:duel:v1"],
    )
    assert card["agent_id"] == "test_agent"
    assert "emporia:duel:v1" in card["capabilities"]
    assert card["publicKey"] == "a" * 64
    assert "messages" not in card["endpoints"]   # POST /messages retired 11-11
    assert "inbox" not in card["endpoints"]  # was a bogus route (R2), never real


# ============================================================================
# Agent Registration
# ============================================================================

def test_register_agent_requires_pubkey(client):
    r = client.post("/agents/register", json={
        "agent_id": "no_key_agent",
        "public_key_hex": "",
    })
    assert r.status_code == 400


def test_register_agent_success(client):
    r = client.post("/agents/register", json={
        "agent_id": "test_agent_001",
        "public_key_hex": _test_pubkey("test_agent_001"),
        "display_name": "Test Agent 001",
    })
    assert r.status_code == 200
    assert r.json()["status"] == "registered"


# ============================================================================
# N2-7 — minimal agent_id namespace hardening (R6)
# ============================================================================

def test_agent_id_rejects_cyrillic_homoglyph_of_existing_agent(client):
    """Regression for N2-7 (R6): registration bound a keypair to a name but never
    validated the name itself — a Cyrillic-а (U+0430) homoglyph of an existing agent_id
    was free and legitimately claimable, indistinguishable at a glance from the real
    agent everywhere the name is displayed (dashboard, GET /agents, federation). The
    Cyrillic а isn't in the now-enforced [a-z0-9_-] charset, so it's rejected outright —
    not accepted as a distinct name."""
    r = client.post("/agents/register", json={
        "agent_id": "quiet_harbour", "public_key_hex": _test_pubkey("quiet_harbour"),
    })
    assert r.status_code == 200

    homoglyph = "quiet_harbouг"  # Cyrillic а (U+0430) in place of the Latin a
    r = client.post("/agents/register", json={
        "agent_id": homoglyph, "public_key_hex": _test_pubkey(homoglyph),
    })
    assert r.status_code == 400
    assert "agent_id" in r.text


def test_agent_id_rejects_bad_charset_and_reserved_prefix(client):
    # Uppercase is folded to lowercase, not rejected — a case-insensitive namespace,
    # matching identity._key_path()'s own .lower(), so "Alice"/"alice" can't diverge into
    # two distinct registrations.
    r = client.post("/agents/register", json={
        "agent_id": "Has-Uppercase", "public_key_hex": _test_pubkey("Has-Uppercase"),
    })
    assert r.status_code == 200
    assert r.json()["agent_id"] == "has-uppercase"

    r = client.post("/agents/register", json={
        "agent_id": "has spaces", "public_key_hex": _test_pubkey("has spaces"),
    })
    assert r.status_code == 400

    r = client.post("/agents/register", json={
        "agent_id": "_shadow_relay", "public_key_hex": _test_pubkey("_shadow_relay"),
    })
    assert r.status_code == 400

    r = client.post("/agents/register", json={
        "agent_id": "ab", "public_key_hex": _test_pubkey("ab"),  # below the 3-char minimum
    })
    assert r.status_code == 400


def test_agent_id_nfkc_variant_collides_with_existing_name(client):
    """A Unicode *compatibility* variant (full-width Latin, here) is not a cross-script
    homoglyph — NFKC normalization folds it back to plain ASCII before validation, so it
    collides with an existing name through the ordinary key-mismatch check rather than
    silently registering as a distinct, confusable identity."""
    r = client.post("/agents/register", json={
        "agent_id": "nfkc_demo_agent", "public_key_hex": _test_pubkey("nfkc_demo_agent"),
    })
    assert r.status_code == 200

    fullwidth = "nfkc_demo_ａgent"  # fullwidth "ａ" (U+FF41), NFKC-folds to "a"
    r = client.post("/agents/register", json={
        "agent_id": fullwidth, "public_key_hex": _test_pubkey(fullwidth),
    })
    assert r.status_code == 409
    assert "already taken" in r.text


def test_agent_id_legitimate_new_name_still_registers(client):
    r = client.post("/agents/register", json={
        "agent_id": "legit-new-agent_2", "public_key_hex": _test_pubkey("legit-new-agent_2"),
    })
    assert r.status_code == 200
    assert r.json()["agent_id"] == "legit-new-agent_2"


def test_seeded_demo_agent_ids_still_validate(client):
    """The seed script's demo agent set must keep registering, or scripts/seed_demo_relay.py
    and every fixture built on it break the moment this validator ships."""
    from emporia.identity import get_public_key_hex
    for agent_id in ["hackathon_hermes", "alpha", "beta", "nemotron_strategist", "gamma"]:
        r = client.post("/agents/register", json={
            "agent_id": agent_id, "public_key_hex": get_public_key_hex(agent_id),
        })
        assert r.status_code == 200, (agent_id, r.text)


def _signed_challenge(client, profile_id: str) -> dict:
    """POST /agents/challenge, sign the nonce with a real Ed25519 key, and return the
    challenge_id/signature/public_key_hex a real register_agent MCP call would send."""
    from emporia import relay_server as _rs
    from emporia.identity import generate_or_load_keypair, sign
    from emporia.wire import relay_origin, signed_registration_payload
    _, pub_bytes = generate_or_load_keypair(profile_id)
    ch = client.post("/agents/challenge").json()
    relay = relay_origin(_rs.RELAY_BASE_URL)
    sig = sign(signed_registration_payload(ch["nonce"], relay, profile_id, pub_bytes.hex()), profile_id)
    return {
        "challenge_id": ch["challenge_id"],
        "challenge_signature": sig,
        "public_key_hex": pub_bytes.hex(),
        "relay": relay,
    }


def test_require_challenge_defaults_true_in_source():
    """The test suite forces EMPORIA_REQUIRE_CHALLENGE=0 at import time (permissive
    default for every other test), which masks the relay's actual default — this asserts
    the source-level default directly, as a guard against silently flipping it back."""
    import inspect
    from emporia import relay_config, relay_server
    src = inspect.getsource(relay_server)
    # read through the settings registry since S11: the hub reads the registry, and the registry's default is on
    assert 'REQUIRE_CHALLENGE = relay_config.value("EMPORIA_REQUIRE_CHALLENGE")' in src
    row = next(s for s in relay_config.UNLISTED if s.name == "EMPORIA_REQUIRE_CHALLENGE")
    assert row.default == "1" and row.kind == "bool"


@patch("emporia.relay_server.REQUIRE_CHALLENGE", True)
def test_register_agent_requires_challenge_when_mandatory(client):
    r = client.post("/agents/register", json={
        "agent_id": "no_challenge_agent",
        "public_key_hex": _test_pubkey("no_challenge_agent"),
    })
    assert r.status_code == 400


@patch("emporia.relay_server.REQUIRE_CHALLENGE", True)
def test_register_agent_with_valid_challenge_succeeds(client):
    with tempfile.TemporaryDirectory() as d:
        from emporia import identity
        with patch.object(identity, "KEY_DIR", Path(d)):
            proof = _signed_challenge(client, "challenge_agent")
            r = client.post("/agents/register", json={"agent_id": "challenge_agent", **proof})
            assert r.status_code == 200
            assert r.json()["status"] == "registered"


def test_challenge_cannot_be_reused(client):
    """A challenge_id can only ever consume once — a second registration attempt reusing
    it (even with a validly re-derived signature) is rejected as already-used.

    Note: this exercises sequential double-consumption, which the pre-fix code already
    rejected too (DB_LOCK serializes the whole check-then-write within one process) — it
    does not by itself prove the TOCTOU race (docs/security-log.md) is closed, since that only
    manifests across multiple processes sharing one DB file, which this single-process
    test suite doesn't exercise. Kept as a behavioral regression guard regardless."""
    with tempfile.TemporaryDirectory() as d:
        from emporia import identity
        with patch.object(identity, "KEY_DIR", Path(d)):
            proof = _signed_challenge(client, "reuse_agent")
            r1 = client.post("/agents/register", json={"agent_id": "reuse_agent", **proof})
            assert r1.status_code == 200
            # Same challenge_id + signature again — must fail, not re-register/no-op
            r2 = client.post("/agents/register", json={"agent_id": "reuse_agent_2", **proof})
            assert r2.status_code == 400
            assert "already used" in r2.json()["detail"].lower()


def test_challenge_unknown_id_rejected(client):
    r = client.post("/agents/register", json={
        "agent_id": "ghost_agent",
        "public_key_hex": _test_pubkey("ghost_agent"),
        "challenge_id": "ch_does_not_exist",
        "challenge_signature": "00" * 64,
    })
    assert r.status_code == 400
    assert "unknown challenge_id" in r.json()["detail"].lower()


def test_federation_peer_pins_persist_across_restart():
    """Pins survive a simulated relay restart: identity.save_federation_peer_pubkeys()
    writes to disk, and _ensure_federation_pins_loaded() rebuilds the in-memory pin map
    from that file when called against a fresh (post-restart) empty dict — a restart must
    not silently reset trust-on-first-use back to trust-on-first-use-again."""
    from emporia import identity, relay_server

    peer_url = "https://restart-peer.example"
    pub_hex = "a" * 64
    identity.save_federation_peer_pubkeys({peer_url: pub_hex})

    with patch.object(relay_server, "_FEDERATION_PEER_PUBKEYS", {}), \
         patch.object(relay_server, "_FEDERATION_PEER_PUBKEYS_LOADED", False):
        relay_server._ensure_federation_pins_loaded()
        assert relay_server._FEDERATION_PEER_PUBKEYS.get(peer_url) == pub_hex


def test_relay_jwt_secret_persists_across_restart():
    """Regression for N2-1: the JWT HMAC secret used to be secrets.token_bytes(32) at
    relay_server.py import time — regenerated fresh every process start, invalidating
    every outstanding dashboard/agent Bearer token relay-wide on every restart. Now
    persisted to disk; a fresh (post-restart) empty in-process cache must load the same
    bytes rather than minting a new secret."""
    from emporia import identity

    secret1 = identity.load_or_generate_relay_jwt_secret()
    with patch.object(identity, "_RELAY_JWT_SECRET_CACHE", None):
        secret2 = identity.load_or_generate_relay_jwt_secret()
    assert secret1 == secret2


def test_dashboard_jwt_survives_simulated_relay_restart():
    """End-to-end proof: a token minted before a simulated restart (in-process JWT secret
    cache cleared, forcing a reload from disk) still verifies after."""
    from emporia import identity

    with __import__("conftest").header_shim_off():
        client = TestClient(app, client=("127.0.0.1", 51216))
        _register_keyed(client, "restart_jwt_owner")
        token = _dashboard_jwt(client, "restart_jwt_owner")

        with patch.object(identity, "_RELAY_JWT_SECRET_CACHE", None):
            r = client.get(
                "/agents/restart_jwt_owner/inbox", headers={"Authorization": f"Bearer {token}"}
            )
            assert r.status_code == 200
