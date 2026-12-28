"""What a stored act still owes: its signed line in the public log, then a move's notices. (Part of the
`emporia.routes.sessions` package.)

The acts are a move and the signed table acts that change the record without one (a leave, a closed-table
confirmation, a round proof). The line is noted in the act's own transaction, as a row of `relay_secrets` (the relay's
own name and value table, never published), and the row is dropped once the line and the notices are done. A relay
killed or a disk that refuses the append leaves the row; it is finished before the table's next signed act (a replay
included), at start-up and by the session sweep. A leave also owes what follows its line, the table's end or its
notices (`finish._after_leave`); the other table acts owe no notice.

A game's end owes its news too. Whatever ends it notes that in the write that ends it (`session_rows.note_end`), and
the note is dropped once every seat's notice is stored; until then `finish_end` tells the seats that have none. A game
ended before there were such notes has none, and is not told again.
"""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import HTTPException

from emporia import attempt_store, rand_game, relay_state, session_audit
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.module_sdk import get_interaction_module
from emporia.session_rows import OWED_PREFIXES

PREFIX, BAD_PREFIX = OWED_PREFIXES[:2]      # a row that cannot be read is renamed to the second and never read again
_ACT = frozenset({"sender", "action", "payload", "signature", "timestamp"})           # a table act: it has no step
_MOVE = _ACT | {"step_number", "rationale", "say", "stable_id", "model_commit", "say_tags"}
LOG_WAIT = "The relay could not write this table's log just now: try again shortly."


def note_owed(conn: Any, session_id: str, line: dict[str, Any], *, post_say: bool = False,
              beside: bool = False) -> None:
    """In the act's transaction. `line` is what `log_public_receipt` takes after the session's id; it gets its time
    here, so the line written now and one written later are the same. `beside`: a leave kept beside the chain, whose
    line is never appended: the row only owes what follows it."""
    line.setdefault("timestamp", int(time.time()))
    # one row at most waits per table: every act under the table's lock finishes it first
    name = f"{line['step_number']:08d}" if "step_number" in line else "act"
    conn.execute("INSERT OR REPLACE INTO relay_secrets (name, value) VALUES (?, ?)",
                 (f"{PREFIX}{session_id}:{name}", json.dumps({"line": line, "post_say": post_say, "beside": beside})))


def act_line(kind: str, payload: dict[str, Any], signature: str) -> dict[str, Any]:
    """The line of a signed table act (`leavers.TABLE_ACTIONS`)."""
    return {"sender": leavers.LEAVE_SENDER, "action": kind, "payload": payload, "signature": signature}


def append_line(session_id: str, line: dict[str, Any]) -> str:
    """Write a noted line and return its block hash; 503 when the log cannot be written (the row stays)."""
    try:
        return session_audit.log_public_receipt(session_id, **line)
    except OSError as e:
        raise HTTPException(503, LOG_WAIT) from e


def _logged(session_id: str, line: dict[str, Any]) -> str:
    """The block hash of `line` in the log, or ""."""
    step = line.get("step_number")
    return session_audit.receipt_hash(session_id, line["signature"], step, line["payload"] if step is None else None)


def _read(value: str) -> dict[str, Any] | None:
    """A row as `note_owed` wrote it, or None."""
    try:
        owed = json.loads(value)
        line = owed["line"]
        ok = set(line) in (_ACT, _MOVE) and isinstance(line.get("step_number", 0), int) \
            and isinstance(line["sender"], str) and isinstance(line["payload"], dict) \
            and isinstance(owed["post_say"], bool) and isinstance(owed["beside"], bool)
    except (ValueError, KeyError, TypeError):
        return None
    return owed if ok else None


def _span(session_id: str) -> tuple[str, str]:
    """The names of a table's rows (of every table's, for ""), as a range of the primary key."""
    stem = PREFIX + (f"{session_id}:" if session_id else "")
    return stem, stem[:-1] + ";"


def owed_rows(session_id: str = "") -> list[tuple[str, dict[str, Any]]]:
    """`(session_id, row)` for every row that reads; one that does not is logged once and set aside."""
    return [(sid, owed) for _, sid, owed in _rows(session_id)]


def _rows(session_id: str) -> list[tuple[str, str, dict[str, Any]]]:
    found = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT name, value FROM relay_secrets WHERE name >= ? AND name < ? ORDER BY name",
                            _span(session_id)).fetchall()
        for name, value in rows:
            sid = name[len(PREFIX):].rsplit(":", 1)[0]
            if (owed := _read(value)) is not None:
                found.append((name, sid, owed))
                continue
            conn.execute("UPDATE OR REPLACE relay_secrets SET name = ? WHERE name = ?",
                         (BAD_PREFIX + name[len(PREFIX):], name))
            relay_state.logger.error("owed_row_set_aside", extra={"session_id": sid})
    return found


