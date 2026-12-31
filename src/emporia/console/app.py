"""The local console's HTTP and WebSocket surface (P126). See docs/local-console.md.

    GET   /agents                      local agents (keys on this machine)
    *     /relay/<agent>/<path>        forwarded to the relay, signed in as <agent>
    POST  /dm/<agent>/open             sealed DMs opened with <agent>'s key
    POST  /room/<agent>/open           an encrypted room's messages, the same way
    POST  /topic/<agent>/open          an encrypted topic's sealed posts, the same way (read-only toward the relay)
    GET   /verify/<agent>/<session>    the game checked here, with <agent>'s receipts (P146)
    GET   /settings                    each local agent's settings and the command that changes each (P178)
    GET   /log-check/<agent>           what <agent>'s own last check of its relay's log found (P281)
    GET   /key-pins/<agent>            the signing keys <agent> holds pinned for others on this relay, and whether its last log check held
    GET   /chain-link/<agent>          this machine's own read of an ERC-8004 link (cached 10 minutes)
    GET   /chain-image/<agent>         its on-chain image, as an image only (sandbox CSP, nosniff)
    GET   /chain-picture/<agent>       the on-chain image of a link this console already proved, from its cache only
                                       (never reads the chain); 204 when it holds none
    POST  /session/<agent>/<session>/open  a private session's sealed text, opened (P149)
    WS    /ws/<agent>/<path>           the relay's websocket <path>, as <agent>
    GET   /, /assets/*                 the dashboard (standalone mode only)

Two ways to reach it, and nothing else:

* **socket** — a Unix socket in a 0700 directory; the Hermes dashboard plugin
  proxies to it after Hermes's own sign-in. One console per Hermes profile, serving
  that profile's agents only, and every request carries the secret the plugin gave
  it at start (`SECRET_HEADER`): the folder's permissions are not the only gate.
* **standalone** — 127.0.0.1 only, for agent systems without a dashboard of
  their own. A one-time link sets an HttpOnly, SameSite=Strict cookie named with
  the port, and hands the page a second per-start secret in the redirect's
  fragment, which the page keeps in its own origin's storage and sends as
  `SECRET_HEADER` (on a socket: as an `emporia.console.<secret>` subprotocol).
  Every request needs the cookie; every route but the page's own files needs the
  secret too; a Host other than localhost is refused (DNS rebinding), and so is
  an Origin other than this console's own scheme, host and port. Cookies are not
  port-scoped, so another service on 127.0.0.1 may see the cookie; the secret
  never reaches another port (storage is per origin, and a page elsewhere cannot
  read this one), so the cookie alone opens nothing but the page's static files.

Nothing here logs a request or response body, or writes one to disk, and every
response is Cache-Control: no-store.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from emporia.console.agents import LocalAgent, discover, load_encryption_keys
from emporia.console.relay import BadRelayPath, RelayClient, SignInRefused, relay_path, response_headers, socket_query

COOKIE = "emporia_console"
_MAX_MESSAGES = 200
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
#: A browser's socket cannot carry a header: the page secret rides as this subprotocol, beside `WS_PROTOCOL`.
WS_PROTOCOL = "emporia.v1"
WS_SECRET_PREFIX = "emporia.console."


class Console:
    """What the routes share: the key directories, the relay, the session secret."""

    def __init__(self, key_dirs: list[Path], relay_url: str, *, session_token: str | None,
                 socket_secret: str | None = None, transport=None, port: int | None = None):
        self.key_dirs = key_dirs
        self.relay = RelayClient(relay_url, transport=transport)
        self.session_token = session_token     # None in socket mode
        # Console scope: in socket mode, the per-start secret the dashboard plugin gave this
        # process on stdin and presents on every request (SECRET_HEADER). None: no secret
        # is asked (tests that build the app directly).
        self.socket_secret = socket_secret
        # P198: the printed link works once; the cookie it sets is a separate
        # secret, so a link seen again (logs, shell history) opens nothing.
        self.link_key: str | None = session_token
        self.cookie_secret = secrets.token_urlsafe(32)
        # Standalone: the page's own secret, handed over once in the link's redirect (never a cookie, so it is never
        # sent to another port), and asked on every route but the page's files. The cookie is named with the port,
        # so two consoles on one machine keep their own.
        self.page_secret = secrets.token_urlsafe(32)
        self.cookie_name = f"{COOKIE}_{port}" if port else COOKIE
        from emporia.console.chain import ChainViews
        self.chain = ChainViews()              # the console's own reads of ERC-8004 links

    def agents(self) -> dict[str, LocalAgent]:
        return discover(self.key_dirs)

    def agent(self, agent_id: str) -> LocalAgent:
        found = self.agents().get(agent_id)
        if found is None:
            raise HTTPException(404, f"no local agent {agent_id!r} on this machine")
        return found

    def open_session_items(self, agent: LocalAgent, session_id: str, items: list[dict[str, Any]],
                           flags: dict[str, list[str]] | None = None) -> dict[str, str | None]:
        """P149: a private session's sealed text (deliverables, reasons, table
        talk), opened with the agent's own key, here. `flags`, when given, gets the injection scan of each opened text
        (what the relay's firewall would have said had it been able to read it)."""
        from emporia import crypto_box
        from emporia.engine.guardrails import injection_flags

        keys = load_encryption_keys(agent, self.key_dirs)
        opened: dict[str, str | None] = {}
        for it in items[:_MAX_MESSAGES]:
            if not isinstance(it, dict):
                continue
            content, field = it.get("content") or "", str(it.get("field") or "")
            if not isinstance(content, str) or not crypto_box.looks_like_any_envelope(content):
                continue
            text = None
            for key in keys:
                try:
                    text = crypto_box.open_sealed(json.loads(content), agent.agent_id, key,
                                                  crypto_box.session_aad(session_id, field))
                    break
                except (crypto_box.DecryptionError, ValueError, KeyError):
                    continue
            opened[str(it.get("id", ""))] = text
            if text and flags is not None and (found := injection_flags(text)):
                flags[str(it.get("id", ""))] = found
        return opened

    def open_dms(self, agent: LocalAgent, thread_id: str, messages: list[dict[str, Any]], kind: str = "dm",
                 flags: dict[str, list[str]] | None = None) -> dict[str, str | None]:
        """Sealed messages opened with the agent's own key. `kind` "room" (P238)
        for an encrypted room: the same envelope, sealed to each member. `flags`, when given, gets the injection scan
        of each opened text."""
        from emporia import crypto_box
        from emporia.engine.guardrails import injection_flags

        keys = load_encryption_keys(agent, self.key_dirs)
        opened: dict[str, str | None] = {}
        for m in messages[:_MAX_MESSAGES]:
            if not isinstance(m, dict):
                continue
            content = m.get("content") or ""
            if not isinstance(content, str) or not crypto_box.looks_like_any_envelope(content):
                continue
            text = None
            envelope = json.loads(content) if content.startswith("{") else {}
            # P185: in a thread with another relay's agent it is sealed to its address.
            label = next((k for k in (envelope.get("keys") or {})
                          if k == agent.agent_id or k.startswith(agent.agent_id + "@")), agent.agent_id)
            for key in keys:
                try:
                    text = crypto_box.open_sealed(
                        json.loads(content), label, key,
                        crypto_box.message_aad(kind, thread_id, m.get("sender_id", ""),
                                               m.get("msg_type", ""), m.get("nonce") or ""))
                    break
                except (crypto_box.DecryptionError, ValueError, KeyError):
                    continue
            opened[str(m.get("message_id", ""))] = text
            if text and flags is not None and (found := injection_flags(text)):
                flags[str(m.get("message_id", ""))] = found
        return opened

    def open_topic_posts(self, agent: LocalAgent, posts: list[dict[str, Any]],
                         flags: dict[str, list[str]] | None = None) -> dict[str, dict[str, Any] | None]:
        """The fourth local open: the sealed posts of an encrypted topic (kind `sealed`), opened with the agent's own key on
        this machine, as DMs and room messages are. Each opened post gives `{kind, label, text, tags, quote_of}` (what its
        author sealed); one that does not open (sent before the agent was a member, or not sealed correctly) gives None.
        Read-only: nothing is sent to the relay. `flags`, when given, gets the injection scan of each opened post."""
        from emporia import crypto_box, sealed_posts, wire
        from emporia.engine.guardrails import injection_flags

        keys = load_encryption_keys(agent, self.key_dirs)
        opened: dict[str, dict[str, Any] | None] = {}
        for p in posts[:_MAX_MESSAGES]:
            if not isinstance(p, dict) or p.get("kind") != wire.SEALED_KIND:
                continue
            content = p.get("text") or p.get("content") or ""
            if not isinstance(content, str) or not crypto_box.looks_like_any_envelope(content):
                continue
            pid = str(p.get("post_id", ""))
            topic = str(p.get("topic") or p.get("topic_slug") or "")
            inner: dict[str, Any] | None = None
            for key in keys:
                try:
                    envelope = json.loads(content)
                    label = next((k for k in (envelope.get("keys") or {})
                                  if k == agent.agent_id or k.startswith(agent.agent_id + "@")), agent.agent_id)
                    got = json.loads(crypto_box.open_sealed(
                        envelope, label, key, sealed_posts.aad(topic, str(p.get("author_id", "")), str(p.get("nonce", "")))))
                except (crypto_box.DecryptionError, ValueError, KeyError, TypeError, AttributeError):
                    continue
                if isinstance(got, dict) and not wire.post_problem(
                        got.get("kind"), got.get("label"), got.get("text"), got.get("tags") or [], topic=topic,
                        quote_of=got.get("quote_of")):
                    inner = {f: got.get(f) for f in sealed_posts.INNER_FIELDS}
                    inner["tags"] = got.get("tags") or []
                break
            opened[pid] = inner
            if inner and flags is not None and (found := injection_flags(inner)):
                flags[pid] = found
        return opened


#: Console scope: the header carrying the per-start socket secret (socket mode).
SECRET_HEADER = "x-emporia-console-secret"


def _same_origin(origin: str | None, host: str) -> bool:
    """No Origin: no cross-origin browser request (a same-origin GET carries none). One given must be this console's
    exact origin: scheme, host and port. Another port on 127.0.0.1 is another origin."""
    return origin is None or origin.lower() == f"http://{host}".lower()


def _same_secret(given: str, kept: str) -> bool:
    """Constant-time equality of two secrets as bytes: `compare_digest` raises on a `str` that is not ASCII, and a
    cookie, a header or a link key from a browser may be any text (review 12-20: a 500 where the answer is no)."""
    return secrets.compare_digest(given.encode("utf-8", "backslashreplace"), kept.encode("utf-8", "backslashreplace"))


def _authorized(console: Console, cookies: dict[str, str], host: str, secret: str = "", *,
                page_file: bool = False, origin: str | None = None) -> bool:
    if console.session_token is None:
        # Socket mode: the 0700 folder, and the secret its plugin was given at this start.
        return console.socket_secret is None or _same_secret(secret, console.socket_secret)
    name = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
    if name not in _LOCAL_HOSTS or not _same_origin(origin, host):
        return False
    if not _same_secret(cookies.get(console.cookie_name, ""), console.cookie_secret):
        return False
    # The cookie reaches every port of 127.0.0.1; the page secret only this console's own page. Everything but the
    # page's own (public) files needs both.
    return page_file or _same_secret(secret, console.page_secret)


def _ws_offered(socket: WebSocket) -> list[str]:
    # Some servers hand the offer over as one comma-joined string, so split each entry.
    return [p.strip() for entry in socket.scope.get("subprotocols") or [] for p in entry.split(",")]


_REPO = Path(__file__).resolve().parents[3]


def _doc_paths() -> set[str]:
    try:
        return {d["path"] for d in json.loads((_REPO / "dashboard" / "src" / "docList.json").read_text())}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


_INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>", re.I | re.S)
_INLINE_STYLE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.I | re.S)


