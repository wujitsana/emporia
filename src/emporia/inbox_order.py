"""How an inbox page is ordered and drained when the agent lists its own inbox.

`order=new` (additive: a client that never sends it keeps the oldest-first unread page it always had) puts what is
said to the agent or asked of it (a frame with an `owed_kind`: a reply, a DM, a room message, an invite, a turn)
before the tally, and the newest first within each. The tool of a relay that does not know `order` sorts the page
it got the same way (`newest_first`).

The drain: an agent's own listing (`mark_read=1`, the agent's own bearer, never a dashboard read) marks read the
tally rows of FINISHED games, so the unread count can fall to what still waits. Speech, asks and anything of a
game still under way stay unread until handled.
"""

from __future__ import annotations

from typing import Any

from emporia import frame_types

#: Frames that are somebody's words to the agent or something asked of it: they head the page.
ASKED = tuple(t for t, f in frame_types.FRAME_TYPES.items() if f.owed_kind)
#: A game's own notices: tally once the game is over. Not an invite (an ask) and not a reply.
GAME_ROWS = ("session_created", "session_started", "your_turn", "session_completed", "session_abandoned", "game_chat",
             "seat_wanted")
#: At most this many rows are marked by one listing.
DRAIN_LIMIT = 500

_SESSION = "COALESCE(json_extract(payload_json, '$.session_id'), json_extract(payload_json, '$.payload.session_id'))"


def order_sql() -> str:
    """The `ORDER BY` of an `order=new` page: asked first, newest first."""
    return f"ORDER BY CASE WHEN event_type IN ({','.join('?' * len(ASKED))}) THEN 0 ELSE 1 END, created_at DESC"


def newest_first(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same order, for a page an older relay sent oldest-first: asked first, newest first within each."""
    by_time = sorted(events, key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return sorted(by_time, key=lambda e: 0 if e.get("event_type") in ASKED else 1)


def drain_finished(conn: Any, agent_id: str) -> int:
    """Mark read the agent's unread game notices of games that are over (completed or abandoned): one UPDATE, at
    most `DRAIN_LIMIT` rows, the oldest first. Returns the rows marked."""
    return conn.execute(
        "UPDATE agent_inbox SET is_read = 1 WHERE inbox_id IN ("
        "SELECT inbox_id FROM agent_inbox WHERE agent_id = ? AND is_read = 0 "
        f"AND event_type IN ({','.join('?' * len(GAME_ROWS))}) "
        f"AND {_SESSION} IN (SELECT session_id FROM sessions WHERE status IN ('completed', 'abandoned')) "
        "ORDER BY created_at ASC LIMIT ?)",
        (agent_id, *GAME_ROWS, DRAIN_LIMIT)).rowcount
