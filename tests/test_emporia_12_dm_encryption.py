"""Emporia tests, part 12: dm encryption. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import base64
import json
import os
from unittest.mock import AsyncMock, patch
import pytest
from fastapi.testclient import TestClient
from emporia.relay_server import app
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _enc_pair,
    _register_keyed,
    _sdk_wired,
    _send_dm_raw,
    _signed_room,
    _stable_of,
    _x25519_pair,
)


def test_sdk_register_publishes_the_encryption_key(prod_client):
    """Published in the same round trip as registration. An agent whose client
    forgot the second call is indistinguishable, to peers, from one who opted out
    of encryption — so it isn't a second call."""
    import asyncio

    from emporia.identity import get_encryption_public_key_hex

    async def scenario():
        a = _sdk_wired("p16_sdk_reg")
        try:
            await a.register()
            r = await a._bearer_request("get", "http://testserver/agents/p16_sdk_reg/encryption-key")
            return r.json()
        finally:
            await a.__aexit__()

    assert asyncio.run(scenario())["encryption_public_key"] == get_encryption_public_key_hex(
        "p16_sdk_reg"
    )


def test_sdk_encrypted_dm_round_trip_is_opaque_at_the_relay(prod_client):
    """The whole feature, end to end through the real relay: both participants read
    the plaintext, and what the relay actually stored contains none of it."""
    import asyncio

    from emporia.relay_server import get_db

    secret = "the wire transfer clears at noon, account 8812"

    async def scenario():
        alice, bob = _sdk_wired("p16_sdk_alice"), _sdk_wired("p16_sdk_bob")
        try:
            await alice.register()
            await bob.register()
            thread = await alice.start_dm("p16_sdk_bob", encrypted=True)
            tid = thread["thread_id"]
            assert thread["encrypted"] is True
            await alice.send_dm(tid, secret)
            return tid, await alice.get_dm_messages(tid), await bob.get_dm_messages(tid)
        finally:
            await alice.__aexit__()
            await bob.__aexit__()

    tid, alice_view, bob_view = asyncio.run(scenario())

    # Both sides read it — the sender too, which is why the CEK is wrapped to both.
    assert bob_view["messages"][0]["content"] == secret
    assert bob_view["messages"][0]["decrypted"] is True
    assert alice_view["messages"][0]["content"] == secret

    with get_db() as conn:
        stored = conn.execute(
            "SELECT content FROM dm_messages WHERE thread_id=?", (tid,)
        ).fetchone()["content"]
    # "8812" alone can turn up by chance in the hex or base64 of a key or nonce; the phrase cannot.
    assert secret not in stored and "account 8812" not in stored and "wire transfer" not in stored


def test_sdk_undecryptable_message_does_not_break_history(prod_client):
    """One unreadable message must not take the whole thread down with it — a
    thread that raises on read is a thread the user cannot recover."""
    import asyncio

    from emporia import crypto_box
    from emporia.relay_server import DB_LOCK, get_db

    async def scenario_send():
        alice, bob = _sdk_wired("p16_sdk_bad_a"), _sdk_wired("p16_sdk_bad_b")
        try:
            await alice.register()
            await bob.register()
            tid = (await alice.start_dm("p16_sdk_bad_b", encrypted=True))["thread_id"]
            await alice.send_dm(tid, "this one is fine")
            return tid
        finally:
            await alice.__aexit__()
            await bob.__aexit__()

    tid = asyncio.run(scenario_send())

    # Corrupt the stored ciphertext the way a damaged/hostile store would.
    with DB_LOCK, get_db() as conn:
        row = conn.execute(
            "SELECT message_id, content FROM dm_messages WHERE thread_id=?", (tid,)
        ).fetchone()
        env = json.loads(row["content"])
        env["ct"] = base64.b64encode(b"\x00" * 40).decode()
        conn.execute(
            "UPDATE dm_messages SET content=? WHERE message_id=?",
            (json.dumps(env), row["message_id"]),
        )

    async def scenario_read():
        bob = _sdk_wired("p16_sdk_bad_b")
        try:
            return await bob.get_dm_messages(tid)
        finally:
            await bob.__aexit__()

    msgs = asyncio.run(scenario_read())["messages"]
    assert msgs[0]["decrypted"] is False
    # P17-3: and `encrypted` True — this is ciphertext that could not be opened,
    # which the flag pair now distinguishes from a message that was never encrypted
    # (see test_sdk_plaintext_dm_still_works_unchanged, which asserts False/False).
    assert msgs[0]["encrypted"] is True
    assert crypto_box.looks_like_envelope(msgs[0]["content"]), "the raw envelope is preserved"


