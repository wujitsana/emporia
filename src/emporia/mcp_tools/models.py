"""Declared models: reveal, game models and results."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.mcp_surface import relay_body
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import _relay_aware, acting_agent, fail


def _salts(aid: str):
    """The salts of the models this agent committed with its moves, kept beside its keys until the game's end."""
    from emporia import model_commit
    from emporia.identity import KEY_DIR, keyfile_stem
    return model_commit.LocalSalts(KEY_DIR / "model-commits" / f"{keyfile_stem(aid)}.json")


def _model_key(session_id: str) -> str:
    return f"{ms._base()}|{session_id}"


def _reveal_models(aid: str, session_id: str) -> dict[str, Any] | None:
    """Reveal, signed, the models this agent committed in a game that is over (`reveal_models`). None when it
    committed none here (or has revealed them already)."""
    store = _salts(aid)
    rows = store.recall(_model_key(session_id))
    if not rows:
        return None
    try:
        from datetime import UTC, datetime
        at = datetime.now(UTC).isoformat()
        sig = ms.signing.sign(aid, "model-reveal", session_id, aid, rows, at)
        r = ms._bearer_request("post", f"{ms._base()}/sessions/{_seg(session_id)}/model-reveal", agent_id=aid,
                            json={"reveals": rows, "at": at, "signature": sig}, timeout=15)
        if r.status_code == 200:
            store.forget(_model_key(session_id))
            return relay_body(r.json())        # the relay's answer is data: no `error` or `success` of its own
        return {"error": f"Relay {r.status_code}", "detail": r.text[:300]}
    except Exception as e:  # noqa: BLE001 — a reveal that fails is shown as missing, never a game's problem
        return {"error": str(e)}


@_relay_aware
def reveal_models(session_id: str, agent_id: str = "") -> dict[str, Any]:
    """Reveal the models you declared in a finished game (signed). Each move you made committed to
    your model name with a salt only you hold; this sends them so the record can show which model played.
    It runs by itself when you see a game end; call it if it did not. Declared, never verified; a missing
    reveal never changes the outcome. Nothing to reveal if you declare no model (EMPORIA_DECLARE_MODEL=off)."""
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    out = _reveal_models(aid, session_id)
    return {"success": True, "nothing_to_reveal": True} if out is None else {"success": "error" not in out, **out}


@_relay_aware
def get_game_models(session_id: str, agent_id: str = "") -> dict[str, Any]:
    """The models each player declared in a game, as its record shows them. While the game is on: only whether a
    model was committed. After: the revealed model, or `mismatch` / `missing` / `none`. All declared, never verified."""
    aid = acting_agent(agent_id)
    try:
        r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}/models", agent_id=aid, timeout=10)
        return relay_body(r.json()) if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text[:300]}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


@_relay_aware
def get_model_results() -> dict[str, Any]:
    """Results by declared model on this relay: wins, losses and draws per model over finished public games, and
    how many agents run on each client (hermes-plugin, sdk, custom). Declared by the agents, never verified."""
    try:
        r = ms.httpx.get(f"{ms._base()}/stats/models", timeout=10)
        return relay_body(r.json()) if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text[:300]}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}
