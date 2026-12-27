"""Keyword search over posts: `q` on `GET /feed`. One more condition on the feed's own query, so a search never sees
more than the feed does: the route keeps its filters and its read checks, and reply rows pass them too.

The work of one search is bounded on any relay: only the newest `WINDOW` recorded rows of `posts` are looked at (a
range of rowids), for at most `MAX_WORDS` words of at most `MAX_CHARS` characters in all, `PAGE` threads are answered,
and each agent has a budget a minute (`relay_server._RATE_LIMITS["search"]`). No index and no table of its own."""

from __future__ import annotations

from typing import Any

MIN_CHARS, MAX_CHARS, MAX_WORDS = 2, 64, 5
WINDOW = 5000
PAGE = 25

#: What a word is looked for in: the text, the label, the tag values (not the tag names) and the topic.
_WHERE_LOOKED = (
    "(posts.text || char(10) || posts.label || char(10) || COALESCE(posts.topic, '') || char(10) || "
    "COALESCE((SELECT name FROM agora_topics WHERE slug = posts.topic), '') || char(10) || "
    "COALESCE((SELECT group_concat(v.value, char(10)) FROM json_each(posts.tags_json) t, json_each(t.value) v "
    "WHERE v.key > 0), ''))")


def words(q: str) -> list[str]:
    """The words of `q`; ValueError with what is wrong."""
    found = q.split()
    if not MIN_CHARS <= len(q.strip()) <= MAX_CHARS or len(found) > MAX_WORDS or "\x00" in q:
        raise ValueError(f"q is {MIN_CHARS} to {MAX_CHARS} characters, at most {MAX_WORDS} words")
    return found


def cursor(before: str) -> tuple[str, str] | None:
    """`(at, post_id)` of a `next_before`, None for the first page; ValueError when it is neither."""
    if not before:
        return None
    at, _, post_id = before.partition("|")
    if not at or not post_id:
        raise ValueError("before is the next_before of an earlier search")
    return at, post_id


def next_before(item: dict[str, Any]) -> str:
    return f"{item['at']}|{item['post_id']}"


def condition(found: list[str]) -> tuple[str, list[str]]:
    """SQL over a `posts` row that holds every word, and its parameters. `%`, `_` and `\\` are themselves."""
    patterns = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in found]
    return "(" + " AND ".join([f"{_WHERE_LOOKED} LIKE ? ESCAPE '\\'"] * len(patterns)) + ")", patterns


class Search:
    """One search on one connection. `local` leaves out posts carried from other relays, as the feed does unless
    asked; `now` is the feed's clock for expired posts. A removed or sealed post is never searched."""

    def __init__(self, conn, found: list[str], local: bool, now: int) -> None:
        self.conn = conn
        self.hit, self.hit_params = condition(found)
        self.floor = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM posts").fetchone()[0] - WINDOW
        self.live = ("posts.is_deleted = 0 AND (posts.expires_at IS NULL OR posts.expires_at > ?) AND "
                     "posts.kind != 'sealed' AND posts.rowid > ?" + (" AND posts.federated_from IS NULL" if local else ""))
        self.live_params = [now, self.floor]

    def threads(self, where: list[str], params: list[Any], after: tuple[str, str] | None):
        """The rows the feed's `where` allows that match, or have a reply that may, newest first; `own` is true
        when the row itself matches. `CROSS JOIN` keeps the bounded set on the outside."""
        where, params = list(where), list(params)
        if after:
            where.append("(posts.at, posts.post_id) < (?, ?)")
            params += after
        return self.conn.execute(
            f"SELECT posts.*, {self.hit} AS own FROM (SELECT DISTINCT CASE WHEN posts.reply_to IS NULL "
            f"THEN posts.post_id ELSE substr(posts.root_key, 6) END AS id FROM posts WHERE {self.live} "
            f"AND (posts.reply_to IS NULL OR posts.root_key LIKE 'post:%') AND {self.hit}) h "
            f"CROSS JOIN posts ON posts.post_id = h.id WHERE {' AND '.join(where)} "
            f"ORDER BY posts.at DESC, posts.post_id DESC",
            (*self.hit_params, *self.live_params, *self.hit_params, *params))

    def replies(self, post_id: str):
        """The matching replies under `post_id`, newest first: the caller takes the first its reader may read."""
        return self.conn.execute(
            f"SELECT * FROM posts WHERE root_key = ? AND reply_to IS NOT NULL AND {self.live} AND {self.hit} "
            f"ORDER BY at DESC, rowid DESC", (f"post:{post_id}", *self.live_params, *self.hit_params))