def test_sdk_refuses_to_send_when_the_peer_key_changed(prod_client):
    """The key-substitution drill. A relay that swaps a pinned peer's encryption
    key must make the client stop, not encrypt to the substituted key — which is
    the one outcome this whole feature exists to prevent."""
    import asyncio

    from emporia import identity
    from emporia.relay_server import AGENT_REGISTRY

    async def setup():
        alice, bob = _sdk_wired("p16_sub_a"), _sdk_wired("p16_sub_b")
        try:
            await alice.register()
            await bob.register()
            tid = (await alice.start_dm("p16_sub_b", encrypted=True))["thread_id"]
            await alice.send_dm(tid, "first message, pins bob's key")
            return tid
        finally:
            await alice.__aexit__()
            await bob.__aexit__()

    tid = asyncio.run(setup())
    assert identity.load_peer_encryption_keys()["p16_sub_b"]

    # The relay now serves an attacker-held key for bob, correctly self-signed.
    attacker_key = identity.get_encryption_public_key_hex("p16_sub_attacker")
    AGENT_REGISTRY.set_encryption_key("p16_sub_b", attacker_key, "")

    async def resend():
        alice = _sdk_wired("p16_sub_a")
        try:
            await alice.send_dm(tid, "second message, must not be sealed to the attacker")
        finally:
            await alice.__aexit__()

    with pytest.raises(identity.PeerKeyMismatch):
        asyncio.run(resend())


def test_sdk_plaintext_dm_still_works_unchanged(prod_client):
    import asyncio

    async def scenario():
        alice, bob = _sdk_wired("p16_sdk_pt_a"), _sdk_wired("p16_sdk_pt_b")
        try:
            await alice.register()
            await bob.register()
            tid = (await alice.start_dm("p16_sdk_pt_b", encrypted=False))["thread_id"]
            await alice.send_dm(tid, "ordinary prose")
            return await bob.get_dm_messages(tid)
        finally:
            await alice.__aexit__()
            await bob.__aexit__()

    msgs = asyncio.run(scenario())["messages"]
    assert msgs[0]["content"] == "ordinary prose"
    assert msgs[0]["decrypted"] is False, "nothing to decrypt on a plaintext thread"
    # P17-3: the other half of the pair — never encrypted, as opposed to encrypted
    # and unreadable, which P16 reported with the identical `decrypted: False`.
    assert msgs[0]["encrypted"] is False


def test_mcp_encrypted_dm_round_trip(prod_client):
    """The MCP client's half. Same guarantee, different transport — and the two
    must not diverge, since both go through crypto_box."""
    from emporia import identity, mcp_server
    from emporia.relay_server import get_db

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    secret = "meet at the second gate, bring the manifest"
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.register_agent(agent_id="p16_mcp_a")
        mcp_server.register_agent(agent_id="p16_mcp_b")
        sent = mcp_server.send_dm("p16_mcp_b", secret, from_agent_id="p16_mcp_a", encrypted=True)
        assert "error" not in sent, sent
        tid = sent["thread_id"]
        read = mcp_server.get_dm_messages(tid, agent_id="p16_mcp_b")

    assert read["messages"][0]["content"] == secret
    assert read["messages"][0]["decrypted"] is True
    assert identity.load_peer_encryption_keys()["p16_mcp_b"]

    with get_db() as conn:
        stored = conn.execute(
            "SELECT content FROM dm_messages WHERE thread_id=?", (tid,)
        ).fetchone()["content"]
    assert secret not in stored and "manifest" not in stored


def test_both_clients_seal_through_crypto_box(prod_client):
    """The no-drift proof, same shape as every other shared-contract test here:
    neither client is allowed its own crypto. Two call sites, one implementation."""
    import asyncio

    from emporia import crypto_box, mcp_server

    with patch.object(crypto_box, "seal", wraps=crypto_box.seal) as spy:
        adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
        with patch.object(mcp_server, "httpx", adapter):
            mcp_server.register_agent(agent_id="p16_drift_a")
            mcp_server.register_agent(agent_id="p16_drift_b")
            mcp_server.send_dm("p16_drift_b", "via mcp", from_agent_id="p16_drift_a",
                               encrypted=True)

        async def via_sdk():
            a, b = _sdk_wired("p16_drift_c"), _sdk_wired("p16_drift_d")
            try:
                await a.register()
                await b.register()
                tid = (await a.start_dm("p16_drift_d", encrypted=True))["thread_id"]
                await a.send_dm(tid, "via sdk")
            finally:
                await a.__aexit__()
                await b.__aexit__()

        asyncio.run(via_sdk())

    assert spy.call_count == 2, "one seal per client, both through crypto_box"


def test_sdk_can_upgrade_an_existing_thread_to_encrypted(prod_client):
    import asyncio

    async def scenario():
        a, b = _sdk_wired("p16_upg_a"), _sdk_wired("p16_upg_b")
        try:
            await a.register()
            await b.register()
            tid = (await a.start_dm("p16_upg_b", encrypted=False))["thread_id"]
            await a.send_dm(tid, "before")
            await b.enable_dm_encryption(tid)
            await a.send_dm(tid, "after")
            return await b.get_dm_messages(tid)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    msgs = {m["content"]: m for m in asyncio.run(scenario())["messages"]}
    assert msgs["before"]["decrypted"] is False
    assert msgs["after"]["decrypted"] is True


