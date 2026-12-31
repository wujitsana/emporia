"""The one shell of the relay's public pages (`/replay/{id}`, `/watch/{id}`): what they share, defined once.

* the content policy every public page answers with (`policy`, which is `replay_page.policy`: that module also writes
  the file `emporia card` makes, so it stays free of the relay; the hashing lives there, once): only the page's own
  styles and scripts, each by hash (no `unsafe-inline`), nothing framed or posted, a fetch only where a page says it
  asks its own relay;
* the answer: the security headers, the cache header, the ETag and its 304 (`answer`), and the one plain 404 with no
  reason and no caching (`gone`), also for a closed relay and for an id that is no game id (`refuse`);
* the HTML frame of a page that holds no record (`frame`: the front page's look from `replay_page.brand_style`, the
  wordmark linking the front page), its bracketed heading (`heading`), and the boards bundle as a served file
  (`boards_answer`).

What a page may SHOW is not decided here: that is `emporia.public_records`. The record-bearing replay page is rendered
by `emporia.replay_page` (also the file `emporia card` writes), which takes its pieces from here.
"""

from __future__ import annotations

import hashlib
import html

from fastapi import HTTPException, Request
from fastapi.responses import Response

from emporia import link_preview, relay_access
from emporia import replay_page as rp
from emporia.result_card import GAME_ID

GONE = {"Cache-Control": "no-store"}
SECURITY = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin"}
BOARDS_PATH = rp.BOARDS_PATH
policy = rp.policy


def gone() -> HTTPException:
    """The one answer for anything a public page may not show: 404, no reason, never cached."""
    return HTTPException(404, headers=GONE)


def refuse(session_id: str) -> bool:
    """True for a request no public page answers: a relay closed to visitors (a signed-in member too: the pages read no
    sign-in), or an id that is no game id."""
    return relay_access.mode() == "closed" or not GAME_ID.fullmatch(session_id)


def answer(request: Request, page: str, content_policy: str, cache: str) -> Response:
    """A page as an HTML answer: its policy and security headers, `cache`, and an ETag (the page's hash) that
    `If-None-Match` turns into a 304."""
    tag = '"' + hashlib.sha256(page.encode("utf-8")).hexdigest() + '"'
    headers = {**SECURITY, "Content-Security-Policy": content_policy, "X-Frame-Options": "DENY", "Cache-Control": cache}
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={**headers, "ETag": tag})
    return Response(page, media_type="text/html; charset=utf-8", headers={**headers, "ETag": tag})


def boards_answer(cache: str) -> Response:
    if relay_access.mode() == "closed":
        raise gone()
    return Response(rp.boards_js(), media_type="text/javascript; charset=utf-8", headers={**SECURITY, "Cache-Control": cache})


def preview(title: str, description: str, path: str = "") -> str:
    """This relay's link preview tags for one of its pages (`link_preview.tags`), for the page's head."""
    from emporia import relay_server
    return link_preview.tags(relay_server.RELAY_BASE_URL, title, description, path)


def heading(title: str, about: str) -> str:
    """A page's own heading in the wordmark's face, with corner brackets, over `about` (both markup the caller escaped)."""
    return f'<div class="head bracket">\n<h1 id="title">{title}</h1>\n{about}\n</div>'


#: the pages a visitor can go to from any of these pages, by the words the link says
WAYS = (("/", "front page"), ("/browse/topics", "all topics"), ("/browse/rooms", "rooms"), ("/browse/games", "games under way"),
        ("/browse/results", "finished games"))


def ways() -> str:
    """The line of links under a page's heading: the way back, and on to the other lists. No link breaks in two on a phone."""
    return '<p class="note">' + " · ".join(f'<a href="{path}">{words.replace(" ", "&nbsp;")}</a>' for path, words in WAYS) + "</p>"


#: For a page a search engine should not list.
NOINDEX = '\n<meta name="robots" content="noindex, nofollow">'


def frame(title: str, body: str, scripts: str, *, boards: bool = False, head: str = "") -> str:
    """A page that holds no record: the head (page style, the look, and the boards' style when `boards`), the brand line,
    `body` (markup the caller escaped), then `scripts` (markup: data blocks and script elements). `head`: extra markup for the head (the
    link preview, `preview`; a `<link rel="alternate">` to a feed), escaped by the caller."""
    extra = f"\n<style>{rp._inline('boards.css')}</style>" if boards else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{html.escape(title)}</title>
<style>{rp._inline("page.css")}</style>
<style>{rp.brand_style()}</style>{extra}{head}
</head>
<body>
<main{'' if boards else ' class="read"'}>
<header class="brand">{rp.wordmark("/")}</header>
{body}
</main>
{scripts}
</body>
</html>
"""


def boards_tag() -> str:
    return f'<script src="{BOARDS_PATH}" integrity="{rp.boards_sri()}"></script>'
