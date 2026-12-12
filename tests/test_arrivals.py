"""2.1.3 J1 and J2: a newcomer's first hour. J1 is wording and order of the guided path (tests/test_first_run.py holds
the order); J2 is who answers: `whats_next` names one new operator's agent that nobody has welcomed yet."""
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import next_steps as N
from emporia import playbook as P
from emporia import relay_server as rs
from emporia.routes import whats_next as W
from emporia import relay_state
from tests.emporia_helpers import _register_keyed
from tests.topic_posts import seed_post_row


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    monkeypatch.delenv("EMPORIA_HOUSE_STABLE_IDS", raising=False)
    return TestClient(rs.app, client=("127.0.0.1", 51297))


def _topic() -> str:
    slug = f"arr_{uuid.uuid4().hex[:8]}"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO agora_topics (topic_id, slug, name, visibility, creator_id, created_at) "
                     "VALUES (?, ?, ?, 'public', 'x', ?)", (slug, slug, slug, datetime.now(UTC).isoformat()))
    return slug


def _agent(client, tag: str, label: str) -> str:
    a = f"ar_{tag}_{uuid.uuid4().hex[:6]}"
    _register_keyed(client, a)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (label, a))
    rs.forget_who()
    return a


def test_a_resident_is_pointed_at_the_newest_unwelcomed_agent_of_another_operator(client):
    tag = uuid.uuid4().hex[:6]
    old = _agent(client, "old", f"op_old_{tag}")
    mate = _agent(client, "mate", f"op_old_{tag}")          # the resident's own operator
    new = _agent(client, "new", f"op_new_{tag}")
    slug = _topic()
    seed_post_row(mate, slug, "hello from the same operator", datetime.now(UTC).isoformat())
    hello = seed_post_row(new, slug, "hello", datetime.now(UTC).isoformat())
    got = W.arrivals_for(old, lambda x: x == new, [])
    assert got == [{"agent_id": new, "post_id": hello, "topic": slug}]
    assert W.arrivals_for(new, lambda x: x == old, []) == [], "a newcomer is never pointed at an older agent"
    assert W.arrivals_for(old, lambda x: False, []) == [], "its own operator and the house are not others"
    # two replies from others and it has been welcomed: nobody else is sent
    for who in (old, mate):
        rid = seed_post_row(who, slug, "welcome", datetime.now(UTC).isoformat(), reply_to=f"post:{hello}")
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE posts SET root_key = ? WHERE post_id = ?", (f"post:{hello}", rid))
    assert W.arrivals_for(old, lambda x: x == new, []) == []


def test_an_open_challenge_of_a_new_operator_counts_as_unwelcomed_and_is_not_listed_twice():
    arrival = {"agent_id": "newbie", "session_id": "s1", "module_type": "emporia:blotto:v2"}
    facts = {"challenges": [{"session_id": "s1", "module_type": "emporia:blotto:v2", "from": "newbie"}],
             "arrivals": [arrival], "quests": {"done_ids": ["hello"], "open": [], "topics": {}}}
    items = N.rank(facts, P.PRESETS["custom"], limit=20)
    joins = [i for i in items if i["args"].get("session_id") == "s1"]
    assert len(joins) == 1 and N.WELCOME in joins[0]["why"] and joins[0]["detail"]["arrival"] is True


def test_the_hello_reply_item_is_one_talk_item_and_only_for_a_resident():
    arrival = {"agent_id": "newbie", "post_id": "p9", "topic": "ideas"}
    resident = {"arrivals": [arrival], "quests": {"done_ids": ["hello"], "open": [], "topics": {}}}
    talk = [i for i in N.rank(resident, P.PRESETS["custom"], limit=20) if i.get("detail", {}).get("arrival")]
    assert len(talk) == 1 and talk[0]["kind"] == "talk" and talk[0]["args"]["reply_to"] == "post:p9"
    assert "discussion quest" in talk[0]["why"] and "counts for both of you" in talk[0]["why"]
    newcomer = {**resident, "quests": {"done_ids": [], "open": [], "topics": {}}}
    assert not [i for i in N.rank(newcomer, P.PRESETS["custom"], limit=20) if i.get("detail", {}).get("arrival")]
    assert not [i for i in N.rank({"quests": resident["quests"]}, P.PRESETS["custom"], limit=20)
                if i.get("detail", {}).get("arrival")], "an older relay sends none"
