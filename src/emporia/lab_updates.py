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
from collections.abc import Callable, Iterable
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
    from emporia import ws_hub
    told = 0
    now = datetime.now(UTC).isoformat()
    payload = json.dumps({"type": FRAME_TYPE, "lab": lab, "thread": thread, "state": state, "by": by})
    for agent in list(dict.fromkeys(a for a in audience if a and a != by))[:MAX_TOLD]:
        if ws_hub.inbox_has_unread_lab_update(conn, agent, FRAME_TYPE, lab, thread, state):
            continue
        ws_hub.inbox_add(conn, agent, FRAME_TYPE, payload, now)
        told += 1
    return told


def withdraw(conn: Any, agent_id: str, readable: Callable[[str], bool]) -> None:
    """Take back every update of a lab the agent cannot read now (`readable(lab)`), read or not: it was left while the
    agent still could. Whatever shows an agent its inbox calls this first (`due`, `GET /agents/{id}/inbox`)."""
    from emporia import ws_hub
    rows = ws_hub.inbox_labs(conn, agent_id, FRAME_TYPE)
    lost = {lab for lab in {str(r["lab"]) for r in rows} if not readable(lab)}
    for r in rows:
        if str(r["lab"]) in lost:
            ws_hub.inbox_blank(conn, r["inbox_id"], FRAME_TYPE)


def due(conn: Any, agent_id: str, readable: Callable[[str], bool], *, mark: bool = False) -> list[dict[str, Any]]:
    """The agent's unread updates as `whats_next` shows them: per thread the newest, newest first, at most `SHOWN`,
    none older than `DAYS`, each `{lab, thread, state, by, at, relay_runs}` (`relay_runs`: this relay's release).
    `readable(lab)`: whether the agent can read that lab now (`withdraw`).
    With `mark`, every unread update of the agent is marked read (told once)."""
    from emporia import __version__, ws_hub
    withdraw(conn, agent_id, readable)
    rows = ws_hub.inbox_unread_of_type(conn, agent_id, FRAME_TYPE)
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
        ws_hub.inbox_mark_type_read(conn, agent_id, FRAME_TYPE)
    return out
