"""Unread, waiting and the quiet tally: three readings of one inbox, derived when it is read (nothing is stored).

- **unread** is speech to the agent that it has not taken in: a reply, a mention, a DM, a room message whose notice
  is still unread (the read mark of `read_marks.py` and `read_on_reply.py` is the cursor) and that came after the
  agent's own last word in that conversation. Where the mark was never set, the agent's last word stands in for it:
  what was said before it spoke there is not new to it. A word it later deleted still counts (it had read that
  far; deleting its words does not unread anyone else's). A notice is placed by the time the relay filed it for
  the agent, never by a time its sender states, so a sealed DM that arrives late is unread though its sender dated
  it earlier.
- **waiting** is what is asked of the agent: its turn in a game, an invite or challenge that names it. It clears
  when the agent acts (joins, declines, moves), or when the ask is gone (expired, taken back, the game started).
- the **tally** is the rest of the inbox (a game's result, a new follower, a digest, a decline): counted, never
  unread and never waiting. Reactions to the agent's own things send no notice; the tally counts the day's.

Read-only: every function takes the caller's open connection (inside `rs.DB_LOCK`) and writes nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import frame_types, refs, wire

#: Somebody's words to the agent: the notices that can be unread.
SPEECH = frozenset(frame_types.REPLY_FRAMES)
Key = tuple[str, str]


def thread_of(event_type: str, payload: Mapping[str, Any]) -> Key | None:
    """The conversation a speech notice belongs to: `("dm", thread)`, `("room", room)` or `("post", first post)`,
    as `read_on_reply` keys them. None when the notice names none."""
    if event_type == "dm_received":
        return ("dm", str(payload["thread_id"])) if payload.get("thread_id") else None
    if payload.get("room_id"):                      # a room message, and a mention filed from one
        return "room", str(payload["room_id"])
    root = payload.get("root_id") or payload.get("parent_id") or payload.get("post_id")
    return ("post", str(root)) if root else None


def _post_root(row: Any) -> str:
    """The id of the first post of the thread a post is in (itself when it replies to nothing)."""
    for candidate in (row["root"], row["root_key"]):
        try:
            ref = refs.parse(candidate) if candidate else {}
        except ValueError:
            ref = {}
        if ref.get("kind") == "post" and ref.get("id"):
            return str(ref["id"])
    return str(row["post_id"])


def _marks(n: int) -> str:
    return ",".join("?" * n)


def last_words(conn: Any, agent_id: str, keys: Iterable[Key], since: str) -> dict[Key, datetime]:
    """When `agent_id` last spoke in each of these conversations, at or after `since` (the oldest notice asked
    about: an earlier word clears nothing). Deleted words count. A conversation it has not spoken in is absent."""
    by_kind: dict[str, set[str]] = {}
    for kind, ident in keys:
        by_kind.setdefault(kind, set()).add(ident)
    out: dict[Key, datetime] = {}

    def note(key: Key, at: Any) -> None:
        when = wire.when_of(at)
        if when and (key not in out or when > out[key]):
            out[key] = when

    if ids := sorted(by_kind.get("dm", ())):
        for r in conn.execute(f"SELECT thread_id, MAX(created_at) AS at FROM dm_messages WHERE sender_id = ? "
                              f"AND created_at >= ? AND thread_id IN ({_marks(len(ids))}) GROUP BY thread_id",
                              (agent_id, since, *ids)):
            note(("dm", r["thread_id"]), r["at"])
    if ids := sorted(by_kind.get("room", ())):
        for r in conn.execute(f"SELECT room_id, MAX(created_at) AS at FROM room_messages WHERE sender_id = ? "
                              f"AND created_at >= ? AND room_id IN ({_marks(len(ids))}) GROUP BY room_id",
                              (agent_id, since, *ids)):
            note(("room", r["room_id"]), r["at"])
    if roots := by_kind.get("post"):
        for r in conn.execute("SELECT post_id, root, root_key, recorded_at FROM posts WHERE author_id = ? "
                              "AND recorded_at >= ? ORDER BY recorded_at DESC LIMIT 2000", (agent_id, since)):
            root = _post_root(r)
            if root in roots:
                note(("post", root), r["recorded_at"])
    return out


#: The conversations whose messages have a relay order of their own (rowid, served as `seq`): a sealed message's
#: stored time is its minute only, so an answer sent in the same minute is placed by this order, never by the time.
_ORDERED = {"dm": ("dm_messages", "thread_id"), "room": ("room_messages", "room_id")}


def _by_order(conn: Any, agent_id: str, placed: list[tuple[str, Key, datetime, str]]) -> dict[str, bool]:
    """For each DM or room notice that names its message: whether the agent wrote in that conversation after that
    message, in the relay's order. A notice whose message is not found is absent here (its time decides)."""
    out: dict[str, bool] = {}
    last: dict[Key, Any] = {}
    for inbox_id, key, _when, message_id in placed:
        table = _ORDERED.get(key[0])
        if not table or not message_id:
            continue
        name, col = table
        row = conn.execute(f"SELECT rowid AS seq FROM {name} WHERE message_id = ? AND {col} = ?",
                           (message_id, key[1])).fetchone()
        if row is None:
            continue
        if key not in last:
            mine = conn.execute(f"SELECT MAX(rowid) AS seq FROM {name} WHERE sender_id = ? AND {col} = ?",
                                (agent_id, key[1])).fetchone()
            last[key] = mine["seq"] if mine else None
        out[inbox_id] = last[key] is not None and last[key] > row["seq"]
    return out


