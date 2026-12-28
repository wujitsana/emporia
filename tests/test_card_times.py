"""A public card carries no time that moves at each start: an unchanged relay list and encryption key binding keep
the time they were first signed with."""
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from emporia import mcp_server, relay_state, visitors, visits
from emporia.relay_server import app


@pytest.fixture
def relay(monkeypatch):
    client = TestClient(app, client=("127.0.0.1", 51281))
    url = mcp_server.RELAY_URL.rstrip("/")
    real = {m: getattr(httpx, m) for m in ("get", "post", "delete")}
    sent: list[tuple[str, dict]] = []

    def route(method):
        def call(target, *a, **kw):
            if not str(target).startswith(url):
                return real[method](target, *a, **kw)
            kw.pop("timeout", None)
            if method == "post":
                sent.append((str(target)[len(url):], kw.get("json") or {}))
            return getattr(client, method)(str(target)[len(url):], **kw)
        return call
    for m in real:
        monkeypatch.setattr(httpx, m, route(m))
    monkeypatch.setenv("EMPORIA_RELAY_SIGN_IN_ORIGINS", url)
    visits.save([])
    return client, sent


def _card(client, aid):
    return client.get(f"/agents/{aid}/card").json()["card"]


def _start(aid):
    out = mcp_server.register_agent(agent_id=aid)
    assert out["success"], out
    return out


def _lists(sent):
    return [b for path, b in sent if path.endswith("/relay-list")]


def test_a_second_start_changes_no_time_and_sends_no_list(relay):
    client, sent = relay
    _start("ct_agent")
    first = _card(client, "ct_agent")
    sent.clear()
    out = _start("ct_agent")
    again = _card(client, "ct_agent")
    assert _lists(sent) == [] and out["relay_list"].endswith(": ok")
    assert again["relay_list"] == first["relay_list"] and again["encryption_key_at"] == first["encryption_key_at"]
    # what an older relay is sent: the binding it already holds, not a new one
    registered = [b for path, b in sent if path == "/agents/register"][0]
    assert registered["encryption_key_at"] == first["encryption_key_at"]


def test_a_relay_that_lost_the_list_or_holds_another_keys_list_gets_a_valid_one(relay):
    client, sent = relay
    _start("ct_lost")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET relay_list_json = NULL WHERE agent_id = 'ct_lost'")
    _start("ct_lost")
    assert mcp_server._relay_list_ok(_card(client, "ct_lost"))
    # a list this key did not sign (a changed key, a relay that altered it) is never sent on: a new one is signed
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT relay_list_json FROM authorized_agents WHERE agent_id = 'ct_lost'").fetchone()
        held = json.loads(row["relay_list_json"])
        held["signature"] = "A" * 86
        held["list"]["updated_at"] = (datetime.now(UTC) - timedelta(days=3)).isoformat()
        conn.execute("UPDATE authorized_agents SET relay_list_json = ? WHERE agent_id = 'ct_lost'", (json.dumps(held),))
    sent.clear()
    _start("ct_lost")
    assert len(_lists(sent)) == 1 and mcp_server._relay_list_ok(_card(client, "ct_lost"))


def test_a_changed_list_is_signed_again(relay, monkeypatch):
    client, sent = relay
    _start("ct_change")
    first = _card(client, "ct_change")["relay_list"]
    monkeypatch.setenv("EMPORIA_A2A_URL", "https://a2a.example")
    _start("ct_change")
    now = _card(client, "ct_change")["relay_list"]
    assert now["a2a_url"] == "https://a2a.example" and now["updated_at"] > first["updated_at"]


def test_the_relay_keeps_the_held_times_when_an_older_client_signs_anew(relay, monkeypatch):
    client, _ = relay
    # an older client: it signs both again at each start
    monkeypatch.setattr(mcp_server, "_publish_relay_list", lambda aid: "ok")
    from emporia.mcp_tools import federation, identity
    monkeypatch.setattr(identity, "_held_binding", lambda *a: None)
    monkeypatch.setattr(federation, "_held_relay_list", lambda *a: None)
    publish = federation._publish_relay_list
    _start("ct_old")
    publish("ct_old")
    first = _card(client, "ct_old")
    _start("ct_old")
    out = publish("ct_old")
    again = _card(client, "ct_old")
    assert out.endswith(": ok")
    assert (again["relay_list"], again["relay_list_signature"]) == (first["relay_list"], first["relay_list_signature"])
    assert again["encryption_key_at"] == first["encryption_key_at"]
    assert again["encryption_key_signature"] == first["encryption_key_signature"]


def test_the_home_check_is_shown_by_day():
    shown = visitors.view('{"kind": "relay", "url": "https://h.example"}',
                          '{"status": "confirmed", "at": "2026-12-28T13:14:15.123456+00:00"}')
    assert shown["check"]["at"] == "2026-12-28"


def test_after_a_change_of_identity_key_the_new_binding_replaces_the_held_one(relay):
    """The held binding was signed by the old key: kept, every peer would refuse the agent's encryption key."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from emporia import agent_registry, key_rotation
    from emporia.wire import signed_encryption_key_payload
    client, _ = relay
    _start("ct_rekey")
    registry = agent_registry.AGENT_REGISTRY
    enc = _card(client, "ct_rekey")["encryption_public_key"]
    key = Ed25519PrivateKey.generate()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET public_key_hex = ? WHERE agent_id = 'ct_rekey'",
                     (key_rotation._public_hex(key),))

    def bind():
        at = datetime.now(UTC).isoformat()
        registry.set_encryption_key("ct_rekey", enc, key_rotation._sign(key, "encryption-key", "ct_rekey", enc, at), at)
        card = _card(client, "ct_rekey")
        assert registry.verify_signature("ct_rekey", signed_encryption_key_payload(
            "ct_rekey", enc, card["encryption_key_at"]), card["encryption_key_signature"])
        return card["encryption_key_at"]
    assert bind() == bind()                    # and from then on the new one keeps its time
