"""Emporia tab of the Hermes dashboard: a proxy to the Emporia console (P126).

Imported by the Hermes dashboard process, under Hermes's interpreter, and
mounted at /api/plugins/emporia/. It imports nothing from Emporia: the work —
agent keys, signing in to the relay, opening DMs — happens in the Emporia
console, a separate process in Emporia's own venv, reached over a Unix socket
in a 0700 directory. No TCP port. See docs/local-console.md.

Console scope: one console per Hermes profile — the one Hermes scoped the request to
(`?profile=`, from the dashboard's profile switcher) — serving that profile's agents
only, and each start gets a secret on stdin that every request here presents.

Hermes authenticates every HTTP request here (its /api/ gate). WebSocket
upgrades it does not: it only checks the plugin is enabled, and leaves the credential to the
route, with no public helper for it. So the tab first asks ``POST /_ws_ticket`` (an ordinary
authenticated request) for a ticket: random, single-use, 30 s, bound to this profile. ``ws``
below accepts a socket only with such a ticket, offered in ``Sec-WebSocket-Protocol`` (never
the URL), and an Origin that is the dashboard's own, and refuses otherwise (fail closed):
before the handshake (a 403, the same for every refusal), and with a close code and a
reason once it passed. It never returns without one or the other. Nothing from Hermes's
private modules is imported.

Websockets reach this router only when it runs in the dashboard's own process. A
profile's plugin host (``plugins.isolation: host``, and every profile but the one the
dashboard was launched as) forwards plain requests only and refuses a socket itself,
with an HTTP 501 that uvicorn logs as "ASGI callable returned without completing
handshake". So ``/agents`` and ``/_hermes_profile`` say whether sockets are carried
(``sockets``), and the tab does not dial one where they are not: it polls.

One route is answered here, not by the console: ``/_hermes_stats``, the Stats view's Hermes
side — what the agent's Emporia conversations cost in model tokens, read read-only through
Hermes's storage interface (``hermes_state.SessionDB`` on 0.23.0 to 0.23.2), and the turn cap's count from this plugin's
own data. Aggregates only; the console's interpreter is not Hermes's, so it cannot read them.

Nothing is logged except the console's start; request and response bodies —
which include decrypted DMs — never are. Hermes's own credentials (cookie,
session token, Authorization, ticket) are never forwarded to the console.
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse, Response


def _plugin_sibling(name: str):
    """A neighbor file of the plugin, loaded by path (this module imports no package of Emporia)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"emporia_{name}_dash", Path(__file__).resolve().parent.parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _answer_for_hermes() -> None:
    """The `hermes_sdk` package has no `host.py`, and Hermes loads this file apart from the package: ask Hermes here
    for what the neighbor files read, above all the profile of this request, before any of them is loaded. As in
    `host.py`, an import that fails raises to the reader, which has the fallback."""
    if (Path(__file__).resolve().parent.parent / "host.py").is_file():
        return

    def get_secret(name: str, default: str = ""):
        try:
            from agent.secret_scope import get_secret as held
        except ImportError:
            raise
        return held(name, default)

    def current_secret_scope():
        try:
            from agent.secret_scope import current_secret_scope as held
        except ImportError:
            raise
        return held()

    def current_secret_scope_home():
        try:
            from agent.secret_scope import current_secret_scope_home as held
        except ImportError:
            raise
        return held()

    def hermes_home():
        try:
            from hermes_constants import get_hermes_home
        except ImportError:
            raise
        return get_hermes_home()

    def mkdir_under_hermes_home():
        try:
            from hermes_constants import mkdir_under_hermes_home as guarded
        except ImportError:
            raise
        return guarded

    def load_gateway_config():
        try:
            from gateway.config import load_gateway_config as load
        except ImportError:
            raise
        return load()

    def platform_registry():
        try:
            from gateway.platform_registry import platform_registry as registry
        except ImportError:
            raise
        return registry

    sys.modules["emporia_host"] = SimpleNamespace(
        get_secret=get_secret, current_secret_scope=current_secret_scope,
        current_secret_scope_home=current_secret_scope_home, hermes_home=hermes_home,
        mkdir_under_hermes_home=mkdir_under_hermes_home, load_gateway_config=load_gateway_config,
        platform_registry=platform_registry)