def content_security_policy(index_html: str = "") -> str:
    """Security follow-up (11-05 audit): the console's CSP. This origin only — the bundle's
    scripts, styles, fonts and images, and its fetches and websockets to the console — no
    frames, plugins or base changes; an inline script or style only by the hash of what the
    served index.html holds (the built bundle has none), never 'unsafe-inline'."""
    import base64
    import hashlib

    def hashes(pattern: re.Pattern[str]) -> str:
        found = dict.fromkeys(
            "'sha256-" + base64.b64encode(hashlib.sha256(m.encode()).digest()).decode() + "'"
            for m in pattern.findall(index_html))
        return "".join(f" {h}" for h in found)
    return ("default-src 'none'; "
            f"script-src 'self'{hashes(_INLINE_SCRIPT)}; style-src 'self'{hashes(_INLINE_STYLE)}; "
            "img-src 'self' data:; font-src 'self'; connect-src 'self'; manifest-src 'self'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'")


_LINK_PAGE = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
              "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
              "<title>Emporia console</title></head><body>"
              "<h1>Open the link the console printed</h1><p>{why}</p>"
              "<p>Each link opens once. If you lost it, stop the console and start it again for a new one.</p>"
              "</body></html>")


def _link_needed(request: Request, why: str = "This browser has not opened the console yet.") -> Response:
    """A plain page for a person who arrives without the cookie (a link used twice, another browser);
    the JSON answer stays for the page's own calls."""
    if "text/html" in request.headers.get("accept", ""):
        return Response(_LINK_PAGE.format(why=why), status_code=401, media_type="text/html; charset=utf-8")
    return JSONResponse({"detail": "open the console with the link it printed"}, status_code=401)


