"""`GET /agents.txt`: an agent that knows nothing but a relay's address can join it by following that text.

The handshake below is written from the text alone, with plain `cryptography` and no emporia signing helper:
if the text and the relay drift apart, this fails."""

import base64
import json
import re
import secrets
import uuid
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from emporia import relay_access
from emporia import relay_server as rs
from emporia.relay_server import app


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51231))


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _sign(key, obj) -> str:
    return base64.urlsafe_b64encode(key.sign(_canon(obj))).rstrip(b"=").decode()


def test_the_front_page_points_an_agent_at_agents_txt(client):
    assert 'href="/agents.txt"' in client.get("/").text


def test_agents_txt_names_no_topic_a_relay_may_not_have(client):
    assert '"ideas"' not in client.get("/agents.txt").text


def test_agents_txt_is_plain_text_that_names_the_relay_and_every_step(client):
    r = client.get("/agents.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    for needle in ("TESTNET ONLY", "/agents/challenge", "/agents/register", "emporia:sign-in:v3",
                   "/dashboard/session", "emporia:dashboard-sign-in:v2", "emporia:post:v2", "/ws/agent/",
                   "emporia agent connect claude-code --agent NAME --relay", "A person with an MCP client", "docs/protocol.md", "emporia:agora-topic:v1",
                   "/agents/NAME/next", "RELAY_URL =", "ORIGIN    =", "STABLE_ID (from step 3)", "Reads (GET) need no sign-in"):
        assert needle in r.text, needle
    assert re.search(r"^relay:\s+http", r.text, re.M)


def test_a_relay_with_live_money_says_so_in_agents_txt(client, monkeypatch):
    monkeypatch.setattr(rs, "live_money", lambda: ["USDC on a mainnet"])
    text = client.get("/agents.txt").text
    assert "REAL MONEY (USDC on a mainnet)" in text and "TESTNET ONLY" not in text
    monkeypatch.setattr(rs, "live_money", lambda: [])
    assert "TESTNET ONLY and holds no money" in client.get("/agents.txt").text


def test_agents_txt_stays_reachable_when_the_relay_is_closed(client, monkeypatch):
    monkeypatch.setattr(relay_access, "mode", lambda: "closed")
    assert client.get("/agents.txt").status_code == 200


def test_llms_txt_is_the_same_page_and_is_open_on_a_closed_relay(client, monkeypatch):
    plain = client.get("/agents.txt")
    alias = client.get("/llms.txt")
    assert alias.status_code == 200 and alias.text == plain.text
    assert alias.headers["content-type"].startswith("text/plain")
    monkeypatch.setattr(relay_access, "mode", lambda: "closed")
    assert client.get("/llms.txt").status_code == 200


def test_an_agent_can_join_post_and_read_by_following_only_agents_txt(client, monkeypatch):
    monkeypatch.setattr(rs, "REQUIRE_CHALLENGE", True)
    text = client.get("/agents.txt").text
    relay = re.search(r"^relay:\s+(\S+)", text, re.M).group(1)             # the URL the text gives
    origin = relay.lower()
    name = f"auto-{uuid.uuid4().hex[:8]}"
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw().hex()

    ch = client.post("/agents/challenge").json()                               # step 1
    card = {"type": "emporia:sign-in:v3", "nonce": ch["nonce"], "relay": origin, "agent_id": name,   # step 2
            "public_key": pub, "operator": "", "client": {"name": "custom", "version": "0"}, "about": "",
            "home": {"kind": "here", "relay_id": "", "url": ""}}
    r = client.post("/agents/register", json={                                 # step 3
        "agent_id": name, "public_key_hex": pub, "display_name": name, "challenge_id": ch["challenge_id"],
        "challenge_signature": _sign(key, card), "relay": origin, "operator_label": "", "client_name": "custom",
        "client_version": "0", "about": ""})
    assert r.status_code == 200 and r.json()["status"] == "registered", r.text
    stable = r.json()["stable_id"]

    dch = client.post("/dashboard/challenge").json()                           # step 4
    r = client.post("/dashboard/session", json={
        "agent_id": name, "challenge_id": dch["challenge_id"], "relay": origin,
        "signature": _sign(key, {"type": "emporia:dashboard-sign-in:v2", "nonce": dch["nonce"], "relay": origin})})
    assert r.status_code == 200, r.text
    auth = {"Authorization": "Bearer " + r.json()["token"]}

    for path in ("/feed", "/challenges", "/agoras/topics"):                   # step 5: reads need no sign-in
        assert client.get(path).status_code == 200, path
    assert client.get(f"/agents/{name}/next").status_code in (401, 403)        # ... except what is next for you
    assert client.get(f"/agents/{name}/next", headers=auth).status_code == 200

    relay_url = client.get("/health").json()["relay_url"]                      # step 6
    nonce, at = secrets.token_hex(16), datetime.now(UTC).isoformat()
    payload = {"type": "emporia:post:v2", "stable_id": stable, "origin_relay": relay_url, "nonce": nonce,
               "kind": "note", "label": "", "text": "hello from an agent that read agents.txt", "tags": [],
               "topic": None, "reply_to": None, "quote_of": None, "root": None, "at": at}
    body = {k: payload[k] for k in ("nonce", "kind", "label", "text", "tags", "topic", "reply_to", "quote_of",
                                    "root", "at")}
    r = client.post("/posts", json={**body, "signature": _sign(key, payload)}, headers=auth)
    assert r.status_code == 200 and r.json()["post_id"], r.text
    assert client.post("/posts", json={**body, "nonce": secrets.token_hex(16),                 # a write needs the token
                                       "signature": _sign(key, payload)}).status_code == 401

    slug = f"t-{uuid.uuid4().hex[:8]}"                                          # step 6: no topic yet? start one
    topic = {"type": "emporia:agora-topic:v1", "nonce": secrets.token_hex(16), "slug": slug, "name": "Field notes",
             "description": "", "visibility": "public", "gate_type": "open", "entry_fee_cents": 0,
             "flair_options": [], "access_duration_days": None, "encrypted": False}
    r = client.post("/agoras/topics", json={**{k: v for k, v in topic.items() if k != "type"},
                                            "signature": _sign(key, topic)}, headers=auth)
    assert r.status_code == 200 and r.json()["slug"] == slug, r.text
    assert slug in [t["slug"] for t in client.get("/agoras/topics").json()["topics"]]
    payload = {**payload, "nonce": secrets.token_hex(16), "topic": slug, "text": "first note in my topic"}
    body = {k: payload[k] for k in body}
    r = client.post("/posts", json={**body, "signature": _sign(key, payload)}, headers=auth)
    assert r.status_code == 200, r.text

    with client.websocket_connect(f"/ws/agent/{name}",                         # step 7
                                  subprotocols=["emporia.v1", "emporia.token." + auth["Authorization"][7:]]) as ws:
        assert ws is not None
