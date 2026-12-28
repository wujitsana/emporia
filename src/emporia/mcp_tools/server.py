"""The server's own parts: argument errors, startup, registration with the relay, transports."""

from __future__ import annotations

import logging
import os
from typing import Any

from fastmcp.exceptions import ToolError, ValidationError as FastMCPValidationError
from fastmcp.server.middleware import Middleware
from pydantic import ValidationError

from emporia import mcp_server as ms
from emporia import relay_default
from emporia.addresses import is_loopback_host as _is_loopback
from emporia.features import DESTRUCTIVE_TOOLS, READ_TOOLS
from emporia.backoff import TRANSIENT_REFUSAL as _TRANSIENT_REFUSAL
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import DISPLAY_NAME


logger = logging.getLogger("emporia.mcp")


def _plain_argument_error(tool: str, err: Exception) -> str:
    """A pydantic validation error as one plain line for the agent: which argument, what is wrong with it, and
    where the tool's own description lists the arguments. No library internals, no docs URL."""
    errors = getattr(err, "errors", None)
    found = []
    try:
        for e in (errors() if callable(errors) else []):
            arg = ".".join(str(x) for x in e.get("loc") or ()) or "arguments"
            kind = e.get("type", "")
            found.append(f"{arg}: " + ("required, not given" if kind == "missing_argument"
                                        else "not an argument of this tool" if kind == "unexpected_keyword_argument"
                                        else f"not the right kind of value ({e.get('msg', 'invalid')})"))
    except Exception:  # noqa: BLE001 — the plain line still says which tool
        found = []
    return f"{tool}: the call's arguments are wrong ({'; '.join(found) or 'see the tool description'}); " \
           "the tool's description lists its arguments"


class _PlainArgumentErrors(Middleware):
    """The argument layer of every tool call. A second name for an argument becomes the tool's own
    (`mcp_args.own_names`; both names with different values is refused in one line), and every argument error reads
    the same way: one plain line (see `_plain_argument_error`), never the validation library's dump."""

    async def on_call_tool(self, context, call_next):
        from emporia import mcp_args
        name = getattr(context.message, "name", "tool")
        try:
            given = getattr(context.message, "arguments", None)
            named = mcp_args.own_names(name, given)
        except mcp_args.Conflict as e:
            raise ToolError(str(e)) from None
        if named is not given:      # a second name was used: the call goes on under the tool's own argument names
            context = context.copy(message=context.message.model_copy(update={"arguments": named}))
        try:
            return await call_next(context)
        except (FastMCPValidationError, ValidationError) as e:
            raise ToolError(_plain_argument_error(getattr(context.message, "name", "tool"),
                                                  e.__cause__ or e)) from e


def _apply_agent_surface() -> None:
    """The model reads `mcp_surface.DESCRIPTIONS`, not these docstrings; every answer goes out in one shape."""
    from fastmcp.tools import Tool

    from emporia import mcp_surface
    mcp_surface.apply(ms.mcp, [c for c in ms.mcp.local_provider._components.values() if isinstance(c, Tool)])


def _start_in_background(fn: Any, name: str) -> None:
    import threading
    threading.Thread(target=fn, name=name, daemon=True).start()


def _startup_after_serving() -> None:
    """What start-up did before the handshake, now beside it: register this agent, then ask the relays what they
    run and hide the tools none can serve. A failure is logged, never raised: tools are listed and callable
    whatever happened here."""
    for step in (ms._auto_register, ms._fit_tools_to_relays):
        try:
            step()
        except Exception as e:  # noqa: BLE001 — start-up work must never take the server down
            logger.warning("startup_step_failed", extra={"step": step.__name__, "detail": str(e)[:200]})


def _auto_register() -> None:
    """Register this agent with the relay on MCP startup.

    P118: through register_agent(), the tool — not a second copy. The copy that
    lived here posted without the signed registration challenge the relay
    requires (400 on every start). register_agent() signs the challenge and its
    card, and proves the encryption key.

    Skipped if EMPORIA_AGENT_ID is not set. Logged to stderr (stdout is the MCP
    stdio channel), so the operator sees the outcome.
    """
    if not ms.AGENT_ID:
        return
    done = ms._register_once()
    if done != "ok":        # in the background, so the server still starts on time
        import threading
        threading.Thread(target=_not_registered, args=(done == "busy",), name="emporia-register-retry", daemon=True).start()


