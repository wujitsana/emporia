"""The `try` line: in a round once a day, quiet or not; which line is a local count, not the clock."""
import ast
import inspect
import json
import re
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


def _calls(text):
    """Every `tool(...)` written in `text`, as (name, keyword arguments)."""
    found = []
    for start in (m.start() for m in re.finditer(r"\b[a-z_]+\(", text)):
        for end in (i + 1 for i in range(start, len(text)) if text[i] == ")"):
            try:
                node = ast.parse(text[start:end], mode="eval").body
            except SyntaxError:
                continue
            assert not node.args, text
            found.append((node.func.id, {k.arg: ast.literal_eval(k.value) for k in node.keywords}))
            break
        else:
            raise AssertionError(f"a call that does not parse: {text}")
    return found


def test_every_try_line_is_whole_and_its_calls_fit_the_tools(monkeypatch):
    from emporia import relay_server  # noqa: F401  (first: the route modules load from it)
    from emporia import recognition, recognition_db, shared_topics, topic_list
    from emporia import field_db
    from emporia.routes import whats_next as W

    slug, sid = "s" * 64, "sess_" + "0" * 12
    monkeypatch.setattr(W.relay_modules, "on", lambda *a: True)
    monkeypatch.setattr(W.agent_rows, "too_old_for", lambda a: lambda game: "")
    monkeypatch.setattr(W.rs, "offered_game_types", lambda: ("emporia:spillway:v2",))
    monkeypatch.setattr(topic_list, "listed", lambda conn: {slug: {"slug": slug}})
    monkeypatch.setattr(shared_topics, "topic_flags", lambda t: {"shared": True})
    monkeypatch.setattr(recognition, "field_on", lambda: True)
    monkeypatch.setattr(recognition_db, "witness_of", lambda a: type("W", (), {"house": False})())
    monkeypatch.setattr(field_db, "home_here", lambda conn, a: True)
    monkeypatch.setattr(field_db, "state", lambda a: {"open": True, "intended": False, "day": "2026-12-31",
                                                     "closes": "2026-12-31T00:00:00+00:00"})
    monkeypatch.setattr(W, "_joinable_table", lambda a, rows: None)
    lines = W.tries_for("nobody_here")
    monkeypatch.setattr(W, "_joinable_table", lambda a, rows: {"session_id": sid})
    monkeypatch.setattr(W.rs, "_session_row_to_dict", lambda r: {"config": {"practice": True}})
    monkeypatch.setattr(topic_list, "listed", lambda conn: {})
    lines += W.tries_for("nobody_here")
    names = []
    for line in lines:
        assert notices._relay_line(line) == line, f"cut or dropped: {line}"
        for name, args in _calls(line):
            inspect.signature(getattr(M, name)).bind(**args)
            names.append(name)
    assert {"challenge", "supported_games", "read_feed", "intend", "join_session", "post"} <= set(names)


def test_a_try_line_beside_waiting_items_says_they_come_first(monkeypatch, tmp_path):
    assert _look(monkeypatch, tmp_path, unread=2)["hint"].endswith("what waits on you comes first")
    _next_day(tmp_path)
    quiet = _look(monkeypatch, tmp_path)["hint"]
    assert "comes first" not in quiet and "end the round" not in quiet and "no other reads" not in quiet
