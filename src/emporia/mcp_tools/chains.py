"""Chain walks that verify a DM thread or a room from its signed log.

Every rule is `emporia.chain_core.ChainWalk`'s, the one the SDK runs too; these tools only fetch the pages it
asks for, with this agent's sign-in, and turn a relay error into the tool's error result."""

from __future__ import annotations

from typing import Any

from emporia import chain_core
from emporia import mcp_server as ms
from emporia.mcp_tools.core import acting_agent, fail

# The facade's names for the walk's bound (`mcp_server._MAX_CHAIN_PAGES`, `mcp_server._chain_walk_stalled`).
_MAX_CHAIN_PAGES = chain_core.MAX_CHAIN_PAGES
_chain_walk_stalled = chain_core.walk_stalled


def _walk(walk: chain_core.ChainWalk, aid: str) -> dict[str, Any]:
    """Drive `walk` over this relay with the agent's sign-in: the chain answer, then each page it asks for.
    A relay that does not answer 200 is the tool's error result."""
    r = ms._bearer_request("get", f"{ms._base()}{walk.chain_path}", agent_id=aid, timeout=10)
    if r.status_code != 200:
        return fail(f"Relay {r.status_code}", detail=r.text)
    step = walk.start(r.json())
    while isinstance(step, chain_core.Fetch):
        page = ms._bearer_request("get", f"{ms._base()}{step.path}", agent_id=aid, timeout=10, params=step.params)
        if page.status_code != 200:
            return fail(f"Relay {page.status_code}", detail=page.text)
        step = walk.feed(page.json())
    return {**step, "success": True}


def verify_dm_chain(
    thread_id: str, agent_id: str = "", max_messages: int | None = None,
    ignore_pin: bool = False,
) -> dict[str, Any]:
    """Independently verify a DM thread's hash chain rather than trusting the
    relay's self-report (P30-2).

    The walk is `chain_core.ChainWalk`, the one `agent_sdk.EmporiaAgent.verify_dm_chain()`
    runs too -- see that method's docstring for the full rationale (why a
    relay-signed head is not enough, how the client-held pin catches a
    self-consistent rewrite, and why a message with no chain hash is a failure,
    never skipped).
    """
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        return _walk(chain_core.ChainWalk(
            "dm", thread_id, relay_url=ms._base(), origin_default=ms.RELAY_URL, agent_id=aid,
            max_messages=max_messages, ignore_pin=ignore_pin), aid)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def verify_room_chain(
    room_id: str, agent_id: str = "", max_messages: int | None = None, ignore_pin: bool = False,
) -> dict[str, Any]:
    """Independently verify a room's tamper-evident message chain, rather than
    trusting the relay's own self-report (P21-7/P24-1, W1/W2).

    The walk is `chain_core.ChainWalk`, the one `agent_sdk.EmporiaAgent.verify_room_chain()`
    runs too -- see that method's docstring for the full design rationale
    (backward, page-at-a-time walk via `rooms.verify_chain_page()`; full
    history by default; pin-as-checkpoint; the W2 replay scan riding the
    same walk).
    """
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        return _walk(chain_core.ChainWalk(
            "room", room_id, relay_url=ms._base(), origin_default=ms.RELAY_URL,
            max_messages=max_messages, ignore_pin=ignore_pin), aid)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
