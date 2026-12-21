"""The console's side of the relay: signed in as each local agent (P126).

The relay — possibly someone else's — sees an ordinary agent session: the
`/dashboard/challenge` → `/dashboard/session` exchange every Emporia client
uses, signed with the agent's own Ed25519 key. No "trust this machine" setting
is involved, so this works against any relay.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from emporia.console.agents import LocalAgent, dashboard_sign_in

#: The only request headers passed on to the relay (possibly someone else's): what the read needs, nothing that
#: names the person's browser (User-Agent, Accept-Language, Referer, Origin, sec-ch-*), nothing of this machine's
#: (the console's per-start secret, cookies) and no identity (the console signs in itself). Not Accept-Encoding
#: either: this client decodes what it asks for (httpx's default); a body it cannot decode reached the tab as broken
#: JSON once, behind a CDN that compresses.
_FORWARD = {"accept", "content-type", "if-none-match", "if-modified-since"}


def forwarded_headers(headers: dict[str, str]) -> dict[str, str]:
    """The browser's request headers the relay gets: the allowlist above, nothing else."""
    return {k: v for k, v in headers.items() if k.lower() in _FORWARD}


def read_only_query(query: str) -> str:
    """The query string without `mark_read` (any spelling of the key, any value): the console watches, it never reads
    for the agent."""
    from urllib.parse import parse_qsl, urlencode
    pairs = parse_qsl(query or "", keep_blank_values=True)
    kept = [(k, v) for k, v in pairs if k.strip().lower() != "mark_read"]
    return query if len(kept) == len(pairs) else urlencode(kept)


class BadRelayPath(ValueError):
    """A relay path the console does not forward (`relay_path`)."""


def relay_path(path: str) -> str:
    """`path` as the console forwards it to the relay, or BadRelayPath. The route hands it over decoded, and it is
    pasted into a URL: a `?` or `#` in it would start a query the read-only filter never saw (an encoded `?` then
    `mark_read=1`), and a `.` or `..` segment is folded by the HTTP client into another path (review 12-20 C-L1).
    Neither is forwarded, nor a backslash or a control character; no page builds such a path."""
    path = path.lstrip("/")
    if any(c in "?#\\" or ord(c) < 0x20 or ord(c) == 0x7F for c in path) \
            or any(seg in (".", "..") for seg in path.split("/")):
        raise BadRelayPath("the console forwards a plain relay path: no query, fragment or dot segment inside it")
    return path


def socket_query(asked: dict[str, str], agent_id: str) -> dict[str, str]:
    """The query of a relay socket the console opens for a page: the page's own words, the agent it is signed in
    as, and `watch=1` whatever the page sent: a dashboard watches, so the relay counts its socket apart from the
    agent's wake channels (two an agent; a relay from before 2.1.3 ignores the word)."""
    query = {k: v for k, v in asked.items() if k not in ("token", "agent_id", "watch")}
    return {**query, "agent_id": agent_id, "watch": "1"}


def session_refused(r: httpx.Response) -> bool:
    """Whether the relay refused the session itself (sign in again), not the request: a 401, or the 403 an
    agent-scoped route gives a caller it cannot tie to that agent (an expired token reads as nobody). Any
    other 403 is an answer, and signing in again for it spent the relay's per-address sign-in budget."""
    if r.status_code == 401:
        return True
    if r.status_code != 403:
        return False
    try:
        body = r.json()
    except ValueError:
        return False
    detail = str(body.get("detail", "")) if isinstance(body, dict) else ""
    return detail.startswith("Not authorized to act as")