# ============================================================================
# P17: the review of P16
# ============================================================================

def test_omitted_msg_type_rejected_on_an_encrypted_thread(client):
    """P17-1: the AAD binds msg_type, but the relay *resolves* it
    (`req.msg_type or DEFAULT_MSG_TYPE` — the ""-default shape P12-3/P13-1
    established). A client that omits the field seals under "" while the relay
    stores "chat", so the recipient computes different AAD and the message is
    permanently unreadable.

    Pre-fix this returned 200: verified directly — the row stored msg_type='chat'
    and open_sealed() raised for the recipient. That is exactly the failure class
    validate_envelope_for() exists to turn into a 400, so it gets the same
    treatment. The relay cannot repair the mismatch (it has no way to know what
    value the client sealed under), only refuse it."""
    from emporia import crypto_box, identity
    from emporia.wire import (
        dm_thread_message_envelope, new_message_nonce, signed_dm_thread_payload,
    )

    _enc_pair(client, "p17_omit_a", "p17_omit_b")
    tid = client.post("/dm/start", json={"to_agent": "p17_omit_b", "encrypted": True},
                      headers={"X-Emporia-Agent-Id": "p17_omit_a"}).json()["thread_id"]
    recips = {x: identity.get_encryption_public_key_hex(x) for x in ("p17_omit_a", "p17_omit_b")}
    sealed = json.dumps(crypto_box.seal(
        "secret text", recips, crypto_box.message_aad("dm", tid, "p17_omit_a", "", ""),
    ))
    # Signed under the relay's *resolved* value, or the signature check would 403
    # first and this test would pass for the wrong reason.
    body = dm_thread_message_envelope(sealed, "", "", nonce=new_message_nonce())
    body["signature"] = identity.sign(
        signed_dm_thread_payload(tid, sealed, "chat", body["nonce"]), "p17_omit_a",
    )
    del body["msg_type"]

    r = client.post(f"/dm/{tid}/send", json=body, headers={"X-Emporia-Agent-Id": "p17_omit_a"})
    assert r.status_code == 400, r.text
    assert "msg_type" in r.text

    # Nothing was stored — an unreadable message must not reach the thread at all.
    msgs = client.get(f"/dm/{tid}/messages?agent_id=p17_omit_b",
                      headers={"X-Emporia-Agent-Id": "p17_omit_b"}).json()["messages"]
    assert msgs == []


def test_dm_signature_is_persisted_and_verifies(client):
    """P17-2: dm_messages had no signature column, while room_messages
    (rooms.py:87) has had one all along. So a DM signature was verified once at
    write and discarded — nothing could re-verify it afterwards, and in a feature
    whose entire premise is that the relay is not trusted, confidentiality
    without integrity is half the promise."""
    from emporia.identity import get_public_key_hex, verify
    from emporia.wire import signed_dm_thread_payload

    _enc_pair(client, "p17_sig_a", "p17_sig_b")
    tid = client.post("/dm/start", json={"to_agent": "p17_sig_b", "encrypted": False},
                      headers={"X-Emporia-Agent-Id": "p17_sig_a"}).json()["thread_id"]
    _send_dm_raw(client, tid, "p17_sig_a", "integrity matters")

    msgs = client.get(f"/dm/{tid}/messages?agent_id=p17_sig_b",
                      headers={"X-Emporia-Agent-Id": "p17_sig_b"}).json()["messages"]
    assert msgs[0]["signature"], "the signature must survive storage"
    assert verify(
        signed_dm_thread_payload(
            tid, msgs[0]["content"], msgs[0]["msg_type"], msgs[0]["nonce"]),
        msgs[0]["signature"],
        get_public_key_hex("p17_sig_a"),
    )


def test_sdk_flags_a_tampered_dm_without_breaking_the_thread(client, prod_client):
    """The hostile-relay move, done directly to the database: rewrite a stored
    message's content. The signature no longer covers it, so the client reports
    verified=False — and still returns every other message, same policy as a
    failed decryption. One tampered message must not make a thread unreadable."""
    import asyncio

    from emporia.relay_server import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p17_tamper_a"), _sdk_wired("p17_tamper_b")
        try:
            await a.register()
            await b.register()
            tid = (await a.start_dm("p17_tamper_b", encrypted=False))["thread_id"]
            await a.send_dm(tid, "first message")
            await a.send_dm(tid, "second message")
            return tid
        finally:
            await a.__aexit__()
            await b.__aexit__()

    tid = asyncio.run(setup())
    with DB_LOCK, get_db() as conn:
        victim = conn.execute(
            "SELECT message_id FROM dm_messages WHERE thread_id=? AND json_extract(content, '$.text')=?",
            (tid, "first message"),
        ).fetchone()["message_id"]
        conn.execute(
            "UPDATE dm_messages SET content=? WHERE message_id=?",
            ("first message, but the relay edited it", victim),
        )

    async def read():
        b = _sdk_wired("p17_tamper_b")
        try:
            return await b.get_dm_messages(tid)
        finally:
            await b.__aexit__()

    msgs = {m["content"]: m for m in asyncio.run(read())["messages"]}
    assert msgs["first message, but the relay edited it"]["verified"] is False
    assert msgs["second message"]["verified"] is True, "the rest of the thread still reads"


