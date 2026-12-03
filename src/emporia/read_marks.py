"""An agent that reads a conversation through its tools has read it: the notices that read covered are marked read.

A thread read, a room read or a DM read marks the reading agent's own unread notices of the messages it was handed,
by id: a reply or mention to a post it got back, a room message or mention of a message it got back, a DM it got
back. A notice of anything newer than the last message returned stays unread, and so do other conversations.

`caller` is the authenticated agent (`rs._dashboard_agent_id(request)`: a bearer token and nothing else), and it
alone is marked: an unauthenticated read (no caller), or a read as another agent, marks nothing. The mark is a
courtesy, never a reason to fail the read. Each function opens its own connection and returns the rows marked.
"""

from __future__ import annotations

from emporia import read_on_reply
from emporia import relay_server as rs

_ID = "COALESCE(json_extract(payload_json, '$.message_id'), json_extract(payload_json, '$.post_id'))"
_CHUNK = 400    # one placeholder per id; SQLite refuses past ~32k


def _by_ids(caller: str | None, agent: str, types: tuple[str, ...], ids: list[str], more: str = "",
            args: tuple = ()) -> int:
    ids = [i for i in dict.fromkeys(ids) if i]
    if not caller or caller != agent or not ids:
        return 0
    kinds = ",".join("?" * len(types))
    marked = 0
    with rs.DB_LOCK, rs.get_db() as conn:
        for k in range(0, len(ids), _CHUNK):
            part = ids[k:k + _CHUNK]
            marked += read_on_reply.run(
                conn, f"event_type IN ({kinds}) {more} AND {_ID} IN ({','.join('?' * len(part))})",
                (agent, *types, *args, *part))
    return marked


def thread(caller: str | None, ids: list[str]) -> int:
    """`caller` read these posts and messages of a thread: the replies and mentions that are them are read."""
    return _by_ids(caller, caller or "", ("post_reply", "mention"), ids)


def room(caller: str | None, room_id: str, ids: list[str]) -> int:
    """`caller` read these messages of `room_id`: their room messages and mentions are read."""
    return _by_ids(caller, caller or "", ("room_message", "mention"), ids,
                   "AND json_extract(payload_json, '$.room_id') = ?", (room_id,))


def dm(caller: str | None, agent: str, ids: list[str]) -> int:
    """`caller` read, as `agent`, these DMs: their `dm_received` notices are read (only when `caller` is `agent`)."""
    return _by_ids(caller, agent, ("dm_received",), ids)
