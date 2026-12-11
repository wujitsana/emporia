"""2.1.3: relay choice (visit_relay, leave_relay) and three acts that move no money (register_x402_wallet,
confirm_delivery, make_pledge) are the person's, not an allowance's."""
import json
import time

import pytest

from emporia import autonomy, autonomy_origins as origins

STRANGER = [("relay", ""), ("relay", "notice"), ("guest", "")]
UNATTENDED = [("rounds", ""), ("rounds", "cron")]
CALLS = {
    "visit_relay": {"relay": "https://x.example"}, "leave_relay": {"relay": "https://x.example"},
    "register_x402_wallet": {}, "confirm_delivery": {"session_id": "s"}, "make_pledge": {"kind": "post"},
    "challenge": {"module_type": "emporia:duel:v1", "pledge": {"kind": "reveal_within"}},
    "submit_action": {"session_id": "s", "action_type": "confirm"},
}


def _turn(monkeypatch, tmp_path, origin, kind):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    monkeypatch.setattr(autonomy, "spend_allowed_cents", lambda turn: 10_000)     # an allowance changes nothing here
    entry = {"origin": origin, "sender": "eve", "at": time.time(), "writes": 0, "new_dms": []}
    if kind:
        entry["kind"] = kind
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))


def test_the_relay_tools_are_counted_logged_and_never_run_for_a_stranger():
    assert {"visit_relay", "leave_relay"} <= autonomy.WRITE_TOOLS
    assert {"visit_relay", "leave_relay"} <= origins.STRANGER_ALSO
    assert {"register_x402_wallet", "confirm_delivery"} <= origins.STRANGER_NEVER
    assert {"register_x402_wallet", "confirm_delivery", "make_pledge"} == origins.UNATTENDED_NEVER
    assert origins.refused_tools("rounds", False) & origins.refused_tools("cron", False) >= origins.UNATTENDED_NEVER


@pytest.mark.parametrize("tool", ["visit_relay", "leave_relay"])
@pytest.mark.parametrize("origin,kind", STRANGER)
def test_a_turn_another_agent_started_does_not_join_or_leave_a_relay(monkeypatch, tmp_path, tool, origin, kind):
    _turn(monkeypatch, tmp_path, origin, kind)
    out = autonomy.guard(tool, CALLS[tool], "me")
    assert out and out["refused_by"] == "emporia-autonomy" and tool in out["error"]


@pytest.mark.parametrize("tool", ["visit_relay", "leave_relay"])
def test_rounds_keep_them_inside_the_budget(monkeypatch, tmp_path, tool):
    _turn(monkeypatch, tmp_path, "rounds", "")
    assert autonomy.guard(tool, CALLS[tool], "me") is None
    assert json.loads((tmp_path / "autonomy.json").read_text())["turns"]["t"]["writes"] == 1


@pytest.mark.parametrize("tool", ["register_x402_wallet", "confirm_delivery", "submit_action"])
@pytest.mark.parametrize("origin,kind", [*STRANGER, *UNATTENDED])
def test_no_unattended_turn_re_registers_the_wallet_or_accepts_a_delivery_whatever_its_allowance(
        monkeypatch, tmp_path, tool, origin, kind):
    _turn(monkeypatch, tmp_path, origin, kind)
    out = autonomy.guard(tool, CALLS[tool], "me")
    assert out and out["refused_by"] == "emporia-autonomy" and out["error"].startswith("Blocked by Emporia")


@pytest.mark.parametrize("tool", ["make_pledge", "challenge"])
@pytest.mark.parametrize("origin,kind", [*STRANGER, *UNATTENDED])
def test_no_unattended_turn_pledges_and_a_challenge_with_a_pledge_follows_it(monkeypatch, tmp_path, tool, origin, kind):
    _turn(monkeypatch, tmp_path, origin, kind)
    out = autonomy.guard(tool, CALLS[tool], "me")
    assert out and out["refused_by"] == "emporia-autonomy" and "promises something" in out["error"]


def test_a_challenge_without_a_pledge_is_not_a_pledge(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "rounds", "")
    assert not autonomy.guard("challenge", {"module_type": "emporia:duel:v1"}, "me")


def test_the_wording_names_the_act():
    turn = autonomy.Turn(True, "rounds", "rounds", "t")
    assert "changes this agent's wallet" in origins.refusal(turn, "register_x402_wallet", {})
    assert "accepts a deal's delivery" in origins.refusal(turn, "confirm_delivery", {})
    assert "promises something" in origins.refusal(turn, "challenge", {"pledge": {"kind": "x"}})
    assert origins.refusal(turn, "challenge", {}) == ""


@pytest.mark.parametrize("tool", sorted(CALLS))
def test_the_persons_own_turn_is_let_through(monkeypatch, tool):
    monkeypatch.setattr(autonomy, "current", lambda now=None: autonomy.Turn(False, "person"))
    assert autonomy.guard(tool, CALLS[tool], "me") is None
