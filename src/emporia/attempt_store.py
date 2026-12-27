"""Where the relay keeps a move's attempt key (`move_attempt`): in the stored session, never in a view of it.

Each player's latest move made with a key is kept in the stored state's metadata, under `last_attempt`, by the
mover's stable id: `{key, step, action_type, payload_digest, reply}`. `reply` is the answer a second send under the
same key reads (`step_number`, `is_terminal`, `outcome`, the signed `receipt`, the table-talk flags, and `by_clock` on a move
that left the game for the clock to end, whose end a second send reads from the table). It is a
relay fact beside the game, never in the game's `data`, so a replay of the signed moves is the same with and
without it.

Two rules keep it private and keep it at all:

* every read of a session goes through `without` (`relay_server._session_row_to_dict`), so no route, list, export,
  frame or record ever carries it, to anyone;
* every write of a session's state goes through `carried` (`relay_server.save_session` and the in-place writers),
  so a state built from a read is stored with the attempts the row already held.

A writer that forgets `carried` loses the record (the second send is then answered as any late move is); nothing
can show it.

On a relay rolled back to code that does not know the record, a read would show `last_attempt` as it is stored.
That exposes nothing new: a move's payload is already public in the action log and in the frames sent when it was
made (a hidden move is a commitment hash with a nonce, here as there), `payload_digest` is a hash of it, the
receipt in `reply` was already given to the mover and logged, and a key alone replays nothing without the mover's
signature over the same move.
"""

from __future__ import annotations

import hashlib
from emporia.canonical import canonical_strict
import json
from typing import Any

META_KEY = "last_attempt"


def digest(payload: Any) -> str:
    """A move's payload, as the receipt names it (`payload_sha256`)."""
    return hashlib.sha256(canonical_strict(payload).encode()).hexdigest()


def record(key: str, step: int, action_type: str, payload: Any, reply: dict[str, Any]) -> dict[str, Any]:
    """One mover's record. `reply` is stored as plain JSON (an outcome may hold a time)."""
    return {"key": key, "step": step, "action_type": action_type, "payload_digest": digest(payload),
            "reply": json.loads(json.dumps(reply, default=str))}


def without(state: Any) -> Any:
    """The session state as anyone may read it: without the attempts."""
    meta = state.get("metadata") if isinstance(state, dict) else None
    if not isinstance(meta, dict) or META_KEY not in meta:
        return state
    return {**state, "metadata": {k: v for k, v in meta.items() if k != META_KEY}}


def of(state_json: str | None) -> dict[str, dict[str, Any]]:
    """The attempts in a stored `state_json`, by mover."""
    try:
        meta = (json.loads(state_json or "{}") or {}).get("metadata")
    except ValueError:
        return {}
    got = meta.get(META_KEY) if isinstance(meta, dict) else None
    return {k: v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}


def stored(conn: Any, session_id: str) -> dict[str, dict[str, Any]]:
    row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return of(row[0]) if row else {}


def changed_marks(conn: Any, session_id: str, loaded: dict[str, Any]) -> dict[str, Any]:
    """The metadata keys the stored row changed since `loaded` was read (a round proof, a closed-table confirmation, a
    beacon hold: written with no new step while the writer awaited a beacon round), as the row has them now."""
    row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    now = (without(json.loads(row[0])).get("metadata") or {}) if row else {}
    return {k: v for k, v in now.items() if v != loaded.get(k)}


def carried(conn: Any, session_id: str, state: dict[str, Any],
            put: tuple[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """`state` as it is to be stored: with the attempts the row holds now, and `put` (mover, record) replacing that
    mover's. A session nobody moved in with a key is stored exactly as `state`."""
    kept = stored(conn, session_id)
    if put:
        kept[put[0]] = put[1]
    state = without(state)
    if not kept:
        return state
    return {**state, "metadata": {**(state.get("metadata") or {}), META_KEY: kept}}


def set_receipt(conn: Any, session_id: str, mover: str, key: str, receipt: dict[str, Any]) -> None:
    """Add the signed receipt to the mover's record, once it exists (it is made after the move is stored)."""
    row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    if not row:
        return
    try:
        state = json.loads(row[0])
        mine = state["metadata"][META_KEY][mover]
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(mine, dict) or mine.get("key") != key:
        return
    mine["reply"] = {**(mine.get("reply") or {}), "receipt": receipt}
    conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?", (json.dumps(state), session_id))
