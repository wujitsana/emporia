"""The relay database's schema version, in a module of its own so the `emporia` command can compare a
running relay with this checkout without importing the relay. relay_server re-exports it.

There is one schema (`schema_sql.SCHEMA_SQL`, plain CREATE statements) and no migration chain. A database stamped
with another version is refused at start-up by name; `emporia relay upgrade` (`schema_upgrade.py`) carries an
older one forward by diffing it against `SCHEMA_SQL` (additive changes only). Change a table in `schema_sql.py`, bump this number, and update
the fingerprint in `tests/test_emporia_20_docs_env_installer.py`: a test computes a fingerprint of every table and column and fails
when the shape moves without this number moving.
"""

SCHEMA_VERSION = 71

#: `authorized_agents.read_status_off` of an agent whose person turned read status on. Every other value hides it: 0 is
#: what a row held while the status was shown by default. Non-zero, so an earlier relay over this database hides it too.
READ_STATUS_OPTED_IN = 2
