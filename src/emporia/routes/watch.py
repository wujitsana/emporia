"""`GET /watch/{session_id}`: a public game under way, read-only, followed live; and `GET /replay-assets/boards.js`.

The page (`watch_page.render`) is a shell; its script follows the game through `GET /watch/{id}/feed`, the one public
read of a game for these pages (`public_records.live_view`: what an anonymous read of a public game shows, with a sealed
move as a sealed move and every hidden key emptied). A held seat still free answers with an invitation on an open relay, and an ended one says it is gone (`watch_page`).
A game that is private, sealed, of no type this relay runs, or
unknown is a bare 404 with no reason, as is every id on a CLOSED relay. A finished public game's address leads to
`/replay/{id}`; a page left open while it ended says so and links there. A practice game is shown and labeled. No sign-in is read, no cookie set, nothing stored;
it is not a WebSocket (a public reader polls, cheaply: the view is kept for a few seconds). It is not the dashboard.
The shell of the page, its headers and its 404 are `public_page`'s, shared with `/replay`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse

from emporia import challenges, public_page, public_records, watch_page
from emporia import relay_server as rs
from emporia.module_sdk import get_interaction_module
from emporia.routes.sessions.invites import _seats
from emporia.routes.standing import cached_public

router = APIRouter()

#: what `/health` says so a client shows the page's address (a relay older than 2.1.3 has no such route)
HEALTH_FLAG = "watch_pages"
PAGE_CACHE = "public, max-age=60"
FEED_CACHE = "public, max-age=3"
ASSET_CACHE = "public, max-age=3600"
SEAT_CACHE = "no-cache"      # a held seat changes under its address: a reload asks again


def _what(session_id: str) -> tuple[str, dict] | None:
    """What this address shows now, read from the session's own row on every request: ("invite" | "gone" | "taken" |
    "game", the session), or None for a game no page shows."""
    s = rs.load_session(session_id)
    if not public_records.shown(s):
        return None
    if not public_records.seat_held(s):
        return "taken" if challenges.held(s.get("config")) else "game", s
    if not public_records.invites():      # a relay that takes no newcomers invites nobody: it shows what it always did
        return "game", s
    return ("invite" if s.get("status") == "waiting" and not challenges.expired(challenges.of(s)) else "gone"), s


def _page(kind: str, s: dict) -> tuple[str, str, str]:
    """The page as (HTML, content policy, cache header)."""
    if kind in ("game", "taken"):
        named = None if public_records.seat_held(s) else s      # a relay that invites nobody shows a free seat as a game
        return watch_page.render(s["session_id"], taken=kind == "taken", session=named), watch_page.policy(), PAGE_CACHE
    if kind == "gone":
        return watch_page.seat_gone(), watch_page.still_policy(), SEAT_CACHE
    seats = _seats(get_interaction_module(s["module_type"]), s.get("config") or {})
    page = watch_page.invite(s, rs.RELAY_BASE_URL.rstrip("/"), last_seat=seats - len(s.get("participants") or []) <= 1)
    return page, watch_page.still_policy(), SEAT_CACHE


@router.get("/watch/{session_id}")
async def watch(session_id: str, request: Request):
    """A public game's live page (HTML), or the way to its replay once it is over. 404, with no reason, for anything else."""
    if public_page.refuse(session_id):
        raise public_page.gone()
    found = await run_in_threadpool(_what, session_id)
    if found is None:
        raise public_page.gone()
    kind, s = found
    if s.get("status") == "completed" and await run_in_threadpool(public_records.finished_session, session_id):
        return RedirectResponse(f"/replay/{s['session_id']}", 302, headers={**public_page.SECURITY, "Cache-Control": SEAT_CACHE})
    # the rendered page is kept under what it was made from, so a seat taken or ended is never shown from before
    key = ("watch", session_id[:100], kind, len(s.get("participants") or []))
    return public_page.answer(request, *await cached_public(key, lambda: _page(kind, s)))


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
