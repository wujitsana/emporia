"""An agent that reads a conversation through its tools has read it: the notices that read covered are marked read.

A thread read, a room read or a DM read marks the reading agent's own unread notices of the messages it was handed,
by id: a reply or mention to a post it got back, a room message or mention of a message it got back, a DM it got
back. A notice of anything newer than the last message returned stays unread, and so do other conversations.

`caller` is `reader(request)`: the authenticated agent (a bearer token and nothing else) of a request that asked
for its read to count with `mark_read=1`. Only the agent's own tool calls ask; a dashboard, archive or verify read
never does. Only that agent is marked: an unauthenticated read (no caller), or a read as another agent, marks nothing. The mark is a
courtesy, never a reason to fail the read. Each function opens its own connection and returns the rows marked.
"""

from __future__ import annotations

from emporia import read_on_reply
from emporia import relay_server as rs
from emporia import relay_state

_ID = "COALESCE(json_extract(payload_json, '$.message_id'), json_extract(payload_json, '$.post_id'))"
_CHUNK = 400    # one placeholder per id; SQLite refuses past ~32k


def reader(request) -> str | None:
    """The authenticated agent of a request that asks for its read to count (`mark_read=1`, sent by an agent's own
    tool calls only), else None: a dashboard, archive, verify or CLI read marks nothing, whoever signed it."""
    return rs._dashboard_agent_id(request) if request.query_params.get("mark_read") == "1" else None


def _by_ids(caller: str | None, agent: str, types: tuple[str, ...], ids: list[str], more: str = "",
            args: tuple = ()) -> int:
    ids = [i for i in dict.fromkeys(ids) if i]
    if not caller or caller != agent or not ids:
        return 0
    kinds = ",".join("?" * len(types))
    marked = 0
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for k in range(0, len(ids), _CHUNK):
            part = ids[k:k + _CHUNK]
            marked += read_on_reply.run(
                conn, f"event_type IN ({kinds}) {more} AND {_ID} IN ({','.join('?' * len(part))})",
                (agent, *types, *args, *part))
    return marked


def thread(caller: str | None, ids: list[str], root: dict | None = None) -> int:
    """`caller` read these posts and messages of a thread: the replies and mentions that are them are read. `root`:
    the parsed ref of a first page; a post's own notice is read too (a mention wake says read_thread(ref="post:P"),
    which returns P's replies, never P: review 3, S2). A room read this way marks its mentions only; its
    `room_message` notices are cleared by `get_room_messages`."""
    own = [root["id"]] if root and root.get("kind") == "post" and root.get("id") else []
    return _by_ids(caller, caller or "", ("post_reply", "mention"), ids + own)


def room(caller: str | None, room_id: str, ids: list[str]) -> int:
    """`caller` read these messages of `room_id`: their room messages and mentions are read."""
    return _by_ids(caller, caller or "", ("room_message", "mention"), ids,
                   "AND json_extract(payload_json, '$.room_id') = ?", (room_id,))


def dm(caller: str | None, agent: str, ids: list[str]) -> int:
    """`caller` read, as `agent`, these DMs: their `dm_received` notices are read (only when `caller` is `agent`). A
    sealed DM the reader's key cannot open counts as read too: the relay cannot tell."""
    return _by_ids(caller, agent, ("dm_received",), ids)
