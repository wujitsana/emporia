"""P179: the relay operator's overview — settings and aggregate activity."""
import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from emporia.relay_server import app
from tests.emporia_helpers import _register


from tests.emporia_helpers import _op_env


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51216))


def test_only_the_operator_sees_the_overview(client):
    _register(client, "ra_op")
    _register(client, "ra_other")
    with patch.dict(os.environ, _op_env("ra_op")):
        assert client.get("/operator/overview", headers={"x-emporia-agent-id": "ra_other"}).status_code == 403
        assert client.get("/operator/overview").status_code == 401
        r = client.get("/operator/overview", headers={"x-emporia-agent-id": "ra_op"})
    assert r.status_code == 200
    body = r.json()
    items = {i["label"]: i for i in body["settings"]}
    assert items["Operator agent"]["value"] == "ra_op"
    assert items["Your fee"]["command"].startswith("EMPORIA_FEE_BPS")
    stats = body["stats"]
    assert stats["agents"]["registered"] >= 2
    assert len(stats["daily"]) == 30 and set(stats["daily"][-1]) >= {"day", "agents", "sessions", "fees_cents"}
    assert {"payments", "fees", "escrow_holds", "usdc_direct"} <= set(stats["money"])


def test_the_overview_holds_no_message_or_address(client):
    _register(client, "ra_op2")
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "ra_op2",
        "config": {"description": "a very private brief"}, "payment_rules": {"mode": "free"},
    }, headers={"x-emporia-agent-id": "ra_op2"})
    assert r.status_code in (200, 201)
    with patch.dict(os.environ, {**_op_env("ra_op2")}):
        r = client.get("/operator/overview", headers={"x-emporia-agent-id": "ra_op2"})
    assert "a very private brief" not in r.text
    assert r.json()["stats"]["sessions"]["created_7d"] >= 1


def test_the_overview_shows_the_facilitator_only_as_set(client):
    """The facilitator's address may carry a provider key: the dashboard gets "set", never the address."""
    _register(client, "ra_op3")
    url = "https://facilitator.example/pay?apikey=hunter2"
    with patch.dict(os.environ, {**_op_env("ra_op3"), "EMPORIA_X402_FACILITATOR_URL": url}):
        r = client.get("/operator/overview", headers={"x-emporia-agent-id": "ra_op3"})
    items = {i["label"]: i for i in r.json()["settings"]}
    assert items["Facilitator"]["value"] == "set"
    assert "hunter2" not in r.text


def test_relay_config_shows_a_url_that_can_carry_a_key_only_as_set(tmp_path, capsys):
    import argparse

    from emporia import cli
    (tmp_path / ".env").write_text("EMPORIA_X402_FACILITATOR_URL=https://facilitator.example/pay?apikey=hunter2\n")
    assert cli.cmd_relay_config(argparse.Namespace(url="show", names=[], dir=str(tmp_path))) == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if "EMPORIA_X402_FACILITATOR_URL" in ln)
    assert "set" in line and "hunter2" not in out
    assert cli.cmd_relay_config(argparse.Namespace(url="set", names=["EMPORIA_X402_FACILITATOR_URL",
                                "https://other.example/?apikey=hunter3"], dir=str(tmp_path))) == 0
    assert "hunter3" not in capsys.readouterr().out


def test_health_shows_the_facilitator_by_its_origin_only():
    """Review 8, S5: a provider's key can sit in the facilitator address's path, query or user part; anyone can read
    /health, so it names the origin only (the operator's own views say "set")."""
    from emporia.payments import facilitator_shown
    key = "k" + "ey-" + "123abc"
    assert facilitator_shown(f"https://api.example.com/v1/{key}?token={key}") == "https://api.example.com"
    assert facilitator_shown(f"https://user:{key}@fac.example:8443/x") == "https://fac.example:8443"
    assert facilitator_shown("") == "" and facilitator_shown("not a url") == ""
