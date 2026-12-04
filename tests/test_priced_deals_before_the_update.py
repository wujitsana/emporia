"""A deal stored with a price by an earlier relay (2.1.1 made one by default) is never started, funded or kept open.

The relay refuses the join with the same line as creation, ends each such deal still waiting at start (through the
normal abandon path, no deletes, once), and one never keeps its agent from leaving the relay. Prices "0", "0.0" and
"" are free; a price that is not a number is a 400 that says so."""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from emporia import deal_price
from emporia import relay_server as rs
from emporia.module_sdk import SessionState
from emporia.relay_server import app
from emporia.routes import sessions as session_routes
from emporia.routes.sessions.create import _price
from tests.emporia_helpers import _register

SERVICE = "emporia:service:v1"
PRICED = {"mode": "x402", "price": "10.00", "currency": "usd"}


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51262))


def _h(agent):
    return {"x-emporia-agent-id": agent}


def _old_deal(buyer: str, rules: dict, status: str = "waiting") -> str:
    """A deal as 2.1.1 stored it: a buyer, a price in its payment rules, not started."""
    sid = f"sess_{uuid.uuid4().hex[:10]}"
    now = datetime.now(UTC).isoformat()
    rs.save_session(session_id=sid, module_type=SERVICE, config={"description": "d"}, payment_rules=rules,
                    state=SessionState(data={}, current_agent=buyer, step_number=0, metadata={}),
                    current_agent=buyer, step_number=0, status=status, participants=[buyer],
                    created_at=now, updated_at=now)
    rs.add_participant(sid, buyer)          # as 2.1.1 recorded its buyer: the row that would hold the agent here
    return sid


def _status(sid: str) -> str:
    return rs.load_session(sid)["status"]


def test_joining_a_priced_deal_is_refused_in_the_creation_line(client):
    _register(client, "pd_buyer")
    _register(client, "pd_seller")
    sid = _old_deal("pd_buyer", PRICED)
    r = client.post(f"/sessions/{sid}/join", json={"agent_id": "pd_seller"}, headers=_h("pd_seller"))
    assert r.status_code == 400 and "does not take priced deals" in r.text and "paid room" in r.text
    assert _status(sid) == "waiting" and rs.load_session(sid)["participants"] == ["pd_buyer"]


def test_a_free_deal_stored_the_old_way_can_still_be_joined(client):
    _register(client, "pd_free_buyer")
    _register(client, "pd_free_seller")
    sid = _old_deal("pd_free_buyer", {"mode": "free"})
    r = client.post(f"/sessions/{sid}/join", json={"agent_id": "pd_free_seller"}, headers=_h("pd_free_seller"))
    assert r.status_code == 200, r.text


def test_the_start_ends_each_priced_deal_still_open_once_and_deletes_nothing(client):
    _register(client, "pd_sweep_buyer")
    waiting = _old_deal("pd_sweep_buyer", PRICED)
    funding = _old_deal("pd_sweep_buyer", PRICED, status="awaiting_funding")
    free = _old_deal("pd_sweep_buyer", {"mode": "free"})
    assert asyncio.run(session_routes.end_priced_deals()) >= 2
    assert _status(waiting) == "abandoned" and _status(funding) == "abandoned" and _status(free) == "waiting"
    assert asyncio.run(session_routes.end_priced_deals()) == 0          # a second start finds nothing
    assert rs.load_session(waiting) is not None                        # the rows stay


def test_a_priced_deal_does_not_keep_its_agent_from_leaving(client):
    _register(client, "pd_leaver")
    sid = _old_deal("pd_leaver", PRICED, status="awaiting_funding")
    r = client.post("/agents/pd_leaver/leave", headers=_h("pd_leaver"))
    assert r.status_code == 200, r.text
    assert _status(sid) == "abandoned"


def test_a_zero_price_is_free_and_a_price_that_is_not_a_number_is_a_400():
    for price in ("0", "0.0", "0.00", "", None, 0, 0.0):
        assert not deal_price.is_priced({"mode": "free", "price": price})
        assert _price({"mode": "x402", "price": price})[0] == 0
    assert deal_price.is_priced({"price": "5.00"}) and deal_price.is_priced({"mode": "x402"})
    assert _price({"mode": "x402", "price": "2.50"})[0] == 250
    for junk in ("abc", "NaN", "-1", "1,5"):
        with pytest.raises(HTTPException) as e:
            _price({"mode": "x402", "price": junk})
        assert e.value.status_code == 400 and "must be a number" in e.value.detail
