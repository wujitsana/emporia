"""A game turn's shared parts: the game module, the commit and receipt files, the gate, the simultaneous submit."""

from __future__ import annotations

import json
import logging
import time
from importlib import import_module
from typing import Any

from emporia import mcp_server as ms
from emporia.module_sdk import MODULE_REGISTRY
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import BOT_FINGERPRINTS, MIN_RATIONALE_CHARS
from emporia.engine.guardrails import sealing_problem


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


def _kept_receipts(aid: str, session_id: str) -> list[dict] | None:
    """Every receipt of the relay's this agent kept for the game (`_keep_receipt`); [] when it holds none, None when the
    file exists and cannot be read (a reader that doubts refuses: B-DUE-4)."""
    try:
        path = _agent_dir(aid, "receipts", session_id, ".jsonl")
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return None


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
    the fresh session; after 20 s, or when the gate is further off, return `sess` and let the plain refusal speak.
    The wait itself is `rand_moves.gate_step`, the one every client makes."""
    from emporia import rand_moves
    started = ms._clock()
    while isinstance(step := rand_moves.gate_step(sess, ms._clock() - started, ms._clock()), rand_moves.Wait):
        ms._sleep(step.seconds)
        try:
            r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}", agent_id=aid, timeout=10)
            r.raise_for_status()
            sess = r.json()
        except Exception:  # noqa: BLE001 — a failed re-read returns the session as last seen
            return sess
    return sess


#: What each relay said its games' actions are (`GET /modules`), as plain rows cleaned by `game_kit.actions`: read once per
#: relay and game, so a game installed here or not is checked the same way. A relay that does not say gives none.
_DECLARED: dict[tuple[str, str], list[dict[str, Any]]] = {}


def declared_actions(module_type: str) -> list[dict[str, Any]]:
    from emporia.game_kit import actions
    if not module_type:
        return []                 # a session that names no game declares nothing: no request to ask
    try:
        key = (ms._base(), module_type)
    except Exception:  # noqa: BLE001 — no relay to ask: nothing is declared
        return []
    if key not in _DECLARED:
        rows: list[dict[str, Any]] = []
        try:
            r = ms._bearer_request("get", f"{ms._base()}/modules?all=1", timeout=10)
            for m in (r.json().get("modules") or []) if r.status_code == 200 else []:
                if isinstance(m, dict) and m.get("module_type") == module_type:
                    rows = actions.clean_rows(m.get("actions"))
        except Exception:  # noqa: BLE001 — a relay that cannot say declares nothing: the relay checks the move itself
            return []
        _DECLARED[key] = rows
    return _DECLARED[key]


def _move_problem(module_type: str, data: dict[str, Any], move: Any, agent_id: str = "") -> str:
    """Found by the end-to-end run: the relay sees only a hash at commit, so an
    illegal move was taken, could not be revealed, and lost the game on time. A game this install has no class for
    (one the relay's operator added) is checked from the shape its module declares. Whose turn comes first: a repeat
    of the caller's own move, checked against the board it made, read as an illegal one (beta, Spillway, 12-03)."""
    if agent_id and data.get("to_move") and data["to_move"] != agent_id:
        last = (data.get("moves") or [None])[-1]
        if isinstance(last, dict) and last.get("by") == agent_id and last.get("channel") is not None:
            return (f"your drop in channel {last['channel']} was already taken (move {last.get('n', len(data['moves']))}): "
                    f"it is {data['to_move']}'s turn, not yours")       # a second call for the move just made
        return f"it is {data['to_move']}'s turn, not yours"
    cls = _load_game_module(module_type)
    if cls is None:
        from emporia.game_kit import actions
        row = actions.row_of(declared_actions(module_type), "seal")
        if row and row.get("checked") and row.get("shape") and (why := actions.shape_problem(row["shape"], move, data)):
            return f"{why}. This game's move is {actions.example(row['shape'], data)} ({actions.MARK})"
        return ""
    check = getattr(cls, "move_problem", None)
    if check and (why := check(cls(), data, move)):
        return why
    return sealing_problem(move, getattr(cls, "SCANNED_BEFORE_SEAL", ()))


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
