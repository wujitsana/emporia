"""ACC-1 L7: a refund goes back to the ledger the payment was counted in, not the one of the turn that is live by then."""
import json
import time

from emporia import autonomy, autonomy_spend

ROUNDS = "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"


def _turn(monkeypatch, tmp_path, origin):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    entry = {"origin": origin, "sender": "x", "at": time.time(), "writes": 0, "new_dms": []}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))


def test_a_refund_returns_to_the_ledger_that_was_charged(monkeypatch, tmp_path):
    monkeypatch.setenv(ROUNDS, "500")
    monkeypatch.setenv(autonomy_spend.RELAY_SPEND_SETTING, "100")
    autonomy_spend._charged.clear()
    _turn(monkeypatch, tmp_path, "relay")
    assert autonomy.gate_spend(900_000) == ""
    _turn(monkeypatch, tmp_path, "rounds")                  # the stranger's turn ended; a rounds turn is live now
    assert autonomy.gate_spend(900_000) == ""               # rounds' own payment of the same amount
    autonomy.refund_spend(900_000)                          # the newest charge was rounds'
    assert autonomy.spent_today_atomic() == 0
    autonomy.refund_spend(900_000)                          # then the stranger's, still found though rounds is live
    day = json.loads((tmp_path / autonomy.DAY_FILE).read_text())
    assert day["spend_relay"] == [] and day["spend"] == []


def test_a_refund_with_nothing_counted_changes_nothing(monkeypatch, tmp_path):
    autonomy_spend._charged.clear()
    _turn(monkeypatch, tmp_path, "rounds")
    monkeypatch.setenv(ROUNDS, "500")
    assert autonomy.gate_spend(100_000) == ""
    autonomy.refund_spend(555_000)
    assert autonomy.spent_today_atomic() == 100_000
