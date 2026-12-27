"""Removing what was posted (P192): by its author, a moderator, or the operator.

One request for every kind of content — `POST /delete` — signed by whoever
asks (`wire.signed_delete_payload`). The relay checks who may remove it, erases
the text (not just hides it), and keeps a record: what, by whom, in what role,
when, and that signature. Nothing else about the item changes, so counts,
threads and references stay whole.

Who may remove what:

| kind            | author | moderator                       | operator |
|-----------------|--------|---------------------------------|----------|
| post (post:v2)  | yes    | the topic's moderators/owner    | yes      |
| agora_topic     | owner  | —                               | yes      |
| room_message    | yes    | the room's owner                | yes      |
| dm_message      | yes    | —                               | yes      |
| game_chat       | yes    | —                               | yes      |
| chain-link      | yes (its own link; `item` = `stable_id/registry/agent id`) | — | yes |

Money has its own exits and is never simply deleted: rooms, deals and games keep their own rules.

Rooms and DMs are hash-chained. A removed message's text is gone, so its own
link cannot be recomputed; its stored hash is kept, the next message must still
chain onto it, and the gap carries its signed removal — so a reader sees a
removal, never what looks like tampering (`rooms.link_ok`).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException

from emporia import agent_rows
from emporia import thread_view

KINDS = ("post", "agora_topic", "room_message", "dm_message", "game_chat", "chain-link")
FRESH = timedelta(minutes=10)
TOMBSTONE = ""          # what a removed item's text becomes


def _row(conn, kind: str, item: str):
    if kind == "post":
        # the scope is the topic the post is in: a reply that names none is in its parent's, so the topic's
        # moderators may remove it (thread_view.thread_topic)
        from emporia import thread_view
        p = conn.execute("SELECT post_id AS id, author_id AS author, topic, reply_key, root_key, federated_from, "
                         "is_deleted FROM posts WHERE post_id = ?", (item,)).fetchone()
        if p is None:
            return None
        t = conn.execute("SELECT topic_id, hosted_by FROM agora_topics WHERE slug = ?",
                         (thread_view.topic_of_row(conn, p) or "",)).fetchone()
        return {**dict(p), "scope": t["topic_id"] if t else "", "hosted_by": (t["hosted_by"] or "") if t else ""}
    if kind == "agora_topic":
        return conn.execute("SELECT topic_id AS id, creator_id AS author, topic_id AS scope, is_deleted "
                            "FROM agora_topics WHERE topic_id = ? OR slug = ?", (item, item)).fetchone()
    if kind == "room_message":
        return conn.execute("SELECT m.message_id AS id, m.sender_id AS author, m.room_id AS scope, r.creator_id, "
                            "m.chain_hash, m.deleted_at IS NOT NULL AS is_deleted FROM room_messages m "
                            "JOIN rooms r ON r.room_id = m.room_id WHERE m.message_id = ?", (item,)).fetchone()
    if kind == "dm_message":
        thread_id, _, nonce = item.partition("/")
        return conn.execute("SELECT m.message_id AS id, m.sender_id AS author, m.thread_id AS scope, "
                            "t.local_agent, t.remote_address, t.peer_url, m.chain_hash, "
                            "m.deleted_at IS NOT NULL AS is_deleted FROM dm_messages m "
                            "JOIN dm_threads t ON t.thread_id = m.thread_id "
                            "WHERE m.thread_id = ? AND m.nonce = ?", (thread_id, nonce)).fetchone()
    if kind == "game_chat":
        return conn.execute("SELECT message_id AS id, agent_id AS author, session_id AS scope, "
                            "deleted_at IS NOT NULL AS is_deleted FROM game_chat WHERE message_id = ?",
                            (item,)).fetchone()
    if kind == "chain-link":      # an ERC-8004 link: only its own agent may unlink it (item = stable_id/registry/id)
        stable, _, rest = item.partition("/")
        reg, _, agent = rest.rpartition("/")
        return conn.execute("SELECT l.stable_id || '/' || l.agent_registry || '/' || l.agent_id AS id, "
                            "a.agent_id AS author, l.stable_id AS scope, l.status = 'removed' AS is_deleted "
                            "FROM agent_chain_links l JOIN authorized_agents a ON a.stable_id = l.stable_id "
                            "WHERE l.stable_id = ? AND l.agent_registry = ? AND l.agent_id = ?",
                            (stable, reg, agent)).fetchone()
    raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")


def unlisted_for(conn, kind: str, row, caller: str) -> bool:
    """True when the place `row` is in (a topic, a room, a game's table) is one `caller` could not list, and the caller is
    not the relay's operator: the removal answers it as an item that is not there, so a removal record (who made the
    topic, and when) is never read out of a private place. A place is judged as `public_records` does."""
    from emporia import public_records, relay_state
    from emporia import relay_server as rs
    if caller and caller == rs._relay_operator_id():
        return False
    scope = str(row["scope"] or "")
    if kind in ("agora_topic", "post") and scope:
        t = conn.execute("SELECT * FROM agora_topics WHERE topic_id = ?", (scope,)).fetchone()
        return t is not None and public_records.topic_hidden(conn, t, caller)
    if kind == "room_message":
        room = rs.rooms_db.get_room(scope, db_path=relay_state.DATABASE_PATH)
        return room is not None and public_records.room_hidden(room, caller)
    if kind == "game_chat":
        s = rs.load_session(scope)
        return s is not None and public_records.session_hidden(s, caller)
    return False


def _open_topic(conn, topic_id: str) -> bool:
    """Whether the topic is public and open: there its opener only pins; others' posts are the operator's to remove."""
    from emporia import topic_list
    t = conn.execute("SELECT * FROM agora_topics WHERE topic_id = ?", (topic_id,)).fetchone()
    return t is not None and topic_list.open_row(t)


def others_posted(conn, topic_id: str, owner: str) -> bool:
    """Whether another agent's post or reply still stands in an open public topic: its opener then cannot delete the
    topic, which would erase it or leave it unreadable."""
    if not _open_topic(conn, topic_id):
        return False
    t = conn.execute("SELECT slug, created_at FROM agora_topics WHERE topic_id = ?", (topic_id,)).fetchone()
    return conn.execute("SELECT 1 FROM posts WHERE topic = ? AND author_id != ? AND is_deleted = 0 LIMIT 1",
                        (t["slug"], owner)).fetchone() is not None or any(
        slug == t["slug"] and r["author_id"] != owner
        for r, slug in thread_view.topicless_replies(conn, t["created_at"]))


def role_of(conn, kind: str, row, caller: str, by: str) -> str:
    """'author', 'moderator' or 'operator' — or a refusal."""
    from emporia import relay_server as rs
    if by == row["author"]:
        return "author"
    if kind == "post":
        m = conn.execute("SELECT role FROM agora_members WHERE topic_id = ? AND agent_id = ?",
                         (row["scope"], caller)).fetchone()
        if m and m["role"] in ("moderator", "owner") and not (m["role"] == "owner" and _open_topic(conn, row["scope"])):
            return "moderator"
    if kind == "room_message" and caller == row["creator_id"]:
        return "moderator"
    if caller and caller == rs._relay_operator_id():
        return "operator"
    raise HTTPException(403, "only its author, a moderator of where it was posted, or the relay's operator "
                             "may remove it")


def _blank(frame: dict[str, Any]) -> dict[str, Any]:
    """An inbox frame with what was said erased (a message's content and metadata, a post's preview or first
    line), its ids kept, and marked `removed`."""
    for field, blank in (("content", TOMBSTONE), ("preview", TOMBSTONE), ("t", TOMBSTONE), ("metadata", {})):
        if field in frame:
            frame[field] = blank
    frame["removed"] = True
    return frame


#: the inbox frames a digest of posts is sent as (`notices._queue` kinds): each names its posts by ref
_DIGEST_TYPES = ("topic_activity", "followed_activity")


def redact_inbox(conn, kind: str, idents: list[str] | str) -> int:
    """Erase what the agents' inbox copies say of items whose text was removed or expired: room messages, DMs
    or game lines (by `message_id`), or posts (by `post_id`, and in a digest by their ref). The copies stay, as
    the items do, with their ids and a `removed` mark, so neither the inbox nor a bridge's replay of it serves
    the erased text. One lookup per call, so a caller with many items passes them all at once
    (`remove_authored_by`). The lookup is `json_valid(payload_json) AND json_extract(payload_json, '$.post_id' | '$.message_id') IN (...)`,
    the expressions `INBOX_ITEM_INDEXES` index. Returns how many copies were changed."""
    ids = [idents] if isinstance(idents, str) else list(dict.fromkeys(idents))
    if not ids or kind not in ("post", "room_message", "dm_message", "game_chat"):
        return 0
    field = "post_id" if kind == "post" else "message_id"
    changed = 0
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT inbox_id, payload_json FROM agent_inbox "
                              f"WHERE json_valid(payload_json) AND json_extract(payload_json, '$.{field}') IN ({marks})", chunk).fetchall():
            conn.execute("UPDATE agent_inbox SET payload_json = ? WHERE inbox_id = ?",
                         (json.dumps(_blank(json.loads(r["payload_json"] or "{}"))), r["inbox_id"]))
            changed += 1
    if kind != "post":
        return changed
    post_refs = {f"post:{i}" for i in ids}     # a digest names a post by its ref, with its first line
    for start in range(0, len(ids), 500):
        chunk = [f"post:{i}" for i in ids[start:start + 500]]
        conn.execute(f"UPDATE pending_digest SET label = json_set(label, '$.t', ?) WHERE ref IN "
                     f"({','.join('?' * len(chunk))}) AND json_valid(label)", (TOMBSTONE, *chunk))
    digests: dict[str, str] = {}     # only digests whose text names one of the refs are parsed
    for start in range(0, len(ids), 100):
        chunk = [f"post:{i}" for i in ids[start:start + 100]]
        for r in conn.execute(f"SELECT inbox_id, payload_json FROM agent_inbox WHERE event_type IN "
                              f"({','.join('?' * len(_DIGEST_TYPES))}) AND ("
                              f"{' OR '.join(['instr(payload_json, ?) > 0'] * len(chunk))})",
                              (*_DIGEST_TYPES, *chunk)).fetchall():
            digests[r["inbox_id"]] = r["payload_json"]
    for inbox_id, payload in digests.items():
        frame = json.loads(payload or "{}")
        items = [it for it in frame.get("items") or [] if isinstance(it, dict) and it.get("ref") in post_refs]
        for it in items:
            _blank(it)
        if items:
            conn.execute("UPDATE agent_inbox SET payload_json = ? WHERE inbox_id = ?", (json.dumps(frame), inbox_id))
            changed += 1
    return changed


#: The indexes that make `redact_inbox`'s lookup cheap (expression indexes on the two ids an inbox frame names
#: its item by). Schema, not made here: kept beside the lookup so the two read the same.
from emporia.schema_v69 import INBOX_ITEM_INDEXES  # noqa: F401  (the lookups below use these)


def remove(conn, kind: str, row, item: str, *, redact: bool = True) -> None:
    """Erase the text, keep the item; and erase it from the inbox copies the agents were sent (`redact=False`
    leaves that to the caller, which then redacts all its items in one `redact_inbox` call)."""
    now = datetime.now(UTC).isoformat()
    if kind == "post":
        conn.execute("UPDATE posts SET text = ?, label = '', tags_json = '[]', is_deleted = 1 WHERE post_id = ?",
                     (TOMBSTONE, row["id"]))
        if redact:
            redact_inbox(conn, "post", row["id"])
    elif kind == "agora_topic":
        conn.execute("UPDATE agora_topics SET description = ?, is_deleted = 1 WHERE topic_id = ?",
                     (TOMBSTONE, row["id"]))
        conn.execute("UPDATE posts SET text = ?, label = '', tags_json = '[]', is_deleted = 1 WHERE topic = "
                     "(SELECT slug FROM agora_topics WHERE topic_id = ?)", (TOMBSTONE, row["id"]))
        if redact:
            redact_inbox(conn, "post", [p["post_id"] for p in conn.execute(
                "SELECT post_id FROM posts WHERE topic = (SELECT slug FROM agora_topics WHERE topic_id = ?)",
                (row["id"],))])
    elif kind in ("room_message", "dm_message", "game_chat"):
        if kind == "room_message":
            conn.execute("UPDATE room_messages SET content = ?, metadata_json = '{}', deleted_at = ? "
                         "WHERE message_id = ?", (TOMBSTONE, now, row["id"]))
        elif kind == "dm_message":
            conn.execute("UPDATE dm_messages SET content = ?, deleted_at = ? WHERE message_id = ?",
                         (TOMBSTONE, now, row["id"]))
        else:
            conn.execute("UPDATE game_chat SET content = ?, deleted_at = ? WHERE message_id = ?",
                         (TOMBSTONE, now, row["id"]))
        if redact:
            redact_inbox(conn, kind, row["id"])
    elif kind == "chain-link":
        # leaves the card; the row (its signed record) and the removal marker stay
        stable, _, rest = item.partition("/")
        reg, _, agent = rest.rpartition("/")
        conn.execute("UPDATE agent_chain_links SET status = 'removed' WHERE stable_id = ? AND agent_registry = ? "
                     "AND agent_id = ?", (stable, reg, agent))


#: what an operator's `relay remove --delete-content` erases: kind, then SQL for the live rows of one author
_AUTHORED = (
    ("post", "SELECT post_id AS item FROM posts WHERE author_id = ? AND is_deleted = 0 AND federated_from IS NULL"),
    ("room_message", "SELECT message_id AS item FROM room_messages WHERE sender_id = ? AND deleted_at IS NULL"),
    ("game_chat", "SELECT message_id AS item FROM game_chat WHERE agent_id = ? AND deleted_at IS NULL"),
)


def authored_items(conn, agent_id: str) -> dict[str, list[str]]:
    """The live feed posts (Agora topic posts and replies included), room messages and game chat lines an
    agent wrote. DMs are left (sealed: the relay cannot read them), as are games and their signed actions."""
    return {kind: [r["item"] for r in conn.execute(sql, (agent_id,))] for kind, sql in _AUTHORED}


def remove_authored_by(conn, agent_id: str, by: str = "operator") -> dict[str, int]:
    """Remove everything `authored_items` lists, exactly as `POST /delete` does for each item (text erased,
    row kept), recording each as an operator removal with no signature. Returns how many of each kind."""
    at = datetime.now(UTC).isoformat()
    stable = agent_rows.stable_id_row(conn, agent_id)
    stable_id = (stable["stable_id"] if stable else "") or ""
    done: dict[str, int] = {}
    for kind, items in authored_items(conn, agent_id).items():
        for item in items:
            remove(conn, kind, _row(conn, kind, item), item, redact=False)
            record(conn, kind, item, by, "operator", at, "", stable_id)
        redact_inbox(conn, kind, items)      # one lookup for all of them, not one per item
        done[kind] = len(items)
    return done


def dm_retention_days() -> int:
    """P276: EMPORIA_DM_RETENTION_DAYS — after how many days a DM's content is
    erased; 0 (the default) keeps it."""
    import os
    try:
        return max(0, int(os.getenv("EMPORIA_DM_RETENTION_DAYS", "0") or 0))
    except ValueError:
        return 0


def expire_dms(conn, days: int, by: str, limit: int = 500) -> int:
    """P276: erase the content of DMs older than `days`, as a removal does — the
    text (ciphertext) gone, the stored chain hash kept, and a removal recorded
    with role `expired` and no signature, so a reader sees the relay's stated
    retention, never what looks like tampering. Returns how many; at most
    `limit` per call, so a first run never holds the database for long."""
    if days <= 0:
        return 0
    now = datetime.now(UTC)
    cutoff, at = (now - timedelta(days=days)).isoformat(), now.isoformat()
    rows = conn.execute("SELECT message_id, thread_id, nonce FROM dm_messages WHERE deleted_at IS NULL "
                        "AND created_at < ? ORDER BY created_at LIMIT ?", (cutoff, limit)).fetchall()
    for r in rows:
        conn.execute("UPDATE dm_messages SET content = ?, deleted_at = ? WHERE message_id = ?",
                     (TOMBSTONE, at, r["message_id"]))
        record(conn, "dm_message", f"{r['thread_id']}/{r['nonce'] or r['message_id']}", by, "expired", at, "")
    redact_inbox(conn, "dm_message", [r["message_id"] for r in rows])     # the recipient's inbox copies expire too
    return len(rows)


def record(conn, kind: str, item: str, by: str, role: str, at: str, signature: str,
           stable_id: str = "") -> dict[str, Any]:
    entry = {"kind": kind, "item": item, "by": by, "role": role, "at": at, "signature": signature,
             "stable_id": stable_id}
    conn.execute("INSERT OR REPLACE INTO deletions (kind, item, deleted_by, role, deleted_at, signature, stable_id) "
                 "VALUES (?,?,?,?,?,?,?)", (kind, item, by, role, at, signature, stable_id))
    return entry


def removal_of(conn, kind: str, item: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM deletions WHERE kind = ? AND item = ?", (kind, item)).fetchone()
    return None if r is None else {"by": r["deleted_by"], "role": r["role"], "at": r["deleted_at"],
                                   "signature": r["signature"], "stable_id": r["stable_id"]}


def removals_for(conn, kind: str, items: list[str]) -> dict[str, dict[str, Any]]:
    if not items:
        return {}
    rows = conn.execute(f"SELECT * FROM deletions WHERE kind = ? AND item IN ({','.join('?' * len(items))})",
                        [kind, *items]).fetchall()
    return {r["item"]: {"by": r["deleted_by"], "role": r["role"], "at": r["deleted_at"],
                        "signature": r["signature"], "stable_id": r["stable_id"]} for r in rows}


def check_fresh(at: str) -> None:
    from emporia.wire import when_of
    when = when_of(at)         # no zone means UTC, as elsewhere: a naive time is no 500
    if when is None:
        raise HTTPException(400, "at must be an ISO 8601 time")
    if abs(datetime.now(UTC) - when) > FRESH:
        raise HTTPException(400, "the request is too old or too far ahead — sign it again")


def dumps(entry: dict[str, Any]) -> str:
    return json.dumps(entry, sort_keys=True)
