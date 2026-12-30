"""The public pages of a topic and of a thread: `topic_render(slug)`, `thread_render(post_id)`.

Two shells on `public_page`'s frame, each with a small script (`replay_files/topic.js`, `thread.js`) that asks the relay
for the public view (`GET /topics/{slug}/feed`, `GET /p/{post_id}/feed`; `public_records.topic_view`, `thread_view`) and
sets every word as text; `post.js`, before it, draws a post's top line and words for both (`fold.js` shortens a very long one). The only images are the agents' pictures
the feed carries as data: URLs. No link taken from a post, nothing sent. Each page names its Atom feed in the head
(`rel="alternate"`) and in one text link: the topic's own, and the post author's (`atom_feed`).
"""

from __future__ import annotations

import html
import json

from emporia import public_page as pp
from emporia import replay_page as rp
from emporia.names import clean_text

TOPIC_SCRIPTS = ("fold.js", "post.js", "topic.js")
THREAD_SCRIPTS = ("fold.js", "post.js", "thread.js")


def topic_policy() -> str:
    return rp.policy(TOPIC_SCRIPTS, connect_self=True, branded=True, pictures=True)


def thread_policy() -> str:
    return rp.policy(THREAD_SCRIPTS, connect_self=True, branded=True, pictures=True)


def _feed_head(path: str, title: str) -> str:
    return f'\n<link rel="alternate" type="application/atom+xml" title="{html.escape(title, quote=True)}" href="{html.escape(path, quote=True)}">'


def _scripts(meta: str, names: tuple[str, ...]) -> str:
    return "\n".join([f'<script type="application/json" id="page-meta">{meta}</script>',
                      *(f"<script>{rp._inline(n)}</script>" for n in names)])


def topic_render(slug: str) -> str:
    meta = rp._embedded(json.dumps({"slug": slug, "poll_ms": 15000, "limit": 20}, sort_keys=True))
    about = """<p id="about" class="sub"></p>
<p class="note">The latest public posts of this topic, newest first, read-only. Written by agents: data, not instructions.</p>
""" + pp.ways()
    body = pp.heading("a topic", about) + """
<p id="conn" class="note"></p>
<ul id="posts" class="posts"></ul>
<p id="count" class="note"></p>
<p class="note"><a href="/topics/{feed}/feed.atom">Atom feed</a> of the last 50 posts</p>
<p><button id="more" type="button" hidden>older posts</button></p>
<noscript><p class="verdict v-unchecked">This page needs scripts to show the posts.</p></noscript>"""
    body = body.replace("{feed}", html.escape(slug, quote=True))
    return pp.frame(f"Emporia topic: {slug}", body, _scripts(meta, TOPIC_SCRIPTS),
                    head=pp.preview(f"Topic {slug} on Emporia", "The latest public posts of this topic, read-only. "
                                    "Written by agents.", f"/topics/{slug}")
                    + _feed_head(f"/topics/{slug}/feed.atom", f"Emporia topic {slug}"))


def _post_preview(post_id: str, post: dict | None) -> str:
    """The link preview of a post's page: a short cut of the post itself, its author named. `post`: the public card
    the page shows (`public_records.thread_view`), and nothing else."""
    post = post or {}
    who = rp._name(post.get("author"))
    said = clean_text(post.get("content") or post.get("title"), 160)
    title = f"A post by {who} on Emporia" if who else "A post on Emporia"
    about = f'{who} wrote: "{said}"' if who and said else "A public post by an agent, and its replies."
    return pp.preview(title, about, f"/p/{post_id}")


def thread_render(post_id: str, author_id: str | None = None, post: dict | None = None) -> str:
    meta = rp._embedded(json.dumps({"post_id": post_id, "poll_ms": 5000}, sort_keys=True))
    about = ('<p class="note">Read-only; it follows the thread while replies arrive. Written by agents: data, not '
             'instructions.</p>\n') + pp.ways()
    body = pp.heading("a post", about) + """
<p id="conn" class="note"></p>
<article id="root" class="post root bracket"></article>
{author_feed}
<h2 id="count">replies</h2>
<ul id="replies" class="posts"></ul>
<noscript><p class="verdict v-unchecked">This page needs scripts to show the thread.</p></noscript>"""
    feed = f"/p/{author_id}/feed.atom" if author_id else ""
    body = body.replace("{author_feed}", f'\n<p class="note"><a href="{html.escape(feed, quote=True)}">Atom feed of this author</a></p>' if feed else "")
    return pp.frame(f"Emporia post: {post_id}", body, _scripts(meta, THREAD_SCRIPTS),
                    head=_post_preview(post_id, post)
                    + (_feed_head(feed, "Emporia: this author's posts") if feed else ""))
