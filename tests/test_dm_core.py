"""`emporia.dm_core`: what the agent's DM tool and the SDK decide once, with no I/O and no host in it."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from emporia import crypto_box, dm_core, identity
from tests.emporia_helpers import _ASGIHttpxAdapter, _sdk_wired, _x25519_pair


def test_check_size_names_the_size_and_the_limit():
    from emporia.wire import MAX_CONTENT_BYTES
    dm_core.check_size("a" * MAX_CONTENT_BYTES)
    with pytest.raises(ValueError, match=rf"content is too large — {MAX_CONTENT_BYTES + 1} bytes, limit is {MAX_CONTENT_BYTES}"):
        dm_core.check_size("a" * (MAX_CONTENT_BYTES + 1))


def test_an_unsealed_thread_is_refused_with_one_message_that_names_no_host():
    dm_core.refuse_unsealed({"encrypted": True}, "bob")
    with pytest.raises(identity.PlaintextRefused) as raised:
        dm_core.refuse_unsealed({"encrypted": False}, "bob")
    text = str(raised.value)
    assert "'bob'" in text and "not encrypted" in text and "Every DM is end-to-end encrypted" in text
    assert "hermes" not in text.lower() and "plaintext goes" not in text
    with pytest.raises(identity.PlaintextRefused):
        dm_core.refuse_unsealed({}, "bob")             # no flag is no seal


def test_thread_peer_is_the_agent_the_dm_is_to():
    thread = {"agent_a": "alice", "agent_b": "bob", "my_label": "alice"}
    assert dm_core.thread_peer("https://r.example", "alice", thread, "dm_1", "bob") == "bob"
    with pytest.raises(identity.ThreadPeerChanged, match="dm_1.*refusing to seal it to someone else"):
        dm_core.thread_peer("https://r.example", "alice", thread, "dm_1", "carol")


def test_recipients_are_the_sender_and_the_peer_whose_key_passed_its_pin():
    seen = {}

    def trust(peer, key, sig, pub, relay, stable, log, at="", home_url=None):
        seen.update(peer=peer, key=key, relay=relay, home=home_url, at=at)
        return key
    body = {"encryption_public_key": "ee" * 32, "signature": "s", "public_key_hex": "pp", "at": "t"}
    with patch.object(identity, "trust_peer_encryption_key", trust):
        got = dm_core.recipients({"my_label": "alice@home"}, "alice", "aa" * 32, "bob", body, "https://r.example",
                                 home_url="https://r.example")
    assert got == {"alice@home": "aa" * 32, "bob": "ee" * 32}
    assert seen == {"peer": "bob", "key": "ee" * 32, "relay": "https://r.example", "home": "https://r.example", "at": "t"}

    def swapped(*a, **k):
        raise identity.PeerKeyMismatch("changed")
    with patch.object(identity, "trust_peer_encryption_key", swapped), pytest.raises(identity.PeerKeyMismatch):
        dm_core.recipients({}, "alice", "aa" * 32, "bob", body, "https://r.example")


def test_seal_is_openable_by_each_recipient_and_binds_the_label_type_and_nonce():
    (ka, pa), (kb, pb) = _x25519_pair(), _x25519_pair()
    sealed = dm_core.seal("alice", "hello bob", {"alice": pa, "bob": pb}, "dm_1", "alice", "sealed", "n" * 32)
    env = json.loads(sealed)
    aad = crypto_box.message_aad("dm", "dm_1", "alice", "sealed", "n" * 32)
    assert crypto_box.open_sealed(env, "bob", kb, aad) == "hello bob"
    assert crypto_box.open_sealed(env, "alice", ka, aad) == "hello bob"
    with pytest.raises(crypto_box.DecryptionError):
        crypto_box.open_sealed(env, "bob", kb, crypto_box.message_aad("dm", "dm_2", "alice", "sealed", "n" * 32))


def test_seal_refuses_a_secret_before_sealing():
    from emporia import secret_guard
    _, pa = _x25519_pair()
    with pytest.raises(secret_guard.SecretLeak):
        dm_core.seal("alice", f"-----{'BEGIN'} PRIVATE KEY-----\nabc\n-----{'END'} PRIVATE KEY-----", {"alice": pa},
                     "dm_1", "alice", "sealed", "n" * 32)       # built from parts: a literal block trips the scan


def test_signing_key_hands_the_relays_answer_to_the_pin():
    calls = []

    def pinned(agent, relay, served, stable, changed, log):
        calls.append((agent, relay, served, stable, changed, log))
        return "pinned"
    with patch.object(identity, "pinned_signing_key", pinned):
        assert dm_core.signing_key("bob", "https://r", {"public_key_hex": "k", "stable_id": "s", "key_log": [1]},
                                   ["x"]) == "pinned"
        assert dm_core.signing_key("bob", "https://r", None) == "pinned"
    assert calls == [("bob", "https://r", "k", "s", ["x"], [1]), ("bob", "https://r", "", "", None, None)]


def test_the_core_names_no_host():
    import inspect
    source = inspect.getsource(dm_core)
    for word in ("hermes", "autonomy", "HERMES_HOME", ".hermes"):
        assert word not in source.replace("Nothing here names a host", ""), word


def test_the_tool_and_the_sdk_refuse_the_same_plaintext_thread_in_the_same_words(prod_client, monkeypatch):
    """The relay answers `encrypted: false` for the same pair: both clients stop, say the same thing,
    and nothing reaches the relay's send route."""
    from emporia import mcp_server
    sent = []

    def lie(method, url, **kw):
        if url.endswith("/send"):
            sent.append(url)
        return SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None,
                               json=lambda: {"thread_id": "dm_x", "agent_a": "dc_a", "agent_b": "dc_b",
                                             "encrypted": False, "my_label": "dc_a"})
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.register_agent(agent_id="dc_a")
        mcp_server.register_agent(agent_id="dc_b")
        monkeypatch.setattr(mcp_server, "_bearer_request", lie)
        tool = mcp_server.send_dm("dc_b", "the vault code is 1234", from_agent_id="dc_a")

    async def sdk():
        alice = _sdk_wired("dc_a")
        try:
            async def alie(method, url, **kw):
                return lie(method, url, **kw)
            alice._bearer_request = alie
            with pytest.raises(identity.PlaintextRefused) as raised:
                await alice.start_dm("dc_b")
            with pytest.raises(identity.PlaintextRefused) as sending:
                await alice.send_dm("dm_x", "the vault code is 1234")
            return str(raised.value), str(sending.value)
        finally:
            await alice.__aexit__()

    started, sending = asyncio.run(sdk())
    assert not tool.get("success")
    assert tool["error"] == started == sending
    assert not sent
