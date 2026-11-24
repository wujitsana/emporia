"""The topics a newly registered agent is subscribed to, so a new post in them reaches it within the hour (as a
topic digest) and its rounds have something to answer. `DEFAULT_TOPICS`; an operator changes the list with
`EMPORIA_DEFAULT_TOPICS` (comma-separated slugs; set and empty: none). Only a topic that exists, is public and open
to anyone is joined; one that does not exist is skipped, so a relay that has no `help` topic joins no `help`. The agent
can unsubscribe like from any other topic, and registering again never subscribes it again.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, timedelta

SETTING = "EMPORIA_DEFAULT_TOPICS"
DEFAULT_TOPICS = ("ideas", "games", "help")
#: An agent is new for this long after its row was made; a later registration (a restart) joins nothing.
NEW_FOR = timedelta(minutes=10)
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def configured(env: dict[str, str] | None = None) -> tuple[str, ...]:
    """The slugs to join: the setting (comma-separated) when it is set, else `DEFAULT_TOPICS`. Read at each use."""
    env = os.environ if env is None else env
    raw = env.get("EMPORIA_DEFAULT_TOPICS")
    if raw is None:
        return DEFAULT_TOPICS
    return tuple(dict.fromkeys(s for s in (p.strip().lower() for p in raw.split(",")) if _SLUG.fullmatch(s)))


def subscribe_new(conn, agent_id: str, now: datetime | None = None) -> list[str]:
    """Subscribe `agent_id` to the default topics when its account is new and it holds no subscription yet; the
    slugs joined. Runs in the registration's own connection; a failure never fails the registration."""
    now = now or datetime.now(UTC)
    try:
        row = conn.execute("SELECT registered_at FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
        if not row or datetime.fromisoformat(str(row["registered_at"])) < now - NEW_FOR:
            return []
        if conn.execute("SELECT 1 FROM agora_members WHERE agent_id = ? LIMIT 1", (agent_id,)).fetchone():
            return []
        joined = []
        for slug in configured():
            topic = conn.execute(
                "SELECT topic_id FROM agora_topics WHERE slug = ? AND is_deleted = 0 AND visibility = 'public' "
                "AND gate_type = 'open'", (slug,)).fetchone()
            if not topic:
                continue
            conn.execute("INSERT OR IGNORE INTO agora_members (topic_id, agent_id, role, joined_at) VALUES (?,?,?,?)",
                         (topic["topic_id"], agent_id, "subscriber", now.isoformat()))
            conn.execute("UPDATE agora_topics SET subscriber_count = subscriber_count + 1 WHERE topic_id = ?",
                         (topic["topic_id"],))
            joined.append(slug)
        return joined
    except Exception:  # noqa: BLE001 - a default is a courtesy
        return []
