"""Small request helpers the relay tests share (one copy, not one per file)."""
from __future__ import annotations

from typing import Any


def agent_header(agent: str) -> dict[str, str]:
    """The header a request carries to say which agent it is made as."""
    return {"x-emporia-agent-id": agent}


def join_session(client: Any, sid: str, who: str) -> Any:
    """`who` joins session `sid`; the response, unchecked."""
    return client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers=agent_header(who))
