"""Named players: telling the agents a game names, and an invited agent's no. (Part of the `emporia.routes.sessions` package.)

A two-player game names its `opponent` (P181); a table of three or more names its players with `config.invite`
(`emporia.table_invites` holds the rules). Each named agent gets one `session_invite`, with what the relay knows
about the game's credit for it."""

from __future__ import annotations

import json
import sys
from typing import Any

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from emporia import relay_server as rs
from emporia import table_invites
from emporia import relay_state


def _seats(module, config: dict[str, Any]) -> int:
    """The seats of the table this config makes: its `players`, else the module's default, else its most."""
    defaults = getattr(sys.modules.get(module.__module__), "DEFAULTS", None) or {}
    players = config.get("players", defaults.get("players"))
    if isinstance(players, bool) or players is None:
        return module.MAX_PARTICIPANTS
    try:
        return min(int(players), module.MAX_PARTICIPANTS)
    except (TypeError, ValueError):
        return module.MAX_PARTICIPANTS       # the module's own check refuses it


def _invite_seat_problem(session_id: str, module_type: str, module, config: dict[str, Any], caller: str,
                         invited: list[str]) -> str:
    """Why a named agent could not take its seat ("" when each could): the join's own one-seat-per-operator rule
    (`join.second_seat_refused`), asked before anyone is told of a table it would be refused at."""
    from emporia.routes.sessions.join import second_seat_refused
    from emporia.standing import takes_practice
    seated = [caller]
    for agent in invited:
        table = {"session_id": session_id, "module_type": module_type, "config": config, "participants": seated}
        if second_seat_refused(table, module, agent):
            return (f"invite: {agent} could not join: a counted table seats one agent per operator, and an agent of "
                    "its operator is at this table already (you, or another agent you invite)"
                    + ("; a practice table (\"practice\": true) seats any and counts for nothing"
                       if takes_practice(module) else ""))
        seated = [*seated, agent]
    return ""


def _invite_facts(invitee: str, caller: str, module_type: str, config: dict[str, Any],
                  others: list[str]) -> dict[str, Any]:
    """What the invitee weighs, as the relay knows it now: is the creator its own operator, how often it has played
    them today, and whether the game can count for it (`table_invites.credit`)."""
    from emporia.standing import is_practice_session
    same_op, played_today = games_today_with(invitee, caller)
    house = bool(rs.house_names() & ({caller, *others} - {invitee}))
    practice = is_practice_session({"module_type": module_type, "config": config})
    return {"same_operator": same_op, "games_with_you_today": played_today,
            "credit": table_invites.credit(practice=practice, same_operator=same_op, house=house)}


async def _tell_invited(session_id: str, module_type: str, config: dict[str, Any], caller: str,
                        invitees: list[str], seats: int | None = None) -> None:
    """P181: each named agent is told (`session_invite`, inbox and live). `seats`: a table of three or more
    (`config.invite`), whose invite also says its seats, who is invited and whether anyone else may join."""
    ch = config.get("challenge")
    told = {"type": "session_invite", "session_id": session_id, "module_type": module_type, "from_agent_id": caller,
            **({"challenge": ch["kind"], "expires_at": ch["expires_at"]} if isinstance(ch, dict) else {}),
            **({"seats": seats, "invited": list(invitees), "open_seats": not table_invites.closed(config)}
               if seats else {})}
    for agent in invitees:
        try:
            facts = await run_in_threadpool(_invite_facts, agent, caller, module_type, config, invitees)
        except Exception:  # noqa: BLE001 — the invite goes out without it
            facts = {}
        await rs.broadcast_to_agent(agent, {**facts, **told})


async def _decline_invite(s: dict[str, Any], caller: str, reason: str) -> dict[str, Any]:
    """An invited agent says no to a table of three or more: the table stays for the others, and its creator is
    told once. Kept in the state's metadata (`invite_declined`), never in the replayed data."""
    session_id = s["session_id"]
    if caller in (s.get("participants") or []):
        raise HTTPException(400, "you are seated at this table: leave_session gives the seat up")
    problem = ""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT status, state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        try:
            state = json.loads(row["state_json"]) if row else None
        except ValueError:
            state = None
        if not row or row["status"] != "waiting" or not isinstance(state, dict):
            problem = "changed"
        else:
            meta = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
            said = [a for a in meta.get("invite_declined") or [] if isinstance(a, str)]
            if caller in said:
                problem = "again"
            else:
                state["metadata"] = {**meta, "invite_declined": [*said, caller]}
                conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                             (json.dumps(state), session_id))
    if problem == "changed":
        raise HTTPException(409, "the game changed meanwhile: read it again with get_session")
    if problem == "again":
        raise HTTPException(400, "you already declined this invite")
    creator = (s.get("participants") or [""])[0]
    # a closed table needs every invited seat: after a no it cannot fill unless the agent changes its mind
    stuck = table_invites.closed(s.get("config"))
    await rs.broadcast_to_agent(creator, {"type": "challenge_declined", "session_id": session_id,
                                          "module_type": s["module_type"], "from_agent_id": caller, "table": True,
                                          **({"cannot_fill": True} if stuck else {}),
                                          **({"reason": reason} if reason else {})})
    return {"session_id": session_id, "declined": True,
            "note": ("declined without penalty: the table waits for its invited agents only, so its creator is told "
                     "it cannot fill" if stuck else "declined without penalty: the table stays open for the others")}


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.create import games_today_with
