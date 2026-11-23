"""ACC-1 H1: several unattended turns live at once: the most restrictive class holds."""
import json
import time

import pytest

from emporia import autonomy, autonomy_origins as origins, autonomy_spend, lessons


def _live(monkeypatch, tmp_path, *entries):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    now = time.time()
    turns = {f"t{i}": {"origin": o, "sender": s, "at": now - age, "writes": 0, "new_dms": [], **({"kind": k} if k else {})}
             for i, (o, k, s, age) in enumerate(entries)}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": turns}))


@pytest.mark.parametrize("mix,expected", [
    ((("relay", "", "eve", 30), ("rounds", "", "rounds", 0)), "relay"),
    ((("relay", "", "eve", 30), ("relay", "notice", "emporia:relay", 0)), "relay"),
    ((("relay", "notice", "emporia:relay", 30), ("rounds", "", "rounds", 0)), "notice"),
    ((("rounds", "cron", "cron", 30), ("rounds", "", "rounds", 0)), "cron"),
    ((("rounds", "", "rounds", 30), ("relay", "", "eve", 0), ("rounds", "cron", "cron", 0)), "relay"),
])
def test_the_most_restrictive_live_turn_decides(monkeypatch, tmp_path, mix, expected):
    _live(monkeypatch, tmp_path, *mix)
    assert origins.turn_class(autonomy.current()) == expected


def test_a_rounds_turn_that_starts_later_does_not_lift_a_strangers_turn(monkeypatch, tmp_path):
    monkeypatch.setenv("EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY", "500")
    monkeypatch.delenv(autonomy_spend.RELAY_SPEND_SETTING, raising=False)
    _live(monkeypatch, tmp_path, ("relay", "", "eve", 30), ("rounds", "", "rounds", 0))
    assert autonomy.spend_allowed_cents() == 0
    assert autonomy.guard("create_room", {"name": "n"}, "me")["refused_by"] == "emporia-autonomy"
    assert lessons.tool("Liar's dice: bids above half the dice usually lose.", "me")["success"] is False


def test_the_same_class_picks_the_newest(monkeypatch, tmp_path):
    _live(monkeypatch, tmp_path, ("relay", "", "old", 60), ("relay", "", "new", 1))
    assert autonomy.current().sender == "new"
