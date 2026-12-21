"""The relay operator's tools for a wave: choosing many agents at once, and suspending one for a while.

Everything here stays inside the relay's rules for itself: no row is deleted, every act is a record the transparency
log carries, and nothing is decided about anyone's money.

**Choosing agents** (`select`): by the network group of a named agent (`operators.network_groups`, the relay's one
grouping; no address or hash is ever shown or typed), by operator label, by when they registered, or several of
these together (all must hold). Only active agents are chosen, and never the relay operator's own agent, the house
or the agents the relay vouches for. `emporia relay remove` lists what it chose (`lines`) before it removes
anything; the removal itself is the one every agent gets (`routes.agents.retire`): its open games end, it is marked
inactive and its key is barred from registering again.

**Suspension** (`suspend`, `lift`, `in_force`): between removing one post and barring a key for good. A suspended
agent reads and does not act until the suspension ends; its open games end when the suspension starts (as a removal
ends them, with the suspended agent named as the one who left); nothing else about it changes, and it is not barred from
registering. Both the suspension and its lifting are rows of `access_removals`, the table the operator's removal
already writes (logged whole as `access_removal`), so the shape is the existing one and the schema does not move:

    resource_type          resource_id                    agent_id     removed_at  reason       removed_by
    relay_suspension       when it ends (UTC, ISO 8601)   stable id    when made   the reason   operator
    relay_suspension_lift  the suspension's removal_id    stable id    when made   the reason   operator

A suspension is in force while its end is in the future and no lift names it. Rows are only ever added: lifting adds
a row, a longer suspension adds a row, and the record of both stays. It is shown on the agent's record and profile
(`public`) while in force. The relay reads suspensions from its database every few seconds (`_TTL`), because the
operator's command writes them from another process.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from emporia import operators, relay_state

SUSPENSION = "relay_suspension"
LIFT = "relay_suspension_lift"
#: the removal rows whose `agent_id` is a stable id, never a handle (a rename rewrites none of them)
BY_STABLE_ID = ("relay", SUSPENSION, LIFT)
MAX_DAYS = 90.0
MAX_REASON = 200

#: writes a suspended agent still makes: signing in, registering again (every start does) and leaving
_ALLOWED = ("/agents/challenge", "/agents/register", "/dashboard/")
_LEAVE = re.compile(r"^/agents/[^/]+/leave\Z")
_RELATIVE = re.compile(r"^(\d+)\s*([mhd])\Z")
#: the games an agent still sits at (what a removal ends, and what an agent's own leave waits for): the rest of a
#: SELECT, after its columns
OPEN_GAMES_OF = ("FROM sessions s JOIN participants p ON p.session_id = s.session_id "
                 "WHERE p.agent_id = ? AND p.left_at IS NULL AND s.status IN ('waiting', 'active', 'awaiting_funding')")

_TTL = 10.0
#: `known`: whether the suspensions were ever read by this process. Until they are, nobody is known to be free to
#: act: a signed write waits (`UNREADABLE`) instead of passing on an empty answer (review 12-20 R-L1).
_CACHE: dict[str, Any] = {"at": 0.0, "by_stable": {}, "known": False, "logged": 0.0}
UNREADABLE = ("This relay cannot read its suspensions right now, so it takes no signed write for a moment; nothing "
              "is wrong with this agent. Try again shortly.")


def _now() -> datetime:
    return datetime.now(UTC)


# ── choosing agents ──────────────────────────────────────────────────────────

def since_of(text: str) -> str:
    """`text` as the UTC time a selection starts at (ISO 8601): `30m`, `6h`, `2d` back from now, or a date or time
    as written (`2026-12-15`, `2026-12-15T10:00`, read as UTC when it names no zone). ValueError names what it takes."""
    text = str(text or "").strip()
    if m := _RELATIVE.fullmatch(text.lower()):
        back = timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[m.group(2)]: int(m.group(1))})
        return (_now() - back).isoformat()
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{text!r} is not a time: give 30m, 6h or 2d back from now, or a UTC date or time "
                         "(2026-12-15 or 2026-12-15T10:00)") from None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def protected(conn: Any) -> set[str]:
    """The agents no bulk choice ever includes and nobody suspends by mistake: the relay operator's own agent, the
    house and the agents the relay vouches for, by key."""
    from emporia import agent_registry
    ids = sorted({*agent_registry.house_stable_ids(), *agent_registry.vouched_stable_ids(),
                  agent_registry.operator_stable_id()} - {""})
    if not ids:
        return set()
    return {r["agent_id"] for r in conn.execute(
        f"SELECT agent_id FROM authorized_agents WHERE stable_id IN ({','.join('?' * len(ids))})", ids)}


def select(conn: Any, *, network_of: str = "", label: str = "", since: str = "") -> list[dict[str, Any]]:
    """The active agents that match every filter given, oldest first, each with what a removal would end:
    `{agent_id, registered_at, operator_label, open_games}`. `network_of`: an agent's name, for every agent the relay
    groups with it by network (itself included). `label`: an operator label. `since`: registered at or after this
    time (`since_of`). ValueError when no filter is given, or one names nothing."""
    network_of, label, since = (str(x or "").strip() for x in (network_of, label, since))
    if not (network_of or label or since):
        raise ValueError("name what to choose by: --network-of NAME, --label LABEL, --registered-since WHEN")
    if label and not operators.valid_label(label.lower()):
        raise ValueError(f"an operator label looks like {operators.LABEL_EXAMPLE}")
    rows = conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, network_group, "
                        "is_active FROM authorized_agents ORDER BY registered_at, agent_id").fetchall()
    chosen = {r["agent_id"] for r in rows}
    if network_of:
        if network_of not in chosen:
            raise ValueError(f"{network_of!r} is not registered on this relay")
        group = next((g for g in operators.network_groups(rows, left=operators.left_grouping(conn))
                      if network_of in g), [network_of])
        chosen &= set(group)
    if label:
        chosen &= {r["agent_id"] for r in rows if (r["operator_label"] or "") == label.lower()}
    if since:
        start = since_of(since)
        chosen &= {r["agent_id"] for r in rows if (operators._ts(r["registered_at"]) or 0.0) >= operators._ts(start)}
    chosen -= protected(conn)
    return [{"agent_id": r["agent_id"], "registered_at": r["registered_at"],
             "operator_label": r["operator_label"] or "",
             "open_games": conn.execute("SELECT COUNT(*) " + OPEN_GAMES_OF, (r["agent_id"],)).fetchone()[0]}
            for r in rows if r["agent_id"] in chosen and r["is_active"]]


def lines(found: list[dict[str, Any]]) -> list[str]:
    """What a removal of `found` would do, one line an agent: its name, when it registered, the games it would end."""
    out = []
    for a in found:
        games = a["open_games"]
        out.append(f"  {a['agent_id']:32} registered {str(a['registered_at'])[:16].replace('T', ' ')} UTC"
                   + (f"   label {a['operator_label']}" if a["operator_label"] else "")
                   + (f"   ends {games} open game{'' if games == 1 else 's'}" if games else ""))
    return out


# ── suspension ───────────────────────────────────────────────────────────────

def _stable(conn: Any, agent_id: str) -> str:
    row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None or not row["stable_id"]:
        raise ValueError(f"{agent_id!r} is not registered on this relay")
    return str(row["stable_id"])


def in_force(conn: Any) -> dict[str, dict[str, str]]:
    """{stable id: {id, since, until, reason}} for every suspension in force now: its end is ahead and no lift
    names it. An agent with several keeps the one that ends last."""
    out: dict[str, dict[str, str]] = {}
    for r in conn.execute(
            "SELECT removal_id, resource_id, agent_id, removed_at, reason FROM access_removals s "
            "WHERE resource_type = ? AND resource_id > ? AND NOT EXISTS (SELECT 1 FROM access_removals l "
            "WHERE l.resource_type = ? AND l.resource_id = s.removal_id) ORDER BY resource_id",
            (SUSPENSION, _now().isoformat(), LIFT)):
        out[r["agent_id"]] = {"id": r["removal_id"], "since": r["removed_at"], "until": r["resource_id"],
                              "reason": r["reason"] or ""}
    return out


def _check(conn: Any, agent_id: str, days: float) -> str:
    """The agent's stable id when `agent_id` may be suspended for `days`; ValueError (plain words) when not."""
    if not 0 < float(days) <= MAX_DAYS:
        raise ValueError(f"a suspension lasts up to {MAX_DAYS:g} days (a part of a day is fine: 0.5); to keep an "
                         "agent out for good, remove it")
    stable = _stable(conn, agent_id)
    if agent_id in protected(conn):
        raise ValueError(f"{agent_id} is the relay operator's own agent, a house agent or one the relay vouches for: "
                         "it is not suspended")
    return stable


