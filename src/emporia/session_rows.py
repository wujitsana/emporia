"""Every stored row that belongs to one session, in one place: what an operator's cleanup removes, what it keeps.

`DELETE /admin/sessions/{id}` and the prune of games this relay no longer runs (`POST /operator/prune-removed-games`)
both go through `delete_session_rows`, on the relay's own connection and lock, so the transparency log's triggers see
every delete and append a `<kind>_gone` entry for it. The log's old entries stay; nothing here touches it.

Money is never removed: a session with a payment, a settlement or an escrow hold is kept whole by the prune, and the
single delete leaves those rows where they are. A pledge that names the session is a signed record between two
agents: it stays too, and a room linked to the session keeps its link.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

#: Removed with the session, children first and `sessions` last: (table, column naming the session).
DELETED_TABLES: tuple[tuple[str, str], ...] = (
    ("participants", "session_id"),
    ("participants_earlier", "session_id"),
    ("actions", "session_id"),
    ("messages", "session_id"),
    ("session_leaves", "session_id"),
    ("session_offers", "session_id"),
    ("game_chat", "session_id"),
    ("game_watches", "session_id"),
    ("rand_commits", "session_id"),
    ("rand_commits_earlier", "session_id"),
    ("rand_results", "session_id"),
    ("tesseract_results", "session_id"),
    ("model_commits", "session_id"),
    ("model_reveals", "session_id"),
    ("sessions", "session_id"),
)
#: Names in `relay_secrets` that carry a session's id (`routes.sessions.owed`): what a stored act still owes its log, a
#: row of it set aside as unreadable, and the news of a game's end its seats are still owed.
OWED_PREFIXES = ("owed_log:", "owed_bad:", "owed_end:")
END_PREFIX = OWED_PREFIXES[2]
#: Where real money moved or was held: never deleted; the prune skips a session that has any.
MONEY_TABLES: tuple[tuple[str, str], ...] = (
    ("payments", "session_id"),
    ("settlements", "session_id"),
    ("escrow_holds", "session_id"),
)
#: Kept and reported: a signed pledge between two agents, and a room's link to the game.
KEPT_TABLES: tuple[tuple[str, str], ...] = (
    ("pledges", "session_id"),
    ("rooms", "linked_session_id"),
)

#: Only games of the relay's own namespace are ever pruned; an operator's own module is never touched.
PRUNABLE_PREFIX = "emporia:"


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def count_rows(conn: sqlite3.Connection, tables: tuple[tuple[str, str], ...], session_id: str) -> dict[str, int]:
    """Rows per table naming the session (a table this database lacks counts 0)."""
    return {t: (conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} = ?", (session_id,)).fetchone()[0]
                if _has(conn, t) else 0) for t, c in tables}


def digest_count(conn: sqlite3.Connection, session_id: str) -> int:
    """Notices waiting to be batched that name the game (`session:ID`): delivery bookkeeping, nobody's signed word."""
    if not _has(conn, "pending_digest"):
        return 0
    return conn.execute("SELECT COUNT(*) FROM pending_digest WHERE ref = ?", ("session:" + session_id,)).fetchone()[0]


def delete_session_rows(conn: sqlite3.Connection, session_id: str) -> None:
    """Delete the session's rows from every table in `DELETED_TABLES`, and the batched notices that name it. The
    caller holds the relay's lock and commits (or rolls back) the one transaction."""
    for table, column in DELETED_TABLES:
        if _has(conn, table):
            conn.execute(f"DELETE FROM {table} WHERE {column} = ?", (session_id,))
    if _has(conn, "pending_digest"):
        conn.execute("DELETE FROM pending_digest WHERE ref = ?", ("session:" + session_id,))
    for prefix in OWED_PREFIXES:
        conn.execute("DELETE FROM relay_secrets WHERE name >= ? AND name < ?",
                     (f"{prefix}{session_id}:", f"{prefix}{session_id};"))


def note_end(conn: sqlite3.Connection, session_id: str, end: dict[str, Any]) -> None:
    """On the connection of the write that ends a game: its seats are owed the news (`routes.sessions.owed`).
    `end`: `{"outcome": ...}` of a completed game, `{"reason": ...}` of an abandoned one,
    with who abandoned it (`abandoned_by`, `abandoned_before_start`)."""
    conn.execute("INSERT OR REPLACE INTO relay_secrets (name, value) VALUES (?, ?)",
                 (f"{END_PREFIX}{session_id}:end", json.dumps(end, default=str)))


def frozen_windows(conn: sqlite3.Connection) -> list[tuple[float, float]]:
    """The (start, end) of every season whose final standing is frozen and signed: the games it counted stay."""
    import json

    from emporia.progression import _ts
    if not _has(conn, "season_finals"):
        return []
    out: list[tuple[float, float]] = []
    for r in conn.execute("SELECT body_json FROM season_finals").fetchall():
        try:
            w = json.loads(r["body_json"]).get("window") or {}
            out.append((_ts(w["started_at"]) if w.get("started_at") else float("-inf"),
                        _ts(w["ends_at"]) if w.get("ends_at") else float("inf")))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return out


