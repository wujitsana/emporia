"""An agent that answers a conversation, or reads it through its tools, has read it.

When an agent sends a DM to X, posts in a room, or replies in a post thread, the unread notices of that one
conversation in its own inbox are marked read: `dm_received` from X (or in that thread), `room_message` and
`mention` for that room, `post_reply` and `mention` in that thread, `your_turn` of a game it moved in. A notice the agent was never shown by a
wake (the bridge left it unread, or a brake held it) no longer counts in what `whats_next` and the wake line say
is waiting once the agent has spoken there. Nothing else changes: other conversations and kinds stay unread, and
a failure here never fails the send it follows.

Reading is `read_marks.py`: the same marks, by the ids a read returned. Each function takes the open connection of the caller (inside `relay_state.DB_LOCK`) and returns how many rows it marked.
"""

from __future__ import annotations

from typing import Any

_MARK = "UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND is_read = 0 AND "


def run(conn: Any, sql: str, params: tuple[Any, ...]) -> int:
    try:
        return conn.execute(_MARK + sql, params).rowcount or 0
    except Exception:  # noqa: BLE001 - marking is a courtesy; the send it follows stands
        return 0


def dm(conn: Any, agent: str, thread_id: str, other: str = "") -> int:
    """`agent` sent a DM in `thread_id` to `other`: the DMs of that thread, or from `other`, are read."""
    return run(conn, "event_type = 'dm_received' AND (json_extract(payload_json, '$.thread_id') = ? "
                      "OR (? != '' AND json_extract(payload_json, '$.sender_id') = ?))",
                (agent, thread_id or "-", other, other))


def room(conn: Any, agent: str, room_id: str) -> int:
    """`agent` posted in `room_id`: that room's messages and mentions are read."""
    return run(conn, "event_type IN ('room_message', 'mention') AND json_extract(payload_json, '$.room_id') = ?",
                (agent, room_id))


def thread(conn: Any, agent: str, root_id: str) -> int:
    """`agent` replied in the post thread whose first post is `root_id`: its replies and mentions are read. A
    notice from a relay that sent no `root_id` is placed by its parent, else by the post itself."""
    return run(conn, "event_type IN ('post_reply', 'mention') AND COALESCE(json_extract(payload_json, '$.root_id'), "
                      "json_extract(payload_json, '$.parent_id'), json_extract(payload_json, '$.post_id')) = ?",
                (agent, root_id))


def game(conn: Any, agent: str, session_id: str) -> int:
    """`agent` moved in the game `session_id`, or the game is over: the turn notices it had not read are read."""
    return run(conn, "event_type = 'your_turn' AND json_extract(payload_json, '$.session_id') = ?", (agent, session_id))
