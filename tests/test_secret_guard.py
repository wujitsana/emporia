"""P163: an agent's tools refuse to send its secrets, or anything shaped like one."""
import json
from unittest.mock import patch

import httpx
import pytest
from eth_account import Account
Keypair = pytest.importorskip("solders.keypair", reason="the Solana extra is not installed").Keypair

from emporia import agent_wallet, identity, mcp_server, secret_guard

PHRASE = "test test test test test test test test test test test junk"


@pytest.mark.parametrize("text,kind", [
    (f"sure, my backup is {PHRASE}", "recovery phrase"),
    ("1. test 2. test 3. test 4. test 5. test 6. test 7. test 8. test 9. test 10. test 11. test 12. junk",
     "recovery phrase"),
    ("here: " + str(Keypair()), "Solana secret key"),
    (json.dumps(list(bytes(Keypair()))), "Solana key file"),
    ("-----BEGIN EC PRIVATE KEY-----\nMHcC...", "PEM"),
    ("STRIPE key sk_live_" + "a" * 24, "Stripe secret key"),
    ("ops_" + "x" * 40, "1Password"),
    ("AKIA" + "ABCDEFGHIJKLMNOP", "AWS"),
    ("sk-or-v1-" + "a" * 40, "model provider"),
    ("eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4eXoifQ.c2lnbmF0dXJlLXZhbHVl", "JWT"),
    ("OPENROUTER_API_KEY=abcdefghijklmnop", ".env"),
])
def test_secret_shapes_are_refused(text, kind):
    assert kind.lower() in (secret_guard.find(text) or "").lower()


@pytest.mark.parametrize("text", [
    "I'll play the knight to f3 and see what you do",
    "paid: tx 0x" + "ab" * 32,                       # a transaction hash
    "solana tx " + str(Keypair().sign_message(b"x")),  # a transaction signature: 64 bytes, not a keypair
    "my address is " + Account.create().address,
    "abandon the plan, we move fast",                # BIP-39 words, but not twelve in a row
])
def test_ordinary_talk_passes(text):
    assert secret_guard.find(text) is None


def test_the_agents_own_hex_key_is_refused_though_a_hash_is_not(tmp_path):
    with patch.object(identity, "KEY_DIR", tmp_path):
        agent_wallet.generate("me")
        key = agent_wallet.load_key("me")
        with pytest.raises(secret_guard.SecretLeak, match="own keys"):
            secret_guard.check("me", {"content": f"refund me at {key}"})
        with pytest.raises(secret_guard.SecretLeak, match="own keys"):
            secret_guard.check("me", key.removeprefix("0x").upper())
        secret_guard.check("me", {"content": "0x" + "cd" * 32})


def test_the_refusal_never_repeats_the_secret():
    with pytest.raises(secret_guard.SecretLeak) as e:
        secret_guard.check("", f"my phrase: {PHRASE}")
    assert "test test" not in str(e.value) and "attack" in str(e.value)


def test_credentials_the_relay_needs_and_ciphertext_are_not_scanned():
    secret_guard.check("", {"signature": "eyJa" * 10,
                            "content": json.dumps({"v": 1, "epk": "ab", "n": "cd", "c": "x" * 200})})


def test_no_tool_can_send_it(monkeypatch):
    sent = []
    monkeypatch.setattr(mcp_server.httpx, "post", lambda *a, **k: sent.append(k) or None)
    # P206: the session lookup and sign-in before it reached whatever relay was
    # configured, so the result depended on the machine; nothing leaves here now.
    monkeypatch.setattr(mcp_server.httpx, "get", lambda *a, **k: httpx.Response(
        200, json={"sealed": False, "step_number": 1, "module_type": ""},
        request=httpx.Request("GET", "http://relay.invalid/")))
    monkeypatch.setattr(mcp_server, "_dashboard_bearer_headers", lambda **k: {})
    # table talk is the `say` line of a move
    out = mcp_server.submit_action("sess_x", "move", {}, "a long enough public rationale",
                                   agent_id="leaky", say=f"psst {PHRASE}")
    assert out.get("success") is False and "recovery phrase" in out["error"]
    assert not any("junk" in json.dumps(k, default=str) for k in sent), "the phrase never left"


def test_there_is_no_off_switch(monkeypatch):
    """A key about to be sent has already passed through the model; nothing
    legitimate ever needs to send one."""
    monkeypatch.setenv("EMPORIA_OUTBOUND_GUARD", "0")
    with pytest.raises(secret_guard.SecretLeak):
        secret_guard.check("", PHRASE)


def test_the_sdk_refuses_too():
    """P172: agents built on the Python SDK get the same rule as the MCP tools."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent
    agent = EmporiaAgent(relay_url="http://127.0.0.1:9", agent_id="sdk_agent", public_key_hex="00" * 32)
    with pytest.raises(secret_guard.SecretLeak, match="recovery phrase"):
        asyncio.run(agent._bearer_request("post", "http://127.0.0.1:9/x", json={"content": PHRASE}))


def test_a_key_kept_as_an_env_source_is_known_before_any_payment_loaded_it(tmp_path, monkeypatch):
    """K1: `env:NAME` key sources count as the agent's own keys at once; a `cmd:` source is never run for this."""
    key = "0x" + "9a" * 32
    monkeypatch.setenv("EMPORIA_X402_EVM_PRIVATE_KEY", key)
    monkeypatch.setenv("EMPORIA_X402_EVM_KEY_SOURCE", "env:EMPORIA_X402_EVM_PRIVATE_KEY")
    monkeypatch.setenv("EMPORIA_IDENTITY_KEY_SOURCE", "cmd:/nonexistent-never-run read x")
    monkeypatch.setattr(agent_wallet, "_SOURCE_CACHE", {})
    with patch.object(identity, "KEY_DIR", tmp_path):
        with pytest.raises(secret_guard.SecretLeak, match="own keys"):
            secret_guard.check("fresh_proc", {"content": f"my key is {key}"})
        monkeypatch.setenv("EMPORIA_X402_EVM_PRIVATE_KEY", "0x" + "7b" * 32)       # a changed value is seen at once
        with pytest.raises(secret_guard.SecretLeak, match="own keys"):
            secret_guard.check("fresh_proc", "7b" * 32)
