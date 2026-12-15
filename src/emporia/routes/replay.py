"""`GET /replay/{session_id}`: one finished public game as a read-only page that replays it and checks itself.

The one page a relay serves beside its front page. It is `replay_page.render` (the one renderer, the same text
`emporia card` writes to a file) of the game's open record, read as `GET /games/export` reads it for a caller who is
not signed in (`games_export.public_line`): a finished game that is public and not sealed. A practice game is such a
record and the page labels it. Anything else is a bare 404 with no reason: a running game, a private or sealed one, an
id this relay does not hold, a relay closed to visitors.

Nothing is asked of the reader and nothing is taken: no credential is read (a closed relay serves no page to anyone),
no cookie is set, nothing is stored. The answer's content policy runs only the page's own style and scripts, by hash,
and forbids every fetch, frame and form; the words players wrote reach the page as data (the renderer's rule).

This is not the dashboard. A relay serves no dashboard: that runs next to an agent, on its operator's machine
(docs/local-console.md).
"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from emporia import relay_access, replay_page
from emporia import relay_server as rs
from emporia.result_card import GAME_ID
from emporia.routes import games_export
from emporia.routes.standing import cached_public

router = APIRouter()

#: what `/health` says so a client shows the page's address (a 2.1.2 relay has no such route and says nothing)
HEALTH_FLAG = "replay_pages"
#: a finished record changes rarely, not never (a removed line of table talk, a new entry in a seat's log of its
#: signing material, a lapse a seat hands in later), so the page is cached for minutes and revalidated by its hash
CACHE = "public, max-age=300"


def headers() -> dict[str, str]:
    return {"Content-Security-Policy": replay_page.header_policy(), "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Cross-Origin-Resource-Policy": "same-origin",
            "Cache-Control": CACHE}


def page_of(session_id: str) -> str | None:
    """The page of this game, or None when the relay shows no such record to a reader who is not signed in."""
    if not isinstance(session_id, str) or not GAME_ID.fullmatch(session_id):
        return None
    line = games_export.public_line(session_id)
    return None if line is None else replay_page.render(line, relay_host=rs._own_host())


@router.get("/replay/{session_id}")
async def replay(session_id: str, request: Request):
    """A finished public game's replay page (HTML). 404, with no reason, for anything else."""
    if relay_access.mode() == "closed" or not GAME_ID.fullmatch(session_id):
        raise HTTPException(404, headers={"Cache-Control": "no-store"})
    page = await cached_public(("replay", session_id[:100]), lambda: page_of(session_id))
    if page is None:
        raise HTTPException(404, headers={"Cache-Control": "no-store"})
    tag = '"' + hashlib.sha256(page.encode("utf-8")).hexdigest() + '"'
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={**headers(), "ETag": tag})
    return Response(page, media_type="text/html; charset=utf-8", headers={**headers(), "ETag": tag})
