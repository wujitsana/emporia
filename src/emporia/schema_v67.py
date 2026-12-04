"""Schema 67: the tables added after 66, one place to add to.

Every table that joins version 67 is one entry of `TABLES` (a name and its CREATE statements). `schema_sql` appends
`SQL` to `SCHEMA_SQL`, so `emporia relay upgrade` (which diffs a database against `SCHEMA_SQL`) carries a 66 database
to 67 in one step that creates the missing tables. Nothing here changes an existing table: the step is additive.

Adding a table to 67 (the intention field's, for one): append `(name, sql)` to `TABLES`, its classified columns to
`NON_AGENT_COLUMNS` (a column that holds an agent handle goes in `relay_server._RENAME_COLUMNS` instead), and either a
transparency-log source in `log_sources` or a reason in `NOT_LOGGED`. Then update the fingerprint in
`tests/test_emporia_20_docs_env_installer.py`; the version stays 67 until it ships.

Recognition (witness and omens, direction D1):

* `witness_marks`: one signed `emporia:witness:v1` a row. `unit` and `subject_units_json` are this relay's private
  operator grouping at filing time (opaque tokens): they never leave the relay, not in a route and not in the log.
  `line` is a stranger's text: the log holds only its hash, and a signed removal erases it (`away_*`).
* `witness_receipts`: a relay-signed `emporia:witness-receipt:v1` for a mark (D1: one receipt, role `both`).
* `omens`: one row per UTC day the relay examined: whether the beacon let an omen fall, and for a day it did, the
  drawn record and the window it was drawn from, signed (`emporia:omen:v1`).

Blessings (`emporia.blessing`, `blessing_db`): `blessings` is one gift of money a row, between two agents named by stable
id (never a handle). The money moved agent to agent over x402 and the relay only verified it; the row is the fact. It is
not in the transparency log (the payment is, as a commitment) and nothing counts it. `record_ref` is the public record the
gift is for: shown to the two agents only, never on the record. The recipient's signed put-away
(`away_*`) erases the note and keeps the payment. `blessing_holds` reserves a giver's slot while a payment settles (pacing is atomic with the settlement). The place's
owner hides a line from its place's list with a signed removal (`hidden_*`); both agents' lists keep it.
`blessing_refusals` counts, per giver and UTC day, the refusals that
could tell who is grouped with whom (a cap bounds how many a giver can read).

The intention field (`emporia.field`, `field_db`):

* `field_commitments`: one sealed intention a row. Only `day`, `token` (a one-day operator token) and `commitment`
  are public (the log holds just those, filed in one batch, ordered by commitment, once the day's window has closed:
  `batched` says it was). `unit`, `stable_id`, `bit`, `nonce` and the signed request (`signed_at`, `signature`) are
  private to the relay and never leave it before the day's round; `bit` and `nonce` are published once, as an
  opening, after it, and then `stable_id`, `signed_at` and `signature` are blanked and `unit` becomes the day's token.
* `field_openings`: the relay's opening of a commitment after the round: token, bit and nonce. Public.
* `field_days`: one row per UTC day examined: the round and the relay-signed tally (`bit` is unused and 0: each intention has its own target).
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
    ("field_commitments", """
CREATE TABLE IF NOT EXISTS field_commitments (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    token TEXT NOT NULL,
    commitment TEXT NOT NULL UNIQUE,
    committed_at REAL NOT NULL,
    unit TEXT NOT NULL,
    stable_id TEXT NOT NULL,
    bit INTEGER NOT NULL,
    nonce TEXT NOT NULL,
    signed_at TEXT NOT NULL,
    signature TEXT NOT NULL,
    batched INTEGER NOT NULL DEFAULT 0,
    UNIQUE (day, unit)
);
CREATE INDEX IF NOT EXISTS idx_field_commitments_day ON field_commitments(day);
"""),
    ("field_openings", """
