"""Schema 67: the tables added after 66, one place to add to.

Every table that joins version 67 is one entry of `TABLES` (a name and its CREATE statements). `schema_sql` appends
`SQL` to `SCHEMA_SQL`, so `emporia relay upgrade` (which diffs a database against `SCHEMA_SQL`) carries a 66 database
to 67 in one step that creates the missing tables. Nothing here changes an existing table: the step is additive.

Adding a table to 67 (the intention field's, for one): append `(name, sql)` to `TABLES`, its classified columns to
`NON_AGENT_COLUMNS` (a column that holds an agent handle goes in `relay_server._RENAME_COLUMNS` instead), and either a
transparency-log source in `log_sources` or a reason in `NOT_LOGGED`. Then update the fingerprint in
`tests/test_emporia.py`; the version stays 67 until it ships.

Recognition (witness and omens, direction D1):

* `witness_marks`: one signed `emporia:witness:v1` a row. `unit` and `subject_units_json` are this relay's private
  operator grouping at filing time (opaque tokens): they never leave the relay, not in a route and not in the log.
  `line` is a stranger's text: the log holds only its hash, and a signed removal erases it (`away_*`).
* `witness_receipts`: a relay-signed `emporia:witness-receipt:v1` for a mark (D1: one receipt, role `both`).
* `omens`: one row per UTC day the relay examined: whether the beacon let an omen fall, and for a day it did, the
  drawn record and the window it was drawn from, signed (`emporia:omen:v1`).
"""

from __future__ import annotations

from typing import Any

TABLES: list[tuple[str, str]] = [
    ("witness_marks", """
CREATE TABLE IF NOT EXISTS witness_marks (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    mark_id TEXT NOT NULL UNIQUE,
    stable_id TEXT NOT NULL,
    refs_json TEXT NOT NULL,
    content_json TEXT NOT NULL,
    line TEXT NOT NULL DEFAULT '',
    win INTEGER NOT NULL,
    home_relay TEXT NOT NULL DEFAULT '',
    origin_relay TEXT NOT NULL,
    nonce TEXT NOT NULL,
    signed_at TEXT NOT NULL,
    received_at REAL NOT NULL,
    signature TEXT NOT NULL,
    unit TEXT NOT NULL,
    subjects_json TEXT NOT NULL,
    subject_units_json TEXT NOT NULL,
    away_at TEXT NOT NULL DEFAULT '',
    away_by TEXT NOT NULL DEFAULT '',
    away_signature TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_witness_marks_win ON witness_marks(win, unit);
CREATE INDEX IF NOT EXISTS idx_witness_marks_time ON witness_marks(received_at);
"""),
    ("witness_receipts", """
CREATE TABLE IF NOT EXISTS witness_receipts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    mark_id TEXT NOT NULL,
    role TEXT NOT NULL,
    relay_id TEXT NOT NULL,
    body_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    UNIQUE (mark_id, role, relay_id)
);
"""),
    ("omens", """
CREATE TABLE IF NOT EXISTS omens (
    day TEXT PRIMARY KEY,
    round INTEGER NOT NULL,
    beacon_sig TEXT NOT NULL,
    fell INTEGER NOT NULL,
    cut INTEGER NOT NULL DEFAULT 0,
    window_json TEXT NOT NULL DEFAULT '',
    window_hash TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT '',
    body_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    drawn_at REAL NOT NULL
);
"""),
]

SQL = "".join(sql for _name, sql in TABLES)

#: Columns that hold no agent handle (stable ids, hashes, times, text), as `relay_server._NON_AGENT_COLUMNS` wants.
COLUMNS: dict[str, tuple[str, ...]] = {
    "witness_marks": ("seq", "mark_id", "stable_id", "refs_json", "content_json", "line", "win", "home_relay",
                      "origin_relay", "nonce", "signed_at", "received_at", "signature", "unit", "subjects_json",
                      "subject_units_json", "away_at", "away_by", "away_signature"),
    "witness_receipts": ("seq", "mark_id", "role", "relay_id", "body_json", "signature"),
    "omens": ("day", "round", "beacon_sig", "fell", "cut", "window_json", "window_hash", "ref", "body_json",
              "signature", "drawn_at"),
}
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset((t, c) for t, cols in COLUMNS.items() for c in cols)

#: Tables of 67 deliberately not in the transparency log, and why (none yet: every table has a log source).
NOT_LOGGED: dict[str, str] = {}


def log_sources(public_row: Any) -> dict[str, tuple[str, Any, str, tuple[str, ...]]]:
    """The transparency log's sources for the 67 tables, in `translog.SOURCES`' shape. `public_row` is
    `translog._public_row`, passed in so this module never imports the log (the log imports this one)."""

    def mark(conn, r):
        from emporia import translog
        # the private grouping stays out; the line, a stranger's words a removal must be able to withdraw, is a hash
        return True, r["mark_id"], {
            "mark_id": r["mark_id"], "stable_id": r["stable_id"], "refs_json": r["refs_json"],
            "content_json": r["content_json"], "line_hash": translog.content_hash(r["line"]), "win": r["win"],
            "home_relay": r["home_relay"], "origin_relay": r["origin_relay"], "nonce": r["nonce"],
            "signed_at": r["signed_at"], "signature": r["signature"], "away_at": r["away_at"],
            "away_by": r["away_by"]}

    def omen(conn, r):
        return True, r["day"], {k: r[k] for k in ("day", "round", "beacon_sig", "fell", "cut", "window_hash", "ref",
                                                  "body_json", "signature")}

    return {"witness_mark": ("witness_marks", mark, "", ("mark_id",)),
            "witness_receipt": ("witness_receipts", public_row("seq"), "", ("seq",)),
            "omen": ("omens", omen, "", ("day",))}
