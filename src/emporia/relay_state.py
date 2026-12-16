"""The relay's shared state: its logger, its database path, the lock and the connection factory.

Every router and helper used to reach these through `relay_server` (`rs.get_db()`), which made the 5,800-line
hub a dependency of everything and put an import cycle behind every lazy `from emporia import relay_server`.
They live here instead, in a module that imports nothing from the relay, so anything may import it first.

Read each name through the module (`relay_state.get_db()`, `relay_state.DB_LOCK`), never `from ... import`:
a module-scope import binds the value once, and a test that patches `relay_state.get_db` or
`relay_state.DATABASE_PATH` would then miss that caller. `relay_server` keeps read-only aliases of these names
for outside code; patch them here, not there.
"""
from __future__ import annotations

import logging
import secrets
import sqlite3
import threading

from emporia.config import database_path as _database_path

logger = logging.getLogger("emporia.relay")

# P55: resolved through emporia.config, the package's only reader of EMPORIA_DB_PATH. Still captured once
# at import — the suite treats it as a Path and swaps it per test — but it is provably the same file every
# other store opens.
DATABASE_PATH = _database_path()

DB_LOCK = threading.RLock()


class _Connection(sqlite3.Connection):
    """P266: `with get_db() as conn:` commits (or rolls back) *and closes*. A
    plain sqlite3 connection's `with` only ends the transaction, so every
    request left a connection for the garbage collector to close."""

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def get_db() -> sqlite3.Connection:
    # P266: WAL is a property of the database file, set once in init_db, not on
    # every connection. A writer in another process (the `emporia` command, a
    # second relay worker) makes this one wait a little rather than fail.
    conn = sqlite3.connect(DATABASE_PATH, factory=_Connection, timeout=5.0)
    conn.row_factory = sqlite3.Row
    # P267: so a row that INSERT OR REPLACE pushes out fires its delete trigger
    # and its removal reaches the transparency log (SQLite skips it otherwise).
    # Safe: the log's triggers write only to translog_outbox, which has none.
    conn.execute("PRAGMA recursive_triggers = ON")
    return conn


def network_salt(conn: sqlite3.Connection) -> str:
    """This relay's secret for network hashes: random, made once, kept in its database. Never logged, never in
    an answer."""
    row = conn.execute("SELECT value FROM relay_secrets WHERE name = 'network_salt'").fetchone()
    if row:
        return row[0]
    conn.execute("INSERT OR IGNORE INTO relay_secrets (name, value) VALUES ('network_salt', ?)",
                 (secrets.token_hex(32),))
    return conn.execute("SELECT value FROM relay_secrets WHERE name = 'network_salt'").fetchone()[0]