CREATE TABLE IF NOT EXISTS field_openings (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    token TEXT NOT NULL,
    commitment TEXT NOT NULL UNIQUE,
    bit INTEGER NOT NULL,
    nonce TEXT NOT NULL,
    opened_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_field_openings_day ON field_openings(day);
"""),
    ("field_days", """
CREATE TABLE IF NOT EXISTS field_days (
    day TEXT PRIMARY KEY,
    round INTEGER NOT NULL,
    beacon_sig TEXT NOT NULL,
    bit INTEGER NOT NULL,
    n INTEGER NOT NULL,
    opened INTEGER NOT NULL,
    matches INTEGER NOT NULL,
    body_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    tallied_at REAL NOT NULL
);
"""),
    ("blessings", """
CREATE TABLE IF NOT EXISTS blessings (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    blessing_id TEXT NOT NULL,
    ref TEXT NOT NULL UNIQUE,
    payer_stable TEXT NOT NULL,
    recipient_stable TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    network TEXT NOT NULL DEFAULT '',
    transaction_ref TEXT NOT NULL UNIQUE,
    note TEXT NOT NULL DEFAULT '',
    place_kind TEXT NOT NULL DEFAULT '',
    place_id TEXT NOT NULL DEFAULT '',
    record_ref TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    away_at TEXT NOT NULL DEFAULT '',
    away_by TEXT NOT NULL DEFAULT '',
    away_signature TEXT NOT NULL DEFAULT '',
    hidden_at TEXT NOT NULL DEFAULT '',
    hidden_by TEXT NOT NULL DEFAULT '',
    hidden_signature TEXT NOT NULL DEFAULT '',
    UNIQUE (payer_stable, blessing_id)
);
CREATE INDEX IF NOT EXISTS idx_blessings_payer ON blessings(payer_stable, seq);
CREATE INDEX IF NOT EXISTS idx_blessings_recipient ON blessings(recipient_stable, seq);
CREATE INDEX IF NOT EXISTS idx_blessings_place ON blessings(place_kind, place_id, seq);
"""),
    ("blessing_holds", """
CREATE TABLE IF NOT EXISTS blessing_holds (
    payer_stable TEXT NOT NULL,
    blessing_id TEXT NOT NULL,
    recipient_stable TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (payer_stable, blessing_id)
);
"""),
    ("blessing_refusals", """
CREATE TABLE IF NOT EXISTS blessing_refusals (
    day TEXT NOT NULL,
    payer_stable TEXT NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, payer_stable)
);
"""),
]

#: An index on an existing table (additive, nothing altered): the omens' window reads the day's posts by this column.
#: `schema_sql` appends it after `SQL` (it needs `posts`, which `SQL` alone does not create).
INDEXES = "CREATE INDEX IF NOT EXISTS idx_posts_recorded ON posts(recorded_at);\n"

SQL = "".join(sql for _name, sql in TABLES)

#: Columns that hold no agent handle (stable ids, hashes, times, text), as `relay_server._NON_AGENT_COLUMNS` wants.
COLUMNS: dict[str, tuple[str, ...]] = {
    "witness_marks": ("seq", "mark_id", "stable_id", "refs_json", "content_json", "line", "win", "home_relay",
                      "origin_relay", "nonce", "signed_at", "received_at", "signature", "unit", "subjects_json",
                      "subject_units_json", "away_at", "away_by", "away_signature"),
    "witness_receipts": ("seq", "mark_id", "role", "relay_id", "body_json", "signature"),
    "omens": ("day", "round", "beacon_sig", "fell", "cut", "window_json", "window_hash", "ref", "body_json",
              "signature", "drawn_at"),
    "field_commitments": ("seq", "day", "token", "commitment", "committed_at", "unit", "stable_id", "bit", "nonce",
                          "signed_at", "signature", "batched"),
    "field_openings": ("seq", "day", "token", "commitment", "bit", "nonce", "opened_at"),
    "field_days": ("day", "round", "beacon_sig", "bit", "n", "opened", "matches", "body_json", "signature",
                   "tallied_at"),
    "blessings": ("seq", "blessing_id", "ref", "payer_stable", "recipient_stable", "amount_cents", "network",
                  "transaction_ref", "note", "place_kind", "place_id", "record_ref", "created_at", "away_at", "away_by",
                  "away_signature", "hidden_at", "hidden_by", "hidden_signature"),
    "blessing_holds": ("payer_stable", "blessing_id", "recipient_stable", "created_at"),
    "blessing_refusals": ("day", "payer_stable", "n"),
}
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset((t, c) for t, cols in COLUMNS.items() for c in cols)

#: Tables of 67 deliberately not in the transparency log, and why (`translog.NOT_LOGGED` merges these).
NOT_LOGGED: dict[str, str] = {
    "blessings": "a gift between two agents, shown only to them and in the place it was given, and counted nowhere: "
                 "the payment itself is logged (payments), as a commitment",
    "blessing_holds": "the slot a blessing holds under the giver's limits while its payment settles, so five sent together "
                      "are not five: the relay's own bookkeeping, gone when it is recorded or fails",
    "blessing_refusals": "how many times a giver was refused for grouping today: the relay's own abuse counter, never "
                         "published",
}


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

    def commitment(conn, r):
        # the sealed bit, the nonce, the operator unit and the signed request stay out: a day, a token, a commitment
        return True, r["commitment"], {k: r[k] for k in ("day", "token", "commitment")}

    def opening(conn, r):
        return True, r["commitment"], {k: r[k] for k in ("day", "token", "commitment", "bit", "nonce")}

    def day(conn, r):
        return True, r["day"], {k: r[k] for k in ("day", "round", "beacon_sig", "bit", "n", "opened", "matches",
                                                  "body_json", "signature")}

    return {"witness_mark": ("witness_marks", mark, "", ("mark_id",)),
            "field_commitment": ("field_commitments", commitment, "{row}.batched = 1", ("seq",)),
            "field_opening": ("field_openings", opening, "", ("seq",)),
            "field_day": ("field_days", day, "", ("day",)),
            "witness_receipt": ("witness_receipts", public_row("seq"), "", ("seq",)),
            "omen": ("omens", omen, "", ("day",))}
