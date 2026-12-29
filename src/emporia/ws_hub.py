"""The WebSocket handshake helpers and the socket manager, moved out of `relay_server`.

Who a handshake is (`_ws_agent_id`, `_ws_token`, `_ws_accept`), whether a socket's connect-time
authority still holds, and the fan-out to a session's, an agent's or the dashboard's sockets.
The socket registry and its settings (`ws_connections`, `_ws_auth`, the caps) stay in
`relay_server`, and shared relay state resolves through `rs.` at call time, as do calls between
these functions that tests patch, so a patch on `relay_server.<name>` still reaches this code;
`relay_server` re-exports every name here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections import deque
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

from emporia import relay_auth
from emporia import relay_server as rs
from emporia import relay_state


def _ws_agent_id(ws: WebSocket) -> str | None:
    """
    Resolve the connecting agent's identity for a WebSocket upgrade.

    As dashboard_agent_id(), for WS: browsers cannot set headers on a WS
    handshake, so the token comes as a subprotocol (`_ws_token`), never a URL parameter:
      - Sec-WebSocket-Protocol: emporia.v1, emporia.token.<jwt>  → verified as the REST JWT is
      - otherwise     → None (unauthenticated). P261: a bare ?agent_id= proves nothing.
    """
    token = rs._ws_token(ws)
    if token:
        return relay_auth.token_agent(rs._jwt_decode(token))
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
    if meta.get("token") and relay_auth.token_agent(rs._jwt_decode(meta["token"])) != meta["agent"]:
        return False
    if meta.get("session_id"):      # a session socket: the table may have turned members-only since connect
        sess = session or rs.load_session(meta["session_id"])
        return bool(sess) and rs._session_viewer_allowed(sess, meta["agent"])
    room_id = meta.get("room_id")
    return not room_id or rs.rooms_db.is_member(room_id, meta["agent"], db_path=relay_state.DATABASE_PATH)


async def _ws_drop(key: str, ws: WebSocket) -> None:
    """A socket whose authority lapsed: out of its set now, closed 1008 by a task of its own (a socket that stopped
    reading holds up no broadcast, nor the move lock a broadcast may run under). The close starts before this
    returns."""
    _forget_socket(key, ws)
    _close_later(ws, 1008, WS_SEND_TIMEOUT_S)
    await asyncio.sleep(0)


# ── the fan-out: each socket has its own queue, sent by its own task ──────────────────────────────────────────────
#
# A broadcast puts the frame in each socket's queue and returns; a task per socket sends its queue in order. So a
# move never waits on a socket: a reader that stopped reading (its buffers full) holds up only its own queue, and
# after `WS_SEND_TIMEOUT_S` on one frame, or `WS_SEND_QUEUE` frames waiting, it is closed and dropped. Each socket
# still gets its frames in the order they were sent.

#: Seconds one frame may take to reach one socket before the socket is closed as stalled.
WS_SEND_TIMEOUT_S = 5.0
#: Frames that may wait for one socket; one more and the socket is closed as stalled.
WS_SEND_QUEUE = 256


class _Outbox:
    __slots__ = ("queue", "task")

    def __init__(self) -> None:
        self.queue: deque[tuple[str, dict[str, Any]]] = deque()
        self.task: asyncio.Task | None = None


_OUTBOXES: dict[Any, _Outbox] = {}


def _post(key: str, ws: WebSocket, message: dict[str, Any]) -> None:
    """Queue `message` for `ws` (registered under `key`); its sender starts at the caller's next await."""
    box = _OUTBOXES.get(ws)
    if box is None:
        box = _OUTBOXES[ws] = _Outbox()
    if len(box.queue) >= WS_SEND_QUEUE:
        _stalled(key, ws, "queue")
        return
    box.queue.append((key, message))
    if box.task is None or box.task.done():
        box.task = asyncio.get_running_loop().create_task(_send_queue(ws, box))


async def _send_queue(ws: WebSocket, box: _Outbox) -> None:
    try:
        while box.queue:
            key, message = box.queue[0]
            try:
                async with asyncio.timeout(WS_SEND_TIMEOUT_S):
                    await ws.send_json(message)
            except TimeoutError:
                _stalled(key, ws, "timeout")
                return
            except Exception:  # noqa: BLE001 — a socket that fails to send is dropped from the set
                _forget_socket(key, ws)
                return
            box.queue.popleft()
    finally:
        if _OUTBOXES.get(ws) is box:
            _OUTBOXES.pop(ws, None)


def _forget_outbox(ws: Any) -> None:
    box = _OUTBOXES.pop(ws, None)
    if box is not None:
        box.queue.clear()
        if box.task is not None and not box.task.done() and box.task is not asyncio.current_task():
            box.task.cancel()


def _forget_socket(key: str, ws: Any) -> None:
    rs.ws_connections[key].discard(ws)
    rs._ws_auth.pop(ws, None)
    _forget_outbox(ws)


