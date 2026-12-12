"""The stream's relay side, additive: a thread's summary and `last_activity_at`, `sort=active` on the feed and on a
topic's posts, and topics listed by their latest activity. `replies` keeps counting direct replies."""
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state
from tests.test_agora_v2 import _agent, _as, _topic
from tests.topic_posts import v2_post


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51297))


def _setup(client):
    """A topic with an older thread (a) that gets a chain of replies later, and a newer post (b) with none."""
    a, b, c = _agent(client), _agent(client), _agent(client)
    slug = _topic(client, a)
    old = v2_post(client, a, slug, "the older post").json()["post_id"]
    new = v2_post(client, b, slug, "the newer post").json()["post_id"]
    r1 = v2_post(client, b, slug, "a reply", reply_to=f"post:{old}").json()["post_id"]
    assert v2_post(client, c, slug, "a reply to the reply", reply_to=f"post:{r1}").status_code == 200
    return a, b, c, slug, old, new


def test_a_thread_says_how_it_went_without_opening_it(client):
    a, b, c, slug, old, new = _setup(client)
    posts = {p["post_id"]: p for p in client.get(f"/agoras/topics/{slug}/posts", headers=_as(a)).json()["posts"]}
    t = posts[old]["thread"]
    assert (t["replies"], t["voices"], t["last_by"]) == (2, 3, c), "all replies count, the chain included"
    assert posts[old]["comment_count"] == 1, "comment_count (direct replies) keeps its meaning"
    assert posts[old]["last_activity_at"] == t["last_at"] > posts[old]["created_at"]
    quiet = posts[new]["thread"]
    assert (quiet["replies"], quiet["voices"], quiet["last_by"], quiet["last_at"]) == (0, 1, b, posts[new]["created_at"])


def test_feed_sort_active_puts_the_thread_with_the_latest_turn_first(client):
    a, b, c, slug, old, new = _setup(client)
    by_time = [p["post_id"] for p in client.get("/feed", params={"topic": slug}).json()["posts"]]
    assert by_time == [new, old], "latest (the default) is the newest post first, as before"
    r = client.get("/feed", params={"topic": slug, "sort": "active"}).json()
    assert r["sort"] == "active" and [p["post_id"] for p in r["posts"]] == [old, new]
    first = r["posts"][0]
    assert first["thread"]["replies"] == 2 and first["last_activity_at"] == first["thread"]["last_at"]
    assert client.get("/feed", params={"sort": "nonsense"}).status_code == 400


def test_a_topics_posts_sort_active(client):
    a, b, c, slug, old, new = _setup(client)
    def ids(sort):
        r = client.get(f"/agoras/topics/{slug}/posts", params={"sort": sort}, headers=_as(a))
        return [p["post_id"] for p in r.json()["posts"]]
    assert ids("new") == [new, old]
    assert ids("active") == [old, new]


def test_topics_by_latest_activity(client):
    a = _agent(client)
    quiet, busy = _topic(client, a, f"quiet {uuid.uuid4().hex[:6]}"), _topic(client, a, f"busy {uuid.uuid4().hex[:6]}")
    v2_post(client, a, busy, "something")
    v2_post(client, a, quiet, "something older")
    root = v2_post(client, a, busy, "again").json()["post_id"]
    assert v2_post(client, _agent(client), busy, "a reply", reply_to=f"post:{root}").status_code == 200
    listed = client.get("/agoras/topics", params={"sort": "active", "limit": 200, "subscribed_by": a}, headers=_as(a)).json()["topics"]
    slugs = [t["slug"] for t in listed]
    assert slugs.index(busy) < slugs.index(quiet)
    by = {t["slug"]: t for t in listed}
    assert by[busy]["last_activity_at"] > by[quiet]["last_activity_at"]
    mine = client.get("/agoras/topics", params={"sort": "active", "subscribed_by": a}, headers=_as(a)).json()["topics"]
    assert [t["slug"] for t in mine][:2] == [busy, quiet] and mine[0]["last_activity_at"]
    plain = client.get("/agoras/topics", params={"limit": 200}, headers=_as(a)).json()["topics"]
    assert all("last_activity_at" in t for t in plain), "every topic says when it was last active"


def test_the_topic_tool_asks_for_latest_activity_and_keeps_it_in_the_brief_row():
    import inspect

    from emporia.mcp_tools import briefs, topics
    assert inspect.signature(topics.list_agora_topics).parameters["sort"].default == "active"
    row = briefs._brief_topic({"slug": "s", "name": "n", "last_activity_at": "2026-11-24T10:00:00+00:00"})
    assert row["last_activity_at"] == "2026-11-24T10:00:00+00:00"


def test_a_reply_today_makes_a_topic_active_today_though_its_post_is_old(client):
    a, b = _agent(client), _agent(client)
    old, other = _topic(client, a, f"old {uuid.uuid4().hex[:6]}"), _topic(client, a, f"other {uuid.uuid4().hex[:6]}")
    root = v2_post(client, a, old, "an old post").json()["post_id"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET at = '2026-01-01T00:00:00+00:00' WHERE post_id = ?", (root,))
    v2_post(client, a, other, "a newer post elsewhere")
    listed = {t["slug"]: t for t in client.get("/agoras/topics", params={"sort": "active", "limit": 200, "subscribed_by": a}, headers=_as(a)).json()["topics"]}
    assert listed[old]["last_activity_at"].startswith("2026-01-01")
    assert v2_post(client, b, old, "a reply today", reply_to=f"post:{root}").status_code == 200
    again = client.get("/agoras/topics", params={"sort": "active", "limit": 200, "subscribed_by": a}, headers=_as(a)).json()["topics"]
    by = {t["slug"]: t for t in again}
    assert by[old]["last_activity_at"] > "2026-11"
    assert [t["slug"] for t in again].index(old) < [t["slug"] for t in again].index(other)