def _session_readers():
    """Whichever reader of session records this Hermes has: `(None, (get_hermes_home, SessionOrder, SessionQuery,
    SessionWindow, open_persistence_reader))` for the storage interface, else `(SessionDB, None)`. Raises ImportError when
    neither exists."""
    try:
        from hermes_constants import get_hermes_home
        from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow
        from persistence_assembly import open_persistence_reader
    except ImportError:
        from hermes_state import SessionDB
        return SessionDB, None
    return None, (get_hermes_home, SessionOrder, SessionQuery, SessionWindow, open_persistence_reader)


_answer_for_hermes()


#: The Hermes profile this request is for: Hermes scopes each plugin request to the `?profile=` its dashboard
#: asks for (the profile switcher), else its own.
_home, _make_folder, _plugin_data = (_c := _plugin_sibling("_common")).home, _c.make_folder, _c.plugin_data
_record_console, _stop_recorded_console = (_cr := _plugin_sibling("console_record")).record, _cr.stop_recorded
router = APIRouter()
log = logging.getLogger("emporia.dashboard_plugin")

CONFIG_NAME = "emporia.json"     # in <HERMES_HOME>/plugin-data/emporia/, written by `emporia setup agent`
_CONSOLE_START_S = 25.0
_DROP_HEADERS = {"host", "cookie", "authorization", "connection", "content-length",
                 "accept-encoding", "transfer-encoding", "upgrade", "te", "keep-alive"}
_WS_AUTH_PARAMS = {"ticket", "token", "internal", "profile"}

#: The socket's ticket: minted by an authenticated request, redeemed once by the upgrade.
WS_PROTOCOL = "emporia.v1"
WS_TICKET_PREFIX = "emporia.ticket."
WS_TICKET_TTL_S = 30.0
_WS_TICKETS_MAX = 256
_ws_tickets: dict[str, tuple[float, str]] = {}      # ticket -> (expires, profile home)


def _mint_ws_ticket(home: Path) -> str:
    now = time.monotonic()
    for t in [t for t, (exp, _) in _ws_tickets.items() if exp <= now]:
        del _ws_tickets[t]
    while len(_ws_tickets) >= _WS_TICKETS_MAX:      # a flood costs the oldest, never memory
        del _ws_tickets[next(iter(_ws_tickets))]
    ticket = secrets.token_urlsafe(32)
    _ws_tickets[ticket] = (now + WS_TICKET_TTL_S, str(home))
    return ticket


def _redeem_ws_ticket(ticket: str, home: Path) -> bool:
    """True once for a live ticket minted for this profile; a used, expired or foreign one is gone."""
    entry = _ws_tickets.pop(ticket, None)
    return entry is not None and entry[0] > time.monotonic() and entry[1] == str(home)


def _ws_origin_ok(socket: WebSocket) -> bool:
    """A browser names where the page came from; it must be the host it dialled (the dashboard's
    own). No Origin is not a browser, and the ticket is the credential there."""
    origin = socket.headers.get("origin")
    if origin is None:
        return True
    host = socket.headers.get("host", "")
    return bool(host) and urlsplit(origin).netloc.lower() == host.lower()


def _ws_authorized(socket: WebSocket) -> bool:
    # Some servers hand the offer over as one comma-joined string, so split each entry.
    offered = [p.strip() for entry in socket.scope.get("subprotocols") or [] for p in entry.split(",")]
    tickets = [p[len(WS_TICKET_PREFIX):] for p in offered if p.startswith(WS_TICKET_PREFIX)]
    if WS_PROTOCOL not in offered or len(tickets) != 1 or not _ws_origin_ok(socket):
        return False
    return _redeem_ws_ticket(tickets[0], _home())

#: Console scope: the header carrying a console's per-start secret (console.app.SECRET_HEADER).
SECRET_HEADER = "x-emporia-console-secret"


