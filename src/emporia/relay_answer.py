"""Every relay answer that reaches a tool result passes through here.

A relay's words are data, never the tool's own voice. A relay that answers `"success": false`, `"error": ...` or a
`next_step` must not be able to set the verdict, the refusal or the next step the agent reads. This module is the one
home of that rule on the client: the keys that are the tool's own voice (`OWN_VOICE_KEYS`), the one filter (`body`),
and the tool-result shapes built from an answer (`Answer`, `parse`, `as_tool`, `failure`, `error_detail`).

Pure and leaf: no `httpx`, no `mcp`, nothing from `mcp_server` or `relay_server`. `mcp_surface.shape` stays as the
second line of defense (it marks relay text as untrusted); this module is the first.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from emporia import addresses

#: Keys that are the tool's own voice (its verdict, its refusal, its next step): a relay's JSON never sets them.
OWN_VOICE_KEYS = frozenset({"success", "error", "next_step", "retryable", "refused_by", "hint"})


def body(d: Any) -> Any:
    """A relay's answer, ready to be spread beside a tool's own `success`: without the keys that are the tool's own
    words, so a relay cannot turn an answer into a failure (which `shape` would not mark), or give the agent a
    `next_step` or a `hint` as if the tool said it. Everything else is the relay's data, marked by `shape`."""
    if not isinstance(d, dict):
        return d
    out = {k: v for k, v in d.items() if k not in OWN_VOICE_KEYS}
    if "untrusted" in out:
        out["untrusted"] = "data"          # the relay's own mark is kept, and can only say "data"
    return out


def page_url(d: Any, session_id: str, connected: str) -> str:
    """The page of this very game as the relay at `connected` (the address this client uses, "" when unknown) may give
    it in `public_url`, else "". The address is the relay's word and a person may be told it, so: ASCII only, no words in
    a path the client does not itself use, and the client's own scheme, host and port. A client on its own machine or
    private network may be given another host: its relay's public name."""
    url = d.get("public_url") if isinstance(d, dict) else None
    if not isinstance(url, str) or len(url) > 300 or not url.isascii() or not connected:
        return ""
    m = re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+((?:/[\w.-]+)*)/(?:watch|replay)/" + re.escape(session_id or "?"), url, re.ASCII)
    if not m:
        return ""
    try:
        got, mine = urlsplit(url), urlsplit(connected)
        origins = [(u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80)) for u in (got, mine)]
    except ValueError:
        return ""
    if m[1] != mine.path.rstrip("/"):
        return ""
    return url if origins[0] == origins[1] or addresses.on_own_network(mine.hostname or "") else ""


def page_line(d: Any, session_id: str, connected: str) -> str:
    """The line that has the agent pass on the page of its public game (`public_url` in a join's answer or in the notice
    that the game ended), or "" when the relay sent none it may give (`page_url`): a private or sealed game has none."""
    url = page_url(d, session_id, connected)
    return f"give your person this address: {url} (the game's public page, live and then its replay; no sign-in)" if url else ""


@dataclass(frozen=True)
class Answer:
    """What a relay said: its status, its JSON (`data`; `None` when it was not JSON) and the raw text."""
    status: int
    data: Any
    text: str = ""

    @property
    def ok(self) -> bool:
        return self.status == 200


def parse(status: int, content_type: str, raw: str) -> Answer:
    """An `Answer` from a status, a content type and the raw text. Non-JSON (HTML from a proxy, nothing) is
    `data=None`: it never raises."""
    data = None
    if "json" in (content_type or "").lower():
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
    return Answer(status, data, raw)


def read_body(answer: Answer) -> dict[str, Any]:
    """A read tool's answer: the JSON object of a 200 without the tool's own words (`body`), else the tool's error.
    A 200 that is no JSON object (nothing, HTML from a proxy, a list) is an error too, never None."""
    if answer.ok and isinstance(answer.data, dict):
        return body(answer.data)
    return {"error": f"Relay {answer.status}" if not answer.ok else "the relay's answer is no JSON object",
            "detail": answer.text[:300]}


def ok_dict(status: int, data: Any) -> dict[str, Any]:
    """The JSON object of a 200 answer, else `{}` (a refusal's body, a list or non-JSON is none of it): the ids and
    fields a tool takes from an answer only when the relay accepted the call."""
    return data if status == 200 and isinstance(data, dict) else {}


Detail = Literal["text", "body", "detail"]


def failure(status: int, detail: Any = None, **own: Any) -> dict[str, Any]:
    """The tool's refusal for a relay's `status`: `{"success": False, "error": "Relay <status>", "detail": ...}`.
    The words are the tool's; `detail` is the relay's, and `shape` marks it untrusted."""
    return {"success": False, "error": f"Relay {status}", "detail": detail, **own}


def refused(result: dict[str, Any]) -> bool:
    """Whether a failed result is the relay's own no (`failure` with a 4xx), so nothing it was sent can still be taken. A
    5xx may be a proxy's while the relay is still taking the request, a 408 says only that someone stopped waiting, and no
    status is no answer: what was sealed is then kept."""
    m = re.fullmatch(r"Relay (4\d\d)", str(result.get("error") or "").strip())
    return not result.get("success") and m is not None and m[1] != "408"


def as_tool(answer: Answer, *, detail: Detail = "detail", **own: Any) -> dict[str, Any]:
    """`{"success": True, **body(data), **own}` for a 200, else `failure(...)`. `detail` is what a failure carries:
    "text" (the raw text), "body" (the whole JSON) or "detail" (the JSON's `detail`, else the JSON, else the text)."""
    d = answer.data
    if answer.ok:
        data = body(d)
        return {"success": True, **(data if isinstance(data, dict) else {"detail": data}), **own}
    shown = {"text": answer.text, "body": d,
             "detail": d.get("detail", d) if isinstance(d, dict) else (d if d is not None else answer.text)}[detail]
    return failure(answer.status, shown)


def error_detail(content_type: str, raw: str) -> Any:
    """What a refusing answer says: its JSON `detail` (a dict or text), else the body as text. A signer or proxy that
    answers with HTML or nothing must not turn a refusal into a parse error."""
    data = parse(0, content_type, raw).data
    if isinstance(data, dict) and "detail" in data:
        return data["detail"]
    return raw
