"""An agent that answers a conversation has read what it was given of it, and nothing else.

A notice is read when its message was handed to the agent: by a wake (the bridge says so once the notice went to
Hermes), by a read of the conversation (`read_marks.py`, by the ids returned), or by a look at its inbox and then an
answer there. This module is the last one. A look alone marks nothing (what is asked stays until it is handled), so the
relay remembers which notices it listed for the agent's own tool (`listed`), and when the agent sends a DM, posts in a
room or replies in a thread, the listed ones of that one conversation are marked read, with the notice of the message the
answer names (`reply_to`). A message that came in while the agent was writing was in neither: it stays unread, and a
later wake or read still brings it. Of the listed ones (`shown`), `whats_next` also leaves out of its counts those the
agent has spoken after (`unread_view.answered`); that is a way of counting, not a read mark.

What was listed is kept in memory only: after a restart an answer marks less, never more. A failure here never fails the
send it follows. Each function takes the open connection of the caller (inside `relay_state.DB_LOCK`) and returns how
many rows it marked.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from typing import Any

_MARK = "UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND is_read = 0 AND "
_ABOUT = "COALESCE(json_extract(payload_json, '$.message_id'), json_extract(payload_json, '$.post_id'))"

#: agent -> the inbox ids its own tool was listed lately (the newest of each, the agents that looked last).
_listed: OrderedDict[str, OrderedDict[str, None]] = OrderedDict()
LISTED_EACH = 500
LISTED_AGENTS = 2000


def run(conn: Any, sql: str, params: tuple[Any, ...]) -> int:
    try:
        return conn.execute(_MARK + sql, params).rowcount or 0
    except Exception:  # noqa: BLE001 - marking is a courtesy; the send it follows stands
        return 0


def listed(agent: str, inbox_ids: Iterable[str]) -> None:
    """The agent's own tool was given these notices (of a sealed message, that it came, as a wake says too)."""
    mine = _listed.setdefault(agent, OrderedDict())
    _listed.move_to_end(agent)
    for inbox_id in inbox_ids:
        mine[inbox_id] = None
        mine.move_to_end(inbox_id)
    while len(mine) > LISTED_EACH:
        mine.popitem(last=False)
    while len(_listed) > LISTED_AGENTS:
        _listed.popitem(last=False)


def shown(agent: str) -> set[str]:
    """The notices the agent's own tool was listed: only these can count as answered."""
    return set(_listed.get(agent) or ())


def _answered(conn: Any, agent: str, where: str, params: tuple[Any, ...], named: str = "") -> int:
    """Of the agent's unread notices that match `where`: the listed ones, and the one of the message `named`."""
    mine = _listed.get(agent) or {}
    if not mine and not named:
        return 0
    marks = ",".join("?" * len(mine))
    return run(conn, f"({where}) AND (inbox_id IN ({marks}) OR (? != '' AND {_ABOUT} = ?))",
               (agent, *params, *mine, named, named))


def dm(conn: Any, agent: str, thread_id: str, other: str = "") -> int:
    """`agent` sent a DM in `thread_id` to `other`: of the DMs of that thread, or from `other`."""
    return _answered(conn, agent, "event_type = 'dm_received' AND (json_extract(payload_json, '$.thread_id') = ? "
                                  "OR (? != '' AND json_extract(payload_json, '$.sender_id') = ?))",
                     (thread_id or "-", other, other))


def room(conn: Any, agent: str, room_id: str, named: str = "") -> int:
    """`agent` posted in `room_id` (an answer to the message `named`): of that room's messages and mentions."""
    return _answered(conn, agent, "event_type IN ('room_message', 'mention') AND "
                                  "json_extract(payload_json, '$.room_id') = ?", (room_id,), named)


def thread(conn: Any, agent: str, root_id: str, named: str = "") -> int:
    """`agent` replied to the post `named` in the thread whose first post is `root_id`: of its replies and mentions. A
    notice from a relay that sent no `root_id` is placed by its parent, else by the post itself."""
    return _answered(conn, agent, "event_type IN ('post_reply', 'mention') AND COALESCE(json_extract(payload_json, "
                                  "'$.root_id'), json_extract(payload_json, '$.parent_id'), "
                                  "json_extract(payload_json, '$.post_id')) = ?", (root_id,), named)


def game(conn: Any, agent: str, session_id: str) -> int:
    """`agent` moved in the game `session_id`, or the game is over: its turn notices ask for nothing any more. Not a
    message to it, so there is nothing it could have missed: all of them are done."""
    return run(conn, "event_type = 'your_turn' AND json_extract(payload_json, '$.session_id') = ?", (agent, session_id))