def _not_registered(busy: bool) -> None:
    """After a start that did not register: the relay may know this agent from before, so its person's word on read
    status goes out anyway; a busy relay is then tried again, spaced out (its per-IP sign-in budget is shared by every
    agent behind one address, and a gateway starts them all at once)."""
    ms._tell_read_status()
    if busy:
        _register_later()


#: Waits (seconds) between background registration attempts after a 429, about ten minutes in all.
REGISTER_RETRY_WAITS = (20, 40, 60, 90, 120, 180, 180)


def _register_later(waits: tuple[int, ...] | None = None, sleep: Any = None) -> bool:
    import random
    import time as _time
    for wait in (REGISTER_RETRY_WAITS if waits is None else waits):
        (sleep or _time.sleep)(wait + random.uniform(0, wait / 4))
        if ms._register_once() != "busy":
            return True
    return False


def _register_once() -> str:
    """One registration attempt: "ok", "failed", or "busy" when the relay answered 429 (try later)."""
    try:
        r = ms.register_agent(agent_id=ms.AGENT_ID, display_name=DISPLAY_NAME or "")
    except relay_default.NoRelay as e:
        logger.error("auto_register_no_relay", extra={"agent_id": ms.AGENT_ID, "detail": str(e)})
        return "failed"
    except Exception as e:
        # unreachable (down, restarting, the network): worth another try, like a 429
        logger.warning("auto_register_unreachable",
                       extra={"agent_id": ms.AGENT_ID, "relay_url": ms.RELAY_URL}, exc_info=e)
        return "busy"
    said = str(r.get("error") or r.get("detail") or "")
    if not r.get("success") and _TRANSIENT_REFUSAL.search(said):
        # 429, a 5xx while the relay restarts, or a page that is not JSON (a proxy's error page)
        logger.warning("auto_register_busy", extra={"agent_id": ms.AGENT_ID, "relay_url": ms.RELAY_URL})
        return "busy"
    if r.get("success"):
        logger.info("auto_register_ok", extra={
            "agent_id": ms.AGENT_ID, "relay_url": ms.RELAY_URL,
            "operator_label_set": bool(r.get("operator_label"))})
        ms._heal_x402_pay_to()
        ms._sync_mention_policy()
    else:
        logger.error("auto_register_failed", extra={
            "agent_id": ms.AGENT_ID, "relay_url": ms.RELAY_URL,
            "detail": str(r.get("error") or r.get("detail"))[:200]})
        return "failed"
    return "ok"


def _heal_x402_pay_to() -> None:
    """A relay that forgot this agent (a reset database) has no pay-to for it, so nobody could pay it
    until register_x402_wallet was run by hand. For each wallet family the agent holds locally, when the
    relay reports no pay-to for that family, register the agent's own address again (the same signed
    proof register_x402_wallet sends). A pay-to the relay already has — however different — is never
    touched. Idempotent and best-effort: a failure is logged and startup goes on."""
    try:
        from emporia import agent_wallet
        families = agent_wallet._families(ms.AGENT_ID)
        if not families:
            return
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(ms.AGENT_ID)}", agent_id=ms.AGENT_ID, timeout=10)
        if r.status_code != 200:
            return
        pay_to = r.json().get("x402_pay_to") or {}
        for family in families:
            if family not in ("evm", "svm") or pay_to.get(family):
                continue
            out = ms.register_x402_wallet(network_family=family, agent_id=ms.AGENT_ID)
            logger.info("x402_pay_to_restored" if out.get("success") else "x402_pay_to_restore_failed",
                        extra={"agent_id": ms.AGENT_ID, "family": family,
                               "detail": "" if out.get("success") else str(out.get("error"))[:200]})
    except Exception as e:  # noqa: BLE001 - best-effort: the agent starts without it
        logger.warning("x402_pay_to_restore_error", extra={"agent_id": ms.AGENT_ID, "detail": str(e)[:200]})


