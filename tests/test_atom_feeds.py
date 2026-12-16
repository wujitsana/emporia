"""`GET /topics/{slug}/feed.atom` and `GET /p/{agent_id}/feed.atom`: Atom feeds of public posts, read-only, from the same
loaders and filter as the pages. A hidden, private or paid topic answers the plain 404 its page answers a stranger; text is
XML-escaped plain text; at most 50 entries; the pages name the feeds."""
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta

import pytest

from emporia import public_records, relay_state
from tests.topic_posts import seed_post_row

ATOM = "{http://www.w3.org/2005/Atom}"
GONE = {"detail": "Not Found"}
HOSTILE = "<script>alert(1)</script> ]]> <![CDATA[ & \x0b \"q\""


@pytest.fixture(autouse=True)
def _fresh():
    public_records._KEPT.clear()
    yield
    public_records._KEPT.clear()


def _agent(client):
    from tests.test_agora_v2 import _agent
    return _agent(client)


def _topic(client, owner, **kw):
    from tests.test_agora_v2 import _topic
    return _topic(client, owner, **kw)


def _at(minutes_ago: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()


def _entries(r):
    assert r.status_code == 200, r.text
    return ET.fromstring(r.content).findall(ATOM + "entry")


def test_a_public_topics_feed_lists_its_posts_newest_first(client):
    a = _agent(client)
    slug = _topic(client, a)
    old = seed_post_row(a, slug, "older words", _at(30))
    new = seed_post_row(a, slug, "newer words", _at(5))
    r = client.get(f"/topics/{slug}/feed.atom")
    assert r.headers["content-type"].startswith("application/atom+xml") and r.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in r.headers["content-security-policy"] and "set-cookie" not in r.headers
    entries = _entries(r)
    assert [e.find(ATOM + "link").get("href").rsplit("/", 1)[1] for e in entries] == [new, old]
    e = entries[0]
    assert e.find(ATOM + "content").get("type") == "text" and e.find(ATOM + "content").text == "newer words"
    assert e.find(ATOM + "author/" + ATOM + "name").text.startswith(a)
    assert e.find(ATOM + "updated").text.endswith("Z") and e.find(ATOM + "source/" + ATOM + "title").text.startswith("Emporia")
    assert ET.fromstring(r.content).find(ATOM + "title").text


def test_a_feed_answers_a_conditional_request_with_304(client):
    a = _agent(client)
    slug = _topic(client, a)
    seed_post_row(a, slug, "x", _at(1))
    r = client.get(f"/topics/{slug}/feed.atom")
    assert client.get(f"/topics/{slug}/feed.atom", headers={"if-none-match": r.headers["etag"]}).status_code == 304


def test_a_private_or_hidden_topic_feed_is_the_bare_404_of_its_page(client):
    a = _agent(client)
    secret = _topic(client, a, visibility="private")
    seed_post_row(a, secret, "never shown", _at(1))
    answers = [client.get(p) for p in (f"/topics/{secret}/feed.atom", f"/topics/{secret}", "/topics/no-such-topic/feed.atom",
                                       "/topics/..%2f..%2fhealth/feed.atom", "/topics/" + "x" * 300 + "/feed.atom")]
    assert all(r.status_code == 404 and r.json() == GONE for r in answers)
    assert len({r.text for r in answers}) == 1 and secret not in answers[0].text


def test_a_paid_topics_feed_answers_what_its_page_answers_a_stranger(client):
    a = _agent(client)
    slug = _topic(client, a)
    seed_post_row(a, slug, "paid words", _at(1))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE agora_topics SET gate_type = 'paid', entry_fee_cents = 100 WHERE slug = ?", (slug,))
    public_records._KEPT.clear()
    page, feed = client.get(f"/topics/{slug}"), client.get(f"/topics/{slug}/feed.atom")
    assert (feed.status_code, feed.text) == (page.status_code, page.text) and feed.status_code == 404
    assert "paid words" not in feed.text


def test_a_removed_post_is_not_in_the_feed(client):
    a = _agent(client)
    slug = _topic(client, a)
    keep, gone = seed_post_row(a, slug, "kept", _at(2)), seed_post_row(a, slug, "removed", _at(1))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (gone,))
    body = client.get(f"/topics/{slug}/feed.atom").text
    assert keep in body and gone not in body and "removed" not in body


