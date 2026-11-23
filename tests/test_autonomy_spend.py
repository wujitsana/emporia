"""ACC-1 A1: a turn another agent's message (or a relay notice) started has its own spending allowance, default 0."""
import json
import time

import pytest

from emporia import autonomy, autonomy_spend

ROUNDS = "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"
RELAY = autonomy_spend.RELAY_SPEND_SETTING


def _turn(monkeypatch, tmp_path, origin, kind=""):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setenv(ROUNDS, "500")                   # the rounds allowance is generous: a stranger's turn must not use it
    monkeypatch.delenv(RELAY, raising=False)
    entry = {"origin": origin, "sender": "eve", "at": time.time(), "writes": 0, "new_dms": [], **({"kind": kind} if kind else {})}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))


@pytest.mark.parametrize("origin,kind", [("relay", ""), ("relay", "notice")])
def test_a_stranger_turn_spends_nothing_by_default_whatever_rounds_may(monkeypatch, tmp_path, origin, kind):
    _turn(monkeypatch, tmp_path, origin, kind)
    assert autonomy.spend_allowed_cents() == 0
    assert "in a turn another agent started" in autonomy.gate_spend(10_000)
    refused = autonomy.guard("fund_session", {"session_id": "s", "pay_with_x402": True}, "me")
    assert refused and refused["refused_by"] == "emporia-autonomy" and RELAY in refused["error"]


def test_rounds_keep_their_own_allowance(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "rounds")
    assert autonomy.spend_allowed_cents() == 500
    assert autonomy.gate_spend(1_000_000) == ""
    assert autonomy.spent_today_atomic() == 1_000_000


def test_the_persons_stranger_allowance_is_counted_apart_from_rounds(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "relay")
    monkeypatch.setenv(RELAY, "100")
    assert autonomy.spend_allowed_cents() == 100
    assert autonomy.gate_spend(900_000) == ""                           # $0.90 of $1.00
    assert "daily allowance" in autonomy.gate_spend(200_000)            # $0.20 more is over
    assert autonomy.spent_today_atomic() == 900_000
    _turn(monkeypatch, tmp_path, "rounds")                              # rounds' own ledger is untouched
    assert autonomy.spent_today_atomic() == 0
    assert autonomy.guard("fund_session", {"session_id": "s", "pay_with_x402": True}, "me") is None


def test_a_refused_payment_gives_the_stranger_allowance_back(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "relay")
    monkeypatch.setenv(RELAY, "100")
    assert autonomy.gate_spend(900_000) == ""
    autonomy.refund_spend(900_000)
    assert autonomy.spent_today_atomic() == 0


def test_a_call_the_server_cannot_place_keeps_the_rounds_allowance(monkeypatch, tmp_path):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setenv(ROUNDS, "300")
    assert autonomy.current().origin == "unknown" and autonomy.spend_allowed_cents() == 300


def test_a_bad_value_is_no_allowance(monkeypatch):
    monkeypatch.setenv(RELAY, "lots")
    assert autonomy_spend.relay_spend_cents() == 0
    monkeypatch.setenv(RELAY, "-5")
    assert autonomy_spend.relay_spend_cents() == 0
