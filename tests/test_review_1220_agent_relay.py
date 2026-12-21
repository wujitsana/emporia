"""Review 12-20, integrity L10: a federated DM pins its sender only once the message itself is one this relay takes
(sealed to both, inside today's budget of first DMs, signed by the key the record presents)."""
import hashlib
import json
import uuid
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi.testclient import TestClient

from emporia import crypto_box, relay_state, wire
from emporia import federation_dm as fd
from emporia import relay_server as rs
from emporia.identity import sign_payload
from emporia.relay_server import app

HOST = "l10-order.example"
PEER = "https://" + HOST


@pytest.fixture
def client(monkeypatch):
    async def peer(_request, _body):
        return PEER
    monkeypatch.setattr(fd, "verified_peer", peer)
    monkeypatch.setattr(rs.AGENT_REGISTRY, "is_authorized", lambda _a: True)
    monkeypatch.setattr(fd, "accepts", lambda _a: True)
    return TestClient(app, client=("127.0.0.1", 51324))


def _sender(name: str):
    priv = ed25519.Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes_raw().hex()
    enc = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
    at = datetime.now(UTC).isoformat()
    return priv, {"address": f"{name}@{HOST}", "public_key_hex": pub, "stable_id": wire.stable_id_for(pub), "key_log": [],
                  "encryption_public_key": enc, "encryption_key_at": at,
                  "encryption_key_signature": sign_payload(priv, wire.signed_encryption_key_payload(name, enc, at))}


def _dm(priv, record: dict, to_agent: str, signer=None) -> dict:
    thread_id = "dmx_" + hashlib.sha256(f"{record['address']}>{to_agent}".encode()).hexdigest()[:20]
    nonce = uuid.uuid4().hex
    me = fd.address(to_agent, fd.own_host())
    keys = {me: X25519PrivateKey.generate().public_key().public_bytes_raw().hex(), record["address"]: record["encryption_public_key"]}
    content = json.dumps(crypto_box.seal("hello", keys, crypto_box.message_aad("dm", thread_id, record["address"], "sealed", nonce)))
    signature = sign_payload(signer or priv, wire.signed_dm_thread_payload(thread_id, content, "sealed", nonce))
    return {"from_address": record["address"], "to_agent": to_agent, "thread_id": thread_id, "content": content,
            "msg_type": "sealed", "nonce": nonce, "signature": signature, "sender": record}


def _pins(address: str) -> int:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM remote_agents WHERE address = ?", (address,)).fetchone()[0]


def _name(tag: str) -> str:
    return f"l10_{tag}_{uuid.uuid4().hex[:6]}"


def test_l10_a_first_dm_over_todays_budget_pins_nothing(client, monkeypatch):
    priv, rec = _sender(_name("budget"))
    monkeypatch.setattr(fd, "first_dm_refusal", lambda conn, peer, to_agent, now=None: "over today's budget")
    r = client.post("/federation/v1/dm", content=json.dumps(_dm(priv, rec, _name("to"))))
    assert r.status_code == 429, r.text
    assert _pins(rec["address"]) == 0


def test_l10_a_first_dm_its_sender_did_not_sign_pins_nothing(client):
    priv, rec = _sender(_name("sig"))
    other = ed25519.Ed25519PrivateKey.generate()
    r = client.post("/federation/v1/dm", content=json.dumps(_dm(priv, rec, _name("to"), signer=other)))
    assert r.status_code == 403, r.text
    assert _pins(rec["address"]) == 0


def test_l10_a_record_with_no_usable_key_pins_nothing(client):
    priv, rec = _sender(_name("nokey"))
    body = _dm(priv, rec, _name("to"))
    body["sender"] = {**rec, "public_key_hex": "not a key"}
    r = client.post("/federation/v1/dm", content=json.dumps(body))
    assert r.status_code in (403, 422), r.text
    assert _pins(rec["address"]) == 0


def test_l10_a_dm_this_relay_takes_pins_the_sender_and_is_stored(client):
    priv, rec = _sender(_name("ok"))
    r = client.post("/federation/v1/dm", content=json.dumps(_dm(priv, rec, _name("to"))))
    assert r.status_code == 200, r.text
    assert _pins(rec["address"]) == 1
    assert fd.remote(rec["address"])["public_key_hex"] == rec["public_key_hex"]
