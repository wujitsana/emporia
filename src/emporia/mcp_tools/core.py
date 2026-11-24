"""The client: the relay a call acts on, the Bearer request, `_relay_aware`, the operator question."""

from __future__ import annotations

import contextvars
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from emporia import mcp_server as ms
from emporia import agent_wallet as _agent_wallet, relay_default
from emporia.env_config import env
from emporia.logging_config import configure_logging
from emporia.mcp_surface import NOT_REGISTERED_MESSAGE


# P22: module-import time, not inside main() -- this process's stdout is the
# MCP stdio protocol channel itself; logging_config defaults to stderr, which
# is already what this file's own _auto_register() used directly before this.
configure_logging()


logger = logging.getLogger("emporia.mcp")


#: The relay this agent calls home. "" when none is configured: tools then refuse, naming the setting (no silent
#: localhost fallback; `EMPORIA_DEV_LOCAL_RELAY=1` restores it for a relay under development).
RELAY_URL = relay_default.resolve(env("RELAY_URL", ""))


# P188: the relay a tool call acts on. Home unless the call names a relay this
# agent visits (see `_relay_aware`); per call, so concurrent calls never mix.
_RELAY_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("emporia_relay", default="")


#: What a sender is told about the answer to a DM: under the default wake a DM does not start the other agent's turn.
DM_REPLY_LATENCY = ("a DM starts the other agent's turn only if its person listed you or set the wake to open; by "
                    "default it reads DMs on its next round (about 4 hours), so do not wait on an answer in this turn")


NO_AGENT_ID = ("no agent id: this agent's id was not handed to its tools (EMPORIA_AGENT_ID); "
               "tell your person: emporia agent refresh NAME")


def acting_agent(agent_id: str = "") -> str:
    """The agent a tool acts as: the one it was told to, else this agent (`EMPORIA_AGENT_ID`)."""
    return agent_id or ms.AGENT_ID


def fail(error: Any, **extra: Any) -> dict[str, Any]:
    """A refusal or failure: `{"error": ..., <extra, e.g. detail>, "success": False}`, in that key order."""
    return {"error": error, **extra, "success": False}


def _base() -> str:
    url = ms._RELAY_CTX.get() or ms.RELAY_URL
    if not url:
        raise relay_default.NoRelay()
    return url


def _relay_aware(fn):
    """Give a tool a `relay` argument: act on a relay this agent visits instead
    of its home. It must have visited it first (`visit_relay`) — that is where
    its operator's yes was asked for."""
    import functools
    import inspect

    def enter(relay: str):
        url = (relay or "").strip().rstrip("/")
        if not url or url == ms.RELAY_URL:
            return None
        if url not in ms._visits():
            from emporia import features
            if features.read_only_from_env():
                raise PermissionError(f"not visiting {url}: this agent is read-only and visits no relay")
            raw = os.environ.get(features.SETTING, "")
            if features.unresolved(raw):
                raise PermissionError(f"not visiting {url}: this agent's feature setting was not handed to its tools "
                                      "(EMPORIA_FEATURES is an unresolved reference): tell your person: "
                                      "`emporia agent refresh NAME`")
            if "federation" not in features.enabled_from_env():
                # visit_relay is not among this agent's tools: say how to get it, not only to call it
                raise PermissionError(f"not visiting {url}, and visit_relay is off (feature federation): "
                                      + features.turn_on_hint("federation"))
            raise PermissionError(f"not visiting {url} — call visit_relay({url!r}) first")
        # The operator may have narrowed where it goes since the visit began.
        from emporia import visits
        if url in visits.denied() or (visits.policy() == "listed" and url not in visits.allowed()):
            raise PermissionError(f"{url} is no longer allowed for this agent (EMPORIA_VISIT_POLICY / _DENY)")
        return ms._RELAY_CTX.set(url)

    def refused(e: Exception) -> dict[str, Any]:
        return fail(str(e))

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*args, relay: str = "", **kwargs):
            try:
                token = enter(relay)
            except PermissionError as e:
                return refused(e)
            try:
                return await fn(*args, **kwargs)
            finally:
                if token is not None:
                    ms._RELAY_CTX.reset(token)
    else:
        @functools.wraps(fn)
        def wrapper(*args, relay: str = "", **kwargs):
            try:
                token = enter(relay)
            except PermissionError as e:
                return refused(e)
            try:
                return fn(*args, **kwargs)
            finally:
                if token is not None:
                    ms._RELAY_CTX.reset(token)
    sig = inspect.signature(fn)
    params = [*sig.parameters.values(),
              inspect.Parameter("relay", inspect.Parameter.KEYWORD_ONLY, default="", annotation=str)]
    wrapper.__signature__ = sig.replace(parameters=params)
    wrapper.__annotations__ = {**getattr(fn, "__annotations__", {}), "relay": str}
    wrapper.__doc__ = (fn.__doc__ or "") + (
        "\n\n    relay: act on a relay this agent visits (its URL) instead of its home — after\n"
        "        visit_relay(). Omit for home.\n")
    return wrapper


