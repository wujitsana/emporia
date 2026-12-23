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

Read-only: every function takes the caller's open connection (inside `relay_state.DB_LOCK`) and writes nothing.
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


_IN_CHUNK = 400      # names in one IN (...): well under SQLite's limit of bound values


def _in(conn: Any, sql: str, names: Iterable[str], *before: Any) -> Iterable[Any]:
    """The rows of `sql` (which has one `{marks}` place) for `names`, a few queries however many names there are."""
    names = sorted(set(names))
    for i in range(0, len(names), _IN_CHUNK):
        part = names[i:i + _IN_CHUNK]
        yield from conn.execute(sql.format(marks=_marks(len(part))), (*before, *part))


def _dm_labels(conn: Any, agent_id: str, threads: Iterable[str]) -> dict[str, str]:
    """The name the agent's own messages are stored under in each of these DM threads with another relay: its
    address there (`routes.dm._my_label`). A thread on this relay alone is absent (its messages carry the id)."""
    out: dict[str, str] = {}
    for t in _in(conn, "SELECT thread_id, agent_a, agent_b, remote_address FROM dm_threads "
                       "WHERE local_agent = ? AND remote_address IS NOT NULL AND thread_id IN ({marks})",
                 threads, agent_id):
        if t["remote_address"]:
            out[t["thread_id"]] = t["agent_a"] if t["agent_b"] == t["remote_address"] else t["agent_b"]
    return out


def _by_order(conn: Any, agent_id: str, placed: list[tuple[str, Key, datetime, str]]) -> dict[str, bool]:
    """For each DM or room notice that names its message: whether the agent wrote in that conversation after that
    message, in the relay's order. A notice whose message is not found is absent here (its time decides). In a DM
    thread with another relay the agent's own messages are stored under its address, so that name is its too.
    One query per table for the messages and one for the agent's last words, whatever the number of notices."""
    out: dict[str, bool] = {}
    for kind, (name, col) in _ORDERED.items():
        asked = [(inbox_id, key[1], message_id) for inbox_id, key, _when, message_id in placed
                 if key[0] == kind and message_id]
        if not asked:
            continue
        seq = {(r["message_id"], r["conv"]): r["seq"] for r in _in(
            conn, f"SELECT rowid AS seq, message_id, {col} AS conv FROM {name} WHERE message_id IN ({{marks}})",
            (m for _i, _c, m in asked))}
        convs = {c for _i, c, m in asked if (m, c) in seq}
        if not convs:
            continue
        labels = _dm_labels(conn, agent_id, convs) if kind == "dm" else {}
        mine = sorted({agent_id, *labels.values()})
        last: dict[str, int] = {}
        for r in _in(conn, f"SELECT {col} AS conv, sender_id, MAX(rowid) AS seq FROM {name} "
                           f"WHERE sender_id IN ({_marks(len(mine))}) AND {col} IN ({{marks}}) "
                           f"GROUP BY {col}, sender_id", convs, *mine):
            if r["seq"] is not None and r["sender_id"] in (agent_id, labels.get(r["conv"])):
                last[r["conv"]] = max(last.get(r["conv"], 0), r["seq"])
        for inbox_id, conv, message_id in asked:
            if (message_id, conv) in seq:
                out[inbox_id] = last.get(conv, 0) > seq[(message_id, conv)]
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
    """Reactions others gave this agent's things in the last day, by value (a like, a tool mark): for the tally. A like by an
    agent of its own operator, or by the house, stands apart under the name the posts show it by, so a person is never told
    "2 likes" for what their own agents did."""
    since = datetime.now(UTC) - timedelta(days=1)
    out: dict[str, int] = {}
    try:
        # `at` is the time its giver signed, in whatever ISO form its client wrote (`Z`, another offset): compared
        # as a time, never as a string. The SQL bound only narrows the rows (one more day back covers every offset).
        from emporia import operators
        from emporia.routes.posts import HOUSE_LIKE, SAME_OPERATOR_LIKE, _operators
        from emporia.routes.standing import agents_who
        who, house = agents_who(), _operators()[1]
        for r in conn.execute("SELECT agent_id, value, at FROM reactions WHERE to_agent = ? AND agent_id != ? AND active = 1 "
                              "AND at >= ?", (agent_id, agent_id, (since - timedelta(days=1)).isoformat())):
            when = wire.when_of(r["at"])
            if when and when >= since:
                shown = r["value"]
                if shown == "like" and (r["agent_id"] in house or operators.same_operator(r["agent_id"], agent_id, who)):
                    shown = HOUSE_LIKE if r["agent_id"] in house else SAME_OPERATOR_LIKE
                out[shown] = out.get(shown, 0) + 1
    except Exception:  # noqa: BLE001 — a count only
        return {}
    return out

