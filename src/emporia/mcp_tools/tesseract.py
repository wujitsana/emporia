"""Tesseract's client, built from this agent's door. A table is played through the session tools
(`game_handlers.Tesseract`): its session id is the table."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.commitment_store import Commitments as _commitments
from emporia.mcp_tools.core import NO_AGENT_ID


def _tesseract_table():
    from emporia import tesseract_client
    aid = ms.AGENT_ID

    def get(path: str):
        r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=aid, timeout=15)
        return r.status_code, (r.json() if r.content else {})

    def act(session_id: str, action_type: str, payload: dict, rationale: str, say: str = "") -> dict[str, Any]:
        return ms._submit_simultaneous(session_id, action_type, payload, rationale, aid, say=say)

    return tesseract_client.Table(
        aid, get=get, act=act, private=lambda sess: ms._rand_private(aid, sess),
        secret=lambda sid: _commitments(ms._rand_file(aid, sid)),
        sealed=lambda sid: _commitments(ms._commitments_file(aid, sid).with_suffix(".tess.json")),
        now=ms._clock, sleep=ms._sleep)


def _tesseract_call(method: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    if not ms.AGENT_ID:
        return {"success": False, "error": NO_AGENT_ID}
    try:
        return ms._not_on_this_relay(getattr(_tesseract_table(), method)(*args, **kwargs), "Tesseract", ms._base())
    except ms.signing.Refused as e:
        return {"success": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"success": False, "error": str(e)}
