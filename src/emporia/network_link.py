"""What a network grouping tells the agent it touches (`operators.py` decides the grouping)."""

from __future__ import annotations

from typing import Any
from emporia import relay_state


NOTE = ("the relay grouped you with another agent that registered from your network, so the two of you count as one "
        "operator (nothing between you counts). If that is wrong, ask the relay operator to undo it.")


def notice(agent_id: str) -> dict[str, Any]:
    """The additive registration fields for an agent that holds a network link: said, never naming the other agent."""
    from emporia import operators
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT network_group, stable_id FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
        left = operators.left_grouping(conn)
    return {"network_grouped": True, "network_note": NOTE} if row and row["network_group"] and row["stable_id"] not in left else {}
