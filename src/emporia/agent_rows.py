"""One home for the one-row lookups other modules make on `authorized_agents` (the identity context's table).

Each takes the caller's open connection, so the caller's transaction and lock stay as they were, and hands back what
`fetchone()` gave: a row or None.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any


def stable_id_row(conn: Any, agent_id: str) -> Any:
    """`{stable_id}` of the agent, or None."""
    return conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()


def agent_of_stable_row(conn: Any, stable_id: str) -> Any:
    """`{agent_id}` of the agent that holds this stable id, or None."""
    return conn.execute("SELECT agent_id FROM authorized_agents WHERE stable_id = ?", (stable_id,)).fetchone()


def exists_row(conn: Any, agent_id: str) -> Any:
    """`(1,)` if an agent by this id is registered (active or not), else None."""
    return conn.execute("SELECT 1 FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()


def registered_at_row(conn: Any, agent_id: str) -> Any:
    """`{registered_at}` of the agent, or None."""
    return conn.execute("SELECT registered_at FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()


def is_active_row(conn: Any, agent_id: str) -> Any:
    """`{is_active}` of the agent, or None."""
    return conn.execute("SELECT is_active FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()


def key_and_stable_row(conn: Any, agent_id: str) -> Any:
    """`{public_key_hex, stable_id}` of the agent, or None."""
    return conn.execute("SELECT public_key_hex, stable_id FROM authorized_agents WHERE agent_id = ?",
                        (agent_id,)).fetchone()


def client_row(conn: Any, agent_id: str) -> Any:
    """`{client_name, client_version}` as the agent declared them at registration, or None."""
    return conn.execute("SELECT client_name, client_version FROM authorized_agents WHERE agent_id = ?",
                        (agent_id,)).fetchone()


def _version_read(agent_id: str) -> Callable[[str], bool]:
    """This agent's client, read once: whether the relay knows it to be older than a release (False for one not
    registered, another client, or none declared)."""
    from emporia import relay_compat, relay_state
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = client_row(conn, agent_id)
    return lambda since: bool(row and since) and relay_compat.client_is_older(row["client_name"], row["client_version"], since)


def is_older_than(agent_id: str, since: str) -> bool:
    return _version_read(agent_id)(since)


def too_old_for(agent_id: str) -> Callable[[str], str]:
    """A function of a game type: the Emporia version this agent would need for it (`compat.client_needed`), "" where it
    can play or the relay does not know its version."""
    from emporia import compat
    older = _version_read(agent_id)

    def needs(module_type: str) -> str:
        since = compat.client_needed(module_type)
        return since if older(since) else ""
    return needs
