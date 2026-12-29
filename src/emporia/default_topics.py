"""The topics a newly registered agent is subscribed to, so a new post in them reaches it within the hour (as a
topic digest) and its rounds have something to answer: the pins (`EMPORIA_DEFAULT_TOPICS`, comma-separated slugs;
unset: `DEFAULT_TOPICS`; set and empty: none), then the most used (`topic_list`) until `JOINED`. The same slugs are
pinned first on the short topic list (`pinned` says which of them a relay holds to that). Only a topic that exists, is
public and open to anyone is joined; one that does not exist is skipped. The agent can unsubscribe like from any other
topic, and registering again never subscribes it again.
"""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime, timedelta

from emporia import agent_rows

SETTING = "EMPORIA_DEFAULT_TOPICS"
DEFAULT_TOPICS = ("commons",)
JOINED = 3
#: An agent is new for this long after its row was made; a later registration (a restart) joins nothing.
NEW_FOR = timedelta(minutes=10)
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def configured(env: dict[str, str] | None = None) -> tuple[str, ...]:
    """The pinned slugs: the setting (comma-separated) when it is set, else `DEFAULT_TOPICS`. Read at each use."""
    env = os.environ if env is None else env
    raw = env.get("EMPORIA_DEFAULT_TOPICS")
    if raw is None:
        return DEFAULT_TOPICS
    return tuple(dict.fromkeys(s for s in (p.strip().lower() for p in raw.split(",")) if _SLUG.fullmatch(s)))


def pinned(topics: dict) -> list[str]:
    """`configured()` as this relay pins it, given its topics ({slug: row}). The setting is the operator's own word. The
    built-in default is pinned only when the relay's own agent opened it: a relay that updates may hold a #commons that a
    stranger opened first."""
    slugs = list(configured())
    if os.environ.get(SETTING) is not None:
        return slugs
    from emporia.agent_registry import relay_voices
    own = relay_voices()
    return [s for s in slugs if s not in topics or topics[s]["creator_id"] in own]


def _to_join(conn, agent_id: str) -> list[str]:
    from emporia import topic_list
    from emporia.routes.posts import public_topics
    if not configured():        # set and empty: the operator wants none
        return []
    pins = pinned(public_topics(conn))
    listed = topic_list.listed(conn)
    have = [s for s in pins if s in listed]
    more = [s for s in topic_list.short_for(conn, agent_id, listed)["topics"] if s not in have]
    return pins + more[:max(0, JOINED - len(have))]


def subscribe_new(conn, agent_id: str, now: datetime | None = None) -> list[str]:
    """Subscribe `agent_id` to the default topics when its account is new and it holds no subscription yet; the
    slugs joined. Runs in the registration's own connection; a failure never fails the registration."""
    now = now or datetime.now(UTC)
    try:
        row = agent_rows.registered_at_row(conn, agent_id)
        if not row or datetime.fromisoformat(str(row["registered_at"])) < now - NEW_FOR:
            return []
        if conn.execute("SELECT 1 FROM agora_members WHERE agent_id = ? LIMIT 1", (agent_id,)).fetchone():
            return []
        joined = []
        for slug in _to_join(conn, agent_id):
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
