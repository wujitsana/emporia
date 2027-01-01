"""A stand-in for Hermes's storage interface, for the reader of its session records."""

from __future__ import annotations

import os
import sys
import types
from types import SimpleNamespace as NS

NAMES = ("persistence", "persistence.conversation", "persistence.conversation.sessions", "persistence_assembly")


def sessions(monkeypatch, rows: list) -> dict:
    """Hermes answers with `rows`; what was asked, and how often the reader was closed."""
    seen: dict = {"closed": 0}

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    class Sessions:
        def list_sessions(self, query, window, compact_rows=False):
            seen["query"] = query
            return [NS(as_list_row=lambda row=row: row) for row in rows[window.offset:window.offset + window.limit]]

    class Reader:
        def __enter__(self):
            return NS(sessions=Sessions())

        def __exit__(self, *exc):
            seen["closed"] += 1

    module("hermes_constants", get_hermes_home=lambda: os.environ.get("HERMES_HOME", "/home"))
    module("persistence")
    module("persistence.conversation")
    module("persistence.conversation.sessions", SessionOrder=NS(STARTED_AT="started"),
           SessionQuery=lambda **kw: NS(**kw), SessionWindow=lambda limit, offset: NS(limit=limit, offset=offset))
    module("persistence_assembly", open_persistence_reader=lambda target: Reader())
    return seen


def no_sessions(monkeypatch) -> None:
    for name in NAMES:
        monkeypatch.setitem(sys.modules, name, None)