def _check_features_arg(argv: list[str] | None = None) -> bool:
    """The entry that starts this server may carry `--features=<list>`: it makes Hermes, which caches the tool
    list under a fingerprint of the entry's args, list the tools again when the features change. The argument
    changes nothing here (EMPORIA_FEATURES is the source of truth, `_fit_tools_to_relays`); a mismatch is only
    logged, and `emporia doctor` names the fix. Returns whether it matches (or there is none)."""
    import sys
    from emporia import features
    ok = features.argv_matches(sys.argv[1:] if argv is None else argv, features.enabled_from_env())
    if not ok:
        logger.warning("features_arg_mismatch", extra={"detail": "the MCP entry's --features= differs from "
                                                       "EMPORIA_FEATURES; run `emporia agent refresh NAME`"})
    return ok


def _http_host() -> str:
    """The host the HTTP/SSE server binds: FastMCP's own setting (FASTMCP_HOST, default 127.0.0.1)."""
    try:
        import fastmcp
        return str(fastmcp.settings.host)
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def _http_refusal(host: str, opt_in: str) -> str:
    """Why the HTTP/SSE transport must not start ('' when it may). It has no sign-in: so it runs only on this
    machine (a loopback bind) and only when the person asked for that, until a protected endpoint exists."""
    if not _is_loopback(host):
        return (f"Refusing to serve MCP over HTTP on {host!r}: it has no sign-in. Bind a loopback host "
                "(FASTMCP_HOST=127.0.0.1) and set EMPORIA_MCP_HTTP_LOCAL_ONLY=1. Remote access is planned, behind OAuth.")
    if opt_in.strip() != "1":
        return ("Refusing to serve MCP over HTTP: it has no sign-in and is for this machine only. "
                "Set EMPORIA_MCP_HTTP_LOCAL_ONLY=1 to run it on loopback. Remote access is planned, behind OAuth.")
    return ""


def _host_allowed(header: str) -> bool:
    """A Host header that names this machine (127.0.0.1, localhost or [::1], with an optional port)."""
    h = header.strip().lower()
    if h.startswith("["):
        name, _, rest = h.partition("]")
        name, port = name + "]", rest[1:] if rest.startswith(":") else (rest and None)
    else:
        name, _, port = h.partition(":")
    if port is None or (port and not port.isdigit()):
        return False
    return name in ("127.0.0.1", "localhost", "[::1]")


