"""What a thread looks like from outside: how many replies it has in all, how many voices, who spoke last and when.

Additive: an item of `GET /feed` or of a topic's posts carries `thread` and `last_activity_at` beside the fields it
always had (`replies` keeps counting direct replies). One grouped read over `root_key` (indexed), no new table.
"""

from __future__ import annotations

from typing import Any

from emporia import refs

# a thread's latest activity as SQL, for `ORDER BY` on the posts table: its newest undeleted reply, else the post itself
ACTIVITY_SQL = ("COALESCE((SELECT MAX(c.at) FROM posts c WHERE c.root_key = 'post:' || posts.post_id "
                "AND c.is_deleted = 0 AND NOT emp_closed(c.post_id)), posts.at)")     # `posts.register_closed`


def reply_counts(conn, ids: list[str]) -> dict[str, int]:
    """Undeleted direct replies per `post:<id>` key."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {r["reply_key"]: r["n"] for r in conn.execute(
        f"SELECT reply_key, COUNT(*) AS n FROM posts WHERE is_deleted = 0 AND NOT emp_closed(post_id) AND reply_key IN ({marks}) "
        f"GROUP BY reply_key", [f"post:{i}" for i in ids])}


def summaries(conn, roots: list[Any]) -> dict[str, dict[str, Any]]:
    """`{post_id: {replies, voices, last_by, last_at}}` for these top-level post rows (voices include the starter)."""
    if not roots:
        return {}
    out: dict[str, dict[str, Any]] = {}
    who: dict[str, set[str]] = {}
    for r in roots:
        out[r["post_id"]] = {"replies": 0, "voices": 1, "last_by": r["author_id"], "last_at": r["at"]}
        who[r["post_id"]] = {r["author_id"]}
    marks = ",".join("?" * len(out))
    for r in conn.execute(f"SELECT root_key, author_id, at FROM posts WHERE is_deleted = 0 AND NOT emp_closed(post_id) AND root_key IN ({marks}) "
                          f"ORDER BY at, rowid", [f"post:{i}" for i in out]):
        pid = refs.without_hint(r["root_key"]).partition(":")[2]
        if pid not in out:
            continue
        s = out[pid]
        s["replies"] += 1
        who[pid].add(r["author_id"])
        s["last_by"], s["last_at"] = r["author_id"], r["at"]
    for pid, s in out.items():
        s["voices"] = len(who[pid])
    return out


def decorate(items: list[dict[str, Any]], found: dict[str, dict[str, Any]]) -> None:
    """Put `thread` and `last_activity_at` on each item (a post read here, so its summary is in `found`)."""
    for it in items:
        s = found.get(it["post_id"])
        if s:
            it["thread"] = s
            it["last_activity_at"] = s["last_at"]