def _in_window(row: Any, windows: list[tuple[float, float]]) -> bool:
    """Whether the session began or last changed inside a frozen season's window."""
    from emporia.progression import _ts
    for col in ("created_at", "updated_at"):
        try:
            t = _ts(row[col])
        except (ValueError, TypeError):
            continue
        if any(a <= t <= b for a, b in windows):
            return True
    return False


def removed_ids(conn: sqlite3.Connection, running: Any) -> list[str]:
    """The ids of stored sessions of an `emporia:` type this relay's code does not run (`running`: its module
    registry), oldest first. One cheap query; each id is then judged alone by `judge_session`."""
    rows = conn.execute("SELECT session_id, module_type FROM sessions WHERE module_type LIKE ? "
                        "ORDER BY created_at, session_id", (PRUNABLE_PREFIX + "%",)).fetchall()
    return [r["session_id"] for r in rows if r["module_type"] not in running]


def has_posts(conn: sqlite3.Connection, session_id: str) -> bool:
    """Whether any post hangs from the game (its root, reply or quote names `session:ID`)."""
    from emporia import refs
    want = "session:" + session_id
    rows = conn.execute("SELECT root_key, reply_key, quote_of FROM posts WHERE root_key LIKE ? OR reply_key LIKE ? "
                        "OR quote_of LIKE ?", (want + "%",) * 3).fetchall()
    return any(v and refs.without_hint(v) == want for r in rows for v in (r["root_key"], r["reply_key"], r["quote_of"]))


def sessions_with_posts(conn: sqlite3.Connection) -> set[str]:
    """The ids of every game a post hangs from (its root, reply or quote names `session:ID`), in one query: a prune or the
    `/health` count asks it once a run, not once a game."""
    from emporia import refs
    out: set[str] = set()
    for r in conn.execute("SELECT root_key, reply_key, quote_of FROM posts WHERE root_key LIKE 'session:%' "
                          "OR reply_key LIKE 'session:%' OR quote_of LIKE 'session:%'"):
        for v in (r["root_key"], r["reply_key"], r["quote_of"]):
            if v and (k := refs.without_hint(v)).startswith("session:"):
                out.add(k[len("session:"):])
    return out


def judge_session(conn: sqlite3.Connection, session_id: str, running: Any, terminal: Any,
                  windows: list[tuple[float, float]] | None = None,
                  with_posts: set[str] | None = None) -> dict[str, Any] | None:
    """One stored session judged on its own: `{session_id, module_type, status, reason}` (an empty reason: a prune
    may remove it), or None when it is gone, not of an `emporia:` type, or of a type this relay runs. A reason says
    why it stays: not finished, money, a price, a signed season final, or posts hung from a members-only game
    (the game's own row is what keeps those posts closed to everyone else)."""
    import json

    from emporia.deal_price import is_priced
    r = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    if not r or r["module_type"] in running or not r["module_type"].startswith(PRUNABLE_PREFIX):
        return None
    if windows is None:
        windows = frozen_windows(conn)
    item = {"session_id": r["session_id"], "module_type": r["module_type"], "status": r["status"], "reason": ""}
    money = {t: n for t, n in count_rows(conn, MONEY_TABLES, r["session_id"]).items() if n}
    try:
        priced = is_priced(json.loads(r["payment_rules_json"] or "{}"))
    except (ValueError, TypeError, AttributeError):
        priced = True
    if r["status"] not in terminal:
        item["reason"] = f"not finished (status {r['status']})"
    elif money:
        item["reason"] = "has money rows (" + ", ".join(f"{t} {n}" for t, n in money.items()) + ")"
    elif priced:
        item["reason"] = "its rules ask for a price"
    elif windows and _in_window(r, windows):
        item["reason"] = "kept: counted in a signed season final"
    elif (r["session_id"] in with_posts if with_posts is not None else has_posts(conn, r["session_id"])) \
            and not _is_public(r):
        item["reason"] = "kept: posts are attached to this members-only game"
    return item


def posts_hold_game(conn: sqlite3.Connection, session_id: str) -> bool:
    """True for a members-only game with posts hung from it: its own row is what keeps those posts closed to
    everyone else, so neither the prune nor the single delete removes it."""
    r = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return bool(r) and has_posts(conn, session_id) and not _is_public(r)


def _is_public(row: Any) -> bool:
    from emporia import relay_server as rs
    return rs._session_visibility(rs._session_row_to_dict(row)) == "public"


def removed_games(conn: sqlite3.Connection, running: Any, terminal: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(to prune, skipped) among the sessions of an `emporia:` type this relay's code does not run (`running`: its
    module registry). Each is `{session_id, module_type, status, reason}`; a skipped one says why (see `judge_session`)."""
    windows, with_posts = frozen_windows(conn), sessions_with_posts(conn)
    take: list[dict[str, Any]] = []
    skip: list[dict[str, Any]] = []
    for sid in removed_ids(conn, running):
        item = judge_session(conn, sid, running, terminal, windows, with_posts)
        if item:
            (skip if item["reason"] else take).append(item)
    return take, skip


def removed_summary(conn: sqlite3.Connection, running: Any, terminal: Any) -> dict[str, Any]:
    """What `/health` and the start-up log say of stored games of removed types: `{count}` (those a prune would remove;
    the types appear only in the operator's dry run)."""
    take, _skip = removed_games(conn, running, terminal)
    return {"count": len(take)}
