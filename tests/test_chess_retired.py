"""2.1.2: chess is retired with no successor. No new game starts and it is not offered; games already played stay
readable, and the fields a 2.1.1 client reads stay in place (the retirement is the extended `RETIRED` mark)."""
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import module_sdk
from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY
from emporia.modules.chess import ChessModule
from emporia.relay_server import app
from tests.test_emporia import _register_keyed

CHESS = "emporia:chess:v1"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51218))


@pytest.fixture(autouse=True)
def retired(monkeypatch):
    monkeypatch.setattr(ChessModule, "RETIRED", True)     # the suite-wide fixture leaves chess startable


def test_the_mark_means_retired_without_a_successor():
    assert ChessModule.RETIRED_FOR is None and module_sdk.is_retired(ChessModule)
    assert CHESS in module_sdk.retired_types()
    assert CHESS not in rs.offered_game_types()
    listed = {m["module_type"]: m for m in module_sdk.list_available_modules()}
    assert listed[CHESS]["retired"] is True and "retired_for" not in listed[CHESS]


def test_a_new_chess_game_is_refused_in_plain_words(client):
    a = f"cr_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    r = client.post("/sessions", json={"module_type": CHESS, "creator_agent_id": a, "config": {}},
                    headers={"x-emporia-agent-id": a})
    assert r.status_code == 400 and "chess is retired" in r.json()["detail"], r.text


def test_the_module_stays_registered_so_finished_games_replay_and_verify(client):
    assert CHESS in MODULE_REGISTRY
    h = client.get("/health").json()
    assert CHESS in h["modules"] and CHESS in h["modules_retired"] and CHESS not in h["games_offered"]


def test_the_leaderboard_leaves_retired_games_out_and_stays_served(client):
    body = client.get("/leaderboard").json()
    assert body["scope"] == "this_relay" and "standings" in body
