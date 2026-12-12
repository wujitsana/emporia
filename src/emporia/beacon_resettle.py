"""One-time settle of the games that finished under the relay before 2.1.1, when a beacon round the relay could not read
voided a game on the spot. The relay stores no finished game's outcome: every reader recomputes it with `is_terminal`,
and the 2.1.1 rules (an unread round is waited for, never voided) would recompute those games differently from how they
ended. This step stores, once, an end for every finished rand game that has none (most read exactly as before), so
history reads as it happened:

* a table whose rounds are all stored now has a real result: kept as its `clock_end`, and the game's own ledger rows
  (`module.on_finished`, e.g. Tesseract's results) written, as finishing would have;
* a game the clock voided long before the 6-hour wait now says that, not "could not be read for 6 hours".

Only the local beacon cache is read, never the network. No notice, payment or settlement is touched. It runs at relay
start-up, once per database (a marker in `relay_secrets`), and appends one JSON line per game to `beacon_resettle.jsonl`
next to the database."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from typing import Any

from emporia import relay_server as rs
from emporia.game_kit.outcome import final_outcome
from emporia.module_sdk import MODULE_REGISTRY, SessionState, get_interaction_module
from emporia import relay_state

MARKER = "beacon_resettle_2_1_1"
LOG_NAME = "beacon_resettle.jsonl"
HISTORY_REASON = ("a beacon round was not read before the clock ran out (relay before 2.1.1), so the game ended with "
                  "no result")
#: Ends a clock decides. A game the old relay voided is given one of these now only because its round was read later,
#: long after its players waited on it: that is the relay's lateness, never a player's, so it stays a void.
CLOCK_ENDS = frozenset({"timeout", "unrevealed", "no_reveals", "forfeit"})


def _filled(module, state: SessionState) -> SessionState:
    """`state` with the rounds the module names, from the relay's cache only (at most 3, as the live path does)."""
    from emporia.routes import beacon as beacon_route
    seen: set[int] = set()
    for _ in range(3):
        rnd = module.beacon_round(state)
        if rnd is None or rnd in seen:
            break
        seen.add(rnd)
        sig = beacon_route.cached(rnd)
        if not sig:
            break
        state = module.with_beacon(state, rnd, sig)
    return state


def _history_void(outcome: dict[str, Any]) -> dict[str, Any]:
    extra = {k: v for k, v in outcome.items()
             if k not in ("winner", "outcome_type", "termination", "reason", "beacon_lost")}
    return final_outcome(None, "draw", "void", reason=HISTORY_REASON, **extra)


def _store(session_id: str, state: SessionState, outcome: dict[str, Any]) -> None:
    from emporia.routes.sessions.finish import _store_clock_end
    _store_clock_end(session_id, state, outcome)


def _old_termination(session_id: str) -> str:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT termination FROM rand_results WHERE session_id = ?", (session_id,)).fetchone()
    return row["termination"] if row else "unrecorded"


def settle() -> dict[str, int]:
    """Store the end of every completed rand game that has none (`stored`; `differs`: of those, the ones whose result
    is not what was logged for them); returns counts. Safe to run again (it skips a stored end)."""
    counts = {"stored": 0, "differs": 0, "skipped": 0, "left": 0}
    log_path = relay_state.DATABASE_PATH.parent / LOG_NAME
    for module_type in sorted(MODULE_REGISTRY):
        module = get_interaction_module(module_type)
        if not module.USES_RAND:
            continue
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            rows = conn.execute("SELECT * FROM sessions WHERE module_type = ? AND status = 'completed'",
                                (module_type,)).fetchall()
        for row in rows:
            sid = row["session_id"]
            try:
                s = rs._session_row_to_dict(row)
                state = SessionState.from_dict(s["state"])
                if state.metadata.get("clock_end") or state.data.get("clock_end"):
                    counts["skipped"] += 1
                    continue
                state = _filled(module, state)
                is_over, outcome = module.is_terminal(state)
                if not is_over or not isinstance(outcome, dict):
                    relay_state.logger.info("beacon_resettle_left", extra={"session_id": sid, "module_type": module_type})
                    counts["left"] += 1
                    continue
                old = _old_termination(sid)
                if outcome.get("termination") == "void" and outcome.get("beacon_lost") is not None:
                    outcome = _history_void(outcome)
                elif old in ("void", "unrecorded") and outcome.get("termination") in CLOCK_ENDS:
                    outcome = _history_void(outcome)    # a round read late must not time out a player who waited on it
                _store(sid, state, outcome)
                if outcome.get("termination") != "void":
                    from emporia.routes.sessions.rand_commits import _record_rand_result
                    _record_rand_result(sid, outcome)       # only inserts when no row was logged
                    module.on_finished({**s, "state": rs.load_session(sid)["state"]}, outcome)
                line = {"session_id": sid, "module_type": module_type, "was": old,
                        "now": outcome.get("termination"), "winner": outcome.get("winner"),
                        "at": datetime.now(UTC).isoformat()}
                relay_state.logger.info("beacon_resettled", extra=line)
                with log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(line) + "\n")
                counts["stored"] += 1
                counts["differs"] += old != "unrecorded" and old != outcome.get("termination")
            except Exception as e:  # noqa: BLE001 - one unreadable game never stops the rest
                relay_state.logger.warning("beacon_resettle_failed", extra={"session_id": sid, "module_type": module_type,
                                                                   "error": f"{type(e).__name__}: {e}"})
                counts["left"] += 1
    return counts


def run_once() -> str | None:
    """Run `settle` unless this database has done it; the marker is set after. Returns the one-line summary."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if conn.execute("SELECT 1 FROM relay_secrets WHERE name = ?", (MARKER,)).fetchone():
            return None
    c = settle()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO relay_secrets (name, value) VALUES (?, ?)",
                     (MARKER, datetime.now(UTC).isoformat()))
    return (f"emporia: stored an end for {c['stored']} finished beacon games, {c['differs']} of them changed from how "
            f"they read before; {c['skipped']} already had an end, {c['left']} left as they were")


def at_start() -> None:
    """The relay's start-up hook: `run_once`, said in the log and on stderr; it never stops the relay starting (the
    marker is not set on a failure, so the next start tries again)."""
    try:
        if line := run_once():
            relay_state.logger.info("beacon_resettle_done", extra={"summary": line})
            print(line, file=sys.stderr)
    except Exception:  # noqa: BLE001
        relay_state.logger.exception("beacon_resettle_failed")
