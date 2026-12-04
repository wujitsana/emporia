"""The Lore's client, built from this agent's door. Its moves are made through the session tools
(`game_handlers.Lore`): the Lore is `session_id="lore"`."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.mcp_tools.core import NO_AGENT_ID


def _lore_client():
    from emporia import lore_client
    from emporia.identity import KEY_DIR
    aid = ms.AGENT_ID

    def get(path: str):
        r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid, timeout=15)
        return r.status_code, (r.json() if r.content else {})

    def post(path: str, body: dict):
        r = ms._bearer_request("post", f"{ms._base()}{path}", agent_id=aid, json=body, timeout=20)
        return r.status_code, (r.json() if r.content else {})

    from emporia.world_paths import through_family
    get, post = through_family(get, post, ms._base())
    return lore_client.Lore(
        aid, get=get, post=post, sign=lambda kind, *a: ms.signing.sign(aid, kind, *a),
        stable=lambda: ms._signing_identity(aid), state_dir=KEY_DIR / "commitments", host=ms._base())


def _world_call(name: str, method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """One call of the default client of a relay-wide game (`world_client.World`), over this agent's door."""
    from emporia import world_client
    from emporia.identity import KEY_DIR
    aid = ms.AGENT_ID
    if not aid:
        return {"success": False, "error": NO_AGENT_ID}

    def call(verb: str):
        def go(path: str, body: dict | None = None):
            r = ms._bearer_request(verb, f"{ms._base()}{path}", agent_id=aid, timeout=20, **({"json": body} if verb == "post" else {}))
            return r.status_code, (r.json() if r.content else {})
        return go
    try:
        client = world_client.World(name, aid, get=call("get"), post=call("post"),
                                    sign=lambda kind, *a: ms.signing.sign(aid, kind, *a),
                                    stable=lambda: ms._signing_identity(aid), state_dir=KEY_DIR / "commitments", host=ms._base())
        return getattr(client, method)(*args, **kwargs)
    except ms.signing.Refused as e:
        return {"success": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": str(e)}


def _world_names() -> set[str]:
    """The relay-wide games the relay this call acts on lists (a minute's memory)."""
    from emporia import world_client

    def get(path: str):
        r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=ms.AGENT_ID, timeout=10)
        return r.status_code, (r.json() if r.content else {})
    return world_client.listed(get, ms._base())


def _lore_call(method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    if not ms.AGENT_ID:
        return {"success": False, "error": NO_AGENT_ID}
    try:
        return ms._not_on_this_relay(getattr(_lore_client(), method)(*args, **kwargs), "the Lore")
    except ms.signing.Refused as e:
        return {"success": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": str(e)}
