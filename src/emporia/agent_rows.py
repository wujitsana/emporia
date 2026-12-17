"""One home for the one-row lookups other modules make on `authorized_agents` (the identity context's table).

Each takes the caller's open connection, so the caller's transaction and lock stay as they were, and hands back what
`fetchone()` gave: a row or None.
"""
from __future__ import annotations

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


def agent_is_older(agent_id: str) -> bool:
    """Whether the relay knows this agent's client to be older than `compat.NEWER_RULES_FROM`, the release whose games it
    cannot play (False for one not registered or that declared no Emporia version)."""
    if not agent_id:
        return False
    from emporia import compat, relay_compat, relay_state
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = client_row(conn, agent_id)
    return bool(row) and relay_compat.client_is_older(row["client_name"], row["client_version"], compat.NEWER_RULES_FROM)