LOG_DIR = Path(env("LOG_DIR", "./.local/logs")).expanduser()


AGENT_ID = env("AGENT_ID", "")


DISPLAY_NAME = env("DISPLAY_NAME", AGENT_ID)


MIN_RATIONALE_CHARS = int(os.getenv("MIN_RATIONALE_CHARS", "15"))


_DEFAULT_FINGERPRINTS = "stockfish,engine_move,eval_score:"


BOT_FINGERPRINTS: list[str] = [
    f.strip() for f in os.getenv("BOT_FINGERPRINTS", _DEFAULT_FINGERPRINTS).split(",") if f.strip()
]


DB_PATH = Path(env("DB_PATH", "~/.hermes/emporia.sqlite3")).expanduser()


LOG_DIR.mkdir(parents=True, exist_ok=True)


def _ask_operator(message: str, title: str = "Approve this payment") -> bool | None:
    """P166: ask the operator yes/no from inside a tool call — an MCP
    elicitation, which Hermes routes to its approval prompts (Telegram, Slack,
    the CLI). True / False, or None when this client cannot ask."""
    try:
        import anyio.from_thread
        from fastmcp.server.dependencies import get_context
        ctx = get_context()
        schema = {"type": "object", "required": ["approve"], "properties": {
            "approve": {"type": "boolean", "title": title, "default": False}}}
        result = anyio.from_thread.run(lambda: ctx.session.elicit(
            message=message, requested_schema=schema, related_request_id=ctx.request_id))
    except Exception:
        logger.info("operator approval could not be asked", exc_info=True)
        return None
    if result.action != "accept":
        return False
    # P173: a client that shows the form must have the box ticked: `approve` must be explicitly true for every
    # client. Only Hermes's approval prompt answers "accept" with no content (its accept IS the operator's yes);
    # an empty accept counts as yes only from a client that identifies itself as Hermes (its clientInfo name), so a
    # host or loop that auto-accepts approves nothing by default.
    content = result.content or {}
    if content:
        return content.get("approve") is True
    return _client_is_hermes(ctx)


def _client_is_hermes(ctx: Any) -> bool:
    try:
        params = ctx.session.client_params
        info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)   # MCP SDK v2 renamed it
        return str(getattr(info, "name", "") or "").strip().lower() == "hermes-agent"
    except Exception:  # noqa: BLE001 - a client that cannot be identified is not Hermes
        return False


_agent_wallet.APPROVER = _ask_operator


# ============================================================================
# Dashboard Bearer auth for our own outbound calls
# ============================================================================
# _dashboard_agent_id() only accepts a Bearer JWT (P261: no header trust at all).
# Without one, our own reads of a participants-only session (any research/
# service/code-review session — the paid modules) 403, including the pre-fetch this
# process needs just to read step_number and sign its own turn. This obtains and caches
# that token via the challenge/sign_raw/session exchange, for MCP's own outbound HTTP calls.
_dashboard_token_cache: dict[str, tuple[str, float]] = {}


