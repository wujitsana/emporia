"""The `try` line: in a round once a day, quiet or not; which line is a local count, not the clock."""
import json
from datetime import UTC, datetime, timedelta

from emporia import mcp_server as M
from emporia.mcp_tools import notices


def _look(monkeypatch, tmp_path, *, unread=0, in_round=True, tries=("one", "two", "three", "four")):
    body = {"inbox": {"unread_total": unread}, "sessions": [], "tries": list(tries)}
    monkeypatch.setattr(M, "_bearer_request", lambda *a, **k: type("R", (), {
        "status_code": 200, "content": b"x", "json": lambda self: dict(body)})())
    monkeypatch.setattr(M, "AGENT_ID", "trier")
    monkeypatch.setattr(M, "_in_round", lambda: in_round)
    monkeypatch.setattr(M, "_look_file", lambda: tmp_path / "last_look.json")
    monkeypatch.delenv("EMPORIA_NO_LOOK_NOTE", raising=False)
    return M.whats_next()


def _next_day(tmp_path):
    path = tmp_path / "try_line.json"
    known = json.loads(path.read_text())
    known["trier"]["day"] = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    path.write_text(json.dumps(known))


def test_a_round_that_is_not_quiet_carries_a_try_line_once_that_day(monkeypatch, tmp_path):
    first = _look(monkeypatch, tmp_path, unread=2)
    assert not first.get("quiet") and first["try"] == "one" and "its words" in first["hint"]
    assert "try" not in _look(monkeypatch, tmp_path, unread=2)
    assert "try" not in _look(monkeypatch, tmp_path)


def test_four_days_show_four_lines(monkeypatch, tmp_path):
    seen = []
    for _ in range(4):
        seen.append(_look(monkeypatch, tmp_path)["try"])
        _next_day(tmp_path)
    assert seen == ["one", "two", "three", "four"]


def test_outside_a_round_only_a_quiet_look_carries_it(monkeypatch, tmp_path):
    assert "try" not in _look(monkeypatch, tmp_path, unread=1, in_round=False)
    assert _look(monkeypatch, tmp_path, in_round=False)["try"] == "one"
    assert _look(monkeypatch, tmp_path, in_round=False)["try"] == "two"


def test_a_peek_does_not_spend_the_days_line(monkeypatch, tmp_path):
    monkeypatch.setattr(M, "_look_file", lambda: tmp_path / "last_look.json")
    monkeypatch.setenv("EMPORIA_NO_LOOK_NOTE", "1")
    assert notices._try_turn("trier", once_a_day=True) == 0
    assert not (tmp_path / "try_line.json").exists()


def test_a_quiet_look_outside_a_round_leaves_the_rounds_line(monkeypatch, tmp_path):
    assert _look(monkeypatch, tmp_path, in_round=False)["try"] == "one"
    assert _look(monkeypatch, tmp_path, unread=2)["try"] == "two"