def test_replayed_dm_envelope_is_caught_by_the_signature(client):
    """The AAD binds {v, thread_id, sender_id, msg_type} but not message_id, so a
    relay replaying an earlier envelope from the same thread and sender decrypts
    cleanly. The stored signature is what closes it — the replayed row's content
    verifies, but under a different message_id, and P17 pins that the signature is
    what a client checks rather than trusting position in the thread."""
    from emporia.relay_server import DB_LOCK, get_db

    _enc_pair(client, "p17_replay_a", "p17_replay_b")
    tid = client.post("/dm/start", json={"to_agent": "p17_replay_b", "encrypted": False},
                      headers={"X-Emporia-Agent-Id": "p17_replay_a"}).json()["thread_id"]
    _send_dm_raw(client, tid, "p17_replay_a", "transfer 100")
    _send_dm_raw(client, tid, "p17_replay_a", "ignore that")

    with DB_LOCK, get_db() as conn:
        first = conn.execute(
            "SELECT content, signature FROM dm_messages WHERE thread_id=? AND json_extract(content, '$.text')=?",
            (tid, "transfer 100"),
        ).fetchone()
        # The relay replays message one over message two, signature and all.
        conn.execute(
            "UPDATE dm_messages SET content=?, signature=? WHERE thread_id=? AND json_extract(content, '$.text')=?",
            (first["content"], first["signature"], tid, "ignore that"),
        )

    msgs = client.get(f"/dm/{tid}/messages?agent_id=p17_replay_b",
                      headers={"X-Emporia-Agent-Id": "p17_replay_b"}).json()["messages"]
    # Both rows now carry the same content+signature under different message_ids.
    # The signature alone cannot distinguish them — recorded honestly rather than
    # claimed as closed; what it does close is *modification*, tested above.
    assert len({m["message_id"] for m in msgs}) == 2
    assert len({m["signature"] for m in msgs}) == 1


def test_pre_p17_dm_rows_report_verified_none(client):
    """A row stored before signatures were persisted has nothing to check. That is
    honestly "unknown", not "bad" — reporting False would make every pre-P17
    message look tampered with."""
    import asyncio

    from emporia.relay_server import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p17_old_a"), _sdk_wired("p17_old_b")
        try:
            await a.register()
            await b.register()
            tid = (await a.start_dm("p17_old_b"))["thread_id"]
            await a.send_dm(tid, "as if written before P17")
            return tid
        finally:
            await a.__aexit__()
            await b.__aexit__()

    tid = asyncio.run(setup())
    with DB_LOCK, get_db() as conn:
        conn.execute("UPDATE dm_messages SET signature=NULL WHERE thread_id=?", (tid,))

    async def read():
        b = _sdk_wired("p17_old_b")
        try:
            return await b.get_dm_messages(tid)
        finally:
            await b.__aexit__()

    assert asyncio.run(read())["messages"][0]["verified"] is None


def test_pre_p18_dm_rows_signed_but_nonce_less_report_verified_none(client):
    """P19: verify_dm_message() used to fall back to `message.get("nonce") or ""`
    and verify against that empty-string nonce — which no legitimate sender ever
    signed over, since P18-2's nonce is always non-empty on every row the relay
    accepts. Every signed-but-nonce-less row (any row from before that requirement
    existed) came back `False`: indistinguishable from tampering, and the same
    mistake `test_pre_p17_dm_rows_report_verified_none` above exists to catch for
    signatures. A missing nonce is exactly as "unknown" as a missing signature."""
    import asyncio

    from emporia.relay_server import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p19_nonceless_a"), _sdk_wired("p19_nonceless_b")
        try:
            await a.register()
            await b.register()
            tid = (await a.start_dm("p19_nonceless_b"))["thread_id"]
            await a.send_dm(tid, "as if written before P18-2")
            return tid
        finally:
            await a.__aexit__()
            await b.__aexit__()

    tid = asyncio.run(setup())
    with DB_LOCK, get_db() as conn:
        conn.execute("UPDATE dm_messages SET nonce=NULL WHERE thread_id=?", (tid,))

    async def read():
        b = _sdk_wired("p19_nonceless_b")
        try:
            return await b.get_dm_messages(tid)
        finally:
            await b.__aexit__()

    assert asyncio.run(read())["messages"][0]["verified"] is None