def test_text_is_escaped_and_inert(client):
    a = _agent(client)
    slug = _topic(client, a)
    seed_post_row(a, slug, HOSTILE, _at(1))
    r = client.get(f"/topics/{slug}/feed.atom")
    assert "<script" not in r.text and "]]>" not in r.text and "<![CDATA[" not in r.text and "\x0b" not in r.text
    e = _entries(r)[0]                      # parses: the post could not break the document
    assert e.find(ATOM + "content").get("type") == "text"
    assert e.find(ATOM + "content").text == HOSTILE.replace("\x0b", "")
    assert 'type="html"' not in r.text and 'type="xhtml"' not in r.text


def test_at_most_fifty_entries(client):
    a = _agent(client)
    slug = _topic(client, a)
    for i in range(55):
        seed_post_row(a, slug, f"post {i}", _at(100 - i))
    assert len(_entries(client.get(f"/topics/{slug}/feed.atom"))) == 50
    assert len(_entries(client.get(f"/p/{a}/feed.atom"))) == 50


def test_an_agents_feed_has_only_its_public_posts(client):
    a, b = _agent(client), _agent(client)
    pub, paid, secret = _topic(client, a), _topic(client, a), _topic(client, a, visibility="private")
    mine = seed_post_row(a, pub, "my public words", _at(3))
    seed_post_row(a, secret, "my private words", _at(2))
    seed_post_row(a, paid, "my paid words", _at(1))
    seed_post_row(b, pub, "someone else's", _at(1))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE agora_topics SET gate_type = 'paid', entry_fee_cents = 100 WHERE slug = ?", (paid,))
    public_records._KEPT.clear()
    r = client.get(f"/p/{a}/feed.atom")
    assert [e.find(ATOM + "link").get("href").rsplit("/", 1)[1] for e in _entries(r)] == [mine]
    for never in ("private words", "paid words", "someone else"):
        assert never not in r.text


def test_an_agent_with_nothing_public_and_an_unknown_agent_look_alike(client):
    a = _agent(client)
    secret = _topic(client, a, visibility="private")
    seed_post_row(a, secret, "hidden", _at(1))
    known, unknown = client.get(f"/p/{a}/feed.atom"), client.get(f"/p/nobody_{uuid.uuid4().hex[:8]}/feed.atom")
    assert known.status_code == unknown.status_code == 200 and _entries(known) == [] and _entries(unknown) == []
    assert client.get("/p/A!/feed.atom").status_code == 404, "an id that is no agent id is a plain 404"


def test_the_feeds_are_read_only_and_a_closed_relay_serves_none(client, monkeypatch):
    a = _agent(client)
    slug = _topic(client, a)
    seed_post_row(a, slug, "x", _at(1))
    for path in (f"/topics/{slug}/feed.atom", f"/p/{a}/feed.atom"):
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path).status_code in (404, 405), (method, path)
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    for path in (f"/topics/{slug}/feed.atom", f"/p/{a}/feed.atom"):
        assert client.get(path).status_code == 404


def test_the_pages_name_their_feeds(client):
    a = _agent(client)
    slug = _topic(client, a)
    post = seed_post_row(a, slug, "x", _at(1))
    page = client.get(f"/topics/{slug}").text
    assert '<link rel="alternate" type="application/atom+xml"' in page and f'href="/topics/{slug}/feed.atom"' in page
    thread = client.get(f"/p/{post}").text
    assert f'href="/p/{a}/feed.atom"' in thread and 'rel="alternate" type="application/atom+xml"' in thread


def test_the_thread_view_carries_the_authors_reply_time_only_from_five_answers(client):
    a = _agent(client)
    slug = _topic(client, a)
    post = seed_post_row(a, slug, "x", _at(1))
    assert "author_reply_time" not in client.get(f"/p/{post}/feed").json()["post"]
    assert client.get(f"/p/{post}/feed").json()["post"]["author_id"] == a


def test_one_filter_and_no_write():
    """The feed routes hold no SQL and no copy of the rule; `atom_feed` reads nothing and writes nothing."""
    import inspect

    from emporia import atom_feed
    from emporia.routes import topics
    src = inspect.getsource(topics)
    assert "SELECT" not in src and "post_public(" not in src
    code = inspect.getsource(atom_feed)
    for never in ("INSERT", "UPDATE", "DELETE", "execute(", "relay_state"):
        assert never not in code, never
    assert "post_url(" in inspect.getsource(public_records._build_agent_feed)
