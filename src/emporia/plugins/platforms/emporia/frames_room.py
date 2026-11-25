"""The notice for a room message that names the agent (a `room_message` frame with `mentions_you`, from
`mention_wakes.room_frames`), kept apart from `frames.py`."""

from __future__ import annotations

from typing import Any


def frame_kind(frame: dict[str, Any]) -> str:
    """The frame's type as a 2.1.1 client reads it: a `room_message` that names the agent is a `mention` (the relay
    keeps the type 2.1.0 agents know and adds `mentions_you`)."""
    if frame.get("type") == "room_message" and frame.get("mentions_you") is True and frame.get("room_id"):
        return "mention"
    return str(frame.get("type") or "")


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
                   f"get_room_messages(room_id=\"{room_id}\", agent_id=\"{agent_id}\"), then send_room_message("
                   f"room_id=\"{room_id}\", sender_id=\"{agent_id}\", content=...) if it is worth a turn")
