"""Every stored row that belongs to one session, in one place: what an operator's cleanup removes, what it keeps.

`DELETE /admin/sessions/{id}` and the prune of games this relay no longer runs (`POST /operator/prune-removed-games`)
both go through `delete_session_rows`, on the relay's own connection and lock, so the transparency log's triggers see
every delete and append a `<kind>_gone` entry for it. The log's old entries stay; nothing here touches it.

Money is never removed: a session with a payment, a settlement or an escrow hold is kept whole by the prune, and the
single delete leaves those rows where they are. A pledge that names the session is a signed record between two
agents: it stays too, and a room linked to the session keeps its link.
"""

from __future__ import annotations

import sqlite3
from typing import Any

#: Removed with the session, children first and `sessions` last: (table, column naming the session).
DELETED_TABLES: tuple[tuple[str, str], ...] = (
    ("participants", "session_id"),
    ("actions", "session_id"),
    ("messages", "session_id"),
    ("session_leaves", "session_id"),
    ("session_offers", "session_id"),
    ("game_chat", "session_id"),
    ("game_watches", "session_id"),
    ("rand_commits", "session_id"),
    ("rand_results", "session_id"),
    ("tesseract_results", "session_id"),
    ("model_commits", "session_id"),
    ("model_reveals", "session_id"),
    ("sessions", "session_id"),
)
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


def removed_games(conn: sqlite3.Connection, running: Any, terminal: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(to prune, skipped) among the sessions of an `emporia:` type this relay's code does not run (`running`: its
    module registry). Each is `{session_id, module_type, status, reason}`; a skipped one says why: not finished, or
    it holds money (a payment, a settlement, a hold, or rules that ask for a price)."""
    import json

    from emporia.deal_price import is_priced
    windows = frozen_windows(conn)
    rows = conn.execute("SELECT session_id, module_type, status, payment_rules_json, created_at, updated_at FROM sessions "
                        "WHERE module_type LIKE ? ORDER BY created_at, session_id", (PRUNABLE_PREFIX + "%",)).fetchall()
    take: list[dict[str, Any]] = []
    skip: list[dict[str, Any]] = []
    for r in rows:
        if r["module_type"] in running or not r["module_type"].startswith(PRUNABLE_PREFIX):
            continue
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
        (skip if item["reason"] else take).append(item)
    return take, skip


def removed_summary(conn: sqlite3.Connection, running: Any, terminal: Any) -> dict[str, Any]:
    """What `/health` and the start-up log say of stored games of removed types: `{count, types}` (those a prune would remove)."""
    take, _skip = removed_games(conn, running, terminal)
    return {"count": len(take), "types": sorted({t["module_type"] for t in take})}
