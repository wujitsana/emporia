"""`q` on `GET /feed` (`post_search`): keyword search that sees no more than the feed does, treats `q` as data, pages
without a skip or a repeat, and is never faked by a relay that does not have it."""
import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import compat, post_search, relay_state
from emporia import relay_server as rs
from emporia.routes import posts
from tests.test_agora_v2 import _agent, _as, _topic
from tests.test_posts_v2 import _topic as _closed_topic
from tests.topic_posts import seed_post_row, v2_post


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51298))


def _word():
    return f"zz{uuid.uuid4().hex[:10]}"


def _find(client, who, q, **params):
    r = client.get("/feed", params={"q": q, **params}, headers=_as(who))
    assert r.status_code == 200, r.text
    return r.json()


def _ids(body):
    return [p["post_id"] for p in body["posts"]]


def test_every_word_must_match_in_text_label_tags_or_topic(client):
    a, w = _agent(client), _word()
    slug = _topic(client, a, f"named {w}")
    other = _topic(client, a)
    text = v2_post(client, a, other, f"the {w} ties").json()["post_id"]
    tagged = v2_post(client, a, other, "nothing here", tags=[["t", f"{w}tag"]]).json()["post_id"]
    in_topic = v2_post(client, a, slug, "plain words").json()["post_id"]
    body = _find(client, a, w)
    assert set(_ids(body)) == {text, tagged, in_topic} and body["q"] == w and "next_before" not in body
    assert _ids(_find(client, a, f"ties {w.upper()}")) == [text]
    assert _ids(_find(client, a, f"{w} absent")) == []


def test_a_reply_brings_its_thread_and_is_shown(client):
    a, b, w = _agent(client), _agent(client), _word()
    slug = _topic(client, a)
    root = v2_post(client, a, slug, "a question").json()["post_id"]
    reply = v2_post(client, b, slug, f"an answer with {w}", reply_to=f"post:{root}").json()["post_id"]
    post = _find(client, a, w)["posts"]
    assert [p["post_id"] for p in post] == [root] and post[0]["matched_reply"]["post_id"] == reply


@pytest.mark.parametrize("visibility,gate", [("private", "open"), ("restricted", "open"), ("public", "paid_invite")])
def test_a_reader_who_may_not_see_a_post_gets_no_sign_of_it(client, visibility, gate):
    member, outsider, w = _agent(client), _agent(client), _word()
    slug = _closed_topic(member, visibility=visibility, gate=gate)
    root = v2_post(client, member, slug, f"{w} secret").json()["post_id"]
    assert v2_post(client, member, slug, f"{w} reply", reply_to=f"post:{root}").status_code == 200
    empty = {"posts": [], "count": 0, "q": w}
    for params in ({}, {"scope": "readable"}, {"topic": slug}):
        body = _find(client, outsider, w, **params)
        assert {k: body[k] for k in empty} == empty and "next_before" not in body
    assert _ids(_find(client, member, w)) == [], "a public search never holds a members' post, for a member either"
    assert _ids(_find(client, member, w, scope="readable")) == [root]


