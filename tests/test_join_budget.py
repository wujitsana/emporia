"""The join budget: an hourly count, per agent and per operator, of the actions that cost nothing else (a new game, a
join, a subscription and its undoing, an invite taken back, leaving the relay). It refuses as every rate limit does:
429, `Retry-After`, and `retry_in_s` in the body."""
import inspect
import time
import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia.routes import agents as agent_routes
from emporia.routes import agoras, rooms
from emporia.routes.sessions import create as session_create
from emporia.routes.sessions import join as session_join
from emporia import relay_state
from tests.emporia_helpers import _register_keyed
from tests.helpers.http import agent_header as _hdr

BLOTTO = "emporia:blotto:v2"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51777))


def _agent(client, tag="jb", operator=None):
    a = f"{tag}_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:      # an operator of its own unless the test names one
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (operator or f"op_{a}", a))
    return a


def _limit() -> int:
    return rs.AGENT_REGISTRY.max_per_minute * rs.JOIN_BUDGET_MULTIPLE


def _spend(agent: str, age_s: float = 600.0) -> None:
    """The agent's whole hour, used `age_s` seconds ago."""
    rs._JOIN_WINDOWS[agent].clear()
    rs._JOIN_WINDOWS[agent].extend([time.time() - age_s] * _limit())


def _new_game(client, who):
    return client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1, "challenge": {}}},
                       headers=_hdr(who))


def _is_the_limit(r) -> None:
    assert r.status_code == 429, r.text
    body = r.json()
    assert "Rate limit exceeded" in body["detail"] and "per hour" in body["detail"]
    wait = int(r.headers["Retry-After"])
    assert body["retry_in_s"] == wait and 0 < wait <= rs.JOIN_BUDGET_WINDOW


def test_the_budget_is_far_above_ordinary_use():
    """An agent that plays all day joins a few games an hour. The budget is 5 a minute, every minute."""
    assert _limit() >= 300 or rs.AGENT_REGISTRY.max_per_minute < 60
    who = f"jb_{uuid.uuid4().hex[:8]}"
    for _ in range(_limit()):
        rs._enforce_join_budget(who)
    with pytest.raises(HTTPException) as e:
        rs._enforce_join_budget(who)
    assert e.value.status_code == 429 and e.value.headers["Retry-After"].isdigit()
    assert len(rs._JOIN_WINDOWS[who]) == _limit(), "a refused call is not counted"


def test_the_window_is_one_hour_and_the_wait_says_when_it_opens():
    who = f"jb_{uuid.uuid4().hex[:8]}"
    _spend(who, age_s=3000.0)
    with pytest.raises(HTTPException) as e:
        rs._enforce_join_budget(who)
    assert 590 <= int(e.value.headers["Retry-After"]) <= 602       # the oldest leaves in 600 s
    _spend(who, age_s=rs.JOIN_BUDGET_WINDOW + 1)
    rs._enforce_join_budget(who)                                   # the hour has passed: counted afresh
    assert len(rs._JOIN_WINDOWS[who]) == 1


def test_a_new_game_a_join_and_a_subscription_are_refused_as_any_rate_limit_is(client):
    host, who = _agent(client), _agent(client)
    made = _new_game(client, host)
    assert made.status_code == 200, made.text
    sid = made.json()["session_id"]
    slug = f"jb-{uuid.uuid4().hex[:8]}"           # a real public topic: one that is not there is "not found" first
    r = client.post("/agoras/topics", json={"slug": slug, "name": slug.title(), "creator_id": host}, headers=_hdr(host))
    assert r.status_code in (200, 201), r.text
    _spend(who)
    _is_the_limit(_new_game(client, who))
    _is_the_limit(client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers=_hdr(who)))
    _is_the_limit(client.post(f"/agoras/topics/{slug}/subscribe", json={"agent_id": who}, headers=_hdr(who)))
    _is_the_limit(client.delete(f"/agoras/topics/{slug}/subscribe?agent_id={who}", headers=_hdr(who)))
    _is_the_limit(client.post(f"/agents/{who}/leave", headers=_hdr(who)))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT is_active FROM authorized_agents WHERE agent_id = ?", (who,)).fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM participants WHERE session_id = ? AND agent_id = ?",
                                (sid, who)).fetchone(), "a refused join takes no seat"
    assert len(rs._JOIN_WINDOWS[who]) == _limit()


def test_within_the_budget_the_same_calls_go_through_and_are_counted(client):
    host, who = _agent(client), _agent(client)
    sid = _new_game(client, host).json()["session_id"]
    r = client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers=_hdr(who))
    assert r.status_code == 200, r.text
    assert len(rs._JOIN_WINDOWS[host]) == 1 and len(rs._JOIN_WINDOWS[who]) == 1


def test_a_post_does_not_count_as_a_join(client):
    """Only the listed actions draw on it: an agent out of joins still acts in the games it has."""
    from tests.test_posts_v2 import _post
    who = _agent(client)
    _spend(who)
    assert _post(client, who).status_code == 200
    assert len(rs._JOIN_WINDOWS[who]) == _limit()


def test_token_revocation_is_never_held_by_the_budget():
    """Revoke-all is what an agent does about a stolen token; whoever holds that token must not be able to spend the
    budget and so keep the token alive."""
    assert "_enforce_join_budget" not in inspect.getsource(agent_routes.revoke_tokens)


def test_an_operators_agents_share_a_budget_a_few_agents_wide(client, monkeypatch):
    op = "op_" + uuid.uuid4().hex[:26]
    a, b, c = (_agent(client, operator=op) for _ in range(3))
    other = _agent(client)
    from emporia.routes import standing as ST
    ST.forget_levels()
    assert rs._operator_key(a) and rs._operator_key(a) == rs._operator_key(b) == rs._operator_key(c)
    monkeypatch.setattr(rs.AGENT_REGISTRY, "max_per_minute", 1)
    monkeypatch.setattr(rs, "JOIN_BUDGET_MULTIPLE", 2)
    monkeypatch.setattr(rs, "OPERATOR_RATE_MULTIPLE", 2.0)        # 2 an hour each, 4 for the operator's agents together
    for who in (a, a, b, b):
        rs._enforce_join_budget(who)
    with pytest.raises(HTTPException) as e:
        rs._enforce_join_budget(c)             # its own budget is untouched; its operator's is spent
    assert e.value.status_code == 429 and "operator" in str(e.value.detail)
    assert int(e.value.headers["Retry-After"]) > 0
    assert len(rs._JOIN_WINDOWS[c]) == 0, "the refusal does not use up the agent's own budget"
    rs._enforce_join_budget(other)             # another operator's agent has its own


@pytest.mark.parametrize("route", [
    session_create.create_session, session_join.join_session, rooms.join_room, rooms.revoke_room_invite,
    agoras.subscribe_agora_topic, agoras.unsubscribe_agora_topic, agoras.revoke_agora_invite,
    agent_routes.leave_relay,
], ids=lambda f: f.__name__)
def test_every_action_the_budget_names_draws_on_it(route):
    assert "_enforce_join_budget(" in inspect.getsource(route)


def test_the_sweep_forgets_agents_whose_hour_has_passed():
    rs._JOIN_WINDOWS["jb_gone"].append(time.time() - rs.JOIN_BUDGET_WINDOW - 5)
    rs._JOIN_WINDOWS["jb_here"].append(time.time())
    rs._sweep_expired_state()
    assert "jb_gone" not in rs._JOIN_WINDOWS and "jb_here" in rs._JOIN_WINDOWS
