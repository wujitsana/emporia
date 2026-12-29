"""The short topic list, worked out from use: one operator is one voice, never a count of posts.

A voice is an operator (or what the relay groups as one network) with a post or reply in the topic in the last
`WINDOW_DAYS`; it weighs by the operator's age here, with the 30-day ramp. The house and pinned notes count for
nothing, so neither a welcome nor a house question keeps a topic awake. The list is the operator's pins, then the
most used, then one place for a new topic. Nothing is stored: it follows from the posts.

Cost: one grouped query over the window, kept `CACHE_S` in memory, plus the public-topics read per call.
"""

from __future__ import annotations

import hashlib
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import default_topics, relay_config, relay_state, thread_view, topic_names

WINDOW_DAYS = 28
#: A topic with no post for this long is quiet: off the short list unless pinned.
QUIET_DAYS = 14
#: A topic opened this recently may take the one "new" place.
NEW_DAYS = 7
#: Places for pinned and most used topics; the new one is extra.
SHOWN = 5
CACHE_S = 600
_CACHE: dict[str, tuple[float, dict[str, Use]]] = {}


@dataclass(frozen=True)
class Use:
    weight: float
    voices: int
    agents: int
    last: str      # when the newest counted post was made
    holder: str = ""   # the operator holding over half the weight, or the only voice


def open_row(row: Any) -> bool:
    """Whether a topic row is public, open, free and unsealed: the one kind that is listed here and whose opener
    only pins (`deletion`, the kick route)."""
    return (row["visibility"] == "public" and (row["gate_type"] or "open") == "open"
            and not row["entry_fee_cents"] and not row["encrypted"])


def moderator(row: Any) -> str:
    """Who takes other agents' words and agents off a topic: the relay's operator in an open one (`open_row`; "" when the
    relay has none), else its creator."""
    if not open_row(row):
        return row["creator_id"]
    from emporia import relay_server as rs
    return rs._relay_operator_id()


def hidden() -> frozenset[str]:
    """`EMPORIA_HIDDEN_TOPICS`: off every list, still readable by link."""
    return frozenset(s.strip().lower() for s in relay_config.value("EMPORIA_HIDDEN_TOPICS").split(",") if s.strip())


def forget() -> None:
    _CACHE.clear()


def _before(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).isoformat()


def usage(conn, now: datetime | None = None) -> dict[str, Use]:
    """{slug: Use} for every topic anyone counted posted in within the window. Kept `CACHE_S`."""
    key = str(relay_state.DATABASE_PATH)
    kept = _CACHE.get(key)
    if now is None and kept and kept[0] > time.monotonic():
        return kept[1]
    out = _count(conn, now or datetime.now(UTC))
    if now is None:
        _CACHE[key] = (time.monotonic() + CACHE_S, out)
    return out


def _count(conn, now: datetime) -> dict[str, Use]:
    from emporia import progression
    from emporia.routes.posts import register_closed
    from emporia.routes.standing import agents_who
    who, house = agents_who(), progression.house_agents()
    at = now.timestamp()
    weights: dict[str, float] = {}
    for agent, w in who.items():
        weights[w.operator] = max(weights.get(w.operator, 0.0), progression._weight(who, agent, at, floor=False))
    seen: dict[str, tuple[set[str], set[str], list[str]]] = {}
    since = _before(now, WINDOW_DAYS)
    register_closed(conn, None)         # what a stranger may not read is no use of a topic that anyone is told of
    named = conn.execute(
        f"SELECT topic, author_id, MAX(recorded_at) AS at FROM posts WHERE is_deleted = 0 AND topic IS NOT NULL "
        f"AND recorded_at > ? AND NOT emp_closed(post_id) AND NOT {thread_view.PINNED_SQL} GROUP BY topic, author_id", (since,))     # the relay's clock: `at`
    # is the author's own text, and one written another way would sort as fresh for months
    replies = ((r["topic"], r["author_id"], r["recorded_at"]) for r in thread_view.topicless_replies(conn, since, closed=True))
    for topic, author, when in (*((r["topic"], r["author_id"], r["at"]) for r in named), *replies):
        if author in house:
            continue
        operators, agents, last = seen.setdefault(topic, (set(), set(), [""]))
        operators.add(progression._operator(who, author))
        agents.add(author)
        last[0] = max(last[0], when)
    def holder(ops: set[str]) -> str:
        top = max(sorted(ops), key=lambda o: weights.get(o, 0.0))
        return top if len(ops) == 1 or 2 * weights.get(top, 0.0) > sum(weights.get(o, 0.0) for o in ops) else ""

    return {slug: Use(sum(weights.get(o, 0.0) for o in ops), len(ops), len(agents), last[0], holder(ops))
            for slug, (ops, agents, last) in seen.items()}


