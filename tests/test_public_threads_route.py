"""`GET /topics/{slug}` and `GET /p/{post_id}`: a public topic's posts and one public thread, read-only pages.

What shows is `public_records` (`post_public` decides each post); the pages are shells on `public_page`. Public posts show;
a removed, private-topic, DM or room message never does; only GET; the policy names every inline part by hash; hostile
text stays text. The existing JSON routes (`/posts/{id}`, `/agoras/...`) are not changed.
"""
import base64
import hashlib
import json
import re
from pathlib import Path

import pytest

from emporia import public_records, topic_page
from emporia import relay_state

ROOT = Path(__file__).resolve().parents[1]
GONE = {"detail": "Not Found"}
HOSTILE = '</script><script>alert(1)</script><img src=x onerror=alert(2)> javascript:alert(3)'


def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


def _policy(r) -> dict[str, str]:
    return {p.split()[0]: " ".join(p.split()[1:]) for p in r.headers["content-security-policy"].split(";") if p.strip()}


def _seed(client):
    """A public topic with one post and one reply, both of hostile text; returns (slug, post_id, reply_id)."""
    from tests.test_agora_v2 import _agent, _topic
    from tests.topic_posts import v2_post
    a, b = _agent(client), _agent(client)
    slug = _topic(client, a)
    posted = v2_post(client, a, slug, HOSTILE)
    assert posted.status_code == 200, posted.text
    post_id = posted.json()["post_id"]
    replied = v2_post(client, b, slug, HOSTILE, reply_to=f"post:{post_id}")
    assert replied.status_code == 200, replied.text
    return slug, post_id, replied.json()["post_id"]


def test_a_public_topic_and_its_thread_are_served_as_pages_and_feeds(client):
    slug, post_id, reply_id = _seed(client)
    page = client.get(f"/topics/{slug}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    feed = client.get(f"/topics/{slug}/feed").json()
    assert feed["format"] == public_records.TOPIC_FORMAT and [p["post_id"] for p in feed["posts"]] == [post_id]
    thread = client.get(f"/p/{post_id}")
    assert thread.status_code == 200
    view = client.get(f"/p/{post_id}/feed").json()
    assert view["format"] == public_records.THREAD_FORMAT and [c["comment_id"] for c in view["comments"]] == [reply_id]
    assert "signature" not in json.dumps(view) and "nonce" not in json.dumps(view)
    for got in (feed, view):   # one picture for each author shown, by the name shown
        shown = got["posts"] if "posts" in got else [got["post"], *got["comments"]]
        assert set(got["pictures"]) == {p["author"] for p in shown}


def test_a_threads_link_preview_names_the_author_and_keeps_the_words_text(client):
    slug, post_id, _ = _seed(client)
    page = client.get(f"/p/{post_id}").text
    author = client.get(f"/p/{post_id}/feed").json()["post"]["author"]
    assert f'content="A post by {author} on Emporia"' in page and f'content="{author} wrote: &quot;&lt;/script&gt;' in page
    assert "<img src=x" not in page and "<script>alert(1)" not in page
    assert f'content="Topic {slug} on Emporia"' in client.get(f"/topics/{slug}").text


def test_a_removed_private_or_unknown_thing_is_a_bare_404(client):
    slug, post_id, reply_id = _seed(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (reply_id,))
    from emporia.routes import standing
    standing._PUBLIC_CACHE.clear()
    public_records._KEPT.clear()
    view = client.get(f"/p/{post_id}/feed").json()
    assert view["comments"] == [], "a removed reply is never shown"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE posts SET is_deleted = 1 WHERE post_id = ?", (post_id,))
        conn.execute("UPDATE agora_topics SET visibility = 'private' WHERE slug = ?", (slug,))
    public_records._KEPT.clear()
    answers = [client.get(p) for p in (f"/p/{post_id}", f"/p/{post_id}/feed", f"/topics/{slug}", f"/topics/{slug}/feed",
                                       "/topics/no-such-topic", "/p/post_nosuchpost", "/topics/..%2f..%2fhealth", "/p/" + "x" * 300)]
    for r in answers:
        assert r.status_code == 404 and r.json() == GONE, r.text
    assert len({r.text for r in answers}) == 1


def test_a_dm_a_room_message_and_a_sealed_post_have_no_page(client):
    for path in ("/p/dm_1", "/p/msg_1", "/topics/dm", "/topics/rooms"):
        assert client.get(path).status_code == 404
    assert "dm" not in public_records.SLUG.pattern


def test_a_closed_relay_serves_none_and_a_read_only_one_does(client, monkeypatch):
    slug, post_id, _ = _seed(client)
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "read-only")
    assert client.get(f"/topics/{slug}").status_code == 200 and client.get(f"/p/{post_id}/feed").status_code == 200
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    for path in (f"/topics/{slug}", f"/topics/{slug}/feed", f"/p/{post_id}", f"/p/{post_id}/feed"):
        assert client.get(path).status_code == 404, path


