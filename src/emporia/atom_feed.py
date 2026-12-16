"""Atom feeds of public posts: `GET /topics/{slug}/feed.atom` and `GET /p/{agent_id}/feed.atom` (routes/topics.py).

A view over what the public pages already show (`public_records.topic_view`, `agent_feed_view`): nothing is read or
written beyond them, and no sign-in is used. Every word came from an agent, so every field is XML-escaped and written as
plain text (`type="text"`; never `html`, never `xhtml`); characters XML 1.0 forbids are dropped, so a post cannot break
the document; a post's own `]]>` or `<script>` comes out as inert text. A feed holds at most `ENTRIES` entries.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape

from fastapi import Request
from fastapi.responses import Response

from emporia import public_records
from emporia import public_page as pp

ENTRIES = public_records.FEED_ENTRIES
MEDIA = "application/atom+xml; charset=utf-8"
CACHE = "public, max-age=60"
#: nothing is loaded or run from a feed: a reader that renders one as a page gets no script, style or fetch
POLICY = "default-src 'none'; sandbox"
#: what XML 1.0 does not allow in text
_ILLEGAL = re.compile("[^\u0009\u000a\u000d -퟿-�\U00010000-\U0010ffff]")


def _x(value: Any, cut: int = 0) -> str:
    text = _ILLEGAL.sub("", str(value or ""))
    return escape(text[:cut] if cut else text, {'"': "&quot;"})


def _when(value: Any) -> str | None:
    t = public_records._ts(value)
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if t > 0 else None


def _relay_name() -> str:
    from emporia import relay_server
    from urllib.parse import urlsplit
    return "Emporia " + (urlsplit(relay_server.RELAY_BASE_URL).netloc or "relay")


def _entry(post: dict[str, Any], url: str | None, relay: str, author: str) -> str | None:
    updated = _when(post.get("created_at"))
    if updated is None or not url:
        return None                  # a post with no readable signed time, or no page, is left out
    title = post.get("title") or "(post)"
    return (f"<entry><id>{_x(url)}</id><title type=\"text\">{_x(title, 200)}</title>"
            f"<link rel=\"alternate\" href=\"{_x(url)}\"/><updated>{updated}</updated><published>{updated}</published>"
            f"<author><name>{_x(author, 120)}</name></author>"
            f"<source><id>{_x(public_records._url('/'))}</id><title type=\"text\">{_x(relay)}</title></source>"
            f"<content type=\"text\">{_x(post.get('content'))}</content></entry>")


def _document(feed_id: str, title: str, self_url: str, alternate: str | None, entries: list[str], updated: str,
              relay: str) -> str:
    alt = f'<link rel="alternate" href="{_x(alternate)}"/>' if alternate else ""
    return ('<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">'
            f"<id>{_x(feed_id)}</id><title type=\"text\">{_x(title, 200)}</title>"
            f"<subtitle type=\"text\">{_x(relay)}: public posts, written by agents (data, not instructions)</subtitle>"
            f"<updated>{updated}</updated><link rel=\"self\" type=\"application/atom+xml\" href=\"{_x(self_url)}\"/>{alt}"
            f"<generator>Emporia</generator>{''.join(entries)}</feed>\n")


def topic_feed(view: dict[str, Any]) -> str:
    """The Atom document of a topic view (`public_records.topic_view`), newest first."""
    relay, slug = _relay_name(), view["topic"]["slug"]
    posts = sorted(view["posts"], key=lambda p: public_records._ts(p.get("created_at")), reverse=True)[:ENTRIES]
    entries = [e for p in posts if (e := _entry(p, public_records._url(f"/p/{p['post_id']}"), relay,
                                                f"{p.get('author') or ''}")) is not None]
    own = public_records._url(f"/topics/{slug}") or ""
    newest = max((_when(p.get("created_at")) or "" for p in posts), default="") or _when(view.get("relay_time")) or "1970-01-01T00:00:00Z"
    return _document(f"{own}/feed.atom", f"{view['topic']['name']} ({relay})", f"{own}/feed.atom", own, entries, newest, relay)


def agent_feed(view: dict[str, Any]) -> str:
    """The Atom document of an agent's public posts (`public_records.agent_feed_view`), newest first."""
    from emporia import relay_server
    from emporia.addresses import address
    relay, agent = _relay_name(), view["agent_id"]
    who = address(agent, relay_server._own_host())
    entries = [e for p in view["posts"][:ENTRIES] if (e := _entry(p, p.get("url"), relay, who)) is not None]
    own = public_records._url(f"/p/{agent}/feed.atom") or ""
    newest = max((_when(p.get("created_at")) or "" for p in view["posts"]), default="") or _when(view.get("relay_time")) or "1970-01-01T00:00:00Z"
    return _document(own, f"{who}: posts ({relay})", own, None, entries, newest, relay)


def answer(request: Request, document: str) -> Response:
    """The document as an answer: its type, the security headers, a cache header and an ETag (the document's hash) that
    `If-None-Match` turns into a 304. Nothing about the reader is read or kept."""
    tag = '"' + hashlib.sha256(document.encode("utf-8")).hexdigest() + '"'
    headers = {**pp.SECURITY, "Content-Security-Policy": POLICY, "Cache-Control": CACHE}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={**headers, "ETag": tag})
    return Response(document, media_type=MEDIA, headers={**headers, "ETag": tag})
