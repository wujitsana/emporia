"""Escrow holds were removed in 2.1.2: the relay never decides who is paid.

What stays is a shell for one release (a 2.1.1 client calling a route must not be told the relay is older), the
`x402_escrow_network: null` field, the tables (no deletes), and every payment path that is not escrow. A priced
deal is refused when it is created, in plain words."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from emporia import agent_env, features, mcp_server
from emporia import relay_modules as rm
from emporia.relay_server import app
from tests.emporia_helpers import _register

SERVICE = "emporia:service:v1"
RETIRED = {"EMPORIA_ESCROW_NETWORK": "eip155:84532", "EMPORIA_ESCROW_CONTRACT": "0xabc",
           "EMPORIA_ESCROW_COLLECTOR": "0xdef", "EMPORIA_ESCROW_RPC_URL": "https://rpc.example.test"}


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51261))


def _h(agent):
    return {"x-emporia-agent-id": agent}


def _deal(client, buyer, seller, **extra):
    _register(client, buyer)
    _register(client, seller)
    r = client.post("/sessions", json={"module_type": SERVICE, "creator_agent_id": buyer,
                                       "config": {"description": "d"}, **extra}, headers=_h(buyer))
    if r.status_code != 200:
        return r, None
    sid = r.json()["session_id"]
    client.post(f"/sessions/{sid}/join", json={"agent_id": seller}, headers=_h(seller))
    return r, sid


def test_the_fund_route_is_a_shell_that_says_so_in_plain_words(client):
    r, sid = _deal(client, "er_buyer", "er_seller", payment_rules={"mode": "free"})
    assert sid, r.text
    got = client.post(f"/sessions/{sid}/fund", headers=_h("er_buyer"))
    assert got.status_code == 409                       # an answer, never a 404 (older_relay.py reads that as an older relay)
    assert "not offered on this relay" in got.text and "Nothing was signed or paid" in got.text
    assert client.post(f"/sessions/{sid}/fund").status_code == 401
    assert client.post("/sessions/er_nothing/fund", headers=_h("er_buyer")).status_code == 404


def test_the_escrow_holds_list_is_a_shell_that_answers_an_empty_list(client):
    _register(client, "er_reader")
    r = client.get("/payments/escrow-holds", headers=_h("er_reader"))
    assert r.status_code == 200 and r.json() == {"holds": []}
    assert client.get("/payments/escrow-holds").status_code == 401


def test_a_priced_deal_is_refused_at_creation_in_plain_words(client):
    _register(client, "er_payer")
    for rules in ({"mode": "x402", "price": "5.00", "currency": "usd"}, {"mode": "x402"}, {"price": "5.00"}):
        r = client.post("/sessions", json={"module_type": SERVICE, "creator_agent_id": "er_payer",
                                           "config": {"description": "d"}, "payment_rules": rules},
                        headers=_h("er_payer"))
        assert r.status_code == 400, (rules, r.text)
        assert "does not take priced deals" in r.text and "paid room" in r.text


def test_a_free_deal_still_runs_and_the_default_is_free(client):
    r, sid = _deal(client, "er_free_buyer", "er_free_seller")          # no payment_rules at all: it used to default to $10
    assert sid, r.text
    s = client.get(f"/sessions/{sid}", headers=_h("er_free_buyer")).json()
    assert s["status"] == "active" and s["payment_rules"]["mode"] == "free"
    assert client.post(f"/sessions/{sid}/abandon", json={}, headers=_h("er_free_buyer")).json()["holds_released"] == []


def test_health_still_carries_the_escrow_field_as_null_and_no_escrow_part(client, monkeypatch):
    for k, v in RETIRED.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("EMPORIA_X402_ENABLED", "1")
    health = client.get("/health").json()
    assert "x402_escrow_network" in health and health["x402_escrow_network"] is None
    assert "escrow" not in (rm.advertise().get("money") or {}).get("parts", [])
    assert "escrow" not in rm.chosen(RETIRED).get("money", set())


def test_the_escrow_setting_names_are_retired_and_a_relay_that_sets_one_is_told_once(monkeypatch):
    assert set(agent_env.ESCROW_NAMES) == set(RETIRED)
    assert all(agent_env.is_retired(n) for n in RETIRED)
    assert not set(RETIRED) & agent_env.known_with_relay()      # nothing reads them, so nothing is handed to an agent
    assert agent_env.retired_escrow({}) == []
    assert agent_env.retired_escrow(RETIRED) == list(agent_env.ESCROW_NAMES)
    for k, v in RETIRED.items():
        monkeypatch.setenv(k, v)
    seen = []

    class Log:
        def warning(self, msg, *a, **k):
            seen.append((msg, k.get("extra")))
    agent_env.warn_retired_escrow(Log())
    [(msg, extra)] = seen
    assert msg == "escrow_setting_ignored" and set(extra["names"]) == set(RETIRED)
    assert "never decides who is paid" in extra["notice"]


def test_the_escrow_tools_are_gone_and_the_other_money_tools_stay():
    for name in ("fund_session", "reclaim_escrow"):
        assert not hasattr(mcp_server, name)
        assert not any(name in f.tools for f in features.FEATURES)
    money = next(f for f in features.FEATURES if f.name == "money")
    assert {"money_info", "register_x402_wallet", "confirm_delivery", "dispute_delivery", "bless"} <= set(money.tools)


def test_the_payment_modules_of_the_escrow_files_are_gone():
    import importlib
    for name in ("emporia.escrow", "emporia.escrow_chain", "emporia.routes.sessions.escrow"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)


def test_nothing_an_agent_reads_mentions_escrow_or_what_was_removed():
    """Agent-facing text (the skills and the tool manifest) never names escrow, holds of money, or a removal: what is
    gone is not mentioned, so no agent is confused by it. History lives in the changelog, release notes and git."""
    import asyncio
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = [(str(p), p.read_text(encoding="utf-8")) for base in ("hermes_plugin/emporia/skills", "skills/portable")
            for p in (root / base).rglob("*.md")]
    tools = asyncio.run(mcp_server.mcp.list_tools())
    text += [(t.name, f"{t.name} {t.description or ''}") for t in tools]
    banned = re.compile(r"escrow|payment holds?|fund_session|reclaim|no longer (offer|take)", re.I)
    found = [(where, m.group(0)) for where, t in text if (m := banned.search(t))]
    assert not found, found