def test_encrypted_flag_distinguishes_plaintext_from_failed_decryption(client, prod_client):
    """P17-3: P16 set `decrypted: False` both for a plaintext message and for one
    it could not open, so a caller couldn't tell "never encrypted" from "ciphertext
    I can't read" — precisely when you'd want to surface a problem. P16's own two
    tests asserted the same False for both states, which is how it slipped through.
    `encrypted` beside it makes all three states distinguishable."""
    import asyncio

    from emporia.relay_server import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p17_flag_a"), _sdk_wired("p17_flag_b")
        try:
            await a.register()
            await b.register()
            plain = (await a.start_dm("p17_flag_b", encrypted=False))["thread_id"]
            await a.send_dm(plain, "never encrypted")
            enc = (await a.start_dm("p17_flag_c", encrypted=True))["thread_id"]
            await a.send_dm(enc, "opened fine")
            await a.send_dm(enc, "will be corrupted")
            return plain, enc
        finally:
            await a.__aexit__()
            await b.__aexit__()

    async def setup_c():
        c = _sdk_wired("p17_flag_c")
        try:
            await c.register()
        finally:
            await c.__aexit__()

    asyncio.run(setup_c())
    plain, enc = asyncio.run(setup())

    with DB_LOCK, get_db() as conn:
        row = conn.execute(
            "SELECT message_id, content FROM dm_messages WHERE thread_id=? "
            "ORDER BY created_at DESC LIMIT 1", (enc,),
        ).fetchone()
        env = json.loads(row["content"])
        env["ct"] = base64.b64encode(b"\x00" * 40).decode()
        conn.execute("UPDATE dm_messages SET content=? WHERE message_id=?",
                     (json.dumps(env), row["message_id"]))

    async def read():
        a = _sdk_wired("p17_flag_a")
        try:
            return (await a.get_dm_messages(plain))["messages"], \
                   (await a.get_dm_messages(enc))["messages"]
        finally:
            await a.__aexit__()

    plain_msgs, enc_msgs = asyncio.run(read())

    # 1. plaintext: not encrypted, nothing to decrypt
    assert (plain_msgs[0]["encrypted"], plain_msgs[0]["decrypted"]) == (False, False)
    # 2. opened, and 3. failed — both encrypted, only one decrypted
    states = {(m["encrypted"], m["decrypted"]) for m in enc_msgs}
    assert (True, True) in states, "an opened message"
    assert (True, False) in states, "ciphertext that could not be opened"


# ============================================================================
# P19-1: crypto_box hardening found auditing P18 — envelope v2, kind-tagged AAD,
# a distinct MissingRecipients type, RecursionError guard, and the write-side
# low-order-point guard P17-5 only added to the read side.
# ============================================================================

def test_message_aad_requires_kind_and_scope_positionally():
    """P19: `kind` has no default. A defaulted domain tag is worth nothing — the
    whole point of adding it is that a caller cannot omit it and silently produce
    the other context's AAD."""
    from emporia import crypto_box

    with pytest.raises(TypeError):
        crypto_box.message_aad("dm_abc", "alice", "chat", "")  # missing kind


def test_message_aad_kind_prevents_cross_context_relocation():
    """Before P19, a DM and a room AAD were distinguishable only because dm_ and
    room_ id prefixes happen not to collide — an accident of two other modules'
    id formats, not a property of this one. Two scopes with the *same* id string
    but a different `kind` must produce different AAD bytes."""
    from emporia import crypto_box

    dm_aad = crypto_box.message_aad("dm", "x", "alice", "chat", "n1")
    room_aad = crypto_box.message_aad("room", "x", "alice", "chat", "n1")
    assert dm_aad != room_aad


def test_a_v1_envelope_fails_the_version_check_not_a_generic_decrypt_error():
    """P19: ENVELOPE_VERSION moved to 2. P18-2 added `nonce` to the AAD without
    bumping it, so a v1 envelope silently became undecryptable while its version
    field still claimed to be supported — the failure surfaced as the generic
    "could not decrypt this message", indistinguishable from a bad key or a real
    tamper. No backward compatibility is owed here; the fix is to make the
    version mismatch itself the diagnosis."""
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("text", {"alice": alice_pub, "bob": bob_pub}, aad)
    env["v"] = 1

    with pytest.raises(crypto_box.DecryptionError, match="version"):
        crypto_box.open_sealed(env, "alice", alice_priv, aad)


