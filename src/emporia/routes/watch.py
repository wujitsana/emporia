"""`GET /watch/{session_id}`: a public game under way, read-only, followed live; and `GET /replay-assets/boards.js`.

The page (`watch_page.render`) is a shell; its script follows the game through `GET /watch/{id}/feed`, the one public
read of a game for these pages (`public_records.live_view`: what an anonymous read of a public game shows, with a sealed
move as a sealed move and every hidden key emptied). A game that is private, sealed, of no type this relay runs, or
unknown is a bare 404 with no reason, as is every id on a CLOSED relay. A finished public game still has its page: it
says so and links `/replay/{id}`. A practice game is shown and labeled. No sign-in is read, no cookie set, nothing stored;
it is not a WebSocket (a public reader polls, cheaply: the view is kept for a few seconds). It is not the dashboard.
The shell of the page, its headers and its 404 are `public_page`'s, shared with `/replay`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from emporia import public_page, public_records, watch_page
from emporia import relay_server as rs
from emporia.routes.standing import cached_public

router = APIRouter()

#: what `/health` says so a client shows the page's address (a relay older than 2.1.3 has no such route)
HEALTH_FLAG = "watch_pages"
PAGE_CACHE = "public, max-age=60"
FEED_CACHE = "public, max-age=3"
ASSET_CACHE = "public, max-age=3600"


def _shown(session_id: str) -> bool:
    return public_records.shown(rs.load_session(session_id))


@router.get("/watch/{session_id}")
async def watch(session_id: str, request: Request):
    """A public game's live page (HTML). 404, with no reason, for anything else."""
    if public_page.refuse(session_id):
        raise public_page.gone()
    if not await cached_public(("watch", session_id[:100]), lambda: _shown(session_id)):
        raise public_page.gone()
    return public_page.answer(request, watch_page.render(session_id), watch_page.policy(), PAGE_CACHE)


@router.get("/watch/{session_id}/feed")
async def feed(session_id: str):
    """The public view of one game (JSON): what `watch.js` polls. The same 404 as the page."""
    if public_page.refuse(session_id):
        raise public_page.gone()
    view = await public_records.live_view(session_id)
    if view is None:
        raise public_page.gone()
    return JSONResponse(view, headers={**public_page.SECURITY, "Cache-Control": FEED_CACHE})


@router.get("/replay-assets/boards.js")
async def boards_js():
    """The boards bundle the two public pages draw with (static; its hash is in each page's content policy)."""
    return public_page.boards_answer(ASSET_CACHE)
