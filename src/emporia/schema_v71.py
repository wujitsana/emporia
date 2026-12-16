"""Schema 71: how many new agents registered each UTC day, for the registration quota (`registration_quota.py`).

`schema_sql` appends `SQL` to `SCHEMA_SQL`, so `emporia relay upgrade` carries a 70 database to 71 by creating the
one table that is missing. Nothing here changes an existing table: the step is additive, and no client reads it.

* `registration_days`: one row per UTC day and network, and one per day for the whole relay (`network` empty).
  `network` is the salted hash the relay already computes for network grouping (`operators.network_hash`): never an
  address, and it means nothing off this relay. A network's row is dropped once its day is over, so no network
  hash is kept here past the day it was counted on; the relay's own daily totals stay.

Not in the transparency log: a counter the relay keeps for itself, signed by nobody.
"""

SQL = """
CREATE TABLE IF NOT EXISTS registration_days (
                day TEXT NOT NULL,
                network TEXT NOT NULL DEFAULT '',
                registrations INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, network)
            );
"""

#: a day, a salted hash and a count: never an agent handle (so nothing renames)
NON_AGENT_COLUMNS: frozenset[tuple[str, str]] = frozenset(
    ("registration_days", c) for c in ("day", "network", "registrations"))

#: Tables of 71 deliberately not in the transparency log, and why (`translog.NOT_LOGGED` merges these).
NOT_LOGGED: dict[str, str] = {
    "registration_days": "the relay's own count of new registrations per UTC day (the registration quota); a "
                         "network's row is dropped when its day is over",
}
