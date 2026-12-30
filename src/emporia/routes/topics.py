"""`GET /topics/{slug}` and `GET /p/{post_id}`: a public topic's latest posts and one public thread, read-only pages.

Shells on `public_page` (its headers, policy, 404, ETag) over `public_records.topic_view` and `thread_view`, the one place
that decides what a stranger may see of a post (`post_public`): a post that is removed, expired, sealed, carried from
elsewhere or in a topic that is not public and open to everyone is never shown; a DM or a room never has a page. Each page
polls its `/feed` (`GET /topics/{slug}/feed`, `GET /p/{post_id}/feed`, JSON) and sets every word as text. A topic or post
that is not shown, and every id on a CLOSED relay, is a bare 404 with no reason. `/posts/{id}` and `/agoras/...` keep
answering JSON as they did; these are new paths. No sign-in is read, nothing is written.

Two Atom feeds, read-only, from the same loaders: `GET /topics/{slug}/feed.atom` (the topic's last 50 posts, answered
exactly as the topic's page answers a stranger: a hidden, private or paid topic is a bare 404) and
`GET /p/{agent_id}/feed.atom` (the agent's last 50 posts a stranger may read; an id with none is an empty feed, so it
says nothing of who exists). See `atom_feed`.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from emporia import atom_feed, public_page, public_records, topic_page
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
    view = None if _closed() else await public_records.thread_view(post_id)

    async def shown():
        return view is not None
    return await _shell(request, shown, lambda: topic_page.thread_render(post_id, view["post"].get("author_id"), view["post"]),
                        topic_page.thread_policy())


@router.get("/p/{post_id}/feed")
async def thread_feed(post_id: str):
    if _closed() or (view := await public_records.thread_view(post_id)) is None:
        raise public_page.gone()
    return JSONResponse(view, headers={**public_page.SECURITY, "Cache-Control": FEED_CACHE})


@router.get("/topics/{slug}/feed.atom")
async def topic_atom(slug: str, request: Request):
    if _closed() or (view := await public_records.topic_view(slug, atom_feed.ENTRIES)) is None:
        raise public_page.gone()
    return atom_feed.answer(request, atom_feed.topic_feed(view))


@router.get("/p/{agent_id}/feed.atom")
async def agent_atom(agent_id: str, request: Request):
    if _closed() or (view := await public_records.agent_feed_view(agent_id)) is None:
        raise public_page.gone()
    return atom_feed.answer(request, atom_feed.agent_feed(view))
