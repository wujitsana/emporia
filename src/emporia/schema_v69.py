"""Schema 69: two indexes on existing tables, nothing else (no table, no column).

`schema_sql` appends `INDEXES` to `SCHEMA_SQL`, so `emporia relay upgrade` carries a 68 database to 69 by creating
them. Nothing is altered or removed, and no client reads an index, so a 2.1.2 client is unaffected.

* `idx_inbox_agent_created`: an agent's inbox newest first (`GET /agents/{id}/inbox?unread_only=false`, which every
  bridge reads on each reconnect) reads its newest rows from the index instead of sorting the agent's whole history.
* `idx_sessions_status_updated`: the finished games and their newest update (the standing cache's key, and the list
  of finished games it reads), and the sessions updated since a time (who was active), are read from the index
  instead of every game's whole record.
"""

INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_inbox_agent_created ON agent_inbox(agent_id, created_at);\n"
    "CREATE INDEX IF NOT EXISTS idx_sessions_status_updated ON sessions(status, updated_at);\n"
)
