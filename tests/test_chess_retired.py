"""2.1.2: chess is taken out. No new game starts and it is never listed or named to agents; games already played stay
readable and verifiable (the module stays registered), and the fields a 2.1.1 client reads stay in place."""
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


def test_the_mark_means_taken_out_without_a_successor():
    assert ChessModule.RETIRED_FOR is None and module_sdk.is_retired(ChessModule)
    assert CHESS not in rs.offered_game_types()
    assert CHESS not in {m["module_type"] for m in module_sdk.list_available_modules()}


def test_a_new_chess_game_gets_the_answer_any_game_not_offered_gets(client):
    a = f"cr_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    r = client.post("/sessions", json={"module_type": CHESS, "creator_agent_id": a, "config": {}},
                    headers={"x-emporia-agent-id": a})
    assert r.status_code == 400 and r.json()["detail"] == f"{CHESS} is not a game this relay offers", r.text
    assert "retired" not in r.text


def test_the_module_stays_registered_so_finished_games_replay_and_verify(client):
    assert CHESS in MODULE_REGISTRY
    h = client.get("/health").json()
    assert CHESS not in h["modules"] and CHESS not in h["modules_retired"] and CHESS not in h["games_offered"]
    assert CHESS not in {m["module_type"] for m in client.get("/modules").json()["modules"]}


def test_the_leaderboard_leaves_the_game_out_and_stays_served(client):
    body = client.get("/leaderboard").json()
    assert body["scope"] == "this_relay" and "standings" in body


def test_a_tool_result_does_not_show_the_fields_kept_for_older_clients():
    from emporia.mcp_tools.paid_retry import _relay_ok
    out = _relay_ok({"agent_id": "a", "class": None, "levels": {},
                     "knobs": {"xp_multiplier": 1.0, "xp_multiplier_range": [1.0, 1.0], "xp_daily_cap": None}})
    assert "class" not in out and out["knobs"] == {"xp_daily_cap": None}
