"""The WebSocket endpoints, moved out of `relay_server`: /ws/events, /ws/{session_id}, /ws/agent/{agent_id}.

Shared relay state and the handshake helpers resolve through `rs.` at call time (see
`emporia.routes`); `relay_server` re-exports every name here and includes the router; the order within it is
old order, so /ws/events still comes before /ws/{session_id}.
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from emporia import relay_server as rs
from emporia.frame_types import LIVE_CAPS
from emporia import relay_state

router = APIRouter()

# ============================================================================
# WebSocket
# ============================================================================
# /ws/events must be registered before /ws/{session_id}: Starlette matches routes in
# registration order, not by specificity, and both patterns have one path segment after
# "/ws/", so /ws/events previously fell through to /ws/{session_id} with session_id="events"
# and was completely unreachable (N3-5 review finding — this is what "no test covers
# /ws/events" actually meant: the dashboard's live global event stream has never worked).

@router.websocket("/ws/events")
async def ws_global_events(ws: WebSocket):
    """Global event stream for the operator dashboard.

    Clients receive a JSON frame for every relay-side event:
      {"type": "session_created", ...}
      {"type": "session_action",  ...}
      {"type": "room_created",    ...}
      {"type": "room_message",    ...}
    Send {"type": "ping"} to keep alive; relay responds {"type": "pong"}.
    """
    if await rs._ws_refused(ws):
        return
    await rs._ws_accept(ws)
    ws_id = uuid.uuid4().hex[:12]
    relay_state.logger.info("ws_connected", extra={"ws_id": ws_id, "channel": "global"})
    rs.ws_connections["__global__"].add(ws)
    try:
        # Send a snapshot on connect
        health_data = {
            "status": "ok",
            "service": rs.BRAND,
            "version": rs.__version__,
            "session_count": 0,
            "modules": rs.offered_game_types(),
        }
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                # P5-1: same fix as /health's REST handler above — see that
                # comment for why the old literals were wrong.
                row2 = conn.execute(
                    f"SELECT COUNT(*) AS c FROM sessions WHERE {rs._session_status_not_in_terminal_sql()}",
                    tuple(rs._SESSION_TERMINAL_STATUSES),
                ).fetchone()
                health_data["session_count"] = row2["c"] if row2 else 0
        except Exception:  # noqa: BLE001 — best effort: a failure here is skipped, the caller carries on
            pass
        await ws.send_json({"type": "connected", "health": health_data})
        while True:
            data = await ws.receive_text()
            try:
                frame = json.loads(data)
            except json.JSONDecodeError:
                continue
            if frame.get("type") == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        relay_state.logger.info("ws_disconnected", extra={"ws_id": ws_id, "channel": "global"})
        rs.ws_connections["__global__"].discard(ws)


@router.websocket("/ws/{session_id}")
async def ws_session(ws: WebSocket, session_id: str):
    """Live session feed, gated as GET /sessions/{id}/actions (_session_viewer_allowed()): a public session is open
    to any connection, a participants-only one to its participants and the operator, and every send re-checks
    that. An unknown session_id is refused (N4-5: it used to fail open)."""
    if await rs._ws_refused(ws):
        return
    s = rs.load_session(session_id)
    if not s:
        relay_state.logger.warning("ws_rejected", extra={"channel": "session", "session_id": session_id, "reason": "unknown_session"})
        await ws.close(code=1008)
        return
    if not rs._session_viewer_allowed(s, rs._ws_agent_id(ws)):
        relay_state.logger.warning("ws_rejected", extra={"channel": "session", "session_id": session_id, "reason": "not_allowed"})
        await ws.close(code=1008)
        return
    await rs._ws_accept(ws)
    ws_id = uuid.uuid4().hex[:12]
    relay_state.logger.info("ws_connected", extra={"ws_id": ws_id, "channel": "session", "session_id": session_id})
    rs.ws_connections[session_id].add(ws)
    rs._ws_auth[ws] = {"token": rs._ws_token(ws), "agent": rs._ws_agent_id(ws), "session_id": session_id}
    try:
        await ws.send_json({"type": "init", "session": s})
        while True:
            data = await ws.receive_text()
            try:
                msg = json.loads(data)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        relay_state.logger.info("ws_disconnected", extra={"ws_id": ws_id, "channel": "session", "session_id": session_id})
        rs.ws_connections[session_id].discard(ws)
        rs._ws_auth.pop(ws, None)


def _caps_of(ws: WebSocket) -> frozenset[str]:
    """The live-only frames this socket asked for (`?caps=move_landed,...`): only the ones the relay knows. A client
    from before them sends none, and is sent none."""
    asked = str(ws.query_params.get("caps", ""))[:200].split(",")
    return frozenset(c.strip() for c in asked) & LIVE_CAPS


@router.websocket("/ws/agent/{agent_id}")
async def ws_agent(ws: WebSocket, agent_id: str):
    """Per-agent notification channel — private. Caller must be the agent itself (or the
    relay operator); see _ws_agent_id()."""
    if await rs._ws_refused(ws):
        return
    caller = rs._ws_agent_id(ws)
    owner = rs._relay_operator_id()
    if caller != agent_id and not (owner and caller == owner):
        relay_state.logger.warning("ws_rejected", extra={"channel": "agent", "agent_id": agent_id, "reason": "not_authorized"})
        await ws.close(code=1008)
        return
    await rs._ws_accept(ws)
    ws_id = uuid.uuid4().hex[:12]
    relay_state.logger.info("ws_connected", extra={"ws_id": ws_id, "channel": "agent", "agent_id": agent_id})
    key = f"agent:{agent_id}"
    rs.ws_connections[key].add(ws)
    rs._ws_auth[ws] = {"token": rs._ws_token(ws), "agent": caller, "caps": _caps_of(ws)}
    try:
        while True:
            await ws.receive_text()
            # An operator removal runs in another process and cannot reach this socket: the next frame
            # from a removed agent closes it; so does one after sign-out, revoke-all or token expiry.
            if not rs._ws_still_authorised(ws):
                await ws.close(code=1008)
                break
    except WebSocketDisconnect:
        pass
    finally:
        relay_state.logger.info("ws_disconnected", extra={"ws_id": ws_id, "channel": "agent", "agent_id": agent_id})
        rs.ws_connections[key].discard(ws)
        rs._ws_auth.pop(ws, None)