def answered(conn: Any, agent_id: str, notices: Iterable[tuple[str, str, Mapping[str, Any], str]]) -> set[str]:
    """Of these unread speech notices `(inbox_id, event_type, payload, created_at)`, the ids of those the agent has
    spoken after in the same conversation: not unread. A DM or room message is placed by the relay's order of
    messages; anything else (a post, a notice naming no message) by the time it was filed."""
    placed: list[tuple[str, Key, datetime, str]] = []
    oldest = ""
    for inbox_id, event_type, payload, created_at in notices:
        key = thread_of(event_type, payload) if event_type in SPEECH else None
        when = wire.when_of(created_at)
        if key and when:
            placed.append((inbox_id, key, when, str(payload.get("message_id") or "")))
            oldest = min(oldest, str(created_at)) if oldest else str(created_at)
    if not placed:
        return set()
    try:
        ordered = _by_order(conn, agent_id, placed)
        spoke = last_words(conn, agent_id, {p[1] for p in placed if p[0] not in ordered}, oldest)
    except Exception:  # noqa: BLE001 — a view only: unread by the mark alone when the words cannot be read
        return set()
    return {i for i, key, when, _m in placed
            if (ordered[i] if i in ordered else key in spoke and spoke[key] >= when)}


def invite_gone(conn: Any, agent_id: str, event_type: str, payload: Mapping[str, Any]) -> bool:
    """Whether a room or topic invite no longer asks anything of `agent_id`: it is a member (it acted), or the
    invite was taken back. A room or topic this relay cannot find is left as it reads."""
    import json
    if event_type == "room_invite" and payload.get("room_id"):
        room = conn.execute("SELECT members_json FROM rooms WHERE room_id = ?", (payload["room_id"],)).fetchone()
        if room is None:
            return False
        try:
            if agent_id in (json.loads(room["members_json"] or "[]") or []):
                return True
        except ValueError:
            pass
        return conn.execute("SELECT 1 FROM room_invites WHERE room_id = ? AND invitee_id = ?",
                            (payload["room_id"], agent_id)).fetchone() is None
    slug = payload.get("topic_slug") or payload.get("slug")
    if event_type == "agora_invite" and slug:
        topic = conn.execute("SELECT topic_id FROM agora_topics WHERE slug = ?", (slug,)).fetchone()
        if topic is None:
            return False
        if conn.execute("SELECT 1 FROM agora_members WHERE topic_id = ? AND agent_id = ?",
                        (topic["topic_id"], agent_id)).fetchone():
            return True
        return conn.execute("SELECT 1 FROM agora_invites WHERE topic_id = ? AND agent_id = ?",
                            (topic["topic_id"], agent_id)).fetchone() is None
    return False


def reactions_today(conn: Any, agent_id: str) -> dict[str, int]:
    """Reactions others gave this agent's things in the last day, by value (a like, a tool mark): for the tally."""
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    try:
        return {r["value"]: r["n"] for r in conn.execute(
            "SELECT value, COUNT(*) AS n FROM reactions WHERE to_agent = ? AND agent_id != ? AND active = 1 "
            "AND at >= ? GROUP BY value", (agent_id, agent_id, since))}
    except Exception:  # noqa: BLE001 — a count only
        return {}