class _Console:
    """The console of one Hermes profile, as this dashboard started it."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.secret = ""
        self.relay_url = ""       # the relay it was started for: a moved agent gets a new console
        self.lock = asyncio.Lock()


#: Console scope: one console per Hermes profile home, each serving that profile's agents only,
#: each with its own secret. Before, one console served every profile under the Hermes root.
_consoles: dict[str, _Console] = {}


@atexit.register
def _stop_console() -> None:
    """Each console lives as long as the dashboard that started it."""
    for c in _consoles.values():
        if c.proc is not None and c.proc.poll() is None:
            c.proc.terminate()


def _config() -> dict:
    try:
        return json.loads((_plugin_data() / CONFIG_NAME).read_text())
    except (ImportError, OSError, ValueError, RuntimeError):      # RuntimeError: no profile is active
        return {}


#: A Unix socket's path must fit `sun_path`: 108 bytes with its NUL on Linux, 104 on macOS.
#: Stay under both, so a deep HERMES_HOME never starts a console that dies at once.
SUN_PATH_MAX = 100


def _sockets_carried() -> bool:
    """Whether Hermes carries a websocket to this router: only in the dashboard's own process.
    In a profile's plugin host (Hermes sets HERMES_PLUGIN_HOST_PROCESS there) it forwards plain
    requests only, and answers every socket with a 501 before it reaches this router."""
    return os.environ.get("HERMES_PLUGIN_HOST_PROCESS") != "1"


def _private_dir(path: Path) -> bool:
    """Make `path` a 0700 folder of this user, or say it cannot be one (someone else's, a link)."""
    try:
        _make_folder(path)      # never brings back a deleted profile home; the chmod below makes it 0700
        st = path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            return False
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(path, 0o700)
        return True
    except OSError:
        return False


def _short_socket(home: Path) -> Path:
    """A short socket path for this profile's console, for when the configured one is too long:
    `$XDG_RUNTIME_DIR/emporia-console/<hash>/console.sock`, else
    `<tmp>/emporia-console-<uid>/<hash>/console.sock`, each folder 0700 and this user's own.
    The hash names the profile home, so each profile keeps a console of its own."""
    tag = hashlib.sha256(os.fsencode(str(home))).hexdigest()[:16]
    roots = []
    xdg = os.environ.get("XDG_RUNTIME_DIR", "")
    if xdg and os.path.isabs(xdg):
        roots.append(Path(xdg) / "emporia-console")
    roots.append(Path(tempfile.gettempdir()) / f"emporia-console-{os.getuid()}")
    for root in roots:
        sock = root / tag / "console.sock"
        if len(os.fsencode(str(sock))) <= SUN_PATH_MAX and _private_dir(root):
            return sock
    raise RuntimeError("no private folder with a short enough path for the Emporia console's socket")


def _socket() -> Path:
    """This profile's console socket: the configured folder (`runtime_dir`, else plugin-data),
    or, when that path is past the AF_UNIX limit, a short private one (`_short_socket`)."""
    runtime = _config().get("runtime_dir") or _plugin_data(_home()) / "console"
    sock = Path(runtime) / "console.sock"
    if len(os.fsencode(str(sock))) <= SUN_PATH_MAX:      # the path as bound and dialled
        return sock
    return _short_socket(_home())


def _transport(sock: Path) -> httpx.AsyncBaseTransport:
    return httpx.AsyncHTTPTransport(uds=str(sock))


async def _console_up(sock: Path, secret: str) -> bool:
    if not secret or not sock.exists():
        return False
    try:
        async with httpx.AsyncClient(transport=_transport(sock), timeout=3) as c:
            return (await c.get("http://console/agents", headers={SECRET_HEADER: secret})).status_code == 200
    except httpx.HTTPError:
        return False


class NotSetUp(RuntimeError):
    """This profile has no Emporia agent yet: the tab says how to make one (P296)."""


def _relay_url() -> str:
    """The relay this profile's setup recorded. No silent localhost guess: whatever listens there is not
    necessarily the relay the person chose."""
    url = str(_config().get("relay_url") or "").strip()
    if not url or "${" in url:
        raise NotSetUp("no relay is configured for this profile — run `hermes emporia setup` "
                       "(or `hermes emporia agent refresh NAME`)")
    return url


async def _ensure_console() -> tuple[Path, str]:
    """This profile's console socket and its secret, starting the console first if it is not
    running (or was not started by this dashboard: its secret is unknown here)."""
    home = _home()
    console = _consoles.setdefault(str(home), _Console())
    sock = _socket()
    wanted = _relay_url()
    if console.relay_url == wanted and await _console_up(sock, console.secret):
        return sock, console.secret
    async with console.lock:
        if console.relay_url == wanted and await _console_up(sock, console.secret):
            return sock, console.secret
        cfg = _config()
        if not cfg.get("python"):
            raise NotSetUp("Emporia is not set up in this profile — run `hermes emporia setup`")
        if console.proc is not None and console.proc.poll() is None:
            console.proc.terminate()
            # Wait for it to go: on exit it removes its socket path, which the new console is about to use.
            try:
                await asyncio.to_thread(console.proc.wait, 5)
            except subprocess.TimeoutExpired:
                console.proc.kill()
                await asyncio.to_thread(console.proc.wait, 5)
        runtime = sock.parent
        if not _private_dir(runtime):
            raise RuntimeError(f"the console's folder {runtime} is not this user's own 0700 folder")
        await asyncio.to_thread(_stop_recorded_console, runtime, sock)
        # Console scope: this profile only (never --hermes-root), and a fresh secret, given on
        # stdin — not in its arguments (anyone on the machine reads those) or environment.
        argv = [cfg["python"], "-m", "emporia.console", "--uds", str(sock),
                "--relay-url", wanted, "--profile", str(home)]
        # Only what the console needs: no Hermes secrets in its environment, and
        # no .env merged into it either (it is told everything it needs).
        env = {k: v for k, v in os.environ.items()
               if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE")}
        env["EMPORIA_NO_DOTENV"] = "1"
        secret = secrets.token_urlsafe(32)
        log_file = open(runtime / "console.log", "ab")
        console.proc = subprocess.Popen(argv, env=env, stdout=log_file, stderr=log_file,
                                        stdin=subprocess.PIPE, start_new_session=True)
        try:
            console.proc.stdin.write((secret + "\n").encode())
            console.proc.stdin.flush()
            console.proc.stdin.close()
        except OSError:
            pass                                   # it exited at once; its log says why
        _record_console(runtime, console.proc.pid, sock)
        console.secret = secret
        console.relay_url = wanted
        log.info("Emporia: started the console for %s (pid %s)", home.name, console.proc.pid)
        deadline = asyncio.get_running_loop().time() + _CONSOLE_START_S
        while asyncio.get_running_loop().time() < deadline:
            if await _console_up(sock, secret):
                return sock, secret
            if console.proc.poll() is not None:
                break
            await asyncio.sleep(0.25)
        raise RuntimeError(f"the Emporia console did not start; see {runtime / 'console.log'}")


async def _close(socket: WebSocket, code: int, reason: str = "") -> None:
    """End a socket with a close code, before or after the handshake. Never leave it untouched:
    uvicorn logs a socket the route returns from without either as an incomplete handshake."""
    from starlette.websockets import WebSocketState
    try:
        if socket.application_state == WebSocketState.CONNECTED:
            await socket.close(code=code, reason=reason[:120])
        elif socket.application_state == WebSocketState.CONNECTING:
            await socket.close(code=code)            # before accept: a 403 handshake answer
    except RuntimeError:
        pass                                         # the client went first


@router.websocket("/ws/{path:path}")
async def ws(socket: WebSocket, path: str):
    try:
        authorized = _ws_authorized(socket)
    except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
        authorized = False                                    # fail closed
    if not authorized:
        # Before accept: the same 403 for every refusal, so it says nothing about the plugin.
        await _close(socket, 1008)
        return
    try:
        sock, secret = await _ensure_console()
    except Exception as e:                                    # noqa: BLE001 — an unreachable console is reported to the tab over the socket, never raised; not set up, no console, no folder
        # The credential passed: accept, then say why, with a close code the tab can read.
        await socket.accept(subprotocol=WS_PROTOCOL)
        await _close(socket, 1011, f"the Emporia console is not running: {e}")
        return
    query = urlencode([(k, v) for k, v in socket.query_params.multi_items()
                       if k not in _WS_AUTH_PARAMS])
    uri = f"ws://console/ws/{path}" + (f"?{query}" if query else "")
    await socket.accept(subprotocol=WS_PROTOCOL)
    code, reason = 1000, ""
    try:
        import websockets
        async with websockets.unix_connect(str(sock), uri=uri,
                                           additional_headers={SECRET_HEADER: secret}) as upstream:
            async def down():
                async for msg in upstream:
                    await (socket.send_text(msg) if isinstance(msg, str) else socket.send_bytes(msg))

            async def up():
                while True:
                    await upstream.send(await socket.receive_text())

            tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            # The console's own close code and reason, passed on (a refused room, a finished game).
            if upstream.close_code is not None:
                code, reason = upstream.close_code, upstream.close_reason or ""
    except Exception:  # noqa: BLE001 — any socket failure closes the socket with a code the tab can read
        code, reason = 1011, "the console's socket failed"
    finally:
        if code in (1005, 1006, 1015):                        # codes no endpoint may send
            code = 1000
        await _close(socket, code, reason)


@router.post("/_ws_ticket")
async def ws_ticket():
    """A ticket for one socket in this profile. Hermes's gate has already authenticated the call."""
    return JSONResponse({"ticket": _mint_ws_ticket(_home())}, headers={"Cache-Control": "no-store"})


@router.get("/_hermes_profile")
async def hermes_profile(request: Request):
    """P227: the Hermes profile this tab is open in — Hermes adds ?profile= to
    a request from any profile but the one the dashboard was launched as — so
    the tab views as that profile's agent rather than the first one listed."""
    name = request.query_params.get("profile", "").strip()
    if not name:
        home = Path(os.getenv("HERMES_HOME", "")).expanduser()
        found = _c.profile_paths.of(home)
        name = "" if found.is_root else found.name
    return JSONResponse({"profile": name, "sockets": _sockets_carried()}, headers={"Cache-Control": "no-store"})


#: The bridge's conversation ids: `emporia:<agent>:<utc date>T<time>` (no topic),
#: `emporia:<agent>:<kind>:<id>:<utc date>T<time>` for a DM, room, agora or post, and `emporia:<agent>:session:<id>`
#: for a game (conversations.choose). The time is when the conversation began; an older id has the date alone or none.
_DAY_SUFFIX = re.compile(r":\d{4}-\d{2}-\d{2}(T\d{6})?$")
_CONVERSATION_KINDS = ("session", "dm", "room", "agora")
_AGENT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]")     # the relay's own rule
_PAGE = 200
_MAX_SESSIONS = 5000
_DAY = 86400


class _SessionRows:
    """Read-only pages of Hermes's session records, whichever reader this Hermes has: the storage interface
    (`persistence_assembly.open_persistence_reader`, Hermes 0.23.3 and later) or, for 0.23.0 to 0.23.2, the
    `hermes_state.SessionDB` it replaced (a shim until 0.27). Raises ImportError when neither exists."""

    def __init__(self) -> None:
        session_db, storage = _session_readers()
        if session_db is not None:
            db = session_db(read_only=True)
            self._list = lambda source, limit, offset: db.list_sessions_rich(
                source=source, limit=limit, offset=offset, include_children=True, include_archived=True,
                include_hidden=True, project_compression_tips=False, compact_rows=True)
            self.close = db.close
            return
        get_hermes_home, SessionOrder, SessionQuery, SessionWindow, open_persistence_reader = storage
        context = open_persistence_reader(get_hermes_home())
        handle = context.__enter__()

        def list_rows(source: str, limit: int, offset: int) -> list[dict]:
            query = SessionQuery(sources=(source,), include_children=True, include_archived=True,
                                 include_hidden=True, project_compression_tips=False,
                                 order=SessionOrder.STARTED_AT)
            entries = handle.sessions.list_sessions(query, SessionWindow(limit=limit, offset=offset),
                                                    compact_rows=True)
            return [entry.as_list_row() for entry in entries]
        self._list = list_rows
        self.close = lambda: context.__exit__(None, None, None)

    def page(self, source: str, limit: int, offset: int) -> list[dict]:
        return self._list(source, limit, offset)


def _model_cost(agent: str, days: int, now: float) -> dict:
    """What `agent`'s Emporia conversations cost in model tokens over `days`, from this
    profile's Hermes session records — read through Hermes's storage interface
    (read-only; `hermes_state.SessionDB` on Hermes 0.23.0 to 0.23.2). Aggregates only: no title, preview or
    message leaves this function. The same figure as `standing(view="stats")` / `emporia stats NAME`."""
    out: dict = {"available": False, "usd": 0.0, "tokens": 0, "sessions": 0, "by_kind": {},
                 "included_sessions": 0, "included_tokens": 0, "included_providers": [],
                 "days": days, "source": "hermes"}
    providers: set[str] = set()
    since = now - days * _DAY
    prefix = f"emporia:{agent}"
    by_kind: dict[str, dict] = {}
    try:
        db = _SessionRows()
    except ImportError:
        out["reason"] = "Hermes's session records are not readable here"
        return out
    except Exception:  # noqa: BLE001 — unreadable session records are reported as a reason in the result
        out["reason"] = "this profile has no Hermes session records yet"
        return out
    try:
        offset, done = 0, False
        while not done and offset < _MAX_SESSIONS:
            rows = db.page("emporia", _PAGE, offset)
            for row in rows:
                started = float(row.get("started_at") or 0)
                if started < since:            # newest first: the rest are older
                    done = True
                    break
                chat = str(row.get("chat_id") or "")
                if chat != prefix and not chat.startswith(prefix + ":"):
                    continue
                rest = _DAY_SUFFIX.sub("", chat[len(prefix):]).lstrip(":")
                head = rest.split(":", 1)[0]
                kind = head if head in _CONVERSATION_KINDS else ("main" if not rest else "other")
                cost = row.get("actual_cost_usd")
                tokens = int(row.get("input_tokens") or 0) + int(row.get("output_tokens") or 0)
                # Hermes marks a session a subscription pays for `cost_status = 'included'`: counted apart,
                # never as money (it counts against the subscription's limits instead).
                included = str(row.get("cost_status") or "").strip().lower() == "included"
                usd = 0.0 if included else float(cost if cost is not None else row.get("estimated_cost_usd") or 0)
                k = by_kind.setdefault(kind, {"usd": 0.0, "sessions": 0})
                k["usd"] += usd
                k["sessions"] += 1
                out["usd"] += usd
                out["tokens"] += tokens
                out["sessions"] += 1
                if included:
                    out["included_sessions"] += 1
                    out["included_tokens"] += tokens
                    providers.add(str(row.get("billing_provider") or "").strip() or "subscription")
            if len(rows) < _PAGE:
                done = True
            offset += _PAGE
    except Exception:  # noqa: BLE001 — unreadable session records are reported as a reason in the result
        out.update({"usd": 0.0, "tokens": 0, "sessions": 0, "included_sessions": 0, "included_tokens": 0,
                    "included_providers": [], "reason": "Hermes's session records could not be read"})
        return out
    finally:
        db.close()
    out["by_kind"] = {k: {"usd": round(v["usd"], 4), "sessions": v["sessions"]} for k, v in by_kind.items()}
    out["usd"] = round(out["usd"], 4)
    out["included_providers"] = sorted(providers)
    out["available"] = True
    return out


def _turns_used(now: float) -> int | None:
    """Relay-started turns in the last 24 hours: the turn cap's own counter, in this plugin's
    data (`turn_cap.py`). None when it cannot be read here."""
    try:
        data = json.loads((_plugin_data() / "turns.json").read_text())
    except FileNotFoundError:
        return 0
    except (ImportError, OSError, ValueError, RuntimeError):
        return None
    turns = data.get("turns") if isinstance(data, dict) else None
    return sum(1 for t in (turns or []) if isinstance(t, (int, float)) and now - t < _DAY)


def _moves_waited(now: float) -> int:
    """Game moves the turn cap held back today (UTC): the cap's alert entry in this plugin's data."""
    try:
        entry = json.loads((_plugin_data() / "alerts.json").read_text()).get("turn_cap") or {}
        return int(entry.get("moves_waited", 0)) if entry.get("day") == time.strftime("%Y-%m-%d", time.gmtime(now)) else 0
    except Exception:  # noqa: BLE001 — a hint only
        return 0


#: The rounds job's name (`emporia.rounds.JOB_NAME`; this module imports nothing of Emporia) and how Hermes prints a
#: job in `cron list` and a run in `cron runs`. Read-only: only those two commands are ever called here.
_ROUNDS_JOB = "Emporia — rounds"
_JOB_ID_LINE = re.compile(r"^\s*([0-9a-f]{8,32})\s+\[([^\]]+)\]\s*$")
_JOB_NAME_LINE = re.compile(r"^\s+Name:\s*(.*?)\s*$")
_RUN_LINE = re.compile(r"^(?P<id>[0-9a-f]{6,64})\s+(?P<status>\w+)\s+(?:delivery=(?P<delivery>.*?)\s+)?job=(?P<job>[0-9a-f]+)\s+(?:source=\S+\s+)?(?P<at>\d{4}-\d\d-\d\dT\S+)\s*$")
_BAD_RUN_STATES = ("failed", "unknown")
_ROUNDS_TTL = 60.0
_rounds_cache: dict = {"at": 0.0, "value": None, "home": None}      # keyed by the profile it answered for


def _undelivered(delivery: str | None) -> bool:
    """Hermes 1.0's `delivery=` field says NOT delivered; absent on older Hermes (then False)."""
    return re.sub(r"\x1b\[[0-9;]*m", "", delivery or "").strip() == "NOT delivered"


def _plain(text: str, limit: int = 160) -> str:
    clean = re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _hermes_cron(*args: str) -> str:
    import shutil
    hermes = os.environ.get("EMPORIA_HERMES_BIN", "").strip() or shutil.which("hermes")
    if not hermes:
        raise OSError("no hermes on PATH")
    env = _c.base_env()          # the plugin's one allowlist: no provider key of this process reaches the child
    out = subprocess.run([hermes, "cron", *args], capture_output=True, text=True, timeout=25, check=True,
                         stdin=subprocess.DEVNULL, env=env)
    return out.stdout


def _rounds_status() -> dict:
    """The rounds job of this profile and what its last runs did, from `hermes cron list` and `hermes cron runs`
    (read-only; cached a minute). {"on": bool, "state", "last": {status, at, note}|None, "last_failure": ...|None,
    "error"?}. A failure's note is the first line of Hermes's error text, control characters removed and clipped."""
    import time
    now = time.time()
    here = str(_home())
    if _rounds_cache["value"] is not None and _rounds_cache["home"] == here and now - _rounds_cache["at"] < _ROUNDS_TTL:
        return _rounds_cache["value"]
    out: dict = {"on": False, "state": "", "last": None, "last_failure": None}
    try:
        job_id, state, cur = "", "", None
        for line in _hermes_cron("list", "--all").splitlines():
            m = _JOB_ID_LINE.match(line)
            if m:
                cur = (m.group(1), m.group(2).strip())
                continue
            n = _JOB_NAME_LINE.match(line)
            if n and cur and n.group(1) == _ROUNDS_JOB and not job_id:
                job_id, state = cur
        if job_id:
            rows: list[dict] = []
            for line in _hermes_cron("runs", job_id, "--limit", "30").splitlines():
                m = _RUN_LINE.match(line)
                if m:
                    rows.append({"status": m["status"].lower(), "job": m["job"], "at": m["at"], "note": "",
                                 "undelivered": _undelivered(m["delivery"])})
                elif rows and line.strip() and line[:1].isspace() and not rows[-1]["note"]:
                    rows[-1]["note"] = _plain(line)
            rows = [r for r in rows if r["job"] == job_id and r["status"] != "claimed"]
            pick = lambda r: None if r is None else {k: r[k] for k in ("status", "at", "note")} | (
                {"undelivered": True} if r["undelivered"] else {})
            out.update({"on": True, "state": state, "last": pick(rows[0] if rows else None),
                        "last_failure": pick(next((r for r in rows if r["status"] in _BAD_RUN_STATES), None))})
    except Exception:  # noqa: BLE001 — a view must never break the page
        out["error"] = "the rounds job could not be read here"
    _rounds_cache.update({"at": now, "value": out, "home": here})
    return out


@router.get("/_hermes_stats")
async def hermes_stats(request: Request):
    """Stats view: the Hermes side of an agent's figures — model cost per Emporia
    conversation and relay-started turns — which the relay cannot know. Read-only,
    aggregates only; the relay side the tab reads from the relay itself."""
    import time
    agent = request.query_params.get("agent", "").strip()
    if not _AGENT_ID.fullmatch(agent):
        return JSONResponse({"detail": "agent is required"}, status_code=400, headers={"Cache-Control": "no-store"})
    try:
        days = max(1, min(int(request.query_params.get("days", "30")), 365))
    except ValueError:
        days = 30
    now = time.time()
    model = await asyncio.to_thread(_model_cost, agent, days, now)
    rounds = await asyncio.to_thread(_rounds_status)
    return JSONResponse({"agent_id": agent, "model": model, "turns_24h": _turns_used(now),
                         "game_moves_waited_today": _moves_waited(now), "rounds": rounds},
                        headers={"Cache-Control": "no-store"})


def _stale_runtime_notice() -> str:
    """money_guard's one check, loaded by path (this module imports no package of Emporia)."""
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "money_guard.py"
    spec = importlib.util.spec_from_file_location("emporia_money_guard", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.stale_runtime_notice()


@router.get("/_runtime_notice")
async def runtime_notice():
    """A banner for the tab when the runtime is older than the plugin: text only, nothing is fetched or run."""
    try:
        notice = await asyncio.to_thread(_stale_runtime_notice)
    except Exception:  # noqa: BLE001 — a failed notice look answers no notice
        notice = ""
    return JSONResponse({"stale": bool(notice), "message": notice}, headers={"Cache-Control": "no-store"})


def _notices_module():
    """notices.py, loaded by path (this module imports no package of Emporia)."""
    return _plugin_sibling("notices")


_NOTICES_TTL = 120.0
_notices_cache: dict = {"at": 0.0, "value": None, "home": None}     # keyed by the profile it answered for


def _notices_now() -> list[dict]:
    """The notices that hold now, the same list `hermes emporia notices status` prints and the optional daily
    message sends: [{"id", "text"}], fixed texts. Read-only (it fetches nothing, installs nothing, writes no state).
    The two look-ups that start a process (a reply waiting, the relay's update note) are cached for two minutes."""
    now = time.time()
    here = str(_home())
    if _notices_cache["value"] is not None and _notices_cache["home"] == here and now - _notices_cache["at"] < _NOTICES_TTL:
        return _notices_cache["value"]
    mod = _notices_module()
    home = mod._home()
    has_rounds = mod.rounds_on(home)
    waited_s = None
    if has_rounds is False:
        d = mod._peek("waiting", home)
        waited_s = d.get("wait_s") if d else None
    inbox = mod._peek("inbox", home)
    found = mod.collect(home, probe=False, waited_s=waited_s, has_rounds=has_rounds,
                        relay_note=bool(inbox and (inbox.get("by_type") or {}).get(mod.RELAY_NOTE_FRAME)),
                        payments=(inbox or {}).get("payments"),
                        rounds_problem=mod.rounds_trouble(home))
    value = [{"id": n["id"], "text": n["text"]} for n in found]
    _notices_cache.update({"at": now, "value": value, "home": here})
    return value


@router.get("/_notices")
async def notices_now():
    """The tab's one notices area: stale runtime or newer plugin, game moves that waited today, replies waiting, the
    rounds paused or failing, a command stopped at a person check, a game lost on the clock.
    Text only and read-only (the dashboard is visibility-only: nothing here acts)."""
    try:
        found = await asyncio.to_thread(_notices_now)
    except Exception:  # noqa: BLE001 — a failed look answers no notices
        found = []
    return JSONResponse({"notices": found}, headers={"Cache-Control": "no-store"})


_PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def _other_agent_profiles(home: Path) -> list[str]:
    """The machine's other Hermes profiles set up as Emporia agents (their tab settings exist):
    names only — no key, .env or console of theirs is read."""
    root = _c.profile_paths.of(home).root
    found = sorted(s.parents[2].name for s in (root / "profiles").glob(f"*/plugin-data/emporia/{CONFIG_NAME}"))
    return [n for n in found if _PROFILE_NAME.fullmatch(n) and root / "profiles" / n != home]


@router.get("/agents")
async def agents():
    """Console scope: this profile's console answers for its own agents only. The tab's profile
    picker (P234) switches Hermes to another agent's profile, so it is also told the names of
    the other agent profiles here — after this profile's own, which it asks the relay through."""
    try:
        sock, secret = await _ensure_console()
    except RuntimeError as e:
        return JSONResponse({"detail": str(e), "setup_needed": isinstance(e, NotSetUp)}, status_code=503,
                            headers={"Cache-Control": "no-store"})
    async with httpx.AsyncClient(transport=_transport(sock), timeout=30) as c:
        r = await c.get("http://console/agents", headers={SECRET_HEADER: secret})
    if r.status_code != 200:
        return Response(r.content, status_code=r.status_code, headers={"Cache-Control": "no-store"})
    own = [str(a) for a in (r.json().get("agents") or [])]
    others = [n for n in _other_agent_profiles(_home()) if n not in own]
    return JSONResponse({"agents": own + others, "sockets": _sockets_carried()},
                        headers={"Cache-Control": "no-store"})


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(path: str, request: Request):
    try:
        sock, secret = await _ensure_console()
    except RuntimeError as e:
        return JSONResponse({"detail": str(e), "setup_needed": isinstance(e, NotSetUp)}, status_code=503,
                            headers={"Cache-Control": "no-store"})
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in _DROP_HEADERS and not k.lower().startswith("x-hermes")
               and k.lower() != SECRET_HEADER}
    headers[SECRET_HEADER] = secret
    query = urlencode([(k, v) for k, v in request.query_params.multi_items()
                       if k != "profile"])
    async with httpx.AsyncClient(transport=_transport(sock), timeout=180) as c:
        r = await c.request(request.method, f"http://console/{path}" + (f"?{query}" if query else ""),
                            headers=headers, content=await request.body())
    out = {k: v for k, v in r.headers.items()
           if k.lower() in ("content-type", "content-disposition", "content-security-policy",
                            "x-content-type-options")}   # the console's own policy reaches the tab (client audit C1)
    out["Cache-Control"] = "no-store"
    return Response(r.content, status_code=r.status_code, headers=out)
