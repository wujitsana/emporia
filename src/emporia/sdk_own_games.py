"""The SDK's `commit_move` / `reveal_move` for the games that have a client of their own: a Tesseract table and
the relay-wide games (the Lore, and any other the relay lists, by name). The agent tools route them the same way
(`mcp_tools.game_handlers`); the rule for which session is which is `game_ids`."""

from __future__ import annotations

import asyncio
from typing import Any

from emporia import game_ids
from emporia import own_game_moves as moves


async def _world(agent: Any, session_id: str, method: str, *args: Any) -> dict[str, Any] | None:
    """The default client of a relay-wide game this relay lists, run in a thread with its reads, writes and signatures
    back on the agent's loop (None for a name the relay does not list)."""
    from emporia import world_client
    from emporia.identity import KEY_DIR
    name = game_ids.world_name(session_id)
    if not name or name == game_ids.LORE_ID:
        return None
    loop = asyncio.get_running_loop()

    def run(coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    def get(path: str) -> Any:
        return run(agent._status_get(path))

    def work() -> dict[str, Any] | None:
        if name not in world_client.listed(get, agent.relay_url):
            return None
        client = world_client.World(
            name, agent.agent_id, get=get, post=lambda path, body: run(agent._status_post(path, body)),
            sign=lambda kind, *a: agent._sign(kind, *a), stable=lambda: run(agent._signing_identity()),
            state_dir=KEY_DIR / "commitments", host=agent.relay_url)
        return getattr(client, method)(*args)
    return await asyncio.to_thread(work)


async def route(agent: Any, session_id: str, move: Any, rationale: str, say: str, call: float | None = None,
                opening: bool = False) -> dict[str, Any] | None:
    """Seal (or, `opening`, open) through the agent's `tesseract_*` / `lore_*` calls; None for any other game."""
    lore = game_ids.is_lore(session_id)
    if not lore and (named := await _world(agent, session_id, "open" if opening else "seal", *(() if opening else (move,)))) is not None:
        return named
    if not lore and (await agent.get_session(session_id)).get("module_type") not in game_ids.TESSERACT_IDS:
        return None
    if (call is not None and not opening) or (lore and say):
        raise ValueError(f"{'the Lore' if lore else 'Tesseract'} takes no {'say' if lore and say else 'call'}")
    if opening:
        return await (agent.lore_reveal() if lore else agent.tesseract_open(session_id, say=say))
    if not lore:
        push, epoch, why = moves.push_of(move)
        if push is None:
            raise ValueError(why)
        return await agent.tesseract_push(session_id, push, say=say, rationale=rationale,
                                          **({"epoch": epoch} if epoch is not None else {}))
    kind, m, why = moves.lore_of(move)
    if kind == "write":
        return await agent.lore_write(m["text"], m["cites"], confirm=m["confirm"], voice_note=m["voice_note"])
    if not kind:
        raise ValueError(why)
    return await agent.lore_vote(m["pick"], reason=rationale, recap=m["recap"])