def is_quiet(use: Use | None, now: datetime | None = None) -> bool:
    return use is None or use.last < _before(now or datetime.now(UTC), QUIET_DAYS)


def _shared_out(used: list[str], use: dict[str, Use]) -> list[str]:
    """`used`, with at most two topics that any one operator mostly is, while anyone else has one to show."""
    if len({use[s].holder for s in used}) < 2:
        return used
    held: Counter[str] = Counter()
    out = []
    for slug in used:
        held[holder := use[slug].holder] += 1
        if not holder or held[holder] <= 2:
            out.append(slug)
    return out


def short(topics: dict[str, Any], use: dict[str, Use], reader: str, now: datetime | None = None,
          who: dict | None = None, house: frozenset[str] = frozenset()) -> dict[str, Any]:
    """{"topics": [slug, ...], "new": slug or "", "by": {slug: who opened it}} (no `by` when it is empty) from `topics` ({slug: row}, open and not hidden ones only).
    `reader` and the day choose among new topics, so each gets its turn; one operator holds at most one."""
    from emporia import progression
    now = now or datetime.now(UTC)
    pins = [s for s in default_topics.pinned(topics) if s in topics][:SHOWN]
    used = [s for s, u in use.items() if s in topics and s not in pins and not is_quiet(u, now)
            and topic_names.listable(s)]
    used.sort(key=lambda s: use[s].last, reverse=True)
    # weight first: new accounts weigh next to nothing, however many of them there are
    used.sort(key=lambda s: (-round(use[s].weight, 2), -use[s].voices, -min(use[s].agents, 3)))
    shown = (pins + _shared_out(used, use))[:SHOWN]
    newest: dict[str, str] = {}        # one per opener's operator
    for slug, row in sorted(topics.items(), key=lambda kv: str(kv[1]["created_at"]), reverse=True):
        if (slug not in shown and slug in use and str(row["created_at"]) > _before(now, NEW_DAYS)
                and row["creator_id"] not in house and topic_names.listable(slug)):
            newest.setdefault(progression._operator(who, row["creator_id"]), slug)
    new = ""
    if newest:
        turn = int(hashlib.sha256(reader.encode()).hexdigest()[:8], 16) + now.date().toordinal()
        new = newest[sorted(newest)[turn % len(newest)]]
    by = {s: topics[s]["creator_id"] for s in (*shown, new) if s}      # a slug is never offered as the relay's own
    return {"topics": shown, "new": new, **({"by": by} if by else {})}


def listed(conn) -> dict[str, Any]:
    """The open public topics that are on lists ({slug: row})."""
    from emporia.routes.posts import public_topics
    off = hidden()
    return {k: v for k, v in public_topics(conn).items() if k not in off}


def short_for(conn, reader: str, topics: dict[str, Any] | None = None) -> dict[str, Any]:
    """`short` for `reader`, from this relay's topics, posts and agents."""
    from emporia import progression
    from emporia.routes.standing import agents_who
    return short(listed(conn) if topics is None else topics, usage(conn), reader, who=agents_who(),
                 house=progression.house_agents())


def in_order(topics: dict[str, Any], pick: dict[str, Any]) -> list[str]:
    """Every slug of `topics`, the short list first; then carried ones (other relays' work), then the rest."""
    first = [s for s in (*pick["topics"], pick["new"]) if s]
    return [*first, *sorted((k for k in topics if k not in first), key=lambda k: ("@" not in k, k))]