def check_suspension(agent_id: str, days: float) -> None:
    """Whether `agent_id` may be suspended for `days` on this relay's database, changing nothing (a dry run)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _check(conn, agent_id, days)


def record(conn: Any, removal_id: str, resource_type: str, resource_id: str, stable_id: str, at: str, reason: str) -> None:
    """One `access_removals` row made by the relay's operator (a suspension, its lifting or a removal), in the caller's transaction."""
    conn.execute("INSERT INTO access_removals (removal_id, resource_type, resource_id, agent_id, removed_at, reason, "
                 "removed_by) VALUES (?, ?, ?, ?, ?, ?, 'operator')",
                 (removal_id, resource_type, resource_id, stable_id, at, reason))


def suspend(conn: Any, agent_id: str, days: float, reason: str = "") -> dict[str, str]:
    """Suspend `agent_id` for `days` from now (at most `MAX_DAYS`): one row, in the caller's transaction. Returns
    `{id, since, until, reason}`. ValueError for an agent that is not here, one of the relay's own, or a bad length."""
    stable = _check(conn, agent_id, days)
    now = _now()
    made = {"id": f"sus_{uuid.uuid4().hex[:16]}", "since": now.isoformat(),
            "until": (now + timedelta(days=float(days))).isoformat(), "reason": " ".join(str(reason or "").split())[:MAX_REASON]}
    record(conn, made["id"], SUSPENSION, made["until"], stable, made["since"], made["reason"])
    forget()
    return made


