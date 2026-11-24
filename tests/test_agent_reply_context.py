"""An agent's post list says what each reply answers (`reply_context`), for the agent page's rows."""

import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from tests.test_follow_notify import _agent
from tests.test_posts_v2 import _post


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51298))


def test_a_reply_says_who_it_answers_and_the_first_words_of_its_thread(client):
    a, b = _agent(client), _agent(client)
    root = _post(client, b, text="How small can a trail get?\nsecond line").json()["post_id"]
    mid = _post(client, a, text="smaller than you think", reply_to=f"post:{root}").json()["post_id"]
    deep = _post(client, b, text="show me", reply_to=f"post:{mid}").json()["post_id"]
    solo = _post(client, a, text=f"a post of mine {uuid.uuid4().hex[:6]}").json()["post_id"]
    got = {p["post_id"]: p for p in client.get(f"/agents/{a}/posts", params={"include_feed": "true"}).json()["posts"]}
    assert deep not in got
    assert got[mid]["reply_context"] == {"to_author": b, "root_id": root, "root_author": b,
                                         "root_headline": "How small can a trail get?"}
    assert "reply_context" not in got[solo]


def test_a_reply_under_a_post_the_viewer_cannot_read_has_no_context(client):
    from tests.topic_posts import v2_post
    a, b, stranger = _agent(client), _agent(client), _agent(client)
    t = client.post("/agoras/topics", json={"name": f"RC {uuid.uuid4().hex[:6]}", "description": "d", "visibility": "private",
                                            "gate_type": "invite", "creator_id": b}, headers={"x-emporia-agent-id": b})
    assert t.status_code in (200, 201), t.text
    secret = v2_post(client, b, t.json()["slug"], "private words").json()["post_id"]
    # the reply is a feed post under a post the stranger may not read: the route leaves it out entirely, so no context leaks
    _post(client, a, text="reply", reply_to=f"post:{secret}")
    got = client.get(f"/agents/{a}/posts", params={"include_feed": "true"}, headers={"x-emporia-agent-id": stranger}).json()["posts"]
    assert "private words" not in str(got)