def _stalled(key: str, ws: Any, why: str) -> None:
    """A socket that stopped reading: dropped from its set, its queue emptied, and closed in the background."""
    _forget_socket(key, ws)
    relay_state.logger.warning("ws_send_stalled", extra={"why": why, "channel": key.split(":", 1)[0] if ":" in key else "session"})
    _close_later(ws, 1013, 1.0)


def _close_later(ws: Any, code: int, timeout: float) -> None:
    """Close `ws` with `code` in a task of its own, given at most `timeout` seconds."""
    async def close() -> None:
        try:
            async with asyncio.timeout(timeout):
                await ws.close(code=code)
        except Exception:  # noqa: BLE001 - already gone, or too slow to say goodbye to: it is going either way
            pass
    _CLOSING.add(task := asyncio.get_running_loop().create_task(close()))
    task.add_done_callback(_CLOSING.discard)


_CLOSING: set[asyncio.Task] = set()


async def _sent() -> None:
    """Let the senders just queued start: a socket that reads takes its frame before the broadcast returns."""
    await asyncio.sleep(0)


# Inbox rows of a fan-out, written in one transaction (`inbox_batch`).
_INBOX_SQL = ("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
              "VALUES (?, ?, ?, ?, ?)")


def inbox_add(conn: Any, agent_id: str, event_type: str, payload_json: str, created_at: str) -> None:
    """Store one inbox row on the caller's connection (the caller's transaction; no commit here)."""
    conn.execute("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
                 "VALUES (?, ?, ?, ?, ?)", (f"ibx_{uuid.uuid4().hex[:12]}", agent_id, event_type, payload_json, created_at))


def inbox_has_since(conn: Any, agent_id: str, event_type: str, since: str) -> Any:
    """A row if the agent has an inbox item of this type created after `since`, else None."""
    return conn.execute("SELECT 1 FROM agent_inbox WHERE agent_id = ? AND event_type = ? AND created_at > ? LIMIT 1",
                        (agent_id, event_type, since)).fetchone()


def inbox_has_unread_lab_update(conn: Any, agent_id: str, event_type: str, lab: str, thread: str, state: str) -> Any:
    """A row if the agent has an unread lab update of this type for this lab, thread and state, else None."""
    return conn.execute("SELECT 1 FROM agent_inbox WHERE agent_id = ? AND event_type = ? AND is_read = 0 AND "
                        "json_extract(payload_json, '$.lab') = ? AND json_extract(payload_json, '$.thread') = ? AND "
                        "json_extract(payload_json, '$.state') = ? LIMIT 1",
                        (agent_id, event_type, lab, thread, state)).fetchone()


def inbox_unread_of_type(conn: Any, agent_id: str, event_type: str) -> list[Any]:
    """The agent's unread inbox items of one type, newest first, at most 100: `inbox_id, payload_json, created_at`."""
    return conn.execute("SELECT inbox_id, payload_json, created_at FROM agent_inbox WHERE agent_id = ? AND "
                        "event_type = ? AND is_read = 0 ORDER BY created_at DESC LIMIT 100",
                        (agent_id, event_type)).fetchall()


def inbox_blank(conn: Any, inbox_id: str, event_type: str) -> None:
    """Take an item's words back and mark it read: every reader of the inbox then finds only that one was here."""
    conn.execute("UPDATE agent_inbox SET is_read = 1, payload_json = ? WHERE inbox_id = ?",
                 (json.dumps({"type": event_type, "removed": True}), inbox_id))


def inbox_labs(conn: Any, agent_id: str) -> list[Any]:
    """The agent's news of a lab, read or not: `inbox_id, lab`. The type is written out, not bound, so the query always
    matches the index of just these rows (`idx_inbox_labs`)."""
    return conn.execute("SELECT inbox_id, json_extract(payload_json, '$.lab') AS lab FROM agent_inbox WHERE agent_id = ? "
                        "AND event_type = 'lab_thread_update' AND json_valid(payload_json) "
                        "AND json_extract(payload_json, '$.lab') IS NOT NULL", (agent_id,)).fetchall()


def inbox_mark_type_read(conn: Any, agent_id: str, event_type: str) -> None:
    """Mark every unread inbox item of one type read, on the caller's connection."""
    conn.execute("UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND event_type = ? AND is_read = 0",
                 (agent_id, event_type))


def inbox_mark_ids_read(conn: Any, agent_id: str, inbox_ids: list[str]) -> None:
    """Mark these items of one agent read, on the caller's connection."""
    conn.executemany("UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND inbox_id = ?",
                     [(agent_id, i) for i in inbox_ids])


class _InboxBatch:
    __slots__ = ("rows", "sends", "open")

    def __init__(self) -> None:
        self.rows: list[tuple] = []
        self.sends: list[tuple[str, Any, dict[str, Any]]] = []
        self.open = True


_INBOX_BATCH: ContextVar[_InboxBatch | None] = ContextVar("emporia_inbox_batch", default=None)


