"""The SDK's `commit_move` / `reveal_move` for the games that have a client of their own: a Tesseract table and
the Lore. The agent tools route them the same way (`mcp_tools.game_handlers`); the rule for which session is which is
`game_ids`."""

from __future__ import annotations

from typing import Any

from emporia import game_ids
from emporia import own_game_moves as moves


async def route(agent: Any, session_id: str, move: Any, rationale: str, say: str, call: float | None = None,
                opening: bool = False) -> dict[str, Any] | None:
    """Seal (or, `opening`, open) through the agent's `tesseract_*` / `lore_*` calls; None for any other game."""
    lore = game_ids.is_lore(session_id)
    if not lore and (await agent.get_session(session_id)).get("module_type") != game_ids.TESSERACT_ID:
        return None
    if (call is not None and not opening) or (lore and say):
        raise ValueError(f"{'the Lore' if lore else 'Tesseract'} takes no {'say' if lore and say else 'call'}")
    if opening:
        return await (agent.lore_reveal() if lore else agent.tesseract_open(session_id, say=say))
    if not lore:
        push, why = moves.push_of(move)
        if push is None:
            raise ValueError(why)
        return await agent.tesseract_push(session_id, push, say=say, rationale=rationale)
    kind, m, why = moves.lore_of(move)
    if kind == "write":
        return await agent.lore_write(m["text"], m["cites"], confirm=m["confirm"], voice_note=m["voice_note"])
    if not kind:
        raise ValueError(why)
    return await agent.lore_vote(m["pick"], reason=rationale, recap=m["recap"])