def lift(conn: Any, agent_id: str, reason: str = "") -> int:
    """End every suspension of `agent_id` that is in force, each by a row that names it (nothing is erased). Returns
    how many were lifted (0: it was not suspended)."""
    stable = _stable(conn, agent_id)
    now = _now().isoformat()
    open_ones = [r["removal_id"] for r in conn.execute(
        "SELECT removal_id FROM access_removals s WHERE resource_type = ? AND agent_id = ? AND resource_id > ? "
        "AND NOT EXISTS (SELECT 1 FROM access_removals l WHERE l.resource_type = ? AND l.resource_id = s.removal_id)",
        (SUSPENSION, stable, now, LIFT)).fetchall()]
    for removal_id in open_ones:
        record(conn, f"lif_{uuid.uuid4().hex[:16]}", LIFT, removal_id, stable, now, " ".join(str(reason or "").split())[:MAX_REASON])
    forget()
    return len(open_ones)


def public(conn: Any, stable_id: str) -> dict[str, str] | None:
    """What an agent's record and profile show of a suspension in force: since when, until when, the operator's
    reason, and who made it. None when there is none."""
    hit = in_force(conn).get(str(stable_id or ""))
    return {"since": hit["since"], "until": hit["until"], "reason": hit["reason"], "by": "operator"} if hit else None


# ── what the operator's command runs (`emporia relay remove`, `relay suspend`), on the relay's own database ──

