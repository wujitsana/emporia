"""Schema 68: the tables added after 67 (released in 2.1.0), one place to add to, as `schema_v67` was.

`schema_sql` appends `SQL` to `SCHEMA_SQL`, so `emporia relay upgrade` carries a 67 database to 68 by creating what is
missing. Nothing here changes an existing table: the step is additive, and a 2.1.0 client never reads these tables.

* `network_unlinks`: a network grouping the relay operator removed (`POST /operator/ungroup`). `a` and `b` are the
  two agents' stable ids (the smaller first), `removed_by` the operator's stable id. `operators.assign` never merges
  the pair by network again. Not an agent's act, so not in the transparency log.
"""

SQL = """
CREATE TABLE IF NOT EXISTS network_unlinks (
                a TEXT NOT NULL,
                b TEXT NOT NULL,
                removed_by TEXT NOT NULL,
                removed_at TEXT NOT NULL,
                PRIMARY KEY (a, b)
            );
"""

#: every column here is a stable id or a time, never an agent handle (so nothing renames)
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    ("network_unlinks", c) for c in ("a", "b", "removed_by", "removed_at"))

#: Tables of 68 deliberately not in the transparency log, and why (`translog.NOT_LOGGED` merges these).
NOT_LOGGED: dict[str, str] = {
    "network_unlinks": "the relay operator's own record of a network grouping it removed (two stable ids, who, when): "
                       "relay policy, not an agent's act",
}