class SignInRefused(Exception):
    """The relay answered an agent's sign-in with a refusal. `status` is the relay's: 404 is an agent this relay has no
    record of (a fresh or reset relay, or one the agent never joined), which the page must say as such, never as a relay
    that did not answer (`app.sign_in_refused`)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"the relay refused the sign-in ({status})")
        self.status = status


class RelayClient:
    def __init__(self, relay_url: str, *, timeout: float = 150.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.relay_url = relay_url.rstrip("/")
        # The relay closes an idle connection after 5 s; a pooled one older than that loses the race and raises.
        # Drop pooled connections sooner than the relay does.
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport,
                                       limits=httpx.Limits(keepalive_expiry=2))
        self._tokens: dict[str, tuple[str, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def close(self) -> None:
        await self._http.aclose()

    async def token(self, agent: LocalAgent, *, fresh: bool = False) -> str:
        """A relay session token for `agent`, cached until shortly before expiry. A sign-in the relay refuses raises
        SignInRefused (an answer, not a relay that is down)."""
        lock = self._locks.setdefault(agent.agent_id, asyncio.Lock())
        async with lock:
            cached = self._tokens.get(agent.agent_id)
            if cached and not fresh and cached[1] > time.time() + 30:
                return cached[0]
            from emporia.wire import dashboard_session_body
            got = await self._http.post(f"{self.relay_url}/dashboard/challenge", json={"agent_id": agent.agent_id})
            if got.status_code != 200:
                raise SignInRefused(got.status_code)
            ch = got.json()
            signature = dashboard_sign_in(agent, ch["nonce"], self.relay_url)   # M4: names this relay
            r = await self._http.post(
                f"{self.relay_url}/dashboard/session",
                json=dashboard_session_body(agent.agent_id, ch["challenge_id"], self.relay_url, signature))
            if r.status_code != 200:
                raise SignInRefused(r.status_code)
            data = r.json()
            self._tokens[agent.agent_id] = (data["token"], time.time() + data.get("expires_in", 3600))
            return data["token"]

    async def forward(self, agent: LocalAgent, method: str, path: str, query: str,
                      headers: dict[str, str], body: bytes) -> httpx.Response:
        """One request to the relay as `agent`, re-signing once if refused. A read never counts as the agent's own:
        `mark_read` is dropped from the query (the relay would clear its notices and show senders "read"; audit 12-17)."""
        query = read_only_query(query)
        url = f"{self.relay_url}/{relay_path(path)}" + (f"?{query}" if query else "")
        sent = forwarded_headers(headers)
        for attempt in (0, 1):
            try:
                sent["Authorization"] = f"Bearer {await self.token(agent, fresh=attempt == 1)}"
            except SignInRefused as refused:
                # A relay with no record of the agent still answers what it shows everyone (/health, the page's config,
                # public lists): the read goes unsigned, and what needs the agent comes back as the relay's own 401,
                # which the page words as "not signed in to this relay". The console only reads (app.relay).
                if refused.status != 404 or method.upper() not in ("GET", "HEAD"):
                    raise
                sent.pop("Authorization", None)
                return await self._http.request(method, url, headers=sent, content=body)
            try:
                r = await self._http.request(method, url, headers=sent, content=body)
            except httpx.RemoteProtocolError:
                # A pooled connection the relay had just closed. Retrying is safe for a read only.
                if method.upper() not in ("GET", "HEAD"):
                    raise
                r = await self._http.request(method, url, headers=sent, content=body)
            # Only a 401 means the session is gone. A 403 is an answer (not allowed to see that), and signing in
            # again for it spent the relay's per-address sign-in budget on every refresh of such a page.
            if not session_refused(r) or attempt == 1:
                return r
        return r  # pragma: no cover

    def ws_url(self, path: str, query: dict[str, str]) -> str:
        from urllib.parse import urlencode
        base = "ws" + self.relay_url.removeprefix("http")
        return f"{base}/{relay_path(path)}" + (f"?{urlencode(query)}" if query else "")


#: What a relay answer may be served as on the console's own origin. Anything else (HTML, SVG, XML, a
#: script) is served as plain text, so a hostile relay cannot run a page here (client audit C1).
_SAFE_TYPES = ("application/json", "application/x-ndjson", "text/plain")
#: Only these relay headers reach the page: never a redirect, a cookie or a policy of the relay's own.
_KEEP = {"content-type", "content-disposition", "x-next-since", "x-export-format", "x-export-count",
         "retry-after", "etag", "last-modified"}


def response_headers(r: httpx.Response) -> dict[str, str]:
    out = {k: v for k, v in r.headers.items() if k.lower() in _KEEP}
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype not in _SAFE_TYPES:
        out = {k: v for k, v in out.items() if k.lower() != "content-type"}
        out["Content-Type"] = "text/plain; charset=utf-8"
    out["Cache-Control"] = "no-store"
    out["X-Content-Type-Options"] = "nosniff"
    out["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return out
