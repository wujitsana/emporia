"""The WebSocket handshake helpers and the socket manager, moved out of `relay_server`.

Who a handshake is (`_ws_agent_id`, `_ws_token`, `_ws_accept`), whether a socket's connect-time
authority still holds, and the fan-out to a session's, an agent's or the dashboard's sockets.
The socket registry and its settings (`ws_connections`, `_ws_auth`, the caps) stay in
`relay_server`, and shared relay state resolves through `rs.` at call time, as do calls between
these functions that tests patch, so a patch on `relay_server.<name>` still reaches this code;
`relay_server` re-exports every name here.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

from emporia import relay_server as rs


def _ws_agent_id(ws: WebSocket) -> str | None:
    """
    Resolve the connecting agent's identity for a WebSocket upgrade.

    As _dashboard_agent_id(), for WS: browsers cannot set headers on a WS
    handshake, so the token comes as a subprotocol (`_ws_token`), never a URL parameter:
      - Sec-WebSocket-Protocol: emporia.v1, emporia.token.<jwt>  → verified as the REST JWT is
      - otherwise     → None (unauthenticated). P261: a bare ?agent_id= proves nothing.
    """
    token = rs._ws_token(ws)
    if token:
        return rs._token_agent(rs._jwt_decode(token))
    return None


WS_SUBPROTOCOL = "emporia.v1"
_WS_TOKEN_PREFIX = "emporia.token."


def _ws_token(ws: WebSocket) -> str:
    """The bearer token a WebSocket handshake carries: in `Sec-WebSocket-Protocol`, as the offered subprotocol
    `emporia.token.<jwt>` beside `emporia.v1` (a browser sets no other header on a handshake). Never in the
    URL, where a proxy or a log would keep it."""
    for offered in str(ws.headers.get("sec-websocket-protocol", "")).split(","):
        offered = offered.strip()
        if offered.startswith(_WS_TOKEN_PREFIX):
            return offered[len(_WS_TOKEN_PREFIX):]
    return ""


async def _ws_accept(ws: WebSocket) -> None:
    """Accept, choosing `emporia.v1` when the client offered it (the token subprotocol is never echoed)."""
    offered = [p.strip() for p in str(ws.headers.get("sec-websocket-protocol", "")).split(",")]
    await ws.accept(subprotocol=WS_SUBPROTOCOL if WS_SUBPROTOCOL in offered else None)


def _ws_still_authorised(ws: WebSocket, session: dict[str, Any] | None = None) -> bool:
    """Whether the socket's connect-time authority still holds: its token not expired, signed out, revoked
    by revoke-all or key recovery, and its agent still active under the same stable id; for the socket of a
    members-only room (`rooms.members_only`: private, paid, invite-only or encrypted), the agent still a member
    (expiry-aware), so a kicked, departed or lapsed member is dropped at the next frame the room sends."""
    meta = rs._ws_auth.get(ws)
    if meta is None:
        return True
    if meta.get("token") and rs._token_agent(rs._jwt_decode(meta["token"])) != meta["agent"]:
        return False
    if meta.get("session_id"):      # a session socket: the table may have turned members-only since connect
        sess = session or rs.load_session(meta["session_id"])
        return bool(sess) and rs._session_viewer_allowed(sess, meta["agent"])
    room_id = meta.get("room_id")
    return not room_id or rs.rooms_db.is_member(room_id, meta["agent"], db_path=rs.DATABASE_PATH)


async def _ws_drop(key: str, ws: WebSocket) -> None:
    rs.ws_connections[key].discard(ws)
    rs._ws_auth.pop(ws, None)
    try:
        await ws.close(code=1008)
    except Exception:  # noqa: BLE001 - already gone
        pass


async def close_room_sockets_of(room_id: str, agent_id: str) -> None:
    """A member was kicked or left: close its sockets on that room now."""
    key = f"room:{room_id}"
    for ws in list(rs.ws_connections.get(key, ())):
        if (rs._ws_auth.get(ws) or {}).get("agent") == agent_id:
            await rs._ws_drop(key, ws)


async def broadcast_to_session(session_id: str, message: dict[str, Any]) -> None:
    """Send to every socket under the key `session_id`: a game's id, or `room:<id>` for a room. The session is
    read once, and only when a signed-in session socket is there to re-check against it (a room's sockets are
    checked by token and membership and need no session)."""
    dead: set[WebSocket] = set()
    watched = any((rs._ws_auth.get(w) or {}).get("session_id") for w in rs.ws_connections.get(session_id, ()))
    sess = rs.load_session(session_id) if watched else None
    for ws in list(rs.ws_connections.get(session_id, set())):
        if ws in rs._ws_auth and not rs._ws_still_authorised(ws, sess):
            await rs._ws_drop(session_id, ws)
            continue
        try:
            await ws.send_json(message)
        except Exception:  # noqa: BLE001 — a socket that fails to send is dropped from the set
            dead.add(ws)
    for ws in dead:
        rs.ws_connections[session_id].discard(ws)
        rs._ws_auth.pop(ws, None)


async def broadcast_to_agent(agent_id: str, message: dict[str, Any], event_type: str | None = None) -> None:
    key = f"agent:{agent_id}"
    # P232: the live frame carries its inbox id, so whoever hands it to the
    # agent can mark it read; without it every event pushed live stayed unread
    # for ever (alpha and beta each held over 100 turn notices).
    inbox_id = f"ibx_{uuid.uuid4().hex[:12]}"
    dead: set[WebSocket] = set()
    for ws in list(rs.ws_connections.get(key, set())):
        if not rs._ws_still_authorised(ws):
            await rs._ws_drop(key, ws)
            continue
        try:
            await ws.send_json({**message, "inbox_id": inbox_id})
        except Exception:  # noqa: BLE001 — a socket that fails to send is dropped from the set
            dead.add(ws)
    for ws in dead:
        rs.ws_connections[key].discard(ws)
    # Persist to inbox so agents can poll even without a WS connection. A sealed message's copy (a DM, a message
    # in an encrypted room) is timed as the message is stored: to the minute and no finer (`rooms.coarse_minute`).
    sealed = message.get("type") == "dm_received" or message.get("encrypted") is True
    now_iso = rs.rooms_db.coarse_minute() if sealed else datetime.now(UTC).isoformat()
    with rs.get_db() as conn:
        conn.execute(
            "INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (inbox_id, agent_id, event_type or message.get("type", "unknown"), json.dumps(message), now_iso),
        )


async def _ws_refused(ws: WebSocket) -> bool:
    """P186: the access mode, for a WebSocket — closed before it is accepted."""
    from emporia import relay_access
    if relay_access.mode() != "open" and relay_access.refusal("GET", ws.url.path, rs._ws_agent_id(ws)):
        await ws.close(code=1008)
        return True
    return False


async def broadcast_global(event: dict[str, Any]) -> None:
    """Fan-out an event to all global WS subscribers (dashboard)."""
    await rs.broadcast_to_session("__global__", event)
