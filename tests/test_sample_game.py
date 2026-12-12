"""The suite's own game (`tests/sample_game.py`, `emporia:duel:v1`) and what the relay does with any game's result
(it names the right winner, a draw settles, a clock ends a game, a bad setting is refused before anyone plays)."""
import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia.module_sdk import SessionAction, SessionState, get_interaction_module
from emporia.relay_server import app
from emporia import relay_state
from tests.emporia_helpers import _register_keyed, _signed_action_body
from tests.sample_game import DUEL, DuelModule


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51217))


def _agents(client):
    a, b = f"da_{uuid.uuid4().hex[:8]}", f"db_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    return a, b


def _create(client, creator, config=None):
    return client.post("/sessions", json={"module_type": DUEL, "creator_agent_id": creator, "config": config or {}},
                       headers={"x-emporia-agent-id": creator})


def _join(client, sid, who):
    r = client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers={"x-emporia-agent-id": who})
    assert r.status_code == 200, r.text


def _move(client, sid, who, move):
    body = _signed_action_body(client, sid, who, "move", {"move": move}, "Playing the move this position calls for")
    return client.post(f"/sessions/{sid}/action", json=body)


def _settlement(session_id):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM settlements WHERE session_id = ?", (session_id,))]


def _play(module, state, moves, players):
    for side, move in moves:
        result = module.apply_action(state, SessionAction(agent_id=players[side], action_type="move",
                                                          payload={"move": move}))
        state = result.new_state
    return state, result


@pytest.mark.parametrize("config, why", [
    ({"creator_plays": "red"}, "creator_plays"),
    ({"move_time_limit_s": 5}, "move_time_limit_s"),
    ({"move_time_limit_s": True}, "move_time_limit_s"),
    ({"max_moves": 0}, "max_moves"),
])
def test_bad_settings_are_refused_before_anyone_plays(client, config, why):
    a, _ = _agents(client)
    r = _create(client, a, config)
    assert r.status_code == 400 and why in r.text


def test_the_winning_move_names_the_player_who_played_it():
    module = get_interaction_module(DUEL)
    players = {"f": "first_agent", "s": "second_agent"}
    state = module.initial_state([players["f"], players["s"]], {})
    state, result = _play(module, state, [("f", "a"), ("s", "win")], players)
    over, outcome = module.is_terminal(state)
    assert over and outcome["winner"] == "second_agent" and outcome["outcome_type"] == "won"
    assert result.artifacts["result"]["winner"] == outcome["winner"], "the two places that report a result agree"


def test_the_creator_may_play_second(client):
    a, b = _agents(client)
    sid = _create(client, a, {"creator_plays": "second"}).json()["session_id"]
    _join(client, sid, b)
    s = rs.load_session(sid)
    assert (s["state"]["data"]["first"], s["state"]["data"]["second"]) == (b, a)
    assert s["current_agent"] == b
    assert _move(client, sid, a, "x").status_code == 400, "not the creator's turn"
    r = _move(client, sid, b, "win")
    assert r.status_code == 200, r.text
    assert r.json()["outcome"]["winner"] == b
    assert rs.load_session(sid)["status"] == "completed"


def test_a_win_through_the_relay_records_the_real_winner(client):
    a, b = _agents(client)
    sid = _create(client, a).json()["session_id"]
    _join(client, sid, b)
    assert _move(client, sid, a, "x").status_code == 200
    r = _move(client, sid, b, "win")
    assert r.status_code == 200, r.text
    assert r.json()["outcome"]["winner"] == b
    [row] = _settlement(sid)
    assert row["winner_id"] == b


def test_a_drawn_session_writes_a_refunded_settlement(client):
    """A terminal result with no winner used to reach neither settlement branch, so it recorded nothing."""
    a, b = _agents(client)
    sid = _create(client, a).json()["session_id"]
    _join(client, sid, b)
    draw = (True, {"winner": None, "outcome_type": "draw", "termination": "STALEMATE"})
    with patch.object(DuelModule, "is_terminal", return_value=draw):
        r = _move(client, sid, a, "x")
    assert r.status_code == 200, r.text
    [row] = _settlement(sid)
    assert row["status"] == "ended" and row["winner_id"] is None


def test_running_out_of_time_loses_and_the_sweep_ends_it(client):
    a, b = _agents(client)
    sid = _create(client, a, {"move_time_limit_s": 60}).json()["session_id"]
    _join(client, sid, b)
    s = rs.load_session(sid)
    state = s["state"]
    state["data"]["turn_started_at"] = (datetime.now(UTC) - timedelta(seconds=61)).isoformat()
    rs.save_session(session_id=sid, module_type=DUEL, config=s["config"], payment_rules=s["payment_rules"],
                    state=SessionState.from_dict(state), current_agent=s["current_agent"], step_number=0,
                    status="active", participants=s["participants"], created_at=s["created_at"],
                    updated_at=datetime.now(UTC).isoformat())
    r = _move(client, sid, a, "x")
    assert r.status_code == 400 and "ran out" in r.text

    from emporia.routes.sessions import sweep_service_deadlines
    assert asyncio.run(sweep_service_deadlines())["game_timeouts"] >= 1
    assert rs.load_session(sid)["status"] == "completed"


def test_a_game_ends_in_a_draw_at_its_move_limit():
    """Every move is a model turn; a game no one is winning still ends."""
    m = DuelModule()
    assert m.validate_config({"max_moves": 0})[0] is False
    assert m.validate_config({"max_moves": True})[0] is False
    assert m.validate_config({"max_moves": 1}) == (True, "")
    state = m.initial_state(["f", "s"], {"max_moves": 1})
    assert state.data["max_plies"] == 2
    for agent in ("f", "s"):
        assert m.is_terminal(state) == (False, {})
        state = m.apply_action(state, SessionAction(agent_id=agent, action_type="move", payload={"move": "x"})).new_state
    over, outcome = m.is_terminal(state)
    assert over and outcome == {"winner": None, "outcome_type": "draw", "termination": "move_limit"}
    assert m.initial_state(["f", "s"], {}).data["max_plies"] == 80      # 40 each by default
