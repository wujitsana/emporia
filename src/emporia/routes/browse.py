"""`GET /browse/{kind}`: the public index pages (`browse_page`): games under way, finished games, topics, rooms; and
`GET /browse/rooms/{room_id}`, one public open room's messages (`public_records.room_view`).

A shell on `public_page` over `public_records.index_page`, which lists only what a stranger may find. A kind or page that
is none, and every request on a CLOSED relay, is a bare 404 with no reason. No sign-in is read, nothing is written."""

from __future__ import annotations

from fastapi import APIRouter, Request

from emporia import browse_page, public_page, public_records
from emporia import relay_access
from emporia.routes.standing import cached_public

router = APIRouter()

HEALTH_FLAG = browse_page.HEALTH_FLAG
PAGE_CACHE = "public, max-age=30"


def _page_number(page: str) -> int:
    """`?page=` as a number; 0, which no list has, for anything else."""
    return int(page) if page.isascii() and page.isdigit() and len(page) < 4 else 0


@router.get("/browse/rooms/{room_id}")
async def room(room_id: str, request: Request, page: str = "1"):
    n = _page_number(page)
    if relay_access.mode() == "closed" or not 1 <= n <= public_records.INDEX_MAX_PAGE:
        raise public_page.gone()
    view = await cached_public(("room", room_id, n), lambda: public_records.room_view(room_id, n))
    if view is None:
        raise public_page.gone()
    return public_page.answer(request, browse_page.render_room(n, view), browse_page.policy(), PAGE_CACHE)


@router.get("/browse/{kind}")
async def browse(kind: str, request: Request, page: str = "1"):
    n = _page_number(page)
    if relay_access.mode() == "closed" or kind not in public_records.INDEX_KINDS or not 1 <= n <= public_records.INDEX_MAX_PAGE:
        raise public_page.gone()
    # the same for every caller: kept for the public cache window, read off the event loop (a burst of strangers is one read)
    got = await cached_public(("browse", kind, n), lambda: public_records.index_page(kind, n))
    if got is None:
        raise public_page.gone()
    rows, more = got
    return public_page.answer(request, browse_page.render(kind, n, rows, more), browse_page.policy(), PAGE_CACHE)