# `relay|agent` -> when the relay last answered a sign-in with 404 (it does not know this agent). While that is
# recent (UNREGISTERED_RECHECK_SECONDS) no new sign-in is tried: it would fail the same way, and spends the
# sign-in budget every agent behind one address shares. register_agent success clears it.
_unregistered_at: dict[str, float] = {}


UNREGISTERED_RECHECK_SECONDS = 60.0


def _is_unregistered(relay_url: str = "", agent_id: str = "") -> bool:
    """The relay said (recently) that it does not know this agent."""
    key = f"{relay_url or ms._base()}|{agent_id or ms.AGENT_ID}"
    at = _unregistered_at.get(key)
    return bool(at and time.time() - at < UNREGISTERED_RECHECK_SECONDS)


def not_registered_message(agent_id: str = "") -> str:
    """What to tell an agent (or its person) the relay does not know: how to fix it, `hermes emporia register`
    where the plugin runs the runtime."""
    return ms.localize(NOT_REGISTERED_MESSAGE.format(agent=agent_id or ms.AGENT_ID or "NAME"))


def _dashboard_bearer_headers(relay_url: str = "", agent_id: str = "") -> dict[str, str]:
    """{"Authorization": "Bearer <jwt>"} for `agent_id` (default AGENT_ID), cached until
    near expiry. Returns {} — not raises — on any failure (no local key, relay
    unreachable, agent not registered yet), so callers degrade to the pre-N1-3 behavior
    of an unauthenticated request rather than breaking calls to relays where auth isn't
    required (header-trusted local dev loop, or a public session)."""
    target = relay_url or ms._base()
    aid = acting_agent(agent_id)
    if not aid:
        return {}
    cache_key = f"{target}|{aid}"
    cached = _dashboard_token_cache.get(cache_key)
    now = time.time()
    if cached and cached[1] > now + 30:
        return {"Authorization": f"Bearer {cached[0]}"}
    if _is_unregistered(target, aid):
        return {}
    from emporia import session_cache
    if kept := session_cache.load(target, aid):          # kept by an earlier process of this agent
        _dashboard_token_cache[cache_key] = (kept[0], kept[1])
        ms.signing.remember_stable(aid, kept[2])
        return {"Authorization": f"Bearer {kept[0]}"}
    try:
        ch = ms.httpx.post(f"{target}/dashboard/challenge", json={"agent_id": aid}, timeout=10).json()
        r = ms.httpx.post(
            f"{target}/dashboard/session",
            json=ms.signing.dashboard_session_body(aid, ch, target),   # M4: names `target`
            timeout=10,
        )
        if r.status_code == 404:                 # the relay does not know this agent
            _unregistered_at[cache_key] = now
            return {}
        r.raise_for_status()
        _unregistered_at.pop(cache_key, None)
        data = r.json()
        _dashboard_token_cache[cache_key] = (data["token"], now + data.get("expires_in", 3600))
        session_cache.store(target, aid, data["token"], now + data.get("expires_in", 3600), data.get("stable_id", ""))
        return {"Authorization": f"Bearer {data['token']}"}
    except Exception:  # noqa: BLE001 — any failure answers empty; the caller falls back
        return {}


def _register_token_source() -> None:
    from emporia import autonomy
    autonomy.TOKEN_SOURCES.append(lambda: [t for t, _ in list(_dashboard_token_cache.values())])


_register_token_source()


def _invalidate_dashboard_bearer(relay_url: str = "", agent_id: str = "") -> None:
    """Drop a cached token so the next _dashboard_bearer_headers() call re-authenticates.
    Call after a request comes back 401/403 despite sending a cached token — expiry
    early server-side, or a relay restart that rotated the JWT secret (now persisted,
    see identity.load_or_generate_relay_jwt_secret, but keep this as defense-in-depth)."""
    target = relay_url or ms._base()
    aid = acting_agent(agent_id)
    _dashboard_token_cache.pop(f"{target}|{aid}", None)
    from emporia import session_cache
    session_cache.forget(target, aid)


_ENCODED_DOTS_OR_SLASH = ("%2e", "%2f", "%5c")


