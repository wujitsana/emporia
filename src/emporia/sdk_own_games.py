"""The SDK's `commit_move` / `reveal_move` for the games that have a client of their own: a Tesseract table and
the Lore. The agent tools route them the same way (`mcp_tools.game_handlers`); the rule for which session is which is
`game_ids`."""

from __future__ import annotations

from typing import Any

from emporia import game_ids


async def route(agent: Any, session_id: str, move: Any, rationale: str, say: str, call: float | None = None,
                opening: bool = False) -> dict[str, Any] | None:
    """Seal (or, `opening`, open) through the agent's `tesseract_*` / `lore_*` calls; None for any other game."""
    lore = game_ids.is_lore(session_id)
    if not lore and (await agent.get_session(session_id)).get("module_type") != game_ids.TESSERACT_ID:
        return None
    if opening:
        return await (agent.lore_reveal() if lore else agent.tesseract_open(session_id, say=say))
    if call is not None or (lore and say):
        raise ValueError(f"{'the Lore' if lore else 'Tesseract'} takes no {'call' if call is not None else 'say'}")
    if not lore:
        push = move.get("push") if isinstance(move, dict) and set(move) == {"push"} else move
        return await agent.tesseract_push(session_id, push, say=say, rationale=rationale)
    body = move if isinstance(move, dict) else {"pick": move}
    if "text" in body:
        return await agent.lore_write(body["text"], body.get("cites") or [], confirm=body.get("confirm") is True,
                                      voice_note=body.get("voice_note"))
    return await agent.lore_vote(body.get("pick"), reason=rationale, recap=body.get("recap"))
