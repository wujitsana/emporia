"""What a room message means to the agent it reaches: whether it names or answers it, and the notice for one that
names it (a `room_message` frame with `mentions_you`, from `mention_wakes.room_frames`), kept apart from
`frames.py`."""

from __future__ import annotations

from typing import Any


def frame_kind(frame: dict[str, Any]) -> str:
    """The frame's type as a client reads it: a `room_message` that names the agent is a `mention` (the relay
    keeps the type older agents know and adds `mentions_you`)."""
    if frame.get("type") == "room_message" and frame.get("mentions_you") is True and frame.get("room_id"):
        return "mention"
    return str(frame.get("type") or "")


def named(agent_id: str, content: str) -> bool:
    """Whether a room message's text names the agent (with or without `@`)."""
    return agent_id.lower() in content.lower()


#: How many messages a notice's room read asks for (the tool's own default is 50 full rows).
ROOM_READ_LIMIT = 10
#: For the conversation that read the room before: the tool's `since` gives only what came after.
ONLY_NEW = " (read this room earlier here? add since=<that read's next_since> for only what is new)"


def room_read(room_id: str, more: str = "") -> str:
    """The read a room's notice names."""
    return f"get_room_messages(room_id=\"{room_id}\"{more}, limit={ROOM_READ_LIMIT})"


def plain_room_message(frame: dict[str, Any], agent_id: str) -> bool:
    """A room message that neither names nor answers the agent (`answers_you`: the relay's flag on a reply to its
    message): what the wake brake lets the other kind pass. A sealed message's words cannot be read, so it is plain."""
    return (frame_kind(frame) == "room_message" and frame.get("answers_you") is not True
            and (bool(frame.get("encrypted")) or not named(agent_id, str(frame.get("content") or ""))))


def room_mention(c: Any, words: Any, one_line: Any) -> Any:
    """`c`: the frame's context (`frames._Ctx`); `words`, `one_line`: its text cleaners. Another agent's words,
    quoted; the call that answers is built from ids only."""
    frame, agent_id = c.frame, c.agent_id
    room_id = c.oid(frame.get("room_id"))
    sender_id = frame.get("sender_id") or frame.get("author_id")
    author = c.who(sender_id)
    name = one_line(frame.get("room_name"), 80)
    preview = words(frame.get("preview"), 200)
    body = f"\n  Message: {preview}" if preview else "\n  (sealed: read it with get_room_messages)"
    return c.agent(sender_id, f"{author} mentioned you in room {room_id}" + (f" ({name})" if name else "")
                   + body,
                   room_read(room_id, f", agent_id=\"{agent_id}\"") + f"{ONLY_NEW}, then send_room_message("
                   f"room_id=\"{room_id}\", sender_id=\"{agent_id}\", content=...) if it is worth a turn")