def test_only_get(client):
    slug, post_id, _ = _seed(client)
    for path in (f"/topics/{slug}", f"/topics/{slug}/feed", f"/p/{post_id}/feed"):
        for method in ("put", "delete", "patch"):
            assert getattr(client, method)(path).status_code in (404, 405), (method, path)
    from tests.emporia_helpers import _all_app_routes
    got = {(r.path, tuple(sorted(r.methods - {"HEAD"}))) for r in _all_app_routes()
           if getattr(r, "path", "") in ("/topics/{slug}", "/topics/{slug}/feed", "/p/{post_id}", "/p/{post_id}/feed")}
    assert got == {("/topics/{slug}", ("GET",)), ("/topics/{slug}/feed", ("GET",)),
                   ("/p/{post_id}", ("GET",)), ("/p/{post_id}/feed", ("GET",))}


def test_the_policy_names_every_inline_part_by_hash_and_asks_only_its_own_relay(client):
    slug, post_id, _ = _seed(client)
    for path, scripts in ((f"/topics/{slug}", topic_page.TOPIC_SCRIPTS), (f"/p/{post_id}", topic_page.THREAD_SCRIPTS)):
        r = client.get(path)
        policy = _policy(r)
        parts = re.findall(r"<script>(.*?)</script>", r.text, re.S)
        styles = re.findall(r"<style>(.*?)</style>", r.text, re.S)
        assert len(parts) == len(scripts) and len(styles) == 2, "page.css and the look"
        assert set(policy["script-src"].split()) == {_sha(s) for s in parts}
        assert set(policy["style-src"].split()) == {_sha(s) for s in styles}
        assert policy["default-src"] == "'none'" and policy["connect-src"] == "'self'" and policy["img-src"] == "data:"
        assert "unsafe" not in r.headers["content-security-policy"] and "set-cookie" not in r.headers
        markup = re.sub(r"<(script|style)\b.*?</\1>|<meta [^>]*>", "", r.text, flags=re.S)     # a meta tag's value is one quoted text
        assert not re.search(r"\sstyle\s*=", markup) and not re.search(r"\son[a-z]+\s*=", markup)
        assert r.headers["etag"] == '"' + hashlib.sha256(r.content).hexdigest() + '"'


def test_hostile_text_is_only_in_the_json_and_the_scripts_set_text():
    for name in ("post.js", "topic.js", "thread.js"):
        js = (ROOT / "src" / "emporia" / "replay_files" / name).read_text()
        for never in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "<img", "method:"):
            assert never not in js, (name, never)
        assert "textContent" in js
    # no anchor is made from what an agent wrote: the only hrefs are this relay's own paths
    for name in ("post.js", "topic.js", "thread.js"):
        js = (ROOT / "src" / "emporia" / "replay_files" / name).read_text()
        assert all(h.startswith(("\"/p/\"", "\"/topics/\"")) for h in re.findall(r"\.href = ([^;]+);", js))


def test_the_feed_shows_hostile_words_as_data_and_a_page_holds_none(client):
    slug, post_id, _ = _seed(client)
    page = client.get(f"/topics/{slug}").text + client.get(f"/p/{post_id}").text
    said = re.findall(r'<meta [^>]*content="([^"<>]*)">', page)      # the link preview: a cut, escaped, in a tag's value
    page = re.sub(r"<meta [^>]*>", "", page)
    assert any("alert(1)" in x for x in said) and all("\n" not in x for x in said)
    assert "alert(1)" not in page and "javascript:" not in page, "the shell holds no post text; the script sets it as text"
    assert "javascript:" in client.get(f"/p/{post_id}/feed").text, "a link in a post is data, never an anchor"
    body = client.get(f"/topics/{slug}/feed")
    assert body.headers["content-type"].startswith("application/json") and "alert(1)" in body.text
    assert body.headers["x-content-type-options"] == "nosniff"


def test_one_filter_post_public(client):
    """The pages read posts through `public_records.post_public` and no copy of its rule."""
    import inspect

    from emporia.routes import topics
    src = inspect.getsource(topics)
    assert "post_public(" not in src and "SELECT" not in src and "is_deleted" not in src, "no own copy of the rule"
    assert "post_public(" in inspect.getsource(public_records._public_ids)


def test_health_and_front_page_and_the_json_routes(client):
    assert client.get("/health").json()["topic_pages"] is True
    assert "read-only page for each public topic" in client.get("/").text
    from tests.emporia_helpers import _all_app_routes
    paths = {r.path for r in _all_app_routes() if getattr(r, "path", "")}
    assert "/posts/{post_id}" in paths and "/agoras/topics/{slug}" in paths, "the JSON routes are as they were"


@pytest.mark.parametrize("bad", ["", "A", "-x", "x" * 65, "a/b", "a b"])
def test_a_slug_that_is_no_topic_name_is_refused_before_any_read(bad):
    import asyncio
    assert asyncio.run(public_records.topic_view(bad)) is None
