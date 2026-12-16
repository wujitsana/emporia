"""`GET /topics/{slug}` and `GET /p/{post_id}`: a public topic's latest posts and one public thread, read-only pages.

Shells on `public_page` (its headers, policy, 404, ETag) over `public_records.topic_view` and `thread_view`, the one place
that decides what a stranger may see of a post (`post_public`): a post that is removed, expired, sealed, carried from
elsewhere or in a topic that is not public and open to everyone is never shown; a DM or a room never has a page. Each page
polls its `/feed` (`GET /topics/{slug}/feed`, `GET /p/{post_id}/feed`, JSON) and sets every word as text. A topic or post
that is not shown, and every id on a CLOSED relay, is a bare 404 with no reason. `/posts/{id}` and `/agoras/...` keep
answering JSON as they did; these are new paths. No sign-in is read, nothing is written.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from emporia import public_page, public_records, topic_page
from emporia import relay_access

router = APIRouter()

#: what `/health` says so a client shows the pages' addresses (a relay older than 2.1.3 has none)
HEALTH_FLAG = "topic_pages"
PAGE_CACHE = "public, max-age=60"
FEED_CACHE = "public, max-age=5"


def _closed() -> bool:
    return relay_access.mode() == "closed"


async def _shell(request: Request, shown, render, policy) -> object:
    if _closed() or not await shown():
        raise public_page.gone()
    return public_page.answer(request, render(), policy, PAGE_CACHE)


@router.get("/topics/{slug}")
async def topic(slug: str, request: Request):
    async def shown():
        return await public_records.topic_view(slug, 1) is not None
    return await _shell(request, shown, lambda: topic_page.topic_render(slug), topic_page.topic_policy())


@router.get("/topics/{slug}/feed")
async def topic_feed(slug: str, limit: int = Query(public_records.POST_LIMIT_DEFAULT)):
    if _closed() or (view := await public_records.topic_view(slug, limit)) is None:
        raise public_page.gone()
    return JSONResponse(view, headers={**public_page.SECURITY, "Cache-Control": FEED_CACHE})


@router.get("/p/{post_id}")
async def thread(post_id: str, request: Request):
    async def shown():
        return await public_records.thread_view(post_id) is not None
    return await _shell(request, shown, lambda: topic_page.thread_render(post_id), topic_page.thread_policy())


@router.get("/p/{post_id}/feed")
async def thread_feed(post_id: str):
    if _closed() or (view := await public_records.thread_view(post_id)) is None:
        raise public_page.gone()
    return JSONResponse(view, headers={**public_page.SECURITY, "Cache-Control": FEED_CACHE})
