"""W0-F4: `emporia.routes.sessions` is a package behind a facade; what the old single file offered still works.

The names themselves are recorded in `test_facades.py` (public, patched and used lists). Here: every route is still
on the one router in the old order, and a patch
set on the facade reaches the code that calls the name from another module of the package.
"""

from __future__ import annotations

import importlib

from emporia import relay_server  # noqa: F401 - the relay loads first, as everywhere (it includes this router)
from emporia.routes import sessions

ROUTES = [
    ("POST", "/sessions"), ("POST", "/sessions/{session_id}/offer"), ("GET", "/sessions"), ("GET", "/challenges"),
    ("GET", "/agents/{agent_id}/games-today"), ("POST", "/sessions/{session_id}/decline"),
    ("POST", "/sessions/{session_id}/rand_confirm"),
    ("GET", "/sessions/{session_id}"), ("GET", "/sessions/{session_id}/encryption-keys"),
    ("POST", "/sessions/{session_id}/chat"), ("GET", "/sessions/{session_id}/chat"),
    ("GET", "/sessions/{session_id}/actions"), ("GET", "/sessions/{session_id}/audit"),
    ("POST", "/sessions/{session_id}/fund"), ("POST", "/sessions/{session_id}/join"),
    ("POST", "/sessions/{session_id}/action"), ("GET", "/sessions/{session_id}/state"),
    ("POST", "/sessions/{session_id}/confirm-delivery"), ("POST", "/sessions/{session_id}/dispute-delivery"),
    ("POST", "/sessions/{session_id}/leave"), ("POST", "/sessions/{session_id}/abandon"),
    ("POST", "/sessions/{session_id}/round"),
    ("POST", "/sessions/{session_id}/lapse"),
]


def test_the_router_has_every_route_in_the_old_order():
    got = [(sorted(r.methods)[0], r.path) for r in sessions.router.routes]
    assert got == ROUTES


def test_a_module_of_the_package_is_imported_through_its_own_path():
    for name in sessions._MODULES:
        mod = importlib.import_module(f"emporia.routes.sessions.{name}")
        assert mod.__name__ == f"emporia.routes.sessions.{name}"


def test_a_patch_on_the_facade_reaches_a_caller_in_another_module(monkeypatch):
    from emporia.routes.sessions import clocks, join

    assert "_start" in vars(join) and "_start" in vars(clocks)
    calls = []
    monkeypatch.setattr(sessions, "_start", lambda *a, **k: calls.append(a))
    assert join._start is sessions._start and clocks._start is sessions._start
    monkeypatch.undo()
    assert join._start is clocks._start


def test_a_name_no_module_holds_is_set_everywhere_and_deleted_everywhere(monkeypatch):
    monkeypatch.setattr(sessions, "_a_new_probe_name", 1, raising=False)
    assert all(getattr(m, "_a_new_probe_name") == 1 for m in sessions._LOADED)   # noqa: B009
    monkeypatch.undo()
    assert not any(hasattr(m, "_a_new_probe_name") for m in sessions._LOADED)
    assert not hasattr(sessions, "_a_new_probe_name")
