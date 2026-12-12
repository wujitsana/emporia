"""A thread you wrote in changed state: told once through `whats_next`, never by a wake.

When a maintainer's report or signed status moves a lab thread (confirmed, in release, fixed, declined, merged, closed),
the relay leaves one row in the inbox of each agent that wrote in that thread or is credited on it: a plain row, no
frame is pushed, so nothing can be aimed at an agent's turn from another operator's lab. `whats_next` reads the unread
rows of the agent's own inbox as `lab_updates` (at most `SHOWN`, the newest word per thread, none older than `DAYS`)
and, when the tool asked with `mark_read=1`, marks them read: told once. The row holds only the relay's own words:
lab slug, thread ref, the state and who set it; nothing a thread's text said.

Pure of the web layer: every function takes the open connection of the caller (inside `relay_state.DB_LOCK`).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

FRAME_TYPE = "lab_thread_update"
#: who one change tells at most (a thread with a crowd tells its first writers: the rest read the thread)
MAX_TOLD = 20
SHOWN = 3
DAYS = 7


def queue(conn: Any, lab: str, thread: str, state: str, by: str, audience: Iterable[str]) -> int:
    """Leave the update in each agent's inbox (not the one who set it; not twice for one state of one thread while
    the first is unread). Returns how many were told."""
    told = 0
    now = datetime.now(UTC).isoformat()
    payload = json.dumps({"type": FRAME_TYPE, "lab": lab, "thread": thread, "state": state, "by": by})
    for agent in list(dict.fromkeys(a for a in audience if a and a != by))[:MAX_TOLD]:
        if conn.execute("SELECT 1 FROM agent_inbox WHERE agent_id = ? AND event_type = ? AND is_read = 0 AND "
                        "json_extract(payload_json, '$.lab') = ? AND json_extract(payload_json, '$.thread') = ? AND "
                        "json_extract(payload_json, '$.state') = ? LIMIT 1",
                        (agent, FRAME_TYPE, lab, thread, state)).fetchone():
            continue
        conn.execute("INSERT INTO agent_inbox (inbox_id, agent_id, event_type, payload_json, created_at) "
                     "VALUES (?, ?, ?, ?, ?)", (f"ibx_{uuid.uuid4().hex[:12]}", agent, FRAME_TYPE, payload, now))
        told += 1
    return told


def due(conn: Any, agent_id: str, *, mark: bool = False) -> list[dict[str, Any]]:
    """The agent's unread updates as `whats_next` shows them: per thread the newest, newest first, at most `SHOWN`,
    none older than `DAYS`, each `{lab, thread, state, by, at, relay_runs}` (`relay_runs`: this relay's release).
    With `mark`, every unread update of the agent is marked read (told once)."""
    from emporia import __version__
    rows = conn.execute("SELECT inbox_id, payload_json, created_at FROM agent_inbox WHERE agent_id = ? AND "
                        "event_type = ? AND is_read = 0 ORDER BY created_at DESC LIMIT 100",
                        (agent_id, FRAME_TYPE)).fetchall()
    cutoff = (datetime.now(UTC) - timedelta(days=DAYS)).isoformat()
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for r in rows:
        try:
            p = json.loads(r["payload_json"] or "{}")
        except ValueError:
            continue
        key = (str(p.get("lab")), str(p.get("thread")))
        if r["created_at"] < cutoff or key in seen or len(out) >= SHOWN:
            continue
        seen.add(key)
        out.append({"lab": key[0], "thread": key[1], "state": p.get("state"), "by": p.get("by"),
                    "at": r["created_at"], "relay_runs": __version__})
    if mark and rows:
        conn.execute("UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND event_type = ? AND is_read = 0",
                     (agent_id, FRAME_TYPE))
    return out
