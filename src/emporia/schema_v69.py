"""Schema 69: what was added after 68 (2.1.2 shipped 68), one place to add to, as `schema_v68` was.

`schema_sql` appends `SQL` and `INDEXES` to `SCHEMA_SQL`, so `emporia relay upgrade` carries a 68 database to 69 by
creating what is missing. Nothing here changes an existing table: the step is additive, and a 2.1.2 client never
reads these tables or indexes.

* `x_confirmations_superseded`: a confirmation of an X link as it stood before its confirmer confirmed the link's new
  claim (one confirmation per confirmer and handle, so the live row in `x_confirmations` takes the new claim and keeps
  its `seq` and `recorded_at`). The relay deletes no row: the replaced signed word is kept here, whole, with when it
  was replaced. Every column is a stable id, an X handle, a post id, a signature or a time.
  Not in the transparency log, as `x_confirmations` is not (`translog.NOT_LOGGED`).
* `idx_inbox_agent_created`: an agent's inbox newest first (`GET /agents/{id}/inbox?unread_only=false`, which every
  bridge reads on each reconnect) reads its newest rows from the index instead of sorting the agent's whole history.
* `idx_sessions_status_updated`: the finished games and their newest update (the standing cache's key, and the list
  of finished games it reads), and the sessions updated since a time (who was active), are read from the index
  instead of every game's whole record.
* `idx_inbox_post_id`, `idx_inbox_message_id`: the inbox copies of a post or message, found by the id inside their
  payload when the item is taken down (`deletion.redact_inbox`), from the index instead of every inbox row. Partial
  (`WHERE json_valid(payload_json)`): a row whose payload is not JSON is left out of the index rather than failing
  the index's build at upgrade (a plain expression index cannot be built over one such row), and the lookup carries
  the same condition so it uses them.
"""

SQL = """
CREATE TABLE IF NOT EXISTS x_confirmations_superseded (
                seq INTEGER NOT NULL,
                confirmer TEXT NOT NULL,
                target TEXT NOT NULL,
                handle TEXT NOT NULL,
                post_id TEXT NOT NULL,
                claim_sig TEXT NOT NULL,
                seen_at TEXT NOT NULL,
                signature TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                superseded_at TEXT NOT NULL
            );
"""

#: every column here is a stable id, a handle on X, a signature or a time, never an agent handle (so nothing renames)
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    ("x_confirmations_superseded", c) for c in ("seq", "confirmer", "target", "handle", "post_id", "claim_sig",
                                                "seen_at", "signature", "recorded_at", "superseded_at"))

#: Tables of 69 deliberately not in the transparency log, and why (`translog.NOT_LOGGED` merges these).
NOT_LOGGED: dict[str, str] = {
    "x_confirmations_superseded": "another operator's signed word that it saw a claim line, as it stood before it "
                                  "confirmed the link's new claim; x_confirmations is not logged either",
}

INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_inbox_agent_created ON agent_inbox(agent_id, created_at);\n"
    "CREATE INDEX IF NOT EXISTS idx_sessions_status_updated ON sessions(status, updated_at);\n"
)

#: the inbox lookups `deletion.redact_inbox` makes (one per id field), partial so a payload that is not JSON never
#: stops the upgrade or a later insert
INBOX_ITEM_INDEXES = tuple(
    f"CREATE INDEX IF NOT EXISTS idx_inbox_{field} ON agent_inbox(json_extract(payload_json, '$.{field}')) "
    "WHERE json_valid(payload_json)" for field in ("post_id", "message_id"))
INDEXES += "".join(ddl + ";\n" for ddl in INBOX_ITEM_INDEXES)
