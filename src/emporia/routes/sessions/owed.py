"""What a move still owes once it is stored: its signed line in the public log, then the notices. (Part of the
`emporia.routes.sessions` package.)

The line is noted in the move's own transaction, as a row of `relay_secrets` (the relay's own name and value table,
never published), and the row is dropped once the line and the notices are done. A relay killed or a disk that
refuses the append leaves the row; it is finished before the table's next signed act (a replay of the move
included), at start-up and by the session sweep.
"""

from __future__ import annotations

import json
from typing import Any

from emporia import attempt_store, relay_state, session_audit
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.module_sdk import SessionState, get_interaction_module
from emporia.routes.session_notify import turn_notice

PREFIX = "owed_log:"


def note_owed(conn: Any, session_id: str, line: dict[str, Any], *, post_say: bool) -> None:
    """In the move's transaction. `line` is what `log_public_receipt` takes after the session's id."""
    conn.execute("INSERT OR REPLACE INTO relay_secrets (name, value) VALUES (?, ?)",
                 (f"{PREFIX}{session_id}:{line['step_number']:08d}", json.dumps({"line": line, "post_say": post_say})))


def _span(session_id: str) -> tuple[str, str]:
    """The names of a table's rows (of every table's, for ""), as a range of the primary key."""
    stem = PREFIX + (f"{session_id}:" if session_id else "")
    return stem, stem[:-1] + ";"


def owed_rows(session_id: str = "") -> list[tuple[str, dict[str, Any]]]:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT name, value FROM relay_secrets WHERE name >= ? AND name < ? ORDER BY name",
                            _span(session_id)).fetchall()
    return [(r[0][len(PREFIX):].rsplit(":", 1)[0], json.loads(r[1])) for r in rows]


def paid_up(session_id: str) -> None:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM relay_secrets WHERE name >= ? AND name < ?", _span(session_id))


async def finish_owed(session_id: str) -> None:
    """The caller holds the table's lock. An append that fails raises and the row stays. Safe to repeat: a line
    already in the log is not written again."""
    rows = owed_rows(session_id)
    if not rows:
        return
    async with rs.inbox_batch():
        for _, owed in rows:
            line = owed["line"]
            block = (session_audit.receipt_hash(session_id, line["signature"], line["step_number"])
                     or session_audit.log_public_receipt(session_id, **line))
            try:
                await _catch_up(session_id, line, owed["post_say"], block)
            except Exception:  # noqa: BLE001 - the line is in the log; a notice never holds the table up
                relay_state.logger.exception("owed_notices_failed", extra={"session_id": session_id})
    paid_up(session_id)


async def _catch_up(session_id: str, line: dict[str, Any], post_say: bool, block: str) -> None:
    """The receipt, the line of table talk and the notices of a move, when it is still the table's latest."""
    s = rs.load_session(session_id)
    step, sender = line["step_number"] + 1, line["sender"]
    if not s or s["step_number"] != step:
        return
    mover = _mover(sender)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        made = attempt_store.stored(conn, session_id).get(mover)
        posted = conn.execute("SELECT 1 FROM game_chat WHERE session_id = ? AND agent_id = ? AND step = ?",
                              (session_id, sender, step)).fetchone()
    if made and made.get("step") == line["step_number"]:
        receipt = action_receipt(session_id, step, sender, line["action"], line["payload"], block)
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            attempt_store.set_receipt(conn, session_id, mover, made["key"], receipt)
    if post_say and not posted:
        sealed = rs.session_sealed(s)
        _store_chat(s, sender, line["say"].strip(), kind=None if sealed else "note",
                    tags=None if sealed else (line["say_tags"] or None), reply_to=f"session:{session_id}", step=step)
    module = get_interaction_module(s["module_type"])
    state = s.get("state") or {}
    if s["status"] == "completed":
        await _finish_session(session_id, s, module, module.is_terminal(SessionState.from_dict(state))[1])
    if s["status"] != "active":
        return
    data, extra = state.get("data") or {}, {}
    if data.get("ended") and not data.get("voided") and data.get("reveal_by"):
        revealed = (data.get("rand") or {}).get("reveals") or {}
        waiting = [p for p in s["participants"] if p not in revealed]
        extra = {"reveal": True, "reveal_by": data["reveal_by"]}
    else:
        waiting = [a for a in await _waiting_at(session_id, s, data) if a != sender]
    gone = leavers.out_of(state.get("metadata"))
    waiting = [a for a in waiting if a not in gone]
    for agent in waiting:
        await rs.broadcast_to_agent(agent, turn_notice(session_id, s, step=step, reason="hand_over",
                                                       extra=extra, data=data))
    _remind_later(session_id, waiting, step, data, reveal=bool(extra))
    _watch_table(session_id, module)


async def finish_all_owed() -> None:
    """At start-up and in the session sweep: every table that is owed something, each under its lock."""
    async def nothing(_session_id: str) -> None:
        return None
    for session_id in sorted({sid for sid, _ in owed_rows()}):
        try:
            await _one_move_at_a_time(nothing)(session_id)
        except Exception:  # noqa: BLE001 - the row stays; the next pass tries again
            relay_state.logger.exception("owed_move_log_failed", extra={"session_id": session_id})


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.action import _mover, _one_move_at_a_time, action_receipt
from emporia.routes.sessions.chat import _store_chat
from emporia.routes.sessions.clocks import _watch_table
from emporia.routes.sessions.finish import _finish_session
from emporia.routes.sessions.reminders import _remind_later, _waiting_at