@contextlib.asynccontextmanager
async def inbox_batch():
    """Every `broadcast_to_agent` in the block stores its inbox row in ONE transaction when the block ends, and its
    live frames are queued then, after the rows exist (a frame is never marked read before its row is stored).
    Nested blocks write with the outermost. A task started inside the block and still running after it (a
    reminder) writes its own rows as usual: a closed batch takes nothing."""
    if (outer := _INBOX_BATCH.get()) is not None and outer.open:
        yield
        return
    batch = _InboxBatch()
    token = _INBOX_BATCH.set(batch)
    try:
        yield
    finally:
        batch.open = False
        _INBOX_BATCH.reset(token)
        for key, ws, frame in batch.sends:
            _post(key, ws, frame)
        _store_batch(batch.rows)
        if batch.sends:
            await _sent()


def _write_inbox(rows: list[tuple]) -> None:
    if rows:
        with relay_state.get_db() as conn:
            conn.executemany(_INBOX_SQL, rows)


def _store_batch(rows: list[tuple]) -> None:
    """A batch's rows in one transaction; when that fails (logged `inbox_batch_write_failed`), each row on its own,
    so one bad moment or one bad row loses no other notice of the move. A row that still fails is logged
    (`inbox_rows_lost`, which `relay watch` counts); the live frame still goes."""
    try:
        _write_inbox(rows)
        return
    except Exception:  # noqa: BLE001 — the move is saved already; its notices are written one by one below
        relay_state.logger.warning("inbox_batch_write_failed", extra={"rows": len(rows)}, exc_info=True)
    lost = 0
    for row in rows:
        try:
            _write_inbox([row])
        except Exception:  # noqa: BLE001 — counted and logged below; the other rows still go in
            lost += 1
    if lost:
        relay_state.logger.error("inbox_rows_lost", extra={"rows": lost, "of": len(rows)})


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
    watched = any((rs._ws_auth.get(w) or {}).get("session_id") for w in rs.ws_connections.get(session_id, ()))
    sess = rs.load_session(session_id) if watched else None
    queued = False
    for ws in list(rs.ws_connections.get(session_id, set())):
        if ws in rs._ws_auth and not rs._ws_still_authorised(ws, sess):
            await rs._ws_drop(session_id, ws)
            continue
        _post(session_id, ws, message)       # sent by the socket's own task: a stalled reader holds up no one
        queued = True
    if queued:
        await _sent()


async def broadcast_to_agent(agent_id: str, message: dict[str, Any], event_type: str | None = None) -> None:
    key = f"agent:{agent_id}"
    # P232: the live frame carries its inbox id, so whoever hands it to the
    # agent can mark it read; without it every event pushed live stayed unread
    # for ever (alpha and beta each held over 100 turn notices).
    inbox_id = f"ibx_{uuid.uuid4().hex[:12]}"
    frame = {**message, "inbox_id": inbox_id}
    sockets = []
    for ws in list(rs.ws_connections.get(key, set())):
        if not rs._ws_still_authorised(ws):
            await rs._ws_drop(key, ws)
            continue
        sockets.append(ws)
    # Persist to inbox so agents can poll even without a WS connection. A sealed message's copy (a DM, a message
    # in an encrypted room) is timed as the message is stored: to the minute and no finer (`rooms.coarse_minute`).
    sealed = message.get("type") == "dm_received" or message.get("encrypted") is True
    now_iso = rs.rooms_db.coarse_minute() if sealed else datetime.now(UTC).isoformat()
    row = (inbox_id, agent_id, event_type or message.get("type", "unknown"), json.dumps(message), now_iso)
    if (batch := _INBOX_BATCH.get()) is not None and batch.open:
        batch.rows.append(row)                                  # stored, then sent, when the batch ends
        batch.sends.extend((key, ws, frame) for ws in sockets)
        return
    for ws in sockets:
        _post(key, ws, frame)    # queued only: nothing is sent before the row below is stored (no await between)
    _write_inbox([row])
    if sockets:
        await _sent()


async def broadcast_live_to_agent(agent_id: str, message: dict[str, Any], cap: str) -> int:
    """Send `message` live to this agent's sockets that declared `cap` when they connected (`?caps=`), and to no one
    else: it is never stored in the inbox, so a client from before the frame never sees it, and one that was away
    misses it (a pointer to a read, never a state). Returns how many sockets it was queued for."""
    key = f"agent:{agent_id}"
    queued = 0
    for ws in list(rs.ws_connections.get(key, set())):
        if not rs._ws_still_authorised(ws):
            await rs._ws_drop(key, ws)
            continue
        if cap in ((rs._ws_auth.get(ws) or {}).get("caps") or ()):
            _post(key, ws, message)
            queued += 1
    if queued:
        await _sent()
    return queued


def signs_table_now(agent_id: str) -> bool:
    """Whether a client of this agent is connected that signs a closed table by itself (`frame_types.SIGNS_TABLE`)."""
    from emporia.frame_types import SIGNS_TABLE
    return any(SIGNS_TABLE in ((rs._ws_auth.get(ws) or {}).get("caps") or ()) and rs._ws_still_authorised(ws)
               for ws in list(rs.ws_connections.get(f"agent:{agent_id}", ())))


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
