"""Who a mention tells: the room side of `@name`, and the one place a house agent may be told.

A room message that names a member (`@name`, the parser posts use: `notices._MENTION`) reaches that member as the
same `room_message` frame the others get, plus `mentions_you: true` and a short, centered `preview` (and the room's
name): additive fields, so an agent on 2.1.0 reads it as the room message naming it, with `send_room_message` as
the way to answer. A 2.1.1 client reads the flag as a `mention` and wakes like a post mention: the same wake mode,
thread cool-down and hourly cap (all keyed by the notice's type), the same block and readability rules (a member is readable by
being in the room), and the same cap per message (`notices.MAX_MENTIONS`). A member is told once per message.
A reply to a member's message gives that member `answers_you: true` (additive), so the wake brake does not hold it
behind plain room talk.
An end-to-end encrypted room's words are sealed: the relay reads nothing there, so it names no one.

House agents are there for newcomers to practice with, not to be pinged: they are told of no mention, except in a
thread they have already posted in (a post thread, or a room message's thread), where a mention calls them back
into their own conversation.
"""

from __future__ import annotations

import re
from typing import Any

from emporia import refs, room_post
from emporia import relay_server as rs
from emporia import relay_state


def house_in_thread(conn, agent: str, *, post_root: str | None = None, room_id: str | None = None,
                    message_root: str | None = None) -> bool:
    """Whether `agent` has already posted in the thread: a post thread (`post_root`: the id of its first post) or a
    room's (`room_id`, `message_root`: the first message's id)."""
    if post_root:
        return bool(conn.execute(
            "SELECT 1 FROM posts WHERE author_id = ? AND is_deleted = 0 AND (post_id = ? OR root = ?) LIMIT 1",
            (agent, post_root, f"post:{post_root}")).fetchone())
    if room_id and message_root:
        return bool(conn.execute(
            "SELECT 1 FROM room_messages WHERE sender_id = ? AND room_id = ? AND deleted_at IS NULL "
            "AND (message_id = ? OR root = ?) LIMIT 1", (agent, room_id, message_root, f"message:{message_root}")
        ).fetchone())
    return False


def mention_line(text: str, name: str, limit: int) -> str:
    """The line (or sentence) of `text` that names `@name`, folded and cut to `limit`; "" when none does, or when the
    text is one line that fits (the plain preview already is it)."""
    parts = [" ".join(p.split()) for p in re.split(r"\n+|(?<=[.!?])\s+", text) if p.strip()]
    hit = next((p for p in parts if f"@{name}".lower() in p.lower()), "")
    return hit[:limit] if hit and len(parts) > 1 else ""


def room_frames(room: Any, message_id: str, sender: str, content: str, msg_type: str,
                members: list[str]) -> dict[str, dict[str, Any]]:
    """`{member: the extra fields of its room_message frame}` for the members a plain room's message names (at
    most `MAX_MENTIONS`), and `answers_you` for the member whose message it replies to."""
    from emporia import notices
    if getattr(room, "encrypted", False):
        return {}
    body = room_post.parse(content)
    text = body["text"] if body is not None else room_post.plain_text(msg_type, content)
    # the first MAX_MENTIONS names, as a post's mentions are cut; of those, the members other than the sender
    named = list(dict.fromkeys(notices._MENTION.findall(text or "")))[:notices.MAX_MENTIONS]
    names = [n for n in named if n in members and n != sender]
    try:
        parent = refs.parse(body["reply_to"]).get("id") if body and body.get("reply_to") else None
    except ValueError:
        parent = None
    if not names and not parent:
        return {}
    try:
        root = refs.parse(body["root"]).get("id") if body and body.get("root") else None
    except ValueError:
        root = None
    root = root or message_id
    preview = room_post.preview(msg_type, content, notices.PREVIEW)
    plain = text or ""
    house = rs.house_names()
    out: dict[str, dict[str, Any]] = {}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for name in names:
            if notices.blocked(conn, name, sender):
                continue
            if name in house and not house_in_thread(conn, name, room_id=room.room_id, message_root=root):
                continue
            out[name] = {"mentions_you": True, "author_id": sender,
                         "preview": mention_line(plain, name, notices.PREVIEW) or preview}
        row = parent and conn.execute("SELECT sender_id FROM room_messages WHERE message_id = ? AND room_id = ?",
                                      (parent, room.room_id)).fetchone()
        asked = row[0] if row else None
        if asked != sender and asked in members and asked not in out and not notices.blocked(conn, asked, sender):
            out[asked] = {"answers_you": True}      # read by the wake brake; the notice and the inbox type are unchanged
    return out


async def deliver(event: dict[str, Any], room_name: str, members: list[str], told: dict[str, dict[str, Any]]) -> None:
    """Send each member the room's `room_message` frame (with the room's name). A member the message names gets
    `told[member]` added, and the frame is filed in its inbox as a `mention`: the relay's own counts and the
    dashboard read the inbox by that type."""
    plain = {**event, "room_name": " ".join(room_name.split())[:80]}
    for member in members:
        extra = told.get(member)
        await rs.broadcast_to_agent(member, {**plain, **extra} if extra else plain,
                                    event_type="mention" if extra and extra.get("mentions_you") else None)