def paid_up(session_id: str, keep: frozenset[str] = frozenset()) -> None:
    """The table's act is done: drop its rows, but those `finish_owed` could not finish, and the note of an end
    whose seats are all told."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for (name,) in conn.execute("SELECT name FROM relay_secrets WHERE name >= ? AND name < ?",
                                    _span(session_id)).fetchall():
            if name not in keep:
                conn.execute("DELETE FROM relay_secrets WHERE name = ?", (name,))
    settle_end(session_id)


def owes_line(session_id: str) -> bool:
    """Whether a stored act of this table is not in the public log yet: no clock ends the table meanwhile."""
    return any(not o["beside"] and not _logged(session_id, o["line"]) for _, o in owed_rows(session_id))


async def finish_owed(session_id: str) -> frozenset[str]:
    """The caller holds the table's lock. An append that fails raises and the row stays. Safe to repeat: a line
    already in the log is not written again. A row whose notices fail stays too (marked `given` once the seat's time
    is given back, which is done once): the names of those are returned."""
    kept: set[str] = set()
    if rows := _rows(session_id):
        async with rs.inbox_batch():
            for name, _, owed in rows:
                line = owed["line"]
                block = "" if owed["beside"] else _logged(session_id, line) or append_line(session_id, line)
                try:
                    if "step_number" in line:
                        if not owed.get("given"):
                            _give_time_back(session_id, line["step_number"] + 1)
                            owed["given"] = True
                        await _catch_up(session_id, line, owed["post_say"], block)
                    elif s := rs.load_session(session_id):      # a table act moves no step
                        _give_time_back(session_id, s["step_number"])
                except Exception:  # noqa: BLE001 - the line is in the log; a notice never holds the table up
                    relay_state.logger.exception("owed_notices_failed", extra={"session_id": session_id})
                    kept.add(name)
                if "step_number" not in line and line["action"] in (leavers.LEAVE, leavers.UNSIGNED_LEAVE):
                    await _after_leave(session_id, line["payload"].get("agent_id"))     # a failure keeps the row
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            for name, _, owed in rows:
                if name in kept:
                    conn.execute("UPDATE relay_secrets SET value = ? WHERE name = ?",
                                 (json.dumps(owed), name))
                else:
                    conn.execute("DELETE FROM relay_secrets WHERE name = ?", (name,))
    try:
        await finish_end(session_id)
    except Exception:  # noqa: BLE001 - the note stays for the next pass; an ended table's answers go on
        relay_state.logger.exception("owed_end_failed", extra={"session_id": session_id})
    return frozenset(kept)


def _give_time_back(session_id: str, step: int) -> None:
    """The seat that was waited for could not act while the move was owed: its clock starts again now. A table held to
    due rounds gets the wait mark a restart leaves (`hold_for_restart`); the move clock's start is put at now, as a hold
    on an unread beacon round puts it."""
    s = rs.load_session(session_id)
    if not s or s["status"] != "active" or s["step_number"] != step:
        return
    module = get_interaction_module(s["module_type"])
    now = rand_game.now()
    hold_for_restart(module, s, now.timestamp())
    if module.HAS_CLOCK_PHASE:
        return
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        fresh = stored_now(conn, session_id, step)
        key = fresh and next((k for k in ("turn_started_at", "phase_started_at") if fresh["data"].get(k)), None)
        if not key:
            return
        state = {**fresh, "data": {**fresh["data"], key: now.isoformat()}}
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ? AND step_number = ? AND status = 'active'",
                     (json.dumps(attempt_store.carried(conn, session_id, state)), session_id, step))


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
    if s["status"] != "active":      # an end has its own note (`finish_end`)
        return
    await _tell_waiting(session_id, s, extra={}, mover=sender)
    _watch_table(session_id, get_interaction_module(s["module_type"]))


async def finish_all_owed() -> None:
    """At start-up and in the session sweep: every table that is owed something, each under its lock."""
    async def nothing(_session_id: str) -> None:
        return None
    for session_id in sorted({sid for sid, _ in owed_rows()} | set(ends_owed())):
        try:
            await _one_move_at_a_time(nothing)(session_id)
        except Exception:  # noqa: BLE001 - the row stays; the next pass tries again
            relay_state.logger.exception("owed_move_log_failed", extra={"session_id": session_id})


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.action import _mover, _one_move_at_a_time, action_receipt
from emporia.routes.sessions.chat import _store_chat
from emporia.routes.sessions.clocks import _watch_table
from emporia.routes.sessions.finish import _after_leave, ends_owed, finish_end, settle_end
from emporia.routes.sessions.reminders import _tell_waiting
from emporia.routes.sessions.sweeps import hold_for_restart, stored_now
