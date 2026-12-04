"""The Lore's calls over the relay-wide route family, with the Lore's own routes as the fallback.

A 2.1.2 plugin asks `/games/lore` first; a 2.1.1 relay has no such route, and answers the framework's plain 404 (`Not
Found`), which is how this plugin knows: it then calls the old `/lore...` routes, and keeps doing so for a few minutes
before it asks again. (The relay's advertised features do not name routes, so the 404 is the signal.) The bodies are
the same either way: the old body goes in the envelope as `body`, with its `at` and `signature` lifted to the top.
Pure apart from the clock; shared by the MCP tools and the SDK.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

RETRY_S = 300
_ABSENT: dict[str, float] = {}      # relay -> when its family was found missing
_VIEW = re.compile(r"/agents/[^/]+/lore")
_ACT = re.compile(r"/lore/chapters/([^/]+)/(seal|reveal|ballot)")
_SIGNED = ("at", "signature")

Get = Callable[[str], tuple[int, Any]]
Post = Callable[[str, dict], tuple[int, Any]]


def safe_json(response: Any) -> Any:
    """A response's JSON body, `{}` when it has none, and `{"detail": <its text>}` when it is not JSON (a proxy's own
    page): the caller then sees an answer to read, never a parse error."""
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {"detail": str(getattr(response, "text", ""))[:300] or "not a JSON answer"}


def _missing(status: int, body: Any) -> bool:
    """Only the framework's own plain 404 for a route that is not there; any other 404 is an answer, with its text."""
    return status in (404, 405) and isinstance(body, dict) and body.get("detail") in ("Not Found", "Method Not Allowed")


def through_family(get: Get, post: Post, host: str, *, clock: Callable[[], float] = time.monotonic) -> tuple[Get, Post]:
    """(get, post) for `lore_client.Lore`: the same calls, sent to `/games/lore...` where the relay has it."""
    def absent() -> bool:
        return clock() - _ABSENT.get(host, -RETRY_S) < RETRY_S

    def answer(status: int, body: Any, old: Callable[[], tuple[int, Any]]) -> tuple[int, Any]:
        if _missing(status, body):
            _ABSENT[host] = clock()
            return old()
        return status, body

    def get2(path: str) -> tuple[int, Any]:
        if _VIEW.fullmatch(path) and not absent():
            return answer(*get("/games/lore"), lambda: get(path))
        return get(path)

    def post2(path: str, body: dict) -> tuple[int, Any]:
        if absent():
            return post(path, body)
        if path == "/lore/join":
            return answer(*post("/games/lore/join", body), lambda: post(path, body))
        if m := _ACT.fullmatch(path):
            env = {"action": m.group(2), "scope": m.group(1), "body": {k: v for k, v in body.items() if k not in _SIGNED},
                   **{k: body[k] for k in _SIGNED if k in body}}
            return answer(*post("/games/lore/act", env), lambda: post(path, body))
        return post(path, body)

    return get2, post2