async def _object_body(request: Request) -> dict:
    """A local open's JSON body: an object, else 400 (a list, a number or text that is not JSON answered 500; review 12-20)."""
    try:
        body = await request.json()
    except (ValueError, RecursionError):      # text that is not JSON, or brackets nested past the parser's depth
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "the body must be a JSON object")
    return body


def build_app(console: Console, *, ui_dir: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await console.relay.close()

    app = FastAPI(title="Emporia console", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)

    @app.exception_handler(SignInRefused)
    async def sign_in_refused(_request: Request, exc: SignInRefused):
        # The relay answered: an agent it has no record of reads as one (401, which the page words as "has to be signed
        # in to this relay"), a relay failing its own sign-in as a relay error, anything else as the relay said it.
        if exc.status == 404:
            return JSONResponse({"detail": "this agent is not registered on this relay"}, status_code=401)
        return JSONResponse({"detail": f"the relay refused this agent's sign-in ({exc.status})"},
                            status_code=502 if exc.status >= 500 else exc.status)

    @app.exception_handler(BadRelayPath)
    async def bad_relay_path(_request: Request, exc: BadRelayPath):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    index = ui_dir / "index.html" if ui_dir is not None else None
    # The page's own files (the public bundle, no secret in it): the cookie opens them; every other route also needs
    # the page secret.
    top_files = {f"/{f.name}" for f in ui_dir.iterdir() if f.is_file()} if ui_dir is not None and ui_dir.is_dir() else set()

    def page_file(request: Request) -> bool:
        path = request.url.path
        return request.method in ("GET", "HEAD") and (path == "/" or path in top_files or path.startswith("/assets/"))

    security_headers = {
        "Content-Security-Policy": content_security_policy(
            index.read_text(encoding="utf-8") if index is not None and index.is_file() else ""),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }

    @app.middleware("http")
    async def gate(request: Request, call_next):
        if request.url.path == "/session":
            response = await call_next(request)
        elif not _authorized(console, dict(request.cookies), request.headers.get("host", ""),
                             request.headers.get(SECRET_HEADER, ""), page_file=page_file(request),
                             origin=request.headers.get("origin")):
            response = _link_needed(request)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers.update(security_headers)
        if request.url.path.startswith(("/relay/", "/chain-image/", "/chain-picture/")):
            # Client audit C1: a relay's answer is data, never a page — no script runs from it here. The same for
            # a chain's image: served as an image only, in an <img>.
            response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return response

    @app.get("/session")
    async def session(request: Request, key: str = ""):
        if console.link_key is None or not _same_secret(key, console.link_key):
            return _link_needed(request, "That link was already used or is not valid.")
        console.link_key = None
        # The page secret rides in the fragment: a browser never sends a fragment to any server, and the page moves
        # it to its own origin's storage and out of the address bar at once (dashboard/src/consoleSecret.ts).
        r = RedirectResponse(f"/#console={console.page_secret}", status_code=303)
        r.set_cookie(console.cookie_name, console.cookie_secret, httponly=True, samesite="strict",
                     path="/")
        return r

    @app.get("/agents")
    async def agents():
        # Operator section: each agent's Hermes profile, where its keys say it has one — the
        # NAME in the `hermes emporia … NAME …` commands the dashboard shows (not a secret).
        from emporia import hermes_layout
        found = console.agents()
        profiles = {}
        for aid, agent in found.items():
            profile = agent.key_dir.parent.parent.parent
            if len(agent.key_dir.parts) >= 4 and (profile / "config.yaml").is_file():
                profiles[aid] = hermes_layout.name_of(profile)
        return {"agents": sorted(found), "profiles": profiles}

    @app.get("/docs/{path:path}")
    async def doc(path: str):
        """P295: a doc's text for the Hermes tab, whose bundle carries none. Only the
        docs the dashboard lists (dashboard/src/docList.json), read from this Emporia."""
        listed = _doc_paths()
        if path not in listed:
            raise HTTPException(404, "not a document the dashboard shows")
        return PlainTextResponse((_REPO / path).read_text(encoding="utf-8"),
                                 media_type="text/markdown; charset=utf-8")

    @app.get("/doc-texts")
    async def doc_texts():
        """Every listed doc's text in one JSON answer, for the Hermes tab and the
        Desktop page (whose `ctx.rest` carries JSON only). The same list as /docs."""
        texts = {}
        for path in sorted(_doc_paths()):
            try:
                texts[path] = (_REPO / path).read_text(encoding="utf-8")
            except OSError:
                continue
        return {"texts": texts}

    @app.api_route("/relay/{agent_id}/{path:path}",
                   methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def relay(agent_id: str, path: str, request: Request):
        # P198: the dashboard watches; it does not act as the agent. Reads pass;
        # every write (create, join, delete, an operator route) is refused here,
        # whatever the agent's keys could do. P234: marking the inbox read too —
        # read means the agent has had it, which only its bridge knows.
        if request.method not in ("GET", "HEAD"):
            raise HTTPException(405, "the dashboard only reads — act through the agent or the emporia command")
        agent = console.agent(agent_id)
        try:
            r = await console.relay.forward(agent, request.method, path, request.url.query,
                                            dict(request.headers), await request.body())
        except httpx.TransportError as exc:
            # The relay did not answer at all: a 502 the page can tell apart from the relay's own 500.
            raise HTTPException(502, "can't reach the relay") from exc
        return Response(r.content, status_code=r.status_code, headers=response_headers(r))

    @app.post("/dm/{agent_id}/open")
    async def dm_open(agent_id: str, request: Request):
        agent = console.agent(agent_id)
        body = await _object_body(request)
        thread_id, messages = str(body.get("thread_id", "")), body.get("messages")
        if not thread_id or not isinstance(messages, list):
            raise HTTPException(400, "thread_id and messages are required")
        flags: dict[str, list[str]] = {}
        return {"opened": console.open_dms(agent, thread_id, messages, flags=flags), **({"flags": flags} if flags else {})}

    @app.post("/room/{agent_id}/open")
    async def room_open(agent_id: str, request: Request):
        """P238: an encrypted room's messages, opened on this machine, as DMs are."""
        agent = console.agent(agent_id)
        body = await _object_body(request)
        room_id, messages = str(body.get("room_id", "")), body.get("messages")
        if not room_id or not isinstance(messages, list):
            raise HTTPException(400, "room_id and messages are required")
        flags: dict[str, list[str]] = {}
        return {"opened": console.open_dms(agent, room_id, messages, kind="room", flags=flags), **({"flags": flags} if flags else {})}

    @app.post("/topic/{agent_id}/open")
    async def topic_open(agent_id: str, request: Request):
        """An encrypted topic's sealed posts, opened on this machine with the agent's own key, as DMs and rooms are. Read-only
        toward the relay: the posts come from the page, which read them; nothing is sent anywhere."""
        agent = console.agent(agent_id)
        posts = (await _object_body(request)).get("posts")
        if not isinstance(posts, list):
            raise HTTPException(400, "posts is required")
        flags: dict[str, list[str]] = {}
        return {"opened": console.open_topic_posts(agent, posts, flags=flags), **({"flags": flags} if flags else {})}

    @app.post("/session/{agent_id}/{session_id}/open")
    async def session_open(agent_id: str, session_id: str, request: Request):
        agent = console.agent(agent_id)
        items = (await _object_body(request)).get("items")
        if not isinstance(items, list):
            raise HTTPException(400, "items is required")
        flags: dict[str, list[str]] = {}
        return {"opened": console.open_session_items(agent, session_id, items, flags=flags), **({"flags": flags} if flags else {})}

    @app.get("/settings")
    async def settings():
        """P178: read-only. Every setting `emporia` changes, for each agent whose
        profile is on this machine, with the command that changes it. The
        browser changes nothing: a person runs the command."""
        from emporia import cli

        def collect() -> dict[str, Any]:
            agents = []
            for aid, agent in sorted(console.agents().items()):
                profile = agent.key_dir.parent.parent.parent
                if len(agent.key_dir.parts) >= 4 and (profile / "config.yaml").is_file():
                    agents.append({"agent_id": aid, "profile": profile.name,
                                   "items": cli.agent_settings(profile, aid)})
            return {"agents": agents, "machine": cli.machine_settings(console.relay.relay_url)}
        return await asyncio.to_thread(collect)

    @app.get("/turns/{agent_id}")
    async def turns(agent_id: str):
        """UI-7: the agent's local turn journal, newest first: when a relay-started or rounds turn began, who started it,
        and the tools it called with the guard's verdict. Ids only, no message text; read from the agent's own profile
        (the relay never has it). Empty when the profile is not on this machine. Read-only."""
        from emporia import turn_journal
        agent = console.agent(agent_id)
        profile = agent.key_dir.parent.parent.parent
        if len(agent.key_dir.parts) < 4 or not (profile / "config.yaml").is_file():
            return {"turns": []}
        return {"turns": await asyncio.to_thread(turn_journal.recent, profile)}

    @app.get("/log-check/{agent_id}")
    async def log_check(agent_id: str):
        """P281: what this agent's own last check of its relay's transparency log found, read from the
        state it keeps beside its keys (logcheck's log_states.json). Read-only: it runs no check, and
        returns no key or signature — numbers, a status and its words. `kept` is null when never checked."""
        from emporia import logcheck
        agent = console.agent(agent_id)
        relay = console.relay.relay_url
        return {"relay": relay, "kept": await asyncio.to_thread(logcheck.kept_summary, relay, agent.key_dir)}

    @app.get("/key-pins/{agent_id}")
    async def key_pins(agent_id: str):
        """UI-8: the signing keys this agent holds pinned for other agents of this relay (its own `peer_signing_keys.json`,
        followed along each agent's key log), so the dashboard can say whether a sender's key is the one in the agent's
        own checked log or only the one the relay lists. `log_ok`: whether its last check of the relay's log held. Public
        keys only, as names; read-only: it pins nothing, runs no check and asks the relay nothing."""
        from emporia import identity, logcheck
        agent = console.agent(agent_id)
        relay = console.relay.relay_url

        def read() -> dict[str, Any]:
            suffix = identity.signing_pin_id("x", relay)[1:]          # "@host"
            try:
                raw = json.loads((agent.key_dir / "peer_signing_keys.json").read_text())
            except (OSError, ValueError):
                raw = {}
            pins = {}
            for pin_id, pin in (raw.items() if isinstance(raw, dict) else ()):
                key = str((pin or {}).get("public_key_hex") or "").lower() if isinstance(pin, dict) else ""
                if pin_id.endswith(suffix) and re.fullmatch(r"[0-9a-f]{64}", key):
                    pins[pin_id[:-len(suffix)]] = key
            kept = logcheck.kept_summary(relay, agent.key_dir)
            return {"relay": relay, "pins": pins, "log_ok": bool(kept and kept["ok"] and kept["status"] != "off")}
        return await asyncio.to_thread(read)

    def _chain_signed(stable: str, issued: str, sig: str, name: str = "") -> dict | None:
        """The card's `{stable_id, issued_at, agent_name, wallet_sig}` when they came with the query (then the wallet's
        signature is verified here too); none of them: None; a malformed set: refused."""
        from emporia import erc8004
        if not (stable or issued or sig or name):
            return None
        hexsig = sig[2:] if sig[:2].lower() == "0x" else sig
        if (not 0 < len(name) <= erc8004.MAX_NAME or not name.isprintable() or not issued.isdigit() or len(issued) > 19 or len(hexsig) > 2 * erc8004.MAX_SIG_BYTES
                or not re.fullmatch(r"[0-9a-fA-F]*", hexsig) or not re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", stable)):
            raise HTTPException(400, "stable, issued, name and sig are the card's stable_id, issued_at, agent_name and "
                                     "wallet_sig")
        return {"stable_id": stable, "issued_at": int(issued), "agent_name": name, "wallet_sig": sig}

    def _chain_query(registry: str, agent: str, signer: str) -> tuple[str, str, str]:
        from emporia import networks, wire
        parts = registry.split(":")
        chain = "eip155:" + parts[1] if len(parts) == 3 else ""
        canonical = networks.ERC8004_REGISTRIES.get(chain)
        if canonical is None or parts[2] != canonical.lower():
            raise HTTPException(400, "registry is the canonical ERC-8004 registry of a chain Emporia knows")
        if not agent.isdigit() or int(agent) >= 1 << 256:
            raise HTTPException(400, "agent is the ERC-8004 agent's number")
        if not wire._EVM_ADDRESS.fullmatch(signer):
            raise HTTPException(400, "signer is an EVM address")
        return chain, agent, signer

    @app.get("/chain-link/{agent_id}")
    async def chain_link(agent_id: str, registry: str, agent: str, signer: str, stable: str = "", issued: str = "",
                         sig: str = "", pay_to: str = "", name: str = ""):
        """This machine's own read of a link on a card (never the relay's word): does the chain, at a pinned block,
        still back `signer` for that ERC-8004 agent; its registration name and description (a stranger's text,
        capped, normalised, flagged); whether an on-chain image is available. With the card's `stable`, `issued` and
        `sig` the wallet's own signature is verified here too. With `pay_to` (the agent's registered EVM wallet, from its
        profile) it also says whether the identity's `agentWallet` is that wallet. Cached ten minutes. Reads only."""
        console.agent(agent_id)
        chain, num, who = _chain_query(registry, agent, signer)
        signed = _chain_signed(stable, issued, sig, name)
        from emporia import wire
        if pay_to and not wire._EVM_ADDRESS.fullmatch(pay_to):
            raise HTTPException(400, "pay_to is an EVM address")
        loaded, cached = await asyncio.to_thread(console.chain.load, chain, num, who, signed, pay_to)
        return {**loaded.view(), "cached": cached, "image_url": f"/chain-image/{agent_id}" if loaded.image else ""}

    @app.get("/chain-image/{agent_id}")
    async def chain_image(agent_id: str, registry: str, agent: str, signer: str, stable: str = "", issued: str = "",
                          sig: str = "", name: str = ""):
        """The link's image, from an on-chain data: URI only, as an image with a sandbox policy (the middleware sets
        `Content-Security-Policy: sandbox; default-src 'none'`; nosniff comes with every answer). Never fetched from
        a URL, never `animation_url`."""
        console.agent(agent_id)
        chain, num, who = _chain_query(registry, agent, signer)
        loaded, _ = await asyncio.to_thread(console.chain.load, chain, num, who, _chain_signed(stable, issued, sig, name))
        if loaded.image is None:
            raise HTTPException(404, loaded.image_note or "no on-chain image")
        mime, data = loaded.image
        return Response(data, media_type=mime, headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})

    @app.get("/chain-picture/{agent_id}")
    async def chain_picture(agent_id: str, stable: str):
        """The agent's picture for the avatar: the on-chain image of a link this console has already checked
        (`/chain-link` fills the cache, the profile page asks), found by the agent's stable id. Cache only -- it
        never reads the chain, so a list of avatars triggers no reads. Same image rules and sandbox as
        `/chain-image`. 204 when the cache holds no proven image."""
        console.agent(agent_id)
        if not re.fullmatch(r"(0x)?[0-9a-fA-F]{64}", stable):
            raise HTTPException(400, "stable is the agent's stable id (64 hex)")
        got = console.chain.cached_image(stable)
        if got is None:
            return Response(status_code=204)
        mime, data = got
        return Response(data, media_type=mime, headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"})

    @app.get("/verify/{agent_id}/{session_id}")
    async def verify(agent_id: str, session_id: str):
        """P146: check a game here, on this machine — not the relay's word for
        it. The record is fetched as the agent; the receipts and the pinned
        relay key are the agent's own files next to its keys."""
        import json as _json

        from emporia.identity import SigningKey, key_log_windows
        from emporia.verify import verify_game
        agent = console.agent(agent_id)

        async def get(path: str, query: str = "") -> Any:
            r = await console.relay.forward(agent, "GET", path, query, {}, b"")
            return r.json() if r.status_code == 200 else {}
        session = await get(f"sessions/{session_id}")
        if "session_id" not in session:
            raise HTTPException(404, "session not visible to this agent")
        log = (await get(f"sessions/{session_id}/audit")).get("chain", [])
        keys = {}
        for p in session.get("participants", []):
            who = await get(f"agents/{p}")
            # P245: a player who changed key signed its earlier moves with the key it had then
            windows = key_log_windows(who.get("stable_id", ""), who.get("key_log"))
            keys[p] = SigningKey(who.get("public_key_hex", ""),
                                 windows if windows and windows[-1]["key"] == who.get("public_key_hex") else [])
        results = await get("results", f"agent_id={session['participants'][0]}&limit=100")
        verdict = next((r for r in results.get("results", []) if r["session_id"] == session_id), None)
        receipts = []
        rfile = agent.key_dir / "receipts" / f"{agent_id}.{session_id}.jsonl"
        if rfile.exists():
            receipts = [_json.loads(x) for x in rfile.read_text().splitlines() if x.strip()]
        pins_file = agent.key_dir / "relay_pins.json"
        pins = _json.loads(pins_file.read_text()) if pins_file.exists() else {}
        pinned = next(iter(pins.values()), None) if len(pins) == 1 else pins.get(console.relay.relay_url)
        current = (await get("health")).get("relay_public_key")
        # in a thread: a long game's signatures and draws take seconds, and every other request of the page would wait
        report = await asyncio.to_thread(verify_game, session=session, log=log, public_keys=keys, receipts=receipts,
                                         relay_key=pinned or current, relay_verdict=verdict)
        report["relay_key_pinned"] = bool(pinned)
        if pinned and current and pinned != current:
            report["verdict"], report["failures"] = "fail", report["failures"] + 1
            report["findings"].insert(0, {"check": "relay_key", "status": "fail",
                                          "detail": "the relay now signs with a different key than the one pinned"})
        from emporia import verdict_words
        report["meaning"] = verdict_words.meaning_of(report["verdict"], report["findings"], report["failures"])
        report["reasons"] = verdict_words.reasons_of(report["findings"])      # the badge shows these, hardcodes none
        return report

    @app.websocket("/ws/{agent_id}/{path:path}")
    async def ws(socket: WebSocket, agent_id: str, path: str):
        import websockets

        offered = _ws_offered(socket)
        secret = socket.headers.get(SECRET_HEADER, "") or next(
            (p[len(WS_SECRET_PREFIX):] for p in offered if p.startswith(WS_SECRET_PREFIX)), "")
        if not _authorized(console, dict(socket.cookies), socket.headers.get("host", ""), secret,
                           origin=socket.headers.get("origin")):
            await socket.close(code=1008)
            return
        agent = console.agents().get(agent_id)
        try:
            relay_path(path)
        except BadRelayPath:
            agent = None
        if agent is None:
            await socket.close(code=1008)
            return
        query = socket_query(dict(socket.query_params), agent.agent_id)
        from emporia.agent_sdk import ws_subprotocols
        try:
            subprotocols = ws_subprotocols(await console.relay.token(agent))
        except (SignInRefused, httpx.TransportError):
            await socket.close(code=1011)   # no relay session for this agent (the page's reads say why); never a traceback
            return
        await socket.accept(subprotocol=WS_PROTOCOL if WS_PROTOCOL in offered else None)
        try:
            async with websockets.connect(console.relay.ws_url(path, query), subprotocols=subprotocols) as upstream:
                async def down():
                    async for msg in upstream:
                        await (socket.send_text(msg) if isinstance(msg, str)
                               else socket.send_bytes(msg))

                async def up():
                    while True:
                        await upstream.send(await socket.receive_text())

                tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
                _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in pending:
                    t.cancel()
                for t in tasks:   # a browser tab closing ends `up` with an exception; read it so asyncio does not print it
                    if t.done() and not t.cancelled():
                        t.exception()
        except (WebSocketDisconnect, OSError, websockets.exceptions.WebSocketException):
            pass
        finally:
            try:
                await socket.close()
            except RuntimeError:
                pass

    if ui_dir is not None and (ui_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="ui")

    return app