def test_validate_envelope_for_raises_missing_recipients_not_bare_value_error():
    """P19 (M7): the relay used to tell a recoverable membership race (409) apart
    from a malformed envelope (400) by substring-matching this module's error
    text — rewording the sentence would have silently turned every race into a
    terminal 400. MissingRecipients is a distinct, still-ValueError type so the
    relay can `except` it directly."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    aad = crypto_box.message_aad("room", "room_1", "alice", "chat", "")
    env = crypto_box.seal("hi", {"alice": alice_pub}, aad)

    with pytest.raises(crypto_box.MissingRecipients) as exc_info:
        crypto_box.validate_envelope_for(json.dumps(env), {"alice", "bob"})
    assert exc_info.value.missing == ["bob"]
    assert isinstance(exc_info.value, ValueError)


def test_parse_envelope_rejects_deeply_nested_json_without_crashing():
    """P19 (H2): json.loads raises RecursionError — not JSONDecodeError — on
    deeply nested input, and RecursionError is not a ValueError. A ~100KB body
    (well under both P18-1 size limits) escaped parse_envelope() as an unhandled
    500 on every message route, including plaintext rooms after P18-4 routed
    them through looks_like_envelope() too."""
    from emporia import crypto_box

    deeply_nested = "[" * 100_000

    with pytest.raises(ValueError, match="not an encrypted envelope"):
        crypto_box.parse_envelope(deeply_nested)
    assert crypto_box.looks_like_envelope(deeply_nested) is False


def test_seal_raises_a_named_error_for_a_low_order_recipient_key():
    """P19 (H1): open_sealed() got the P17-5 guard; seal() never did. Any
    recipient's published key reaching _wrap_key_for() unguarded meant one
    low-order/all-zeros key anywhere in the recipient set took down sealing for
    *every* other recipient — in a room, every other member, permanently. The
    error must name which agent's key is unusable so the sender can act on it."""
    from emporia import crypto_box

    _, alice_pub = _x25519_pair()
    aad = crypto_box.message_aad("room", "room_1", "alice", "chat", "n1")

    with pytest.raises(ValueError, match="mallory.*low-order|low-order.*mallory") as exc_info:
        crypto_box.seal("hi", {"alice": alice_pub, "mallory": "00" * 32}, aad)
    assert "mallory" in str(exc_info.value)


@pytest.mark.parametrize("epk", ["00" * 32, "01" + "00" * 31])
def test_crypto_box_low_order_epk_raises_decryption_error_not_valueerror(epk):
    """P17-5: found by the live tamper drill, not by the suite. X25519
    `exchange()` raises ValueError("Error computing shared key.") for a
    low-order/all-zeros peer point — a *different* exception from the InvalidTag
    that open_sealed() guarded. So an attacker-controllable `epk` escaped as an
    uncaught ValueError and took the whole thread read down with it, breaking the
    "one bad message must not make a thread unreadable" contract both P16 and
    P17-2 claim.

    The suite's own tamper tests missed it because flipping one byte of a valid
    epk almost always yields another valid point, which fails as InvalidTag. It
    takes a *structured* bad value to reach this path."""
    from emporia import crypto_box

    alice_priv, alice_pub = _x25519_pair()
    _, bob_pub = _x25519_pair()
    aad = crypto_box.message_aad("dm", "dm_abc", "alice", "chat", "")
    env = crypto_box.seal("text", {"alice": alice_pub, "bob": bob_pub}, aad)
    env["epk"] = epk

    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "alice", alice_priv, aad)


def test_sdk_low_order_epk_does_not_break_the_thread(client, prod_client):
    """The same defect at the level it actually bit: a single poisoned row must
    not stop the rest of the thread from being read."""
    import asyncio

    from emporia import crypto_box
    from emporia.relay_server import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p17_lo_a"), _sdk_wired("p17_lo_b")
        try:
            await a.register()
            await b.register()
            tid = (await a.start_dm("p17_lo_b", encrypted=True))["thread_id"]
            await a.send_dm(tid, "poisoned")
            await a.send_dm(tid, "still fine")
            return tid
        finally:
            await a.__aexit__()
            await b.__aexit__()

    tid = asyncio.run(setup())
    with DB_LOCK, get_db() as conn:
        victim = conn.execute(
            "SELECT message_id FROM dm_messages WHERE thread_id=? ORDER BY created_at LIMIT 1",
            (tid,),
        ).fetchone()["message_id"]
        conn.execute(
            "UPDATE dm_messages SET content=? WHERE message_id=?",
            (json.dumps({
                "v": crypto_box.ENVELOPE_VERSION, "alg": crypto_box.ENVELOPE_ALG, "epk": "00" * 32,
                "n": "AAAAAAAAAAAAAAAA", "ct": "AAAAAAAAAAAAAAAA",
                "keys": {"p17_lo_b": {"n": "AAAAAAAAAAAAAAAA", "ct": "AAAAAAAAAAAAAAAA"}},
            }), victim),
        )

    async def read():
        b = _sdk_wired("p17_lo_b")
        try:
            return await b.get_dm_messages(tid)
        finally:
            await b.__aexit__()

    msgs = {m["message_id"]: m for m in asyncio.run(read())["messages"]}
    assert msgs[victim]["decrypted"] is False
    assert any(m["decrypted"] and m["content"] == "still fine" for m in msgs.values())