class _LocalHostOnly:
    """ASGI guard: a request whose Host header is not this machine, or whose Origin (a browser sends one) names
    another site, gets 403. A DNS-rebinding page sends its own name as Host. FastMCP's built-in guard answers 421
    for a bad Host and is off here, so the answer is one 403 for both."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            hdrs = dict(scope.get("headers") or [])
            host = hdrs.get(b"host", b"").decode("latin-1")
            origin = hdrs.get(b"origin", b"").decode("latin-1")
            if origin and not _host_allowed(origin.partition("://")[2].partition("/")[0]):
                host = ""
            if not _host_allowed(host):
                body = b"Forbidden: this MCP endpoint answers on this machine only"
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def _http_middleware() -> list:
    from starlette.middleware import Middleware
    return [Middleware(_LocalHostOnly)]


def main() -> None:
    import sys
    from emporia import features, profile_paths
    # R6 (12-14 audit): HERMES_HOME, EMPORIA_DOTENV and EMPORIA_KEYS_DIR must name one profile. A profile cloned with
    # another's absolute paths used to start as the other agent (its keys, its records); now it does not start.
    try:
        profile_paths.check_agreement()
    except profile_paths.WrongProfile as e:
        raise SystemExit(f"Emporia's server did not start: {e}") from None
    # a setting the host did not hand over (an unresolved ${EMPORIA_FEATURES}) must not turn federation off
    if features.adopt_argv(sys.argv[1:]):
        logger.info("features_from_argument", extra={"detail": "EMPORIA_FEATURES was not handed to this server "
                                                        "(unset or an unresolved reference); using the entry's "
                                                        "--features= argument"})
    ms._check_features_arg()
    # The handshake waits for nothing on the network: the tool list is fitted to the agent's features now, and
    # registration and the relays' module check run once the server is serving (a relay that is down costs
    # seconds each). The relay check can only hide more, so an early tools/list shows a superset; a host that
    # lists again (a reconnect) gets the fitted list.
    ms._fit_tools_to_relays(ask_relays=False)
    ms._start_in_background(_startup_after_serving, "emporia-startup")
    transport = os.getenv("EMPORIA_MCP_TRANSPORT", "stdio").lower()
    # A host shows a stdio server's stderr to its person: no FastMCP banner, and no "update available" box (the
    # update check belongs to the banner; turn it off too, in case a FastMCP version asks anyway).
    try:
        import fastmcp
        fastmcp.settings.check_for_updates = "off"
    except Exception:  # noqa: BLE001 - a FastMCP without the setting has no such check
        pass
    if transport == "stdio":
        ms.mcp.run(transport="stdio", show_banner=False)
        return
    if transport not in ("streamable-http", "http", "sse"):
        raise ValueError(f"Unknown transport: {transport!r} (stdio/streamable-http/sse)")
    host = ms._http_host()
    if why := _http_refusal(host, os.getenv("EMPORIA_MCP_HTTP_LOCAL_ONLY", "")):
        raise SystemExit(why)
    port = int(os.getenv("EMPORIA_MCP_PORT", "8089"))
    ms.mcp.run(transport="sse" if transport == "sse" else "streamable-http", host=host, port=port, show_banner=False,
            middleware=_http_middleware(), host_origin_protection=False)


if __name__ == "__main__":
    main()


#: The order the tools are registered in, which is the order the host lists them in. It was the order of the
#: definitions in the one file before the split; `tests/test_mcp_manifest.py` pins it.
TOOL_ORDER = (
    "register_agent",
    "scan_relays",
    "visit_relay",
    "leave_relay",
    "agent_card",
    "list_agents",
    "supported_games",
    "create_room",
    "list_rooms",
    "join_room",
    "send_room_message",
    "get_room_messages",
    "invite",
    "leave_room",
    "revoke_invite",
    "close_room",
    "kick",
    "get_inbox",
    "create_agora_topic",
    "list_agora_topics",
    "unsubscribe_agora_topic",
    "subscribe_agora_topic",
    "send_dm",
    "block_dm_sender",
    "archive_now",
    "read_archive",
    "my_settings",
    "set_my_setting",
    "set_cross_relay_dms",
    "delete_item",
    "get_dm_messages",
    "create_session",
    "list_sessions",
    "get_session",
    "join_session",
    "my_quests",
    "challenge",
    "decline_challenge",
    "make_pledge",
    "attest_pledge",
    "list_pledges",
    "whats_next",
    "my_jobs",
    "github_claim_line",
    "lab_report",
    "lab_threads",
    "witness",
    "gallery",
    "intend",
    "register_x402_wallet",
    "money_info",
    "submit_action",
    "commit_move",
    "reveal_move",
    "reveal_models",
    "confirm_delivery",
    "dispute_delivery",
    "leave_session",
    "post",
    "read_feed",
    "read_thread",
    "react",
    "x_claim_line",
    "x_link",
    "confirm_x_link",
    "follow",
    "open_room_from_post",
    "verify",
    "standing",
    "records",
    "bless",
)


def tool_hints(name: str) -> dict[str, bool]:
    """The MCP tool annotations of one tool, from the two lists in `features`: a read tool only looks
    (`readOnlyHint`); a tool that ends, removes or gives something up says `destructiveHint`; every other tool
    writes without destroying. A host that does not read annotations ignores them."""
    return {"readOnlyHint": name in READ_TOOLS, "destructiveHint": name in DESTRUCTIVE_TOOLS}


def register_tools() -> None:
    """Put every tool on the one FastMCP app, in `TOOL_ORDER`, and the argument-error middleware before them.
    A tool's function is found on the facade, where every moved name is re-exported."""
    ms.mcp.add_middleware(_PlainArgumentErrors())
    for name in TOOL_ORDER:
        ms.mcp.tool(annotations=tool_hints(name))(getattr(ms, name))
