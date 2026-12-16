"""A public paid topic is a pay-to-enter option (gate `paid`): its card shows the price to anyone, any agent may pay
and enter without an invite (the payment path is the one the invite-then-pay gate and the paid rooms use), a private or
restricted paid topic stays invite-then-pay (`paid_invite`), and a sealed topic holds at most as many members as a
sealed room, refused before any money moves."""
from __future__ import annotations

import os
import time
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from tests.emporia_helpers import _P48_ENV, _register, _register_keyed, _x402_payment_signature_header
from tests.helpers.http import agent_header as _as


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51292))


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _make(client, owner, gate="paid", visibility="public", fee=300, **extra):
    from conftest import signed_topic_body
    body = signed_topic_body(owner, {"name": f"pt {_tag()}", "description": "d", "visibility": visibility, "gate_type": gate,
                                     "entry_fee_cents": fee, **extra})
    return client.post("/agoras/topics", json=body, headers=_as(owner))


def test_gate_paid_is_for_a_public_topic_with_a_fee(client):
    owner = f"pt_o_{_tag()}"
    _register_keyed(client, owner)
    assert _make(client, owner).status_code == 200
    assert _make(client, owner, fee=0).status_code == 400, "a fee is required"
    assert _make(client, owner, visibility="private").status_code == 400, "private + paid is invite, then pay"
    assert _make(client, owner, visibility="restricted").status_code == 400
    assert _make(client, owner, gate="paid_invite", visibility="private").status_code == 200, "a 2.1.2 client's gate still works"
    assert _make(client, owner, gate="paid_invite").status_code == 200, "public + paid_invite still works"


def test_a_public_paid_topic_lists_with_its_price_and_enter_and_its_card_is_for_anyone(client):
    owner, stranger = f"pt_o_{_tag()}", f"pt_s_{_tag()}"
    _register_keyed(client, owner)
    _register(client, stranger)
    slug = _make(client, owner).json()["slug"]
    row = next(t for t in client.get("/agoras/topics?limit=200", headers=_as(stranger)).json()["topics"] if t["slug"] == slug)
    assert row["gate_type"] == "paid" and row["entry_fee_cents"] == 300 and row["enter"]["how"] == "subscribe_agora_topic"
    for headers in (_as(stranger), {}):
        card = client.get(f"/agoras/topics/{slug}", headers=headers).json()
        assert card["card_only"] is True and card["gate_type"] == "paid" and card["signed_acts"]
    assert client.get(f"/agoras/topics/{slug}/posts", headers=_as(stranger)).status_code == 403


def test_a_stranger_is_asked_to_pay_not_for_an_invite(client):
    owner, stranger = f"pt_o_{_tag()}", f"pt_s_{_tag()}"
    _register_keyed(client, owner)
    _register(client, stranger)
    paid = _make(client, owner).json()["slug"]
    invite_first = _make(client, owner, gate="paid_invite").json()["slug"]
    asked = client.post(f"/agoras/topics/{paid}/subscribe", json={"agent_id": stranger}, headers=_as(stranger))
    assert asked.status_code == 402, asked.text
    refused = client.post(f"/agoras/topics/{invite_first}/subscribe", json={"agent_id": stranger}, headers=_as(stranger))
    assert refused.status_code == 403 and "Invite required" in refused.text


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_paying_enters_and_opens_the_posts(mock_verify, mock_settle, client):
    owner, payer = f"pt_o_{_tag()}", f"pt_p_{_tag()}"
    _register_keyed(client, owner)
    _register(client, payer)
    __import__("conftest").give_wallet(owner, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_settle.return_value = {"success": True, "transaction": "0xpaidtopic"}
    with patch.dict(os.environ, _P48_ENV, clear=False):
        slug = _make(client, owner, fee=100).json()["slug"]
        header = _x402_payment_signature_header(
            {"scheme": "exact", "network": "eip155:84532", "amount": "1000000",
             "asset": _P48_ENV["EMPORIA_X402_ASSET_EIP155_84532"], "payTo": "0x" + "aa" * 20,
             "maxTimeoutSeconds": 300, "extra": {"name": "USDC", "version": "2"}},
            {"signature": "0xsig", "authorization": {"from": "0x" + "19" * 20, "nonce": "0x" + "0b" * 32,
                                                     "validBefore": str(int(time.time()) + 300)}})
        got = client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": payer},
                          headers={**_as(payer), "PAYMENT-SIGNATURE": header})
    assert got.status_code == 200, got.text
    assert client.get(f"/agoras/topics/{slug}/posts", headers=_as(payer)).status_code == 200


def test_a_full_sealed_topic_refuses_before_any_payment(client, monkeypatch):
    from tests.test_agora_v2 import _publish_key
    owner, late = f"pt_o_{_tag()}", f"pt_l_{_tag()}"
    _register_keyed(client, owner)
    _register_keyed(client, late)
    _publish_key(client, owner)
    _publish_key(client, late)
    # sealed only where the creator invites: a paid_invite topic (a sealed pay-to-enter one is refused, see below)
    assert _make(client, owner, encrypted=True).status_code == 400
    slug = _make(client, owner, gate="paid_invite", visibility="restricted", encrypted=True).json()["slug"]
    from conftest import signed_topic_act
    assert client.post(f"/agoras/topics/{slug}/invite", json={"invitee_id": late, **signed_topic_act("invite", slug, late, owner)},
                       headers=_as(owner)).status_code == 200
    monkeypatch.setattr("emporia.routes.agoras._sealed_cap", lambda: 1)        # the owner already fills it
    full = client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": late}, headers=_as(late))
    assert full.status_code == 403 and "full" in full.text, "refused as full, not asked to pay (402)"
    monkeypatch.setattr("emporia.routes.agoras._sealed_cap", lambda: 512)
    assert client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": late}, headers=_as(late)).status_code == 402