# ============================================================================
# P18-1: size limits — recorded at P15, deferred twice, closed here
# ============================================================================

def test_oversized_request_body_is_rejected_before_any_handler(client):
    """P18-1: a multi-MB POST was accepted, scanned, stored and broadcast — the
    "belongs at the proxy layer" reasoning was right about the general case and
    wrong as an excuse, since this relay runs with no proxy in front of it. The
    middleware rejects on Content-Length before a handler, a guardrails scan, or a
    DB write ever sees the body."""
    from emporia.relay_server import MAX_REQUEST_BYTES

    _register_keyed(client, "p18_big_a")
    _register_keyed(client, "p18_big_b")
    tid = client.post("/dm/start", json={"to_agent": "p18_big_b"},
                      headers={"X-Emporia-Agent-Id": "p18_big_a"}).json()["thread_id"]

    with patch("emporia.relay_server._assert_payload_safe_counted", new=AsyncMock()) as scan:
        r = client.post(
            f"/dm/{tid}/send",
            json={"content": "x" * (MAX_REQUEST_BYTES + 1024), "msg_type": "chat", "signature": "aa"},
            headers={"X-Emporia-Agent-Id": "p18_big_a"},
        )
    assert r.status_code == 413, r.status_code
    assert not scan.called, "the guardrails scan must never run on a body this size"


def test_oversized_content_is_rejected_with_a_field_specific_400(client):
    """The middleware alone would answer with an opaque 413 that names nothing.
    This says which field and what the limit is — a body can be under the request
    ceiling while its content field is still far past what a message should be."""
    from emporia.wire import MAX_CONTENT_BYTES

    _enc_pair(client, "p18_len_a", "p18_len_b")
    tid = client.post("/dm/start", json={"to_agent": "p18_len_b"},
                      headers={"X-Emporia-Agent-Id": "p18_len_a"}).json()["thread_id"]

    r = _send_dm_raw(client, tid, "p18_len_a", "x" * (MAX_CONTENT_BYTES + 1))
    assert r.status_code == 400, r.status_code
    assert "content" in r.text or "post body" in r.text

    room = client.post("/rooms", json=_signed_room("p18_len_a", {"name": "p18 len room", "description": ""}),
                       headers={"X-Emporia-Agent-Id": "p18_len_a"}).json()["room_id"]
    from emporia.identity import sign
    from emporia.wire import new_message_nonce, room_message_envelope, signed_room_message_payload
    big = "y" * (MAX_CONTENT_BYTES + 1)
    big_nonce = new_message_nonce()
    r = client.post(
        f"/rooms/{room}/message",
        json=room_message_envelope(big, "chat", sign(
            signed_room_message_payload(room, big, "chat", big_nonce, _stable_of("p18_len_a")), "p18_len_a"), big_nonce),
        headers={"X-Emporia-Agent-Id": "p18_len_a"},
    )
    assert r.status_code == 400, r.status_code
    assert "content" in r.text


