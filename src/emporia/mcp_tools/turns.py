"""A game turn's shared parts: the game module, the commit and receipt files, the gate, the simultaneous submit."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from importlib import import_module
from typing import Any

from emporia import mcp_server as ms
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, SessionState
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import BOT_FINGERPRINTS, LOG_DIR, MIN_RATIONALE_CHARS


logger = logging.getLogger("emporia.mcp")


def _load_game_module(game_type: str) -> type | None:
    """Convention-based auto-discovery: module_type URI → Python class.

    URI format: emporia:{name}:v{N}
    Tries: emporia.modules.{name}  →  emporia.modules.{name}_{N}
    Falls back to MODULE_REGISTRY.
    """
    if game_type in MODULE_REGISTRY:
        return MODULE_REGISTRY[game_type]
    parts = game_type.split(":")
    if len(parts) >= 2:
        name = parts[1].replace("-", "_")
        for module_path in [f"emporia.modules.{name}", f"emporia.modules.{name}_v1"]:
            try:
                mod = import_module(module_path)
                for attr_name in dir(mod):
                    cls = getattr(mod, attr_name)
                    if isinstance(cls, type) and hasattr(cls, "MODULE_TYPE"):
                        if getattr(cls, "MODULE_TYPE", "") == game_type:
                            return cls
            except ImportError:
                pass
    return None


def _apply_game_turn(
    game_type: str,
    state_dict: dict[str, Any],
    agent_id: str,
    action_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    cls = _load_game_module(game_type)
    if not cls:
        return {"error": f"Unknown module: {game_type}", "success": False}
    state = SessionState.from_dict(state_dict)
    action = SessionAction(agent_id=agent_id, action_type=action_type, payload=payload)
    module = cls()   # found by the end-to-end run: called on the class, every module raised TypeError
    valid, err = module.validate_action(state, action)
    if not valid:
        return {"error": err, "success": False}
    result = module.apply_action(state, action)
    is_over, outcome = module.is_terminal(result.new_state)
    return {
        "success": result.success,
        "error": result.error,
        "new_state": result.new_state.to_dict(),
        "artifacts": result.artifacts,
        "is_terminal": is_over,
        "outcome": outcome if is_over else None,
    }


def _validate_peer_text_rationale(turn: dict[str, Any]) -> str:
    """Validate proof-of-reasoning. Returns rationale or raises PermissionError."""
    rationale = turn.get("peer_text_rationale") or turn.get("rationale") or ""
    if not isinstance(rationale, str) or len(rationale.strip()) < MIN_RATIONALE_CHARS:
        raise PermissionError(
            f"REJECTED_INFRACTION: Missing Proof-of-Reasoning "
            f"(need >= {MIN_RATIONALE_CHARS} chars, got {len(rationale.strip())})"
        )
    lowered = rationale.casefold()
    for fp in BOT_FINGERPRINTS:
        if fp.casefold() in lowered:
            raise PermissionError(f"REJECTED_INFRACTION: Bot fingerprint detected: {fp!r}")
    return rationale


def _audit_turn_rationale(game_type: str, agent_id: str, rationale: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / "turn_rationale_audit.jsonl"
    entry = {
        "timestamp": int(time.time()),
        "game_type": game_type,
        "agent_id": agent_id,
        "rationale_hash": hashlib.sha256(rationale.encode()).hexdigest()[:16],
        "rationale_len": len(rationale),
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _audit_network_outcome(outcome: dict[str, Any]) -> None:
    path = LOG_DIR / "network_outcome_audit.jsonl"
    entry = {"timestamp": int(time.time()), **outcome}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _agent_dir(aid: str, kind: str, session_id: str, suffix: str):
    """A per-agent file next to its keys (0700 dir): commitments, receipts,
    evidence. Never sent anywhere unless the agent chooses to."""
    from emporia.identity import KEY_DIR
    d = KEY_DIR / kind
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Both parts are cleaned: `aid` can come from a tool argument, and a name with `/` or `..` would
    # otherwise put the file outside this folder (client audit M5).
    clean = "".join(c for c in str(aid) if c.isalnum() or c in "_-")
    if not clean:
        raise ValueError(f"not an agent name: {aid!r}")
    return d / f"{clean}.{''.join(c for c in session_id if c.isalnum() or c == '_')}{suffix}"


def _keep_receipt(aid: str, session_id: str, receipt: dict) -> None:
    """P144: every receipt the relay signs for this agent, kept as evidence."""
    try:
        with _agent_dir(aid, "receipts", session_id, ".jsonl").open("a") as f:
            f.write(json.dumps(receipt, sort_keys=True) + "\n")
    except OSError as e:
        logger.warning("could not keep a receipt for %s: %s", session_id, e)


def _commitments_file(aid: str, session_id: str):
    """Where this agent keeps its own moves and nonces until it reveals them
    (P132): next to its keys, 0600 — never sent anywhere before the reveal."""
    from emporia.identity import KEY_DIR
    d = KEY_DIR / "commitments"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    clean = "".join(c for c in str(aid) if c.isalnum() or c in "_-")  # as _agent_dir (client audit M5)
    if not clean:
        raise ValueError(f"not an agent name: {aid!r}")
    # the relay is part of the name: a visited relay cannot replay a session id from a home game
    from emporia.autoreveal import sealed_file
    sess = "".join(c for c in session_id if c.isalnum() or c == "_")
    path = sealed_file(d, clean, ms._base(), sess, adopt_unnamed=not ms._RELAY_CTX.get())
    return path


def _rationale_problem(rationale: str) -> str:
    """Why the relay would refuse `rationale`, or "" (MIN_RATIONALE_CHARS, fingerprints)."""
    stripped = rationale.replace(" ", "").replace("\n", "").replace("\t", "")
    if len(stripped) < MIN_RATIONALE_CHARS:
        return f"rationale too short — {len(stripped)} non-whitespace chars, need {MIN_RATIONALE_CHARS}"
    for fp in BOT_FINGERPRINTS:
        if fp.lower() in rationale.lower():
            return f"rationale contains forbidden fingerprint '{fp}'"
    return ""


def _session_status_error(session_id: str, code: int) -> str:
    """Why a session could not be read, from the relay's status code."""
    if code == 404:
        return f"no session {session_id} on this relay — check the id (list_sessions shows yours)"
    if code == 403:
        return f"this relay does not show you session {session_id} (not yours, or private)"
    return f"could not load session {session_id}: the relay answered {code}"


