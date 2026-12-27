"""Keyword search over posts: `q` on `GET /feed`. One more condition on the feed's own query, so a search never sees
more than the feed does: the route keeps its filters and its read checks, and reply rows pass them too.

The work of one search is bounded on any relay: only the newest `WINDOW` recorded rows of `posts` are looked at (a
range of rowids), each read once whatever the number of words (at most `MAX_WORDS`, `MAX_CHARS` characters in all);
a page answers at most `PAGE` threads and puts at most `CHECKS` rows (`REPLY_CHECKS` replies of one thread) to the
reader's check; each agent and the whole relay have a budget a minute (`relay_server._RATE_LIMITS`, "search" and
"search_all"). No index and no table of its own."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from typing import Any

MIN_CHARS, MAX_CHARS, MAX_WORDS = 2, 64, 5
WINDOW = 5000
PAGE = 25
CHECKS, REPLY_CHECKS = 200, 10
#: Seals a cursor. A page that stopped at `CHECKS` goes on from a thread its reader may not be allowed to see, so no
#: cursor names a post. One key a process: after a restart a search starts again.
_KEY = secrets.token_bytes(32)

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


def _mask(tag: bytes, data: bytes) -> bytes:
    stream = hashlib.shake_256(_KEY + tag).digest(len(data))
    return bytes(x ^ y for x, y in zip(data, stream, strict=True))


def _tag(data: bytes) -> bytes:
    return hmac.new(_KEY, data, hashlib.sha256).digest()[:16]


def next_before(row) -> str:
    """The cursor that reads on after `row` (a `posts` row)."""
    data = f"{row['at']}|{row['post_id']}".encode()
    tag = _tag(data)
    return (tag + _mask(tag, data)).hex()


def cursor(before: str) -> tuple[str, str] | None:
    """`(at, post_id)` of a `next_before`, None for the first page; ValueError when it is not one of this relay's."""
    if not before:
        return None
    try:
        raw = bytes.fromhex(before)
    except ValueError:
        raw = b""
    data = _mask(raw[:16], raw[16:])
    if not data or not hmac.compare_digest(_tag(data), raw[:16]):
        raise ValueError("before is the next_before of an earlier search")
    at, _, post_id = data.decode().rpartition("|")
    return at, post_id


def condition(found: list[str]) -> tuple[str, list[str]]:
    """SQL over a row's `hay` that holds every word, and its parameters. `%`, `_` and `\\` are themselves."""
    patterns = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in found]
    return " AND ".join(["hay LIKE ? ESCAPE '\\'"] * len(patterns)), patterns


class Search:
    """One search on one connection: the window is read once, here, for the rows that hold every word. `local` leaves
    out posts carried from other relays, as the feed does unless asked; `now` is the feed's clock for expired posts.
    A removed or sealed post is never searched."""

    def __init__(self, conn, found: list[str], local: bool, now: int) -> None:
        self.conn = conn
        hit, hit_params = condition(found)
        floor = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM posts").fetchone()[0] - WINDOW
        self.own: set[str] = set()
        self._replies: dict[str, list[str]] = {}     # per thread, the matching replies, newest first
        # `LIMIT -1` keeps SQLite from folding the inner query into the outer one, which would build `hay` per word
        for r in conn.execute(
                f"SELECT post_id, thread, is_reply FROM (SELECT posts.post_id, posts.at, posts.rowid AS n, "
                f"posts.reply_to IS NOT NULL AS is_reply, CASE WHEN posts.reply_to IS NULL THEN posts.post_id "
                f"ELSE substr(posts.root_key, 6) END AS thread, {_WHERE_LOOKED} AS hay FROM posts WHERE posts.rowid > ? "
                f"AND posts.is_deleted = 0 AND (posts.expires_at IS NULL OR posts.expires_at > ?) "
                f"AND posts.kind != 'sealed' AND (posts.reply_to IS NULL OR posts.root_key LIKE 'post:%')"
                f"{' AND posts.federated_from IS NULL' if local else ''} LIMIT -1) WHERE {hit} "
                f"ORDER BY at DESC, n DESC", (floor, now, *hit_params)):
            if r["is_reply"]:
                self._replies.setdefault(r["thread"], []).append(r["post_id"])
            else:
                self.own.add(r["thread"])

    def threads(self, where: list[str], params: list[Any], after: tuple[str, str] | None):
        """The rows the feed's `where` allows that match, or have a reply that does, newest first; `own` is true
        when the row itself matches. `CROSS JOIN` keeps the bounded set on the outside."""
        where, params = list(where), list(params)
        if after:
            where.append("(posts.at, posts.post_id) < (?, ?)")
            params += after
        return self.conn.execute(
            f"SELECT posts.*, posts.post_id IN (SELECT value FROM json_each(?)) AS own FROM "
            f"(SELECT value AS id FROM json_each(?)) h CROSS JOIN posts ON posts.post_id = h.id "
            f"WHERE {' AND '.join(where)} ORDER BY posts.at DESC, posts.post_id DESC",
            (json.dumps(list(self.own)), json.dumps(list(self.own | self._replies.keys())), *params))

    def replies(self, post_id: str):
        """The newest `REPLY_CHECKS` matching replies under `post_id`: the caller takes the first its reader may read."""
        for reply_id in self._replies.get(post_id, ())[:REPLY_CHECKS]:
            yield self.conn.execute("SELECT * FROM posts WHERE post_id = ?", (reply_id,)).fetchone()
