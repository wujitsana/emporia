"""A session this client saw sealed stays sealed for it (audit 12-10).

A private session's free text is sealed to its players when the relay says the session is `sealed`. That flag is the
relay's word: a relay could serve `sealed: false`, and a relay before 2.1.3 let one player turn a sealed session
public by linking a public room to it. So once this client has seen a session sealed with another player in it, it
keeps sealing what it sends there and opening what it reads, whatever the relay says later. Nothing is then sent in
plaintext to a session that was sealed: the text goes sealed to the players, or the send fails.

Kept for the life of the process (the MCP server, an SDK agent); the relay refuses the unsealing itself, so this is
the second line, not the only one.
"""

from __future__ import annotations

from typing import Any

_SEEN: set[tuple[str, str, str]] = set()


def held(agent_id: str, relay_url: str, session: Any) -> Any:
    """`session` as this client must treat it: marked `sealed` when it was seen sealed before (with another
    player in it), else as the relay served it. Records a sealed one. Anything that is not a session passes."""
    if not isinstance(session, dict) or not session.get("session_id"):
        return session
    key = (str(agent_id or ""), str(relay_url or "").rstrip("/"), str(session["session_id"]))
    if session.get("sealed"):
        if len(session.get("participants") or []) > 1:
            _SEEN.add(key)
        return session
    if key in _SEEN:
        return {**session, "sealed": True}
    return session