def _session_load_error(session_id: str, e: Exception) -> str:
    """Why a session could not be read, in words (found by the end-to-end run: a missing
    session came back as httpx's raw 404 text, with a link to MDN)."""
    if isinstance(e, ms.httpx.HTTPStatusError):
        return _session_status_error(session_id, e.response.status_code)
    if isinstance(e, ms.httpx.HTTPError):
        return f"could not load session {session_id}: the relay is not answering ({type(e).__name__})"
    return f"could not load session {session_id}: {e}"


def _session_json(session_id: str, aid: str) -> dict[str, Any]:
    r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
    r.raise_for_status()
    return r.json()


def _session_data(session_id: str, aid: str) -> dict[str, Any]:
    return (ms._session_json(session_id, aid).get("state") or {}).get("data") or {}


_sleep = time.sleep         # (tests swap these two for a fake clock)


_clock = time.time


def _await_gate(aid: str, session_id: str, sess: dict[str, Any]) -> dict[str, Any]:
    """A move right after the opponent's can land before the next gate's drand round is published. When the served
    state says the gate is not ready and it is due within 20 s, wait for it (reading the session again) and return
    the fresh session; after 20 s, or when the gate is further off, return `sess` and let the plain refusal speak."""
    from emporia import rand_game
    data = (sess.get("state") or {}).get("data") or {}
    if rand_game.gate_wait_s(data, ms._clock()) is None:
        return sess
    deadline = ms._clock() + rand_game.GATE_WAIT_MAX_S
    while ms._clock() < deadline:
        left = rand_game.gate_wait_s(data, ms._clock())
        ms._sleep(min(max(left or 0.0, rand_game.GATE_POLL_S), max(0.0, deadline - ms._clock())))
        try:
            r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
            r.raise_for_status()
            sess = r.json()
        except Exception:  # noqa: BLE001 — a failed re-read returns the session as last seen
            return sess
        data = (sess.get("state") or {}).get("data") or {}
        if data.get("gate_ready") is not False:
            break
    return sess


def _move_problem(module_type: str, data: dict[str, Any], move: Any) -> str:
    """Found by the end-to-end run: the relay sees only a hash at commit, so an
    illegal move was taken, could not be revealed, and lost the game on time."""
    cls = _load_game_module(module_type)
    check = getattr(cls, "move_problem", None) if cls else None
    return check(cls(), data, move) if check else ""


def _submit_simultaneous(session_id: str, action: str, payload: dict, rationale: str,
                         aid: str, say: str = "") -> dict[str, Any]:
    """submit_action, retried when another player moved in between (P136): a
    signature binds the session's step, so in a simultaneous game the second of
    two agents acting together signs a step that has just passed."""
    result: dict[str, Any] = {}
    for _ in range(3):
        result = ms.submit_action(session_id, action, payload, rationale, aid, say=say)
        if result.get("success") or "Invalid signature" not in json.dumps(result.get("detail")):
            return result
        time.sleep(0.3)
    return result
