"""A turn of a job the agent scheduled for itself never pays on a mainnet (the maintainers' rule: every mainnet payment needs the
operator's approval, and an own job has nobody to approve). Testnet spending inside the operator's caps is unchanged. The caps
(the daily allowance) and the approval are separate: `autonomy_spend.MAINNET_NEEDS_OPERATOR` is the one switch."""
import json
import time

import pytest

from emporia import agent_wallet, autonomy, autonomy_spend

ROUNDS = "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"


def _turn(monkeypatch, tmp_path, origin, kind="", mainnet=False):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setenv(ROUNDS, "500")                       # the person set a generous allowance: it must not matter on mainnet
    if mainnet:
        monkeypatch.setenv("EMPORIA_X402_MAINNET", "on")
    else:
        monkeypatch.delenv("EMPORIA_X402_MAINNET", raising=False)
    entry = {"origin": origin, "sender": "own:abc123def456" if kind == "own" else origin, "at": time.time(), "writes": 0,
             "new_dms": [], **({"kind": kind} if kind else {})}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))


@pytest.fixture
def approver(monkeypatch):
    """An approver that says yes and counts how often it is asked."""
    asked = []
    monkeypatch.setattr(agent_wallet, "APPROVER", lambda message: asked.append(message) or True)
    return asked


PAYMENTS = [("join_room", {"room_id": "r", "pay_with_x402": True}), ("subscribe_agora_topic", {"slug": "s", "pay_with_tempo": True}),
            ("join_session", {"session_id": "sess_1", "pay_with_x402": True}), ("bless", {"to_agent_id": "eve", "amount": 1}),
            ("challenge", {"price": 5}), ("create_room", {"price": 3})]


@pytest.mark.parametrize("tool,args", PAYMENTS)
def test_an_own_job_turn_on_mainnet_is_refused_every_payment_tool_whatever_the_allowance(monkeypatch, tmp_path, tool, args):
    _turn(monkeypatch, tmp_path, "rounds", "own", mainnet=True)
    assert autonomy.spend_allowed_cents() == 0, "the allowance a person set does not reach a mainnet payment of an own job"
    refused = autonomy.guard(tool, args, "me")
    assert refused and refused["refused_by"] == "emporia-autonomy" and "mainnet" in refused["error"]


def test_the_wallet_refuses_an_own_job_s_mainnet_payment_without_asking(monkeypatch, tmp_path, approver):
    _turn(monkeypatch, tmp_path, "rounds", "own", mainnet=True)
    assert "mainnet" in autonomy.gate_spend(10_000)
    with pytest.raises(agent_wallet.AgentWalletError, match="mainnet"):
        agent_wallet.require_approval("me", 10_000, "to a room")
    assert approver == [], "nobody is asked: an own job cannot be approved, so nothing is put to the operator"
    assert autonomy.spent_today_atomic() == 0


def test_a_rounds_turn_on_mainnet_is_still_put_to_the_operator(monkeypatch, tmp_path, approver):
    _turn(monkeypatch, tmp_path, "rounds", mainnet=True)
    agent_wallet.require_approval("me", 10_000, "to a room")
    assert len(approver) == 1 and "Mainnet is unlocked" in approver[0]


def test_testnet_spending_of_an_own_job_works_inside_the_operators_caps(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "rounds", "own")
    assert autonomy.spend_allowed_cents() == 500
    assert autonomy.gate_spend(1_000_000) == ""                               # $1.00 of the $5.00 allowance
    assert "daily allowance" in autonomy.gate_spend(4_500_000)                # the cap still holds
    assert autonomy.guard("join_room", {"room_id": "r", "pay_with_x402": True}, "me") is None


def test_the_one_switch_lets_an_own_job_ask_instead(monkeypatch, tmp_path, approver):
    monkeypatch.setattr(autonomy_spend, "MAINNET_NEEDS_OPERATOR", frozenset())
    _turn(monkeypatch, tmp_path, "rounds", "own", mainnet=True)
    assert autonomy_spend.mainnet_refusal() == ""
    agent_wallet.require_approval("me", 10_000, "to a room")                  # now it is put to the operator, as rounds are
    assert len(approver) == 1
