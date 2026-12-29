"""`GET /games/export`: finished public games as JSON lines, a dataset for multi-agent research.

Each line is one game with everything needed to re-verify it offline (`emporia.game_export`,
`scripts/verify_export.py`). Private games, a game linked to a private room, and sealed games are never
included: only what `GET /sessions/{id}` already shows to anyone. Table talk is data the players
wrote and is marked untrusted. Nothing here is the relay's opinion except the signed referee result.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from emporia import game_export, operators, public_records
from emporia import relay_server as rs
from emporia.module_sdk import SessionState, get_interaction_module, stored_only_note
from emporia.session_audit import get_public_log
from emporia.standing import game_module_types
from emporia import relay_state
from emporia import agent_rows

router = APIRouter()

NDJSON = "application/x-ndjson"


def _seats(s: dict[str, Any]) -> list[dict[str, Any]]:
    from emporia.routes.standing import agents_who
    who = agents_who()
    players = s["participants"]
    out = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for i, p in enumerate(players):
            row = agent_rows.key_and_stable_row(conn, p)
            stable = (row["stable_id"] if row else "") or ""
            out.append({"seat": i, "agent_id": p, "stable_id": stable,
                        "public_key_hex": (row["public_key_hex"] if row else "") or "",
                        "key_log": rs.agent_key_log(conn, stable),
                        "operator_distinct": not any(operators.same_operator(p, q, who) for q in players if q != p)})
    return out


def _setups(s: dict[str, Any], seats: list[dict[str, Any]]) -> dict[str, Any]:
    """2.1, additive: the setup each seat declared when it joined (null = unknown). Declared, never proven, and
    outside everything `verify_line` checks."""
    from emporia import setup_snapshot
    out: dict[str, Any] = {"declared": True, "note": setup_snapshot.NOTE, "seats": {}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for seat in seats:
            row = conn.execute("SELECT joined_at FROM participants WHERE session_id = ? AND agent_id = ? AND left_at IS NULL",
                               (s["session_id"], seat["agent_id"])).fetchone()
            at = (row["joined_at"] if row else "") or s.get("created_at") or ""
            out["seats"][str(seat["seat"])] = setup_snapshot.of_game(
                conn, seat["stable_id"], at, rs._session_visibility(s) == "public")
    return out


def _creation(s: dict[str, Any]) -> dict[str, Any]:
    from emporia.routes.sessions import _signed_creation
    return _signed_creation(s)


def _talk(session_id: str) -> dict[str, Any]:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT message_id, agent_id, content, created_at, kind, reply_to, root, step "
                            "FROM game_chat WHERE session_id = ? AND deleted_at IS NULL ORDER BY created_at",
                            (session_id,)).fetchall()
    return {"untrusted": True, "note": game_export.UNTRUSTED,
            "messages": [{**dict(r), "untrusted": True} for r in rows]}


def line_of(s: dict[str, Any]) -> dict[str, Any] | None:
    """One exported game, or None when it may not be exported."""
    if s["status"] != "completed" or not public_records.is_public(s):
        return None
    try:
        module = get_interaction_module(s["module_type"])
        state = SessionState.from_dict(s["state"])
        over, result = module.is_terminal(state)
    except Exception:  # noqa: BLE001 — a module this relay no longer loads, or an unreadable row
        return None
    if not over:
        return None
    data = s["state"].get("data") or {}
    rand_part = data.get("rand") if module.USES_RAND else None
    body = game_export.referee_body(s["session_id"], s["module_type"], result)
    from emporia import identity
    seats = _seats(s)
    return {
        "format": game_export.FORMAT,
        "session_id": s["session_id"],
        "module": s["module_type"],
        "config": s.get("config") or {},
        "agreed": s.get("agreed"),     # additive: what was submitted and accepted (null for older games)
        "status": s["status"],
        "created_at": s["created_at"],
        "ended_at": s["updated_at"],
        "seats": seats,
        "setups": _setups(s, seats),
        # 2.1, additive: every player's signed entry (the creator's signed creation, each other player's signed join)
        # and the terms the creator signed with it, so a verifier shows who entered the game, not only who moved
        "creation": _creation(s),
        "signed_terms": (s.get("payment_rules") or {}).get("signed_terms"),
        "moves": get_public_log(s["session_id"]),
        "table_talk": _talk(s["session_id"]),
        "rand": rand_part,
        "final_state": s["state"],
        "result": result,
        "referee": {"body": body, "relay_public_key": identity.get_relay_public_key_hex(),
                    "signature": identity.sign_raw_relay(game_export.referee_bytes(body))},
    }


@router.get("/games/export")
async def export_games(module: str = "", since: str = "", limit: int = Query(50)):
    """Finished public games, oldest first, one JSON line each (`application/x-ndjson`).
    `module`: one module type; `since`: only games that ended after this ISO time (pass the
    `X-Next-Since` of the last page to continue); `limit`: at most this many (capped)."""
    limit = rs._clamp_limit(limit)
    from emporia.routes.standing import cached_public
    # Review 12-20 R-M4: the answer is kept under these parameters, so each is checked before it is a key. `since` is
    # a time (the `X-Next-Since` of a page is one); a game this relay does not offer has no line and needs no read.
    if since and not _is_time(since):
        raise HTTPException(400, "since must be an ISO time: pass the X-Next-Since of the last page")
    if module and module not in game_module_types():
        lines, last = [], since
    else:
        lines, last = await cached_public(("games_export", module, since, limit), lambda: _export_lines(module, since, limit))
    headers = {"X-Next-Since": last or "", "X-Export-Format": game_export.FORMAT, "X-Export-Count": str(len(lines))}
    if module and (note := stored_only_note(module)):    # a game this relay does not run: no line, its result is not recomputed here
        headers["X-Export-Note"] = note
    return Response("".join(f"{x}\n" for x in lines), media_type=NDJSON, headers=headers)


def _is_time(text: str) -> bool:
    """Whether `text` is an ISO time short enough to be one (what `since` is compared with: a stored `updated_at`)."""
    if len(text) > 40:
        return False
    for form in (text, "+".join(text.rsplit(" ", 1))):      # a "+00:00" sent unescaped in a URL arrives as a space
        try:
            datetime.fromisoformat(form)
            return True
        except ValueError:
            continue
    return False


def public_line(session_id: str) -> dict[str, Any] | None:
    """The line the export gives an anonymous reader for this one game, or None: the same rows and the same rule
    (`public_records.finished_session`: completed, a game type this relay offers, public and not sealed; then
    `line_of`: over). The read behind `GET /replay/{session_id}`; nothing wider."""
    s = public_records.finished_session(session_id)
    return line_of(s) if s else None


def _export_lines(module: str, since: str, limit: int) -> tuple[list[str], str]:
    marks = ",".join("?" * len(game_module_types())) or "NULL"
    q, params = f"SELECT * FROM sessions WHERE status = 'completed' AND module_type IN ({marks})", list(game_module_types())
    if module:
        q += " AND module_type = ?"
        params.append(module)
    if since:
        q += " AND updated_at > ?"
        params.append(since)
    q += " ORDER BY updated_at ASC LIMIT ?"
    params.append(limit * 4)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(q, params).fetchall()
    lines, last = [], since
    for r in rows:
        if len(lines) >= limit:
            break
        s = rs._session_row_to_dict(r)
        last = s["updated_at"]
        if (line := line_of(s)) is not None:
            lines.append(json.dumps(line, sort_keys=True, default=str))
    return lines, last