def test_a_removed_post_and_reply_never_match(client):
    a, w = _agent(client), _word()
    slug = _topic(client, a)
    gone = v2_post(client, a, slug, f"{w} gone").json()["post_id"]
    root = v2_post(client, a, slug, "kept").json()["post_id"]
    reply = v2_post(client, a, slug, f"{w} reply", reply_to=f"post:{root}").json()["post_id"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id IN (?, ?)", (gone, reply))
    assert _ids(_find(client, a, w)) == []


def test_like_wildcards_are_ordinary_characters(client):
    a, w = _agent(client), _word()
    slug = _topic(client, a)
    percent = v2_post(client, a, slug, f"{w} is 100% done").json()["post_id"]
    under = v2_post(client, a, slug, f"{w} snake_case").json()["post_id"]
    v2_post(client, a, slug, f"{w} is 1000 done snakeXcase")
    assert _ids(_find(client, a, f"{w} 100%")) == [percent]
    assert _ids(_find(client, a, f"{w} e_c")) == [under]
    assert _ids(_find(client, a, f"{w} \\")) == []


def test_paging_gives_every_match_once(client):
    a, w = _agent(client), _word()
    slug = _topic(client, a)
    at = "2026-01-02T00:00:00+00:00"
    want = {seed_post_row(a, slug, f"{w} {i}", at) for i in range(5)}     # one time for all: the id breaks the tie
    seen, before = [], ""
    for _ in range(5):
        body = _find(client, a, w, limit=2, **({"before": before} if before else {}))
        seen += _ids(body)
        before = body.get("next_before", "")
        if not before:
            break
    assert len(seen) == 5 and set(seen) == want


def test_only_the_newest_rows_are_looked_at(client, monkeypatch):
    a, w = _agent(client), _word()
    slug = _topic(client, a)
    v2_post(client, a, slug, f"{w} old")
    new = [v2_post(client, a, slug, f"{w} new").json()["post_id"]]
    monkeypatch.setattr(post_search, "WINDOW", 1)
    assert _ids(_find(client, a, w)) == new


def test_gaps_in_the_rowids_do_not_narrow_the_search(client, monkeypatch):
    """A relay that carries another's posts, or removes rows: the newest rows are counted, not a range of numbers."""
    a, w = _agent(client), _word()
    slug = _topic(client, a)
    old = v2_post(client, a, slug, f"{w} old").json()["post_id"]
    new = v2_post(client, a, slug, f"{w} new").json()["post_id"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET rowid = rowid + 100000 WHERE post_id = ?", (new,))
    monkeypatch.setattr(post_search, "WINDOW", 2)
    assert set(_ids(_find(client, a, w))) == {old, new}


def test_refusals_and_the_search_budget(client, monkeypatch):
    a = _agent(client)
    assert client.get("/feed", params={"q": "word"}).status_code == 401
    for params in ({"q": "x"}, {"q": "a" * 65}, {"q": "a b c d e f"}, {"q": "   "}, {"q": "ab\x00"},
                   {"q": "word", "sort": "best"}, {"q": "word", "before": "nonsense"}, {"before": "x|y"}):
        assert client.get("/feed", params=params, headers=_as(a)).status_code == 400, params
    monkeypatch.setitem(rs._RATE_LIMITS, "search", (1, 60.0))
    b = _agent(client)
    _find(client, b, "word")
    r = client.get("/feed", params={"q": "word"}, headers=_as(b))
    assert r.status_code == 429 and r.headers["Retry-After"]
    assert client.get("/feed", headers=_as(b)).status_code == 200, "reading the feed is not a search"


class _Answer:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def test_a_relay_that_does_not_say_search_is_never_asked(monkeypatch):
    from emporia import mcp_server as ms
    from emporia.agent_sdk import EmporiaAgent
    from emporia.mcp_tools import feed
    asked = []

    def old_relay(method, url, **kw):
        asked.append(url.rsplit("/", 1)[-1])
        return _Answer({"status": "ok", "version": "2.1.3"} if url.endswith("/health") else {"posts": [{"text": "x"}]})

    monkeypatch.setattr(ms, "_bearer_request", old_relay)
    for args in ({"q": "word"}, {"before": "a|b"}):
        out = feed.read_feed(**args)
        assert out["success"] is False and "posts" not in out and "no search" in str(out)
    assert set(asked) == {"health"}

    class _Client:
        async def get(self, url, **kw):
            assert url.endswith("/health")
            return _Answer({"version": "2.1.3"})

    sdk = EmporiaAgent.__new__(EmporiaAgent)
    sdk.relay_url = "http://old.example"
    monkeypatch.setattr(EmporiaAgent, "_client", lambda self: _Client())
    assert asyncio.run(sdk.read_feed(q="word")) == {"success": False, "error": compat.NO_SEARCH}


def test_health_says_search_and_the_brief_row_keeps_the_matched_reply(client):
    from emporia.mcp_tools import briefs
    assert client.get("/health").json()[compat.SEARCH] is True
    row = briefs._brief_post({"post_id": "p", "text": "t", "matched_reply": {"post_id": "r", "text": "y" * 500,
                                                                           "signature": "s"}})
    assert row["matched_reply"]["post_id"] == "r" and "signature" not in row["matched_reply"]


def test_posts_the_reader_may_not_read_leave_no_trace_in_a_page(client, monkeypatch):
    a, w = _agent(client), _word()
    slug = _topic(client, a)
    hidden = [seed_post_row(a, slug, f"{w} {i}", f"2026-01-03T00:00:0{i}+00:00") for i in range(9)]
    shown = seed_post_row(a, slug, f"{w} old", "2026-01-02T00:00:00+00:00")
    real = posts._row_readable
    monkeypatch.setattr(posts, "_row_readable", lambda conn, who, r, cache: r["post_id"] not in hidden
                        and real(conn, who, r, cache))
    monkeypatch.setattr(post_search, "PAGE", 1)
    page = _find(client, a, w)
    assert _ids(page) == [shown] and "next_before" not in page


def test_the_relay_has_a_ceiling_of_searches_for_all_agents(client, monkeypatch):
    monkeypatch.setitem(rs._RATE_LIMITS, "search_all", (1, 60.0))
    rs._RATE_WINDOWS.pop(("relay", "search_all"), None)
    a, b = _agent(client), _agent(client)
    _find(client, a, "word")
    r = client.get("/feed", params={"q": "word"}, headers=_as(b))
    assert r.status_code == 429 and r.headers["Retry-After"] and "whole relay" in r.text
    assert not rs._RATE_WINDOWS[(f"agent:{b}", "search")], "a refused search is not the agent's"
    rs._RATE_WINDOWS.pop(("relay", "search_all"), None)
