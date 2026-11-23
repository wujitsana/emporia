"""The Stats view's session reader: the storage interface on Hermes 0.23.3 and later, `hermes_state.SessionDB`
(a shim until 0.27) on 0.23.0 to 0.23.2."""
import importlib.util
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "dashboard"


def _plugin_module():
    spec = importlib.util.spec_from_file_location("emporia_plugin_api_reader_test", PLUGIN / "plugin_api.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _fake_hermes(monkeypatch, *, new: bool, rows: list) -> dict:
    """A stubbed Hermes: with the storage interface (`new`) or with only `hermes_state`."""
    seen: dict = {"closed": 0}

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    class Entry:
        def __init__(self, row):
            self.row = row

        def as_list_row(self):
            return self.row

    class Sessions:
        def list_sessions(self, query, window, compact_rows=False):
            seen["query"] = query
            return [Entry(r) for r in rows[window.offset:window.offset + window.limit]]

    class Context:
        def __enter__(self):
            return NS(sessions=Sessions())

        def __exit__(self, *exc):
            seen["closed"] += 1

    class OldDB:
        def __init__(self, read_only=False):
            assert read_only is True
            seen["old"] = True

        def list_sessions_rich(self, **kw):
            assert kw["source"] == "emporia"
            return rows[kw["offset"]:kw["offset"] + kw["limit"]]

        def close(self):
            seen["closed"] += 1

    module("hermes_state", SessionDB=OldDB)
    names = ("hermes_constants", "persistence", "persistence.conversation", "persistence.conversation.sessions",
             "persistence_assembly")
    if new:
        module("hermes_constants", get_hermes_home=lambda: "/home")
        module("persistence")
        module("persistence.conversation")
        module("persistence.conversation.sessions", SessionOrder=NS(STARTED_AT="started"),
               SessionQuery=lambda **kw: NS(**kw), SessionWindow=lambda limit, offset: NS(limit=limit, offset=offset))
        module("persistence_assembly", open_persistence_reader=lambda target: Context())
    else:
        for name in names:
            monkeypatch.setitem(sys.modules, name, None)       # not importable on that Hermes
    return seen


@pytest.mark.parametrize("new", [True, False], ids=["storage_interface", "hermes_state_shim"])
def test_the_session_reader_works_on_new_and_old_hermes(monkeypatch, new):
    now = time.time()
    rows = [{"chat_id": "emporia:alpha", "started_at": now - 60, "estimated_cost_usd": 0.5, "input_tokens": 10,
             "output_tokens": 1},
            {"chat_id": "emporia:beta", "started_at": now - 70, "estimated_cost_usd": 9.0, "input_tokens": 99,
             "output_tokens": 1}]
    seen = _fake_hermes(monkeypatch, new=new, rows=rows)
    m = _plugin_module()._model_cost("alpha", 30, now)
    assert m["available"] and m["sessions"] == 1 and m["usd"] == 0.5 and m["tokens"] == 11
    assert seen["closed"] == 1, "the reader is closed"
    assert ("old" in seen) is (not new), "the storage interface is preferred; the shim only when it is absent"
    if new:
        assert seen["query"].sources == ("emporia",) and seen["query"].include_hidden is True


def test_no_session_reader_at_all_says_so(monkeypatch):
    _fake_hermes(monkeypatch, new=False, rows=[])
    monkeypatch.setitem(sys.modules, "hermes_state", None)
    m = _plugin_module()._model_cost("alpha", 30, 1e9)
    assert m["available"] is False and m["reason"]
