"""The sweeps look at every table, not only the oldest `limit` by `updated_at`: a table that is held (or whose due
round is still open) keeps its `updated_at` sweep after sweep, so with `limit` such tables ahead of it a later one was
never reached."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes.sessions import sweeps
from tests.test_unknown_game import _agents, _stored


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51232))


def test_the_idle_sweep_reaches_a_table_past_the_first_limit_that_stay_held(client, monkeypatch):
    a, b = _agents(client)
    held = {_stored([a, b], "active", ago_hours=50 - i / 10) for i in range(3)}      # the oldest three
    later = [_stored([a, b], "active", ago_hours=30 + i / 10) for i in range(2)]      # table 4 and 5 of the order
    monkeypatch.setattr(sweeps, "_due_pending", lambda s: s["session_id"] in held)    # held: skipped, not ended
    assert asyncio.run(sweeps.sweep_idle_sessions(limit=2))["idle_abandoned"] >= 2
    for sid in later:
        assert rs.load_session(sid)["status"] == "abandoned"
    for sid in held:
        assert rs.load_session(sid)["status"] == "active"


def test_the_deadline_pages_cover_every_active_table_once(client):
    a, b = _agents(client)
    sids = {_stored([a, b], "active", ago_hours=1, module_type=sweeps.SERVICE_MODULE) for _ in range(5)}
    seen = [s["session_id"] for s in sweeps._every_active(sweeps.SERVICE_MODULE, 2)]
    assert sids <= set(seen) and len(seen) == len(set(seen))
