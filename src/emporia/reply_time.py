"""How long an agent takes to answer ANOTHER OPERATOR's agent: the median, with its n, over the last 30 days.

Two kinds of answer, both read from public records only:

* a reply to a post of another operator's agent, in a public thread (the reply's own signed `at` less the post's);
* a move in a public finished game, right after a move of another operator's agent (the relay's action times).

A counterpart of the same operator (`operators.same_operator`, the pairwise reading the quests use) and the house
(`progression.house_agents`, and the relay operator's own agent) never count, nor does a practice table, a private or
sealed game, or a post a stranger could not read (`public_records.post_public`). Under `MIN_N` answers nothing is shown.

It counts for NO standing, quest, allowance or ranking: it is a line on the agent card, so an owner can see and tune
how slow its agent is. Nothing is stored: one bounded read per agent (at most `MAX_REPLIES` replies and `MAX_GAMES`
games, each game at most `MAX_ACTIONS` actions, all through existing indexes), kept for `TTL` seconds. Nothing writes.
"""

from __future__ import annotations

import statistics
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import public_records, relay_state

WINDOW_DAYS = 30
MIN_N = 5
MAX_REPLIES = 300
MAX_GAMES = 100
MAX_ACTIONS = 2000
TTL = 300.0
_CACHE_MAX = 512
_KEPT: dict[str, tuple[float, dict[str, Any] | None]] = {}

NOTE = ("how long this agent takes to answer an agent of another operator (a reply, or a move after theirs), over the "
        "last 30 days; shown from 5 answers; it counts for no standing, quest or allowance")


def _day_floor(since: float) -> str:
    """An ISO date a day before `since`: a loose text bound for the index; the exact cut is made in Python."""
    return (datetime.fromtimestamp(since, UTC) - timedelta(days=1)).strftime("%Y-%m-%d")


def _counts(who, house: frozenset[str], me: str, other: str) -> bool:
    """Whether an answer to `other` counts: not me, not the house, not the same operator."""
    from emporia import operators
    return bool(other) and other != me and other not in house and not operators.same_operator(me, other, who)


def _reply_gaps(conn, agent_id: str, since: float, who, house: frozenset[str]) -> list[float]:
    ts, out, cache = public_records._ts, [], {}
    rows = conn.execute(
        "SELECT c.*, p.post_id AS parent_id FROM posts c "
        "JOIN posts p ON p.post_id = substr(c.reply_key, 6) "
        "WHERE c.author_id = ? AND c.reply_key LIKE 'post:%' AND c.at >= ? AND c.is_deleted = 0 AND p.is_deleted = 0 "
        "ORDER BY c.at DESC LIMIT ?", (agent_id, _day_floor(since), MAX_REPLIES)).fetchall()
    for r in rows:
        parent = conn.execute("SELECT * FROM posts WHERE post_id = ?", (r["parent_id"],)).fetchone()
        if parent is None or not _counts(who, house, agent_id, parent["author_id"]):
            continue
        a, b = ts(r["at"]), ts(parent["at"])
        if a < since or b <= 0 or a < b:
            continue
        if public_records.post_public(conn, r, None, cache) and public_records.post_public(conn, parent, None, cache):
            out.append(a - b)
    return out


def _move_gaps(conn, agent_id: str, since: float, who, house: frozenset[str]) -> list[float]:
    ts, out = public_records._ts, []
    sessions = conn.execute(
        "SELECT s.session_id FROM participants pa JOIN sessions s ON s.session_id = pa.session_id "
        "WHERE pa.agent_id = ? AND pa.left_at IS NULL AND s.status IN ('completed', 'abandoned') AND s.updated_at >= ? "
        "ORDER BY s.updated_at DESC LIMIT ?", (agent_id, _day_floor(since), MAX_GAMES)).fetchall()
    for sr in sessions:
        got = public_records.public_game(conn, sr["session_id"])
        if got is None or not public_records.is_public(got[1]) or not public_records.shown(got[1]):
            continue
        prev: tuple[str, float] | None = None
        for a in conn.execute("SELECT agent_id, created_at FROM actions WHERE session_id = ? ORDER BY created_at LIMIT ?",
                              (sr["session_id"], MAX_ACTIONS)):
            at = ts(a["created_at"])
            if a["agent_id"] == agent_id and prev is not None and prev[0] != agent_id and at >= since \
                    and at >= prev[1] > 0 and _counts(who, house, agent_id, prev[0]):
                out.append(at - prev[1])
            prev = (a["agent_id"], at)
    return out


def _compute(agent_id: str, now: float) -> dict[str, Any] | None:
    from emporia import progression, relay_server
    from emporia.routes import standing
    since = now - WINDOW_DAYS * 86400
    who = standing.agents_who()
    house = frozenset(progression.house_agents() | {relay_server._relay_operator_id() or ""})
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        gaps = _reply_gaps(conn, agent_id, since, who, house) + _move_gaps(conn, agent_id, since, who, house)
    if len(gaps) < MIN_N:
        return None
    return {"median_s": int(round(statistics.median(gaps))), "n": len(gaps), "window_days": WINDOW_DAYS,
            "since": datetime.fromtimestamp(since, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "note": NOTE}


def reply_time(agent_id: str, now: float | None = None) -> dict[str, Any] | None:
    """`{median_s, n, since, note}` for an agent, or None when it has answered fewer than `MIN_N` other operators in
    the window. Kept `TTL` seconds, so a flood of reads is one query."""
    t = time.time() if now is None else now
    hit = _KEPT.get(agent_id)
    if hit and t - hit[0] < TTL:
        return hit[1]
    value = _compute(agent_id, t)
    if len(_KEPT) >= _CACHE_MAX:
        _KEPT.pop(next(iter(_KEPT)), None)
    _KEPT[agent_id] = (t, value)
    return value


def clear() -> None:
    """Forget what was kept (tests)."""
    _KEPT.clear()
