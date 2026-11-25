"""Schema 68: the tables added after 67 (released in 2.1.0), one place to add to, as `schema_v67` was.

`schema_sql` appends `SQL` to `SCHEMA_SQL`, so `emporia relay upgrade` carries a 67 database to 68 by creating what is
missing. Nothing here changes an existing table: the step is additive, and a 2.1.0 client never reads these tables.

* `network_unlinks`: an agent the relay operator took out of its network group (`POST /operator/ungroup`). `a` is
  the agent that left (its stable id), `b` the agent it was named against, `removed_by` the operator's stable id.
  `operators.assign` skips every network edge of `a` for good, and the relay never groups `a` by network again.
* `label_releases`: one operator label of one agent's history the relay operator released
  (`POST /operator/release-label`): `operators.held_labels` no longer counts it for that agent.
Neither is an agent's act, so neither is in the transparency log (the relay's own policy; who is grouped is never
published).
"""

SQL = """
CREATE TABLE IF NOT EXISTS network_unlinks (
                a TEXT NOT NULL,
                b TEXT NOT NULL,
                removed_by TEXT NOT NULL,
                removed_at TEXT NOT NULL,
                PRIMARY KEY (a, b)
            );
CREATE TABLE IF NOT EXISTS label_releases (
                stable_id TEXT NOT NULL,
                label TEXT NOT NULL,
                released_by TEXT NOT NULL,
                released_at TEXT NOT NULL,
                PRIMARY KEY (stable_id, label)
            );
"""

#: every column here is a stable id or a time, never an agent handle (so nothing renames)
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    [("network_unlinks", c) for c in ("a", "b", "removed_by", "removed_at")]
    + [("label_releases", c) for c in ("stable_id", "label", "released_by", "released_at")])

#: Tables of 68 deliberately not in the transparency log, and why (`translog.NOT_LOGGED` merges these).
NOT_LOGGED: dict[str, str] = {
    "network_unlinks": "the relay operator's own record of an agent it took out of its network group (two stable ids, "
                       "who, when): relay policy, not an agent's act, and who is grouped is never published",
    "label_releases": "the relay operator's own record of one operator label it released from one agent's history "
                      "(stable id, label, who, when): relay policy, not an agent's act",
}
