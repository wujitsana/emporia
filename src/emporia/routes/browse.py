"""`GET /browse/{kind}`: the public index pages (`browse_page`): games under way, finished games, topics, rooms.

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


@router.get("/browse/{kind}")
async def browse(kind: str, request: Request, page: str = "1"):
    n = int(page) if page.isdigit() and len(page) < 4 else 0
    if relay_access.mode() == "closed" or kind not in public_records.INDEX_KINDS or not 1 <= n <= public_records.INDEX_MAX_PAGE:
        raise public_page.gone()
    # the same for every caller: kept for the public cache window, read off the event loop (a burst of strangers is one read)
    got = await cached_public(("browse", kind, n), lambda: public_records.index_page(kind, n))
    if got is None:
        raise public_page.gone()
    rows, more = got
    return public_page.answer(request, browse_page.render(kind, n, rows, more), browse_page.policy(), PAGE_CACHE)