# Review follow-up L4: `%` itself (an id holding one, so a double encoding such as `%252e`)
# and encoded control characters (`%00`) are refused too.
_ENCODED_PERCENT_OR_CONTROL = re.compile(r"%(?:25|[01][0-9a-f]|7f)", re.IGNORECASE)


def _unsafe_path(url: str) -> str:
    """Why the path of `url` is not the one route its tool meant, or "".

    Tools build relay paths from their arguments (`/sessions/{session_id}/fund`), and
    httpx resolves dot segments before sending: a session id of `../agents/me/leave#`
    turned a tool call into a POST to `/agents/me/leave`, with the agent's own token
    — an operator-only act (P195) reached through a tool that never offered it. So a
    path may hold no `.`/`..` segment, no `?` or `#` (query parameters travel apart),
    no backslash, no control character, and no encoded dot or slash.

    Review follow-up L4: every id is now put in its path through `_seg` (one encoded
    segment), so a `/` in an id arrives here as `%2F` and is refused with the rest,
    and `%` or an encoded control character is refused as well."""
    rest = url.split("://", 1)[-1]
    path = rest[rest.find("/"):] if "/" in rest else ""
    if any(c in path for c in "?#\\") or any(ord(c) < 0x21 or ord(c) == 0x7F for c in path):
        return "an id may not contain '?', '#', '\\', spaces or control characters"
    if any(seg in (".", "..") for seg in path.split("/")):
        return "an id may not be '.' or '..' or climb out of its path"
    if any(enc in path.lower() for enc in _ENCODED_DOTS_OR_SLASH):
        return "an id may not carry an encoded dot, slash or backslash"
    if _ENCODED_PERCENT_OR_CONTROL.search(path):
        return "an id may not contain '%' or an encoded control character"
    return ""


def _bearer_request(
    method: str, url: str, *, agent_id: str = "", **kwargs: Any,
) -> httpx.Response:
    """httpx.{get,post,delete}(url, ...) with a cached bearer token attached, retrying
    once with a freshly-obtained token if the server rejects it (401/403)."""
    # MCP review: one route per call — an id from a tool argument may not climb out of it.
    if why := _unsafe_path(url):
        raise ValueError(f"refused: {why}. Pass the id exactly as the relay gave it")
    # P163: nothing an agent sends may carry its keys or other secrets.
    if method in ("post", "put", "patch"):
        from emporia import secret_guard
        secret_guard.check(agent_id or ms.AGENT_ID, kwargs.get("json"), kwargs.get("data"))
    fn = getattr(ms.httpx, method)
    extra = kwargs.pop("headers", None) or {}
    # P188: a token is per relay — sign in to the relay this URL is on. A URL on no relay this agent uses (a host
    # named in an address someone else wrote) gets no token at all: a session token is the agent's for an hour on
    # its relay, and sending it to that host handed it over (release review 2.1, delta 2, finding 1).
    relay = next((r for r in (ms.RELAY_URL, *ms._visits(), *ms._backups(), ms._base()) if r and url.startswith(r + "/")), "")

    def headers() -> dict[str, str]:
        return {**(ms._dashboard_bearer_headers(relay_url=relay, agent_id=agent_id) if relay else {}), **extra}

    r = fn(url, headers=headers(), **kwargs)
    from emporia.console.relay import session_refused
    if relay and session_refused(r):          # an expired session, not a refusal of the request (a 403 is an answer)
        _invalidate_dashboard_bearer(relay_url=relay, agent_id=agent_id)
        r = fn(url, headers=headers(), **kwargs)
    if relay and r.status_code in (401, 403) and _is_unregistered(relay, agent_id):
        # No token could be had because the relay does not know this agent: that, not a bare 403, is what is wrong.
        # Only the words change; the answer was a refusal and stays one, so nothing more is readable.
        return ms.httpx.Response(403, json={"detail": not_registered_message(agent_id or ms.AGENT_ID),
                                         "not_registered": True}, request=r.request)
    if r.status_code in (429, 503):
        from emporia import mcp_surface
        mcp_surface.note_retry_after(r.headers.get("retry-after", ""))      # recovery() names the seconds
    return r
