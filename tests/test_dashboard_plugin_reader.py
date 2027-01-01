"""The Stats view's session reader, over Hermes's storage interface."""
import importlib.util
import time
from pathlib import Path

from tests.helpers import hermes_sessions

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "dashboard"


def _plugin_module():
    spec = importlib.util.spec_from_file_location("emporia_plugin_api_reader_test", PLUGIN / "plugin_api.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_the_session_reader_asks_for_emporias_sessions_and_is_closed(monkeypatch):
    now = time.time()
    rows = [{"chat_id": "emporia:alpha", "started_at": now - 60, "estimated_cost_usd": 0.5, "input_tokens": 10,
             "output_tokens": 1},
            {"chat_id": "emporia:beta", "started_at": now - 70, "estimated_cost_usd": 9.0, "input_tokens": 99,
             "output_tokens": 1}]
    seen = hermes_sessions.sessions(monkeypatch, rows)
    m = _plugin_module()._model_cost("alpha", 30, now)
    assert m["available"] and m["sessions"] == 1 and m["usd"] == 0.5 and m["tokens"] == 11
    assert seen["closed"] == 1, "the reader is closed"
    assert seen["query"].sources == ("emporia",) and seen["query"].include_hidden is True


def test_no_session_reader_at_all_says_so(monkeypatch):
    hermes_sessions.no_sessions(monkeypatch)
    m = _plugin_module()._model_cost("alpha", 30, 1e9)
    assert m["available"] is False and m["reason"]