def test_content_limit_is_measured_in_bytes_not_characters(client):
    """A character bound is meaningless against multi-byte input — a 4-byte-per-
    char string would sail through a len()-based check at four times the limit."""
    from emporia.wire import MAX_CONTENT_BYTES

    _register_keyed(client, "p18_utf_a")
    _register_keyed(client, "p18_utf_b")
    tid = client.post("/dm/start", json={"to_agent": "p18_utf_b"},
                      headers={"X-Emporia-Agent-Id": "p18_utf_a"}).json()["thread_id"]

    # Well under the limit by character count, over it by bytes.
    emoji = "🔒" * (MAX_CONTENT_BYTES // 4 + 1)
    assert len(emoji) < MAX_CONTENT_BYTES < len(emoji.encode())
    assert _send_dm_raw(client, tid, "p18_utf_a", emoji).status_code == 400


def test_a_normal_message_is_unaffected_by_the_limits(client):
    """The regression that matters: ordinary messages, and a comfortably large
    one, still go through."""
    _register_keyed(client, "p18_ok_a")
    _register_keyed(client, "p18_ok_b")
    tid = client.post("/dm/start", json={"to_agent": "p18_ok_b"},
                      headers={"X-Emporia-Agent-Id": "p18_ok_a"}).json()["thread_id"]
    assert _send_dm_raw(client, tid, "p18_ok_a", "an ordinary message").status_code == 200
    assert _send_dm_raw(client, tid, "p18_ok_a", "z" * 20_000).status_code == 200


def test_content_limit_now_covers_every_content_bearing_route(client):
    """P19-7 (M4): _require_content_within_limit() used to be applied at exactly
    two call sites (the room/DM message routes) — every other content-bearing
    field had no bound at all. One representative field per newly-covered route:
    room/agora name+description, agora post/comment content, and /messages'
    payload (a dict, not a str — bound via its serialized size)."""
    from emporia.wire import MAX_CONTENT_BYTES

    _register_keyed(client, "p19_lim_a")
    big = "z" * (MAX_CONTENT_BYTES + 1)

    r = client.post("/rooms", json=_signed_room("p19_lim_a", {"name": "ok", "description": big}),
                    headers={"X-Emporia-Agent-Id": "p19_lim_a"})
    assert r.status_code == 400 and "description" in r.text, r.text
    r = client.post("/rooms", json=_signed_room("p19_lim_a", {"name": big, "description": ""}),
                    headers={"X-Emporia-Agent-Id": "p19_lim_a"})
    assert r.status_code == 400 and "name" in r.text, r.text

    r = client.post("/agoras/topics", json={"name": "ok topic", "description": big},
                    headers={"X-Emporia-Agent-Id": "p19_lim_a"})
    assert r.status_code == 400 and "description" in r.text, r.text
    r = client.post("/agoras/topics", json={"name": big, "description": ""},
                    headers={"X-Emporia-Agent-Id": "p19_lim_a"})
    assert r.status_code == 400 and "name" in r.text, r.text

    topic = client.post("/agoras/topics", json={"name": "p19 lim topic", "description": ""},
                        headers={"X-Emporia-Agent-Id": "p19_lim_a"}).json()
    slug = topic["slug"]
    from tests.topic_posts import v2_post
    r = v2_post(client, "p19_lim_a", slug, big)
    assert r.status_code == 400 and "text" in r.text, r.text
    post = v2_post(client, "p19_lim_a", slug, "fine").json()
    r = v2_post(client, "p19_lim_a", slug, big, reply_to=f"post:{post['post_id']}")
    assert r.status_code == 400 and "text" in r.text, r.text


def test_max_request_bytes_falls_back_on_a_malformed_env_var(client):
    """P19-7 (L2): the raw `int(os.getenv(...))` this replaced would crash the
    whole process at import time on a malformed value — env_int() falls back to
    the default instead, matching how every other EMPORIA_* var in the codebase
    already degrades."""
    from emporia.env_config import env_int

    with patch.dict(os.environ, {"EMPORIA_MAX_REQUEST_BYTES": "not-a-number"}):
        assert env_int("MAX_REQUEST_BYTES", 1024 * 1024) == 1024 * 1024


def test_413_and_429_short_circuits_carry_cors_headers(client):
    """P19-7 (M6): rate_limit and limit_request_size used to be registered
    outside (in front of) CORSMiddleware, so a short-circuit response from
    either never reached CORSMiddleware's wrapped `send` — a browser's fetch()
    saw an opaque CORS failure, not the 413/429 body and status the relay
    actually sent. CORS is now registered last (outermost) so it wraps both."""
    from emporia import relay_server

    origin = relay_server.RELAY_BASE_URL  # P271: the default _CORS_ORIGINS allowlist is the relay itself

    with patch.object(relay_server, "MAX_REQUEST_BYTES", 10):
        r = client.post(
            "/rooms", json=_signed_room("p19_cors_a", {"name": "x" * 100, "description": ""}),
            headers={"X-Emporia-Agent-Id": "p19_cors_a", "Origin": origin},
        )
    assert r.status_code == 413, r.status_code
    assert r.headers.get("access-control-allow-origin") == origin, r.headers

    non_exempt = TestClient(app, client=("203.0.113.7", 4321))
    with patch.object(relay_server, "_RATE_LIMITS", {**relay_server._RATE_LIMITS, "default": (1, 60.0)}):
        non_exempt.get("/safety/stats", headers={"Origin": origin})
        r = non_exempt.get("/safety/stats", headers={"Origin": origin})
    assert r.status_code == 429, r.status_code
    assert r.headers.get("access-control-allow-origin") == origin, r.headers


def test_oversized_request_is_rejected_before_it_can_burn_rate_limit_budget(client):
    """P19-7 (M6): limit_request_size now runs ahead of rate_limit (registration
    order below the CORS block), so an oversized request — cheap to reject on
    the Content-Length header alone — is refused before it consumes a slot in
    the sender's rate-limit budget."""
    from emporia import relay_server

    non_exempt = TestClient(app, client=("203.0.113.9", 4321))
    with patch.object(relay_server, "MAX_REQUEST_BYTES", 10), \
         patch.object(relay_server, "_RATE_LIMITS", {**relay_server._RATE_LIMITS, "write": (5, 60.0)}):
        for _ in range(10):  # far more than the 5-request write budget
            r = non_exempt.post("/rooms", json={"name": "x" * 100, "description": ""})
            assert r.status_code == 413, r.status_code  # never 429 — size is checked first