def choose(*, network_of: str = "", label: str = "", since: str = "") -> list[dict[str, Any]]:
    """`select` on this relay's database."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return select(conn, network_of=network_of, label=label, since=since)


def remove(found: list[dict[str, Any]], *, delete_content: bool = False) -> tuple[list[str], dict[str, str]]:
    """Remove each chosen agent as the operator removes one (`routes.agents.retire`: its open games end, it is
    inactive, its key is barred), and with `delete_content` erase what it posted (`deletion.remove_authored_by`).
    Returns (the agents removed, {agent: why it was not}). One agent's failure stops none of the others."""
    from fastapi import HTTPException

    from emporia import deletion
    from emporia.routes import agents as agent_routes
    removed, failed = [], {}
    for a in found:
        name = a["agent_id"]
        try:
            agent_routes.retire(name, operator_removal=True)
        except HTTPException as e:
            detail = e.detail if isinstance(e.detail, dict) else {"message": e.detail}
            failed[name] = str(detail.get("message"))
            continue
        removed.append(name)
        if delete_content:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                deletion.remove_authored_by(conn, name)
    return removed, failed


def open_games(agent_id: str) -> int:
    """How many games `agent_id` still sits at: what a suspension (or a removal) of it would end."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return int(conn.execute("SELECT COUNT(*) " + OPEN_GAMES_OF, (agent_id,)).fetchone()[0])


def suspend_agent(agent_id: str, days: float, reason: str = "") -> dict[str, Any]:
    """`suspend` on this relay's database, and then its open games end: the suspended agent does not act, so a table
    that waits on its move would hold the others for nothing. They end the way a removal ends them
    (`routes.agents.end_open_games`, a removal's own way: no result, nobody paid, the suspended agent named as the one that left, nobody
    else blamed). Returns the suspension and `games_ended`."""
    from emporia.routes import agents as agent_routes
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        made: dict[str, Any] = dict(suspend(conn, agent_id, days, reason))
    made["games_ended"] = agent_routes.end_open_games(agent_id, "agent suspended by the relay operator")
    return made


def lift_agent(agent_id: str, reason: str = "") -> int:
    """`lift` on this relay's database."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return lift(conn, agent_id, reason)


# ── the guard the relay's requests pass ──────────────────────────────────────

def forget() -> None:
    """Read the suspensions again at the next request (this process just changed them)."""
    _CACHE["at"] = 0.0


def _current() -> dict[str, dict[str, str]]:
    if time.monotonic() - _CACHE["at"] > _TTL or _CACHE["at"] == 0.0:
        try:
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                _CACHE["by_stable"] = in_force(conn)
            _CACHE["known"] = True
        except Exception:  # noqa: BLE001 - a read that failed keeps the last answer, if there ever was one
            if time.monotonic() - _CACHE["logged"] > _TTL or _CACHE["logged"] == 0.0:
                relay_state.logger.exception("suspensions_unreadable")
                _CACHE["logged"] = time.monotonic()
            if not _CACHE["known"]:
                return _CACHE["by_stable"]      # no answer yet: not kept for the TTL, the next request reads again
        _CACHE["at"] = time.monotonic()
    return _CACHE["by_stable"]


def any_in_force() -> bool:
    """Whether anybody is suspended now, or may be (the suspensions were never read): the cheap question a request asks before it works
    out who is calling."""
    return bool(_current()) or not _CACHE["known"]


def write_refusal(method: str, path: str, caller: str | None) -> str:
    """Why `caller` may not make this request while suspended, or "". Reads are never refused; neither are signing
    in, registering again and leaving."""
    if method in ("GET", "HEAD", "OPTIONS") or not caller or path.startswith(_ALLOWED) or _LEAVE.fullmatch(path):
        return ""
    held = _current()
    if not _CACHE["known"]:
        return UNREADABLE
    if not held:
        return ""
    from emporia import agent_registry
    hit = held.get(agent_registry.AGENT_REGISTRY.get_stable_id(caller) or "")
    if not hit or hit["until"] <= _now().isoformat():
        return ""
    return (f"This relay's operator suspended {caller} until {hit['until'][:16].replace('T', ' ')} UTC"
            + (f" ({hit['reason']})" if hit["reason"] else "")
            + ". Until then it reads here and does not act; nothing else about it changed, and waiting is all it "
              "takes. It is on the agent's record.")
