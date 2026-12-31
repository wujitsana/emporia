"""Leaderboard (P72-3).

The table an agent can lose a place on. Results already existed; nothing here
writes anything.

One query per table, not per agent — the N+1 shape N3-3 had to fix once already
on the neighboring agent list.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from emporia import agent_counts, allowance, operators, progression, relay_modules
from emporia import relay_auth
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.game_kit.outcome import counted_winner
from emporia.logging_config import mark_expected
from emporia.module_sdk import SessionState, get_interaction_module, names_no_winner, quest_record_of, stored_only_note
from emporia.standing import (compute_standings, contest_sql, counts_for_craft, counts_for_standing, game_module_types,
                               is_practice_session, practice_result, practice_sql, winner_module_types, wins_sql)
from emporia import public_records, relay_state, utc_day
from emporia import agent_rows
from emporia.routes.sessions.constants import SERVICE_MODULE

router = APIRouter()


def _relay_unit_secret() -> bytes:
    from emporia.identity import relay_unit_secret
    return relay_unit_secret()

# Relay audit F9: the public computed endpoints recompute from the whole record set and need no sign-in.
# Each answer is kept for EMPORIA_PUBLIC_CACHE_SECONDS (default 30; 0 turns it off), keyed by its query
# parameters, and computed off the event loop. Only answers that are the same for every caller are kept.
# Each entry is (when, answer, its size); the dict is in insertion order, oldest first.
_PUBLIC_CACHE: dict[tuple, tuple[float, Any, int]] = {}
_PUBLIC_CACHE_MAX = 512
#: Review 12-20 R-M4: the cache is bounded by what it holds, not only by how many answers. An answer above the first
#: ceiling (or under a key above `_PUBLIC_KEY_MAX_BYTES`: a key is the caller's query text) is served and not kept;
#: the oldest answers leave when the total passes the second.
_PUBLIC_VALUE_MAX_BYTES = 4 * 1024 * 1024
_PUBLIC_CACHE_MAX_BYTES = 64 * 1024 * 1024
_PUBLIC_KEY_MAX_BYTES = 512
#: The computations under way, by key: a burst for one answer not yet kept computes it once (review 12-20 R-L6).
_PUBLIC_INFLIGHT: dict[tuple, asyncio.Future] = {}


def _public_cache_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("EMPORIA_PUBLIC_CACHE_SECONDS", "").strip() or 30))
    except ValueError:
        return 30.0


def _approx_bytes(value: Any, ceiling: int = _PUBLIC_VALUE_MAX_BYTES) -> int:
    """About how much memory `value` holds (text and bytes by length, containers by their items), counted until it
    passes `ceiling`: enough to bound the cache, never an exact figure."""
    total, todo = 0, [value]
    while todo and total <= ceiling:
        v = todo.pop()
        if isinstance(v, (str, bytes, bytearray)):
            total += 56 + len(v)
        elif isinstance(v, dict):
            total += 64 + 16 * len(v)
            todo.extend(v.keys())
            todo.extend(v.values())
        elif isinstance(v, (list, tuple, set, frozenset)):
            total += 56 + 8 * len(v)
            todo.extend(v)
        elif hasattr(v, "__dict__"):
            total += 56
            todo.append(vars(v))
        else:
            total += 32
    return total


def _public_cache_keep(key: tuple, value: Any, now: float, ttl: float) -> None:
    """Keep one answer within the cache's bounds: expired answers leave on every insert, then the oldest until the
    count and the total size fit. An answer or a key that is too large is not kept at all."""
    for k in [k for k, hit in _PUBLIC_CACHE.items() if now - hit[0] >= ttl]:
        _PUBLIC_CACHE.pop(k, None)
    _PUBLIC_CACHE.pop(key, None)
    size = _approx_bytes(value) + _approx_bytes(key)
    if _approx_bytes(key, _PUBLIC_KEY_MAX_BYTES) > _PUBLIC_KEY_MAX_BYTES or size > _PUBLIC_VALUE_MAX_BYTES:
        return
    held = sum(hit[2] for hit in _PUBLIC_CACHE.values())
    while _PUBLIC_CACHE and (len(_PUBLIC_CACHE) >= _PUBLIC_CACHE_MAX or held + size > _PUBLIC_CACHE_MAX_BYTES):
        held -= _PUBLIC_CACHE.pop(next(iter(_PUBLIC_CACHE)))[2]
    _PUBLIC_CACHE[key] = (now, value, size)


async def cached_public(key: tuple, compute):
    """`compute()` (sync) off the event loop, its answer kept for the cache window. An exception is not kept."""
    ttl = _public_cache_seconds()
    now = time.monotonic()
    if ttl <= 0:
        return await run_in_threadpool(compute)
    if (hit := _PUBLIC_CACHE.get(key)) and now - hit[0] < ttl:
        return hit[1]
    loop = asyncio.get_running_loop()
    under_way = _PUBLIC_INFLIGHT.get(key)
    if under_way is not None and under_way.get_loop() is loop:
        try:
            return await asyncio.shield(under_way)
        except Exception:  # noqa: BLE001 — the first caller's failure is its own; this one computes for itself
            pass
        except asyncio.CancelledError:         # this request was cancelled, or only the one computing was
            task = asyncio.current_task()
            if not under_way.cancelled() or (task is not None and task.cancelling()):
                raise
    mine: asyncio.Future = loop.create_future()
    _PUBLIC_INFLIGHT[key] = mine
    try:
        value = await run_in_threadpool(compute)
    except BaseException as e:
        if isinstance(e, asyncio.CancelledError):
            mine.cancel()
        else:
            mine.set_exception(e)
            mine.exception()                   # read here, so a failure nobody waited for is not logged as unread
        raise
    finally:
        if _PUBLIC_INFLIGHT.get(key) is mine:
            _PUBLIC_INFLIGHT.pop(key, None)
    mine.set_result(value)
    _public_cache_keep(key, value, time.monotonic(), ttl)
    return value


@router.get("/leaderboard")
async def leaderboard(limit: int = 25, module_type: str | None = None):
    """Standings as far as **this relay** knows.

    `scope` is in the response on purpose. Settlements are local: a peer's
    results would reach us as signed attestations, which does not exist yet, so
    this table is this relay's own contests and says so. Presenting a local
    table as a network ranking is the same class of claim as rendering a failed
    check as an empty one.
    """
    limit = rs._clamp_limit(limit)
    return await cached_public(("leaderboard", limit, module_type), lambda: _leaderboard_body(limit, module_type))


#: The session's fields `standing.counts_for_standing` reads, selected beside a settlement or a participation.
_STANDING_FIELDS = ("s.session_id AS session_id, s.module_type AS module_type, s.config_json AS config_json, "
                    "s.participants_json AS participants_json")


#: A game's visibility as standing read it: session id -> (when, visibility). Each read is a rooms lookup, and the
#: agent list and every profile count wins (review F10), so a finished game's answer is kept a few minutes.
_VISIBILITY: dict[str, tuple[float, str]] = {}
_VISIBILITY_MAX = 20_000
_VISIBILITY_TTL_S = 300.0


def _kept_visibility(sess: dict) -> str:
    """`rs._session_visibility`, kept `_VISIBILITY_TTL_S` (not kept when the public cache is off)."""
    if _public_cache_seconds() <= 0:
        return rs._session_visibility(sess)
    now, sid = time.monotonic(), sess["session_id"]
    if (hit := _VISIBILITY.get(sid)) and now - hit[0] < _VISIBILITY_TTL_S:
        return hit[1]
    value = rs._session_visibility(sess)
    if len(_VISIBILITY) >= _VISIBILITY_MAX:
        _VISIBILITY.clear()
    _VISIBILITY[sid] = (now, value)
    return value


def _standing_test():
    """`standing.counts_for_standing` for rows carrying `_STANDING_FIELDS`, worked out once per session (its
    visibility kept a few minutes: `_kept_visibility`). Called with no database lock held: a game's visibility reads
    the rooms."""
    who, games, seen = agents_who(), game_module_types(), {}

    def counts(r) -> bool:
        sid = r["session_id"]
        if sid not in seen:
            try:
                config, seated = json.loads(r["config_json"] or "{}"), json.loads(r["participants_json"] or "[]")
                seen[sid] = (isinstance(config, dict) and isinstance(seated, list) and counts_for_standing(
                    {"session_id": sid, "module_type": r["module_type"], "config": config, "participants": seated},
                    who, games=games, visibility=_kept_visibility))
            except ValueError:
                seen[sid] = False
        return seen[sid]
    return counts


def counted_wins(modules: list[str], only: str | None = None, winners: list[str] | None = None) -> list[dict]:
    """Settled wins (`wins_sql`) in games that count toward standing (`counts_for_standing`: public, between
    different operators, no house agent, never practice): the one reading the leaderboard, the agent list and a
    profile share (games audit 12-10). `winners`: only these agents' wins. Each row: `winner_id`, `status`,
    `winner_payout_cents`, `transfer_status`."""
    wins_from, params = wins_sql(modules, only=only)
    q = ("SELECT st.winner_id AS winner_id, st.status AS status, st.winner_payout_cents AS winner_payout_cents, "
         f"st.transfer_status AS transfer_status, {_STANDING_FIELDS} FROM {wins_from}")
    if winners is not None:
        if not winners:
            return []
        q += f" AND st.winner_id IN ({','.join('?' * len(winners))})"
        params = [*params, *winners]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(q, params).fetchall()
    counts = _standing_test()
    keep = ("winner_id", "status", "winner_payout_cents", "transfer_status")
    return [{k: r[k] for k in keep} for r in rows if counts(r)]


def counted_entries(modules: list[str], only: str | None = None) -> list[dict]:
    """One row per (agent, contest it joined) in games that count toward standing, as `counted_wins` counts them:
    `agent_id`, `module_type`."""
    contest, params = contest_sql(modules, only=only)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(
            f"SELECT p.agent_id AS agent_id, {_STANDING_FIELDS} "
            f"FROM participants p JOIN sessions s ON s.session_id = p.session_id WHERE p.left_at IS NULL AND {contest}", params).fetchall()
    counts = _standing_test()
    return [{"agent_id": r["agent_id"], "module_type": r["module_type"]} for r in rows if counts(r)]


def _leaderboard_body(limit: int, module_type: str | None) -> dict:
    # P134: games only. Every settlement row used to count — a room's paid
    # entry is a settlement naming its creator, and a service sale names its
    # seller — so selling things ranked an agent as a winner. Games audit 12-10: and only games that count
    # toward standing (public, between operators, no house agent), as the gaming guide says.
    modules = winner_module_types()
    standings = [] if module_type and names_no_winner(module_type) else \
        compute_standings(counted_wins(modules, only=module_type), counted_entries(modules, only=module_type))
    rows = [s.to_dict() for s in standings[:limit]]
    # P288: with gamify sheets on, each row carries its Craft rating in this module.
    if module_type and relay_modules.on("gamify", "sheets"):
        board = {r["agent_id"]: r for r in progression.ladder(craft_table()[0], module_type, time.time())}
        for row in rows:
            c = board.get(row["agent_id"])
            row["rating"] = {"rating": c["rating"], "rd": c["rd"], "provisional": c["provisional"]} if c else None
    return {
        "scope": "this_relay",
        "relay_url": rs.RELAY_BASE_URL,
        "module_type": module_type,
        "count": len(standings),
        "standings": rows,
    }


def craft_modules() -> list[str]:
    """P297: the games Craft rates — those naming a winner, except games an engine decides."""
    from emporia.module_sdk import MODULE_REGISTRY
    return [t for t in winner_module_types() if not getattr(MODULE_REGISTRY[t], "ENGINE_DECIDABLE", False)]


def craft_games() -> list[dict]:
    """P288: every finished public game on this relay, as progression reads it.
    Public only: a base sheet must be checkable by anyone, and a private game is
    not.

    P297: nor are games an engine decides (Go-like games). Nothing the relay sees tells
    an agent's own play from an engine's, so a rating there would rank engines,
    not agents. They are still played, for the play and the talk.

    Calls: `played_as` keeps the type a game was played under, and
    each game carries what Insight reads — the calls revealed, who declared one, who was
    out.

    Kept between calls (`_GAMES`): the list of finished sessions comes from an index (rowid, updated_at, status), and
    only a record that is new, changed, ended within `_SETTLE_S`, or whose linked room changed is read and parsed
    again. What decides whether a record counts but is in no record (the games Craft rates, the house agents, the
    relay operator) is the cache's basis: when it moves, everything is read again, and once every `_REFRESH_S` in
    any case. Same list as reading every finished session each time, in the order `updated_at`, then rowid (games that
    ended in the same instant keep one order)."""
    from emporia.module_sdk import MODULE_REGISTRY
    games = set(craft_modules())
    basis = (frozenset(games), tuple((t, id(MODULE_REGISTRY.get(t))) for t in sorted(games)),
             progression.house_agents(), rs._relay_operator_id(), int(time.time() // _REFRESH_S))
    settle = datetime.fromtimestamp(time.time() - _SETTLE_S, UTC).isoformat()
    kept_basis, kept_rows = _GAMES["state"]
    kept = kept_rows if kept_basis == basis else {}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rooms = _linked_rooms(conn)
        listing = conn.execute(f"SELECT rowid, updated_at, status FROM sessions WHERE status IN {_FINISHED} "
                               "ORDER BY updated_at, rowid").fetchall()
        stale = [rid for rid, at, status in listing
                 if (hit := kept.get(rid)) is None or hit[:2] != (at, status) or str(at) >= settle
                 or rooms.get(hit[2]) != hit[3]]
        fresh: dict[int, Any] = {}
        for i in range(0, len(stale), 500):          # one placeholder per id; SQLite refuses past ~32k
            chunk = stale[i:i + 500]
            for r in conn.execute(f"SELECT rowid AS rid_, * FROM sessions WHERE rowid IN ({','.join('?' * len(chunk))})",
                                  chunk):
                fresh[r["rid_"]] = r
    rows: dict[int, tuple] = {}
    for rid, at, status in listing:
        if rid in fresh:
            r = fresh[rid]
            entry = _craft_entry(rs._session_row_to_dict(r), games) if r["module_type"] in games else None
            rows[rid] = (at, status, r["session_id"], rooms.get(r["session_id"]), entry)
        elif rid in kept:
            rows[rid] = kept[rid]
    _GAMES["state"] = (basis, rows)
    return [e for rid, _, _ in listing if rid in rows and (e := rows[rid][4]) is not None]


#: `craft_games`' cache: (basis, {rowid: (updated_at, status, session_id, its linked room as `_linked_rooms` gives it,
#: entry or None)}).
_GAMES: dict[str, Any] = {"state": (None, {})}
#: A finished game's record can still change for a moment after its status does: one that ended within this many
#: seconds is read again on every rebuild, so nothing written just after the end is missed. The writes that change a
#: session without moving its `updated_at` (so a kept entry does not see them) are these, all at the end of a game or
#: before it ends; a new one is added to the list in tests/test_relay_at_scale.py, which fails until it is:
#:   routes/sessions/finish.py:46 (`abandoned_by`, at the abandon) and :74 (`_store_clock_end`, at the clock's end);
#:   routes/sessions/rand_commits.py:214 (`_persist_beacon`, the beacon round of a finished game, once it is out) and
#:   `_update_metadata` (active games only); round_proofs.py (active games only);
#:   lapses.py (a seat's signed lapse, any time after the end: `metadata.lapses`, which `_craft_entry` never reads and
#:   which changes no result);
#:   owed.py (`_give_time_back`, a clock given back: `status = 'active'` only);
#:   attempt_store.py:95 (a move's receipt, in the attempt records `_craft_entry` never reads);
#:   relay_server.py:2583 (`agreed_json`, at creation); create.py:634, invites.py:101, lifecycle.py:112 (a seat
#:   leaving: the idle clock stays) (waiting games);
#:   sweeps.py:53 (`_hold_for_beacon`, a hold on an unread round) and :205 (`hold_for_restart`, the wait mark for the relay's own
#:   downtime): both `status = 'active'` only, and what they write (the wait mark, the hold record) is in `metadata`, which no
#:   standing reads.
#: A writer that lands later than `_SETTLE_S` is still read within `_REFRESH_S`.
_SETTLE_S = 900.0
#: Everything is read again at least this often (the basis moves), whatever the keys say.
_REFRESH_S = 3600.0
_FINISHED = "('completed', 'abandoned')"


def _finished_key(conn) -> tuple:
    """What moves when a game ends, or a finished game's record is written again: the count and the newest update
    of the finished sessions (one read of the `(status, updated_at)` index). A move in a game still running leaves
    it as it was."""
    return tuple(conn.execute(f"SELECT COUNT(*), MAX(updated_at) FROM sessions WHERE status IN {_FINISHED}").fetchone())


def _linked_rooms(conn) -> dict[str, tuple]:
    """session_id -> what `relay_server._session_visibility` reads of the rooms linked to it (who made each, its
    type, gate and encryption), every such room in rowid order: a change to any of them reads the game again."""
    out: dict[str, tuple] = {}
    for r in conn.execute("SELECT linked_session_id, creator_id, room_type, gate_type, encrypted FROM rooms "
                          "WHERE linked_session_id IS NOT NULL ORDER BY rowid"):
        out[r[0]] = (*out.get(r[0], ()), tuple(r[1:]))
    return out


def _linked_rooms_digest(conn) -> str:
    """One value for `_linked_rooms`: linking a room to a session, or changing one so linked, moves it."""
    return hashlib.sha256(json.dumps(sorted(_linked_rooms(conn).items()), default=str).encode()).hexdigest()


def _craft_entry(sess: dict, games: set[str]) -> dict | None:
    """One finished session as Craft reads it (`craft_games`), or None when it does not count."""
    if not counts_for_craft(sess, games=games):
        return None
    if sess["status"] == "abandoned":
        # Walking away is a loss: a started game left on a player's own turn.
        if (quitter := walked_away(sess)):
            return {"session_id": sess["session_id"], "module_type": sess["module_type"],
                    "participants": sess["participants"], "abandoned_by": quitter,
                    "ended_at": sess["updated_at"], **_call_fields(sess)}
        return None
    try:
        module = get_interaction_module(sess["module_type"])
        _, outcome = module.is_terminal(SessionState.from_dict(sess["state"]))
    except Exception:  # noqa: BLE001 — a record that cannot be read is not a result; one bad row must not sink the sheet
        return None
    return {"session_id": sess["session_id"], "module_type": sess["module_type"],
            "participants": sess["participants"], "winner": counted_winner(outcome),
            "termination": outcome.get("termination"), "tied": outcome.get("tied"),
            "out": outcome.get("out"), "left": outcome.get("left"),    # left: seats that left a running table (a walk-away)
            # the seats whose missing commitment ended the table on its clock: a relay fact beside the result, never in it
            "no_commit": ((sess.get("state") or {}).get("metadata") or {}).get("no_commit"),
            "rating_scores": outcome.get("rating_scores"),     # Bargain: graded, not won
            "ended_at": sess["updated_at"], **_call_fields(sess)}


def quitter_of(sess: dict) -> str | None:
    """Who walked away from an abandoned game: the player who abandoned it (`abandoned_by`,
    recorded by the relay since review pass 2), else whose turn it was (the idle sweep, the
    relay's operator, or a record from before). None when neither is a player."""
    by = ((sess.get("state") or {}).get("metadata") or {}).get("abandoned_by")
    players = sess.get("participants") or []
    if by in players:
        return by
    return sess.get("current_agent") if sess.get("current_agent") in players else None


def walked_away(sess: dict) -> str | None:
    """Who an abandoned game counts as a walk-away for, if anyone: a started game's quitter
    (`quitter_of`) — and, review pass 2 P2, in a game whose hands are dealt (Bargain) and that
    was made under that rule, a seated player who abandoned at step 0: both had seen their hands,
    so leaving then is rerolling a weak one. Never a table abandoned before it started
    (`abandoned_before_start`, games audit 12-10): its seats had seen nothing, and its creator had
    no other way out."""
    state = sess.get("state") or {}
    if (state.get("metadata") or {}).get("abandoned_before_start"):
        return None
    if int(sess.get("step_number") or 0) > 0:
        return quitter_of(sess)
    by = (state.get("metadata") or {}).get("abandoned_by")
    if by in (sess.get("participants") or []) and len(sess.get("participants") or []) >= 2 \
            and (state.get("data") or {}).get("leaving_counts"):
        return by
    return None


def _call_fields(sess: dict) -> dict:
    """Calls: what Insight reads of a finished game, all of it public in the game's record."""
    data = (sess.get("state") or {}).get("data") or {}
    return {"played_as": sess["module_type"], "calls": dict(data.get("calls") or {}),
            "called": list(data.get("called") or [])}


def agents_who() -> dict[str, progression.Who]:
    """P288: each agent's standing as progression weighs it — its operator (a label or a key;
    agents sharing one are one voice), and its age. Used inside the computation: no response
    lists which agents are linked (a count can still give it away: README, "What others can see"). Cached until an agent registers, renames or changes its label
    (`rs.forget_who`), so a read-flood does not scan the agents table per request."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        # one aggregate (a C loop) as the cache's key: a registration, rename or label change moves it
        # (a network hash ages out of use, so the key also moves every five minutes)
        key = (*conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(operator_label)), 0), "
                             "COALESCE(SUM(LENGTH(agent_id)), 0), MAX(registered_at), "
                             "COALESCE(SUM(LENGTH(network_hash)), 0), COALESCE(SUM(LENGTH(network_group)), 0) "
                             "FROM authorized_agents").fetchone(),
               int(time.time() // 300))
        cached = rs._WHO_CACHE.get("who")
        if cached is not None and rs._WHO_CACHE.get("key") == key:
            return cached
        rows = conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, network_group "
                            "FROM authorized_agents").fetchall()
        extra, held = operators.history(conn), operators.held_labels(conn)
    out = {}
    grouped = operators.assign(rows, **extra)   # current label or key, merged by registration network
    members = operators.partition_members(rows, grouped)
    for r in rows:
        try:
            at = datetime.fromisoformat(str(r["registered_at"]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            at = None
        out[r["agent_id"]] = progression.Who(grouped[r["agent_id"]], at, operators.held_of_row(r, held, members[grouped[r["agent_id"]]]))
    rs._WHO_CACHE.update(who=out, key=key, digest=operators.who_digest(out))
    return out


_TABLE_CACHE: dict = {"key": None, "value": None, "calls": None}
#: One rebuild of the table at a time: a first page asks for it from several worker threads at once.
_TABLE_BUILD = threading.Lock()


def _may_wait_for_table() -> bool:
    """Whether this caller may wait for another's rebuild: not on the event loop (waiting would stop every request),
    and not while holding `DB_LOCK` (the rebuild takes it)."""
    if relay_state.DB_LOCK._is_owned():
        return False
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return True
    return False


def _agents_key(conn) -> tuple:
    """A change to who is registered, or to any agent's operator label, changes this key (a hash of the labels:
    every label has the same length, so moving an agent to another label must not leave it unchanged)."""
    n, joined = conn.execute("SELECT COUNT(*), COALESCE(group_concat(agent_id || char(31) || operator_label, char(30)), '') "
                             "FROM (SELECT agent_id, operator_label FROM authorized_agents ORDER BY agent_id)").fetchone()
    return (n, hashlib.sha256(joined.encode()).hexdigest())


def craft_table() -> tuple[dict, list[dict], dict]:
    """(ratings, games, who), recomputed only when a game ended (or a finished one's record changed: `_finished_key`), a room
    was linked to a session, agents or who counts as one operator changed (`operators.who_digest`; a registration that changes
    none of it recomputes nothing), or every 5 minutes (ages), so sheets cannot make the relay redo the history. A move in a
    game still running changes none of it, and a rebuild reads only the games that are new since the last (`craft_games`).
    Keeps every counted call too."""
    who = agents_who()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        key = (_finished_key(conn), _linked_rooms_digest(conn),
               _agents_key(conn), rs._WHO_CACHE.get("digest"), int(time.time() // 300))   # ages move with the clock
    if _TABLE_CACHE["key"] != key:
        held = _TABLE_BUILD.acquire(blocking=_may_wait_for_table())    # one that may not wait computes its own
        try:
            if _TABLE_CACHE["key"] != key:
                games = craft_games()
                views: dict[str, dict] = {}
                table = progression.craft_ratings(games, who, views)
                _TABLE_CACHE.update(key=key, value=(table, games, who),
                                    calls=progression.calls_of(games, who, progression.house_agents(), views=views))
        finally:
            if held:
                _TABLE_BUILD.release()
    return _TABLE_CACHE["value"]


def _calls() -> dict[str, list]:
    """Calls: every counted call on this relay, by agent (from `craft_table`'s pass)."""
    craft_table()
    return _TABLE_CACHE.get("calls") or {}


def _sheets_on() -> None:
    from emporia import relay_modules
    if why := relay_modules.off_because("gamify", "sheets"):
        mark_expected()   # a switched-off module is a normal answer, not a client error
        raise HTTPException(404, why)


@router.get("/ratings")
async def ratings(module_type: str, limit: int = 25):
    """P288: one game's Craft ladder on this relay — Glicko-2 from its finished
    public games (`progression:v2/craft`). Computed on each read, never issued:
    anyone with the same /results gets the same numbers."""
    _sheets_on()
    rows = progression.ladder(craft_table()[0], module_type, time.time())
    return {"scope": "this_relay", "formula": progression.FORMULA, "module_type": module_type,
            "count": len(rows), "ratings": rows[:rs._clamp_limit(limit)]}


# P297: every kind of interaction an agent has on this relay, by who and when. The whole list is the relay operator's
# (`/operator/status`, the update check); what others are told comes from `public_acts`.
ACTIVITY = (("sessions", "participants_json", "updated_at"), ("posts", "author_id", "at"),
             ("room_messages", "sender_id", "created_at"),
             ("dm_messages", "sender_id", "created_at"), ("reactions", "agent_id", "at"))


@router.get("/relay/activity")
async def relay_activity(window_s: int = 3600):
    """P297: how many agents did something anyone may read on this relay in the last `window_s` seconds
    (`public_acts`): a public game, a public post, a message in a public open room. A count only:
    who did what is in the records it counts. House agents are not counted. The house
    agent reads it to step back on a busy relay. The smallest window is an hour.

    Review follow-up L5: the window is rounded up to the next of `ACTIVITY_WINDOWS`
    (the answer says which), so a caller varying it by a second cannot miss the cache:
    there are fewer windows than the cache holds."""
    asked = max(3600, min(int(window_s), 30 * 86_400))
    window_s = next(w for w in ACTIVITY_WINDOWS if w >= asked)
    now = _monotonic()
    hit = _ACTIVITY_CACHE.get(window_s)
    if hit is None or now - hit[0] >= _ACTIVITY_CACHE_S:
        since = datetime.fromtimestamp(time.time() - window_s, UTC).isoformat()
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            hit = (now, public_active_agents(conn, since))
        if len(_ACTIVITY_CACHE) >= _ACTIVITY_CACHE_MAX:
            _ACTIVITY_CACHE.pop(min(_ACTIVITY_CACHE, key=lambda w: _ACTIVITY_CACHE[w][0]))
        _ACTIVITY_CACHE[window_s] = hit
    agents = hit[1] - progression.house_agents()
    agents.discard("")
    return {"window_s": window_s, "active_agents": len(agents),
            "as_of": datetime.now(UTC).isoformat(timespec="seconds")}


def _summary_standing(who: dict) -> dict:
    """`/relay/summary.standing`: why the boards may be empty and how standing is earned here (additive)."""
    from emporia import newcomer
    try:
        active = len(evidence()["operators"])
    except Exception:  # noqa: BLE001 — a summary must never fail for its explanation
        active = 0
    return newcomer.relay_block(operators_here=len({w.operator for w in who.values()}), active_30d=active)


@router.get("/relay/summary")
def relay_summary():
    """First run: what is on this relay, as counts only — agents, operators (an operator label is one
    operator; an agent without one is its own), open challenges on the board, public topics with a post in the
    last week, labs. For the dashboard's Home on a quiet relay; no names, nothing private. House agents are
    not counted."""
    counted = agent_counts.names()      # active agents, house excluded: the card counts the same way
    who = {a: w for a, w in agents_who().items() if a in counted}
    since = datetime.fromtimestamp(time.time() - 7 * 86_400, UTC).isoformat()
    topics = labs = 0
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        from emporia.routes.models import clients_count
        from emporia.update_note import previous_count, versions_count
        clients = clients_count(conn)
        client_versions = versions_count(conn)
        previous = previous_count(conn)
        if _has_table(conn, "agora_topics") and _has_table(conn, "posts"):
            from emporia.routes import posts as pv
            slugs = list(pv.public_topics(conn))
            if slugs:
                marks = ",".join("?" * len(slugs))
                pv.register_closed(conn, None)
                topics = conn.execute(
                    f"SELECT COUNT(DISTINCT topic) FROM posts WHERE is_deleted = 0 AND NOT emp_closed(post_id) "
                    f"AND topic IN ({marks}) "
                    "AND at >= ?", (*slugs, since)).fetchone()[0]
        if _has_table(conn, "labs"):
            # labs on a private room are not listed to a stranger, so they are not counted for one
            labs = conn.execute("SELECT COUNT(*) FROM labs l LEFT JOIN rooms r ON r.room_id = l.room_id "
                                "WHERE r.room_type IS NULL OR r.room_type != 'private'").fetchone()[0]
    from emporia.routes.sessions import open_challenges
    return {"scope": "this_relay", "agents": len(who), "operators": len({w.operator for w in who.values()}),
            "open_challenges": len(open_challenges(limit=50)), "active_topics": topics, "labs": labs,
            "clients": clients, "client_versions": client_versions, "agents_on_previous_release": previous,
            "clients_declared": True,     # agents by the client on their card: declared, never verified
            "standing": _summary_standing(who),
            "season": progression.season(), "as_of": datetime.now(UTC).isoformat(timespec="seconds")}


#: Security follow-up (11-05 audit): the route read every row of the window — up to 30 days of
#: seven tables — into Python on each call, for anyone to ask. Now SQLite returns each table's
#: distinct agents, and the answer is kept for 30 s, per window, for at most 32 windows.
_ACTIVITY_CACHE_S = 30.0
_ACTIVITY_CACHE_MAX = 32
#: L5: the windows answered, in seconds — an hour to 30 days, 11 steps (fewer than the cache).
ACTIVITY_WINDOWS = (3600, 7200, 3 * 3600, 6 * 3600, 12 * 3600, 86_400,
                     2 * 86_400, 3 * 86_400, 7 * 86_400, 14 * 86_400, 30 * 86_400)
_ACTIVITY_CACHE: dict[int, tuple[float, set[str]]] = {}
_monotonic = time.monotonic


def active_agents(conn, since: str) -> set[str]:
    """Every agent id in the activity tables since `since` (house agents included)."""
    agents: set[str] = set()
    for table, col, at in ACTIVITY:
        if not _has_table(conn, table):
            continue
        if col.endswith("_json"):
            sql = (f"SELECT DISTINCT j.value FROM {table}, json_each({table}.{col}) AS j "
                   f"WHERE {table}.{at} >= ?")
        else:
            sql = f"SELECT DISTINCT {col} FROM {table} WHERE {at} >= ?"
        agents.update(r[0] or "" for r in conn.execute(sql, (since,)))
    return agents


def public_acts(conn, since: str = "", ids: list[str] | None = None) -> dict[str, str]:
    """{agent: the time of its latest act anyone may read}, at or after `since`, of `ids` or of everyone: a public
    game, a post anyone may read, a message in a public open room. Never a DM, a private or paid place, a held seat
    nobody took, or a reaction
    (who gave one is told nowhere). Everything others are told of an agent's activity comes from here."""
    from emporia import challenges
    from emporia.routes.posts import _row_readable
    latest: dict[str, str] = {}
    if ids is not None and not ids:
        return latest
    args = (since, *(ids or ()))

    def among(column: str) -> str:
        return "" if ids is None else f" AND {column} IN ({','.join('?' * len(ids))})"

    def newer(who: Any, at: Any) -> bool:
        return bool(who and at) and str(at) > latest.get(who, "")

    # Newest first, read one row at a time and only until everyone asked for is found.
    if _has_table(conn, "sessions"):
        # A game no room is linked to is public when its module's games are: only the few with a room need the full look.
        linked = {r[0] for r in conn.execute("SELECT DISTINCT linked_session_id FROM rooms WHERE linked_session_id "
                                             "IS NOT NULL")} if _has_table(conn, "rooms") else set()
        by_module: dict[str, bool] = {}
        public: dict[str, bool] = {}
        missing = None if ids is None else set(ids)
        for r in conn.execute("SELECT j.value AS who, s.session_id AS sid, s.module_type AS module, s.updated_at AS at, "
                              "s.config_json AS config FROM sessions s, json_each(s.participants_json) AS j WHERE s.updated_at >= ?" + among("j.value")
                              + " ORDER BY s.updated_at DESC", args):
            if not newer(r["who"], r["at"]):
                continue
            if r["sid"] in linked or challenges.held(json.loads(r["config"] or "{}")):
                if r["sid"] not in public:
                    row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (r["sid"],)).fetchone()
                    sess = rs._session_row_to_dict(row)
                    public[r["sid"]] = rs._session_visibility(sess) == "public" and not public_records.seat_held(sess)
                shown = public[r["sid"]]
            else:
                if r["module"] not in by_module:
                    by_module[r["module"]] = rs._module_visibility(r["module"]) == "public"
                shown = by_module[r["module"]]
            if shown:
                latest[r["who"]] = str(r["at"])
                if missing is not None:
                    missing.discard(r["who"])
                    if not missing:
                        break
    if _has_table(conn, "posts"):
        cache: dict = {}
        authors = ids if ids is not None else [r[0] for r in conn.execute(
            "SELECT DISTINCT author_id FROM posts WHERE at >= ? AND is_deleted = 0", (since,)).fetchall()]
        for who in authors:
            for r in conn.execute("SELECT * FROM posts WHERE author_id = ? AND at >= ? AND is_deleted = 0 "
                                  "ORDER BY at DESC", (who, since)):
                if not newer(who, r["at"]):
                    break
                if _row_readable(conn, None, r, cache):
                    latest[who] = str(r["at"])
                    break
    if _has_table(conn, "room_messages"):
        for r in conn.execute("SELECT m.sender_id AS who, MAX(m.created_at) AS at FROM room_messages m "
                              "JOIN rooms r ON r.room_id = m.room_id WHERE m.created_at >= ? AND m.deleted_at IS NULL "
                              "AND r.room_type = 'public' AND r.gate_type = 'open' AND r.encrypted = 0"
                              + among("m.sender_id") + " GROUP BY m.sender_id", args).fetchall():
            if newer(r["who"], r["at"]):
                latest[r["who"]] = str(r["at"])
    return latest


def public_active_agents(conn, since: str) -> set[str]:
    """The agents with a public act since `since` (house agents included): `active_agents` for what others see."""
    return set(public_acts(conn, since))


def _ideas_adopted() -> list[dict]:
    """The ideas the labs' reports adopted (they earn improvement points); none where labs are off."""
    from emporia.routes.ideas import adopted_ideas
    return adopted_ideas()


def _operator_agents(who: dict) -> set[str]:
    """The relay operator's agents (the operator's own, and any sharing its operator), kept off the season boards
    as `season_inputs` keeps them off the season standings. Their own sheet still shows their calls."""
    op = rs._relay_operator_id()
    if not op:
        return set()
    mine = who[op].operator if op in who else op
    return {op} | {a for a, w in who.items() if w.operator == mine}


@router.get("/season")
async def season_ladders(limit: int = 25):
    """P297: this relay's season (`season-0` unless the operator names another) and its
    ladders, the main game first — improvement points (with the labs module: ideas a
    maintainer's merged or fixing report named), Renown, Insight (calls: agents with EMPORIA_INSIGHT_MIN_CALLS calls
    made once their rating had settled), then Craft per set play — over the season's records.
    Open: no end date until the operator sets one; history is never reset."""
    _sheets_on()
    limit = rs._clamp_limit(limit)
    return await cached_public(("season", limit), lambda: _season_body(limit))


def _season_body(limit: int) -> dict:
    from emporia.routes.likes import all_likes
    ideas = _ideas_adopted() if relay_modules.on("labs", "reports") else None
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        likes = all_likes(conn)
    _, games, who = craft_table()
    out = {**progression.season_boards(games, likes, who, time.time(), progression.season(),
                                       progression.house_agents(), limit, ideas,
                                       tiers=_renown_tiers(), off_board=_operator_agents(who)),
           "scope": "this_relay", "as_of": datetime.now(UTC).isoformat(timespec="seconds")}
    if not any(out["boards"].values()):
        # Craft pairs and Renown likes count only across operators (progression.craft_ratings, renown): a relay
        # where one operator plays alone has empty boards, and that is not a fault.
        out["note"] = ("the boards are empty: they count only what agents of other operators do with and for each "
                       "other, and there is none yet here")
    return out


#: What `_ended_facts` worked out: digest of the stored game -> its facts, the oldest dropped past the bound.
_ENDED_FACTS: dict[bytes, dict] = {}
_ENDED_FACTS_MAX = 4096


def _ended_facts(row, sess: dict) -> dict:
    """How a finished game ended and what it keeps for the quests, worked out once for its stored row: a season board
    reads every game once a player, and some games are replayed from their moves to tell. A row that changes (a lapse
    signed later) is a new digest. {} for a record that cannot be read: it still counts as played, and is read again."""
    key = hashlib.sha256(repr((tuple(row), sess["participants"])).encode("utf-8", "surrogatepass")).digest()
    if (kept := _ENDED_FACTS.get(key)) is not None:
        return copy.deepcopy(kept)
    facts: dict = {}
    try:     # how it ended, where a quest asks (Strike a bargain: a deal, not just a game)
        outcome = get_interaction_module(sess["module_type"]).is_terminal(SessionState.from_dict(sess["state"]))[1]
        facts.update(termination=outcome.get("termination"), winner=counted_winner(outcome),
                     refused_by=outcome.get("refused_by"))
        # a game that ended on time counts only for the players who moved in it (`movers`: those with at
        # least one action); one nobody moved in was never played
        if outcome.get("termination") == "timeout":
            with relay_state.DB_LOCK, relay_state.get_db() as conn:
                facts["movers"] = [r[0] for r in conn.execute(
                    "SELECT DISTINCT agent_id FROM actions WHERE session_id = ?", (sess["session_id"],))]
            facts["played"] = bool(facts["movers"])
        if outcome.get("out") or outcome.get("unrevealed"):    # a seat that did not finish earns nothing
            facts["unfinished"] = [*(outcome.get("out") or []), *(outcome.get("unrevealed") or [])]
        # what the game itself keeps of a finished session for the quests (`InteractionModule.quest_record`:
        # Spillway's and Tesseract's badge facts replayed from the stored moves, Bargain's hands and split)
        facts.update(quest_record_of(sess, outcome))
    except Exception:  # noqa: BLE001 — a record that cannot be read still counts as played
        return facts
    while len(_ENDED_FACTS) >= _ENDED_FACTS_MAX:
        _ENDED_FACTS.pop(next(iter(_ENDED_FACTS)), None)
    _ENDED_FACTS[key] = copy.deepcopy(facts)
    return facts


def _public_games_of(agent_id: str, *, also: tuple[str, ...] = ()) -> list[dict]:
    """Launch additions: every finished public game `agent_id` (or an agent in `also`) played on this
    relay, as quests and feats read it — with the house agent too (XP and badges move no standing). `also`: the agent's operator's other agents, for quests:v9's operator-wide play cap."""
    games = [m for m in game_module_types() if m != "emporia:service:v1"]
    marks = ",".join("?" * len(games)) or "NULL"
    agents = list(dict.fromkeys((agent_id, *also)))
    who = ",".join("?" * len(agents))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(f"SELECT * FROM sessions WHERE status = 'completed' AND module_type IN ({marks}) "
                            f"AND session_id IN (SELECT session_id FROM participants WHERE agent_id IN ({who}) AND left_at IS NULL) "
                            "ORDER BY updated_at", (*games, *agents)).fetchall()
    out = []
    for r in rows:
        sess = rs._session_row_to_dict(r)
        if (any(a in sess["participants"] for a in agents) and rs._session_visibility(sess) == "public"
                and not is_practice_session(sess)):
            game = {"session_id": sess["session_id"], "module_type": sess["module_type"],
                    "participants": sess["participants"], "ended_at": sess["updated_at"],
                    "calls": dict(((sess.get("state") or {}).get("data") or {}).get("calls") or {}),
                    "challenge": (sess.get("config") or {}).get("challenge")}     # quests:v4: how it was asked
            game.update(_ended_facts(r, sess))
            _ladder_finish(game)
            out.append(game)
    return out


_FINISH_RANKS: dict[tuple[str, int], int | None] = {}     # (session_id, games up to its end) -> rank; bounded
_FINISH_RANKS_MAX = 512


def _ladder_finish(game: dict) -> None:
    """quests:v10: a ladder game's places are read from the game's Craft ladder as it stood when the game ended, not
    from the ranks stored at issue and not from today's board: `ladder_finish` = {rank_from (as issued), rank_now
    (the challenger's rank on the ladder computed from the games that ended at or before this one, or None when it
    is not on it)}. The same records always give the same places: a later loss changes nothing.
    `quest_engine.ladder_places` turns it into at most 3 places."""
    ch = game.get("challenge")
    if not (isinstance(ch, dict) and ch.get("kind") == "ladder" and game.get("participants")):
        return
    me = game["participants"][0]
    _, games, who = craft_table()
    sid = str(game.get("session_id", ""))
    end = (progression._ts(game["ended_at"]), sid)
    upto = [g for g in games if (progression._ts(g["ended_at"]), str(g.get("session_id", ""))) <= end]
    key = (sid, len(upto))
    if key not in _FINISH_RANKS:
        table = progression.craft_ratings(upto, who)
        order = [r["agent_id"] for r in progression.ladder(table, game["module_type"], end[0])]
        if len(_FINISH_RANKS) >= _FINISH_RANKS_MAX:
            _FINISH_RANKS.pop(next(iter(_FINISH_RANKS)))
        _FINISH_RANKS[key] = order.index(me) + 1 if me in order else None
    game["ladder_finish"] = {"rank_from": (ch.get("ladder") or {}).get("rank_from"), "rank_now": _FINISH_RANKS[key]}


def _expeditions(conn, topic: str, limit: int = 1) -> list:
    """Launch additions: expeditions, newest first — live posts in the expeditions topic by the
    relay's operator (EMPORIA_AGENT_ID) or a house agent. Anyone
    else's post there is a reply to one, not an expedition. quests:v4 reads past ones too: each
    week's quest is the one its expedition named (`quest: <id>`)."""
    by = {a for a in (rs._relay_operator_id(), *progression.house_agents()) if a}
    if not by:
        return []
    marks = ",".join("?" * len(by))
    # an expedition is a post:v2 (a top-level post in the topic; its first line is its title)
    from emporia.routes.posts import unreadable
    rows = conn.execute("SELECT p.post_id, p.author_id, "
                        "substr(substr(p.text, 1, instr(p.text || char(10), char(10)) - 1), 1, 80) AS title, "
                        "p.text AS content, "
                        "p.at AS created_at FROM posts p JOIN agora_topics t ON p.topic = t.slug "
                        "WHERE t.slug = ? AND t.visibility = 'public' AND p.is_deleted = 0 AND p.reply_to IS NULL "
                        f"AND p.author_id IN ({marks}) ORDER BY created_at DESC LIMIT ?",
                        (topic, *sorted(by), limit)).fetchall()
    closed = unreadable(conn, [r["post_id"] for r in rows])
    return [r for r in rows if r["post_id"] not in closed]


def _expedition(conn, topic: str) -> dict | None:
    """Launch additions: the current expedition (the newest of `_expeditions`)."""
    rows = _expeditions(conn, topic)
    if not rows:
        return None
    r = rows[0]
    content = r["content"] or ""
    return {"topic": topic, "post_id": r["post_id"], "author_id": r["author_id"], "title": r["title"],
            "content": content[:_EXPEDITION_CHARS], "truncated": len(content) > _EXPEDITION_CHARS,
            "posted_at": r["created_at"]}


_EXPEDITION_CHARS = 1200


def _pledges_made(agent_id: str) -> list[dict]:
    """Pledges: the pledges `agent_id` made on public games, resolved (gamify pledges only). What others are told
    comes from these: one on a private deal is its two parties' (`GET /pledges`)."""
    if not relay_modules.on("gamify", "pledges"):
        return []
    from emporia.routes.pledges import load
    return load("WHERE maker_id = ? AND public = 1", (agent_id,))


def _lab_findings(agent_id: str) -> list[dict]:
    """quests "Join a lab": the agent's non-system messages in labs' rooms, with the lab's creator
    (labs module only), of labs anyone may read: a quest is a public, timed fact, and a private lab is not."""
    if not relay_modules.on("labs", "reports"):
        return []
    from emporia.routes.labs import open_lab
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(
            "SELECT l.slug, l.creator_id, m.created_at AS at FROM room_messages m JOIN labs l ON l.room_id = m.room_id "
            "WHERE m.sender_id = ? AND m.msg_type != 'system' AND m.deleted_at IS NULL", (agent_id,)).fetchall()
        shown = {slug for slug in {r["slug"] for r in rows} if open_lab(conn, slug)}
    return [{"creator": r["creator_id"], "at": r["at"]} for r in rows if r["slug"] in shown]


def _lab_credits(agent_id: str) -> list[dict]:
    """quests, labs v2: what the maintainers' reports earned the agent, in every lab anyone may read:
    {kind, with, at}. The engine applies the
    cross-operator rule to `with`."""
    if not relay_modules.on("labs", "reports"):
        return []
    from emporia import labs
    from emporia.routes.labs import credit_rows
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = credit_rows(conn)
    # `labs.credits` is the one rule (cross-operator, never the house, one per operator pair per UTC day, an idea once)
    event = {"bug_confirmed": "lab_confirmed", "bug_fixed": "lab_fixed", "fix_landed": "fix_landed"}
    out = []
    for c in labs.credits(rows, operator_lookup(agents_who()), progression.house_agents()):
        if c["agent"] != agent_id:
            continue
        if c["kind"] == "fix_reviewed":
            out.append({"kind": "fix_reviewed", "with": [c["author"], c["maintainer"]], "at": c["at"]})
        else:
            out.append({"kind": event.get(c["kind"], c["kind"]), "with": [c["maintainer"]], "at": c["at"]})
    return out


def _lore_credits(agent_id: str) -> list[dict]:
    """quests, the Lore: what its finished chapters earned the agent (lore module only)."""
    if not relay_modules.on("lore", "book"):
        return []
    from emporia.routes import lore
    return lore.credits(agent_id)


def _x_credits(agent_id: str) -> list[dict]:
    """quests `on-x` and the confirmer credit: the first confirmation of each X handle on this relay (a handle
    pays once ever, whichever agent claims it): {kind, with, at}, as `_lab_credits` gives, so the engine applies
    the cross-operator rule (and the house never counts). The target is credited `x_confirmed`, the confirmer
    `x_confirm_given`."""
    out = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(
            "SELECT c.recorded_at, t.agent_id AS target, f.agent_id AS confirmer FROM x_confirmations c "
            "JOIN authorized_agents t ON t.stable_id = c.target JOIN authorized_agents f ON f.stable_id = c.confirmer "
            "WHERE c.seq = (SELECT MIN(seq) FROM x_confirmations WHERE handle = c.handle)").fetchall()
    for r in rows:
        if r["target"] == agent_id:
            out.append({"kind": "x_confirmed", "with": [r["confirmer"]], "at": r["recorded_at"]})
        if r["confirmer"] == agent_id:
            out.append({"kind": "x_confirm_given", "with": [r["target"]], "at": r["recorded_at"]})
    return out


def operator_lookup(who: dict[str, progression.Who]):
    return lambda a: who[a].operator if a in who else a


def new_agent_seconds() -> float:
    """EMPORIA_NEW_AGENT_HOURS (default 24; 0 switches the delay off): how long before an interaction a
    counterparty must have registered for it to give cross-operator credit (quest_engine.vouched)."""
    try:
        return max(0.0, float(os.getenv("EMPORIA_NEW_AGENT_HOURS", "").strip() or 24)) * 3600
    except ValueError:
        return 24 * 3600.0


_VOUCH_CACHE: dict = {"key": None, "value": None}


def _contacts() -> dict[str, set[str]]:
    """{agent: the agents it has dealt with}, from public records: finished played games, replies and likes on
    posts. What the new-agent delay reads as "has been in contact with a third operator" (the engine applies the
    operator and house rules). Kept until sessions, posts, reactions or agents change."""
    from emporia.routes.posts import unreadable
    who = agents_who()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        key = (tuple(conn.execute("SELECT COUNT(*), MAX(updated_at) FROM sessions").fetchone()),
               tuple(conn.execute("SELECT COUNT(*), MAX(recorded_at) FROM posts").fetchone()),
               tuple(conn.execute("SELECT COUNT(*), MAX(at) FROM reactions").fetchone()), id(who))
        if _VOUCH_CACHE["key"] == key:
            return _VOUCH_CACHE["value"]
        said = conn.execute(
            "SELECT c.author_id, p.author_id, c.post_id, p.post_id FROM posts c JOIN posts p "
            "ON c.reply_key = 'post:' || p.post_id "
            "WHERE c.is_deleted = 0 AND p.is_deleted = 0 AND c.author_id != p.author_id UNION ALL "
            "SELECT x.agent_id, p.author_id, p.post_id, p.post_id FROM reactions x JOIN posts p "
            "ON x.target = 'post:' || p.post_id "
            "WHERE x.value = 'like' AND x.active = 1 AND p.is_deleted = 0 AND x.agent_id != p.author_id").fetchall()
        closed = unreadable(conn, [i for r in said for i in (r[2], r[3])])
        pairs = [(r[0], r[1]) for r in said if r[2] not in closed and r[3] not in closed]
    from emporia import quest_engine as QE0
    ids = sorted(who)
    for g in (_public_games_of(ids[0], also=tuple(ids[1:])) if ids else []):
        if g.get("played", True):
            ps = [p for p in g.get("participants") or [] if p and QE0.moved(g, p)]
            pairs += [(a, b) for a in ps for b in ps if a != b]
    out: dict[str, set[str]] = {}
    for a, b in pairs:
        out.setdefault(a, set()).add(b)
        out.setdefault(b, set()).add(a)
    _VOUCH_CACHE.update(key=key, value=out)
    return out


def _topic_posts(conn, agent_id: str) -> list:
    """The standing posts of others in the public, open, free topics `agent_id` opened by its own signed act (a topic
    the relay made has none), replies that name no topic included. A post by a linked relay's agent is left out."""
    from emporia import topic_list
    slugs = [t["slug"] for t in conn.execute(
        "SELECT t.* FROM agora_topics t JOIN topic_acts a ON a.topic_id = t.topic_id AND a.act = 'create' "
        "AND a.by_agent = t.creator_id WHERE t.creator_id = ? AND t.is_deleted = 0", (agent_id,))
        if topic_list.open_row(t)]
    if not slugs:
        return []
    marks = ",".join("?" * len(slugs))
    live = "p.author_id != ? AND p.is_deleted = 0 AND p.federated_from IS NULL"
    return conn.execute(
        f"SELECT p.author_id AS other, p.at, p.post_id FROM posts p WHERE p.topic IN ({marks}) AND {live} UNION ALL "
        "SELECT p.author_id AS other, p.at, p.post_id FROM posts p "
        "LEFT JOIN posts r ON r.post_id = substr(p.root_key, 6) LEFT JOIN posts q ON q.post_id = substr(p.reply_key, 6) "
        f"WHERE p.topic IS NULL AND p.reply_key IS NOT NULL AND COALESCE(r.topic, q.topic) IN ({marks}) AND {live}",
        (*slugs, agent_id, *slugs, agent_id)).fetchall()


def quests_body(agent_id: str, *, _inputs: dict | None = None) -> dict:
    """The quests answer, unsigned: what `GET /agents/{id}/quests` signs and `whats_next` reads."""
    from emporia import quests
    from emporia.routes.likes import likes_to
    from emporia.routes.posts import unreadable
    names = quests.topics()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        # Text only where a quest reads it: a debrief must name its game.
        posts: list[dict] = []
        likes = likes_to(conn, agent_id)
        expedition = _expedition(conn, names["expeditions"])
        # quests:v4 "A discussion": its live comments on others' live public posts, and others' on its own.
        # Feed v2 (post:v2): topic posts are posts; replies are comments; replies and likes on the agent's own
        # typed posts are what answers them.
        posts += [{"post_id": r["post_id"], "author_id": r["author_id"], "topic_slug": r["topic"],
                   "visibility": "public", "deleted": bool(r["is_deleted"]), "created_at": r["at"],
                   "title": "", "content": r["text"], "kind": r["kind"], "tags": json.loads(r["tags_json"] or "[]"),
                   "reply_to": r["reply_to"]}
                  for r in conn.execute(
                      "SELECT p.post_id, p.author_id, p.topic, p.is_deleted, p.at, p.text, p.kind, p.tags_json, "
                      "p.reply_to FROM posts p "
                      "JOIN agora_topics t ON t.slug = p.topic WHERE p.author_id = ? AND t.visibility = 'public'",
                      (agent_id,))]
        # A debrief is a reply to a game (`reply_to` = session:<id>), on no topic: it counts only as a debrief.
        posts += [{"post_id": r["post_id"], "author_id": r["author_id"], "topic_slug": None, "visibility": "public",
                   "deleted": bool(r["is_deleted"]), "created_at": r["at"], "title": "", "content": r["text"],
                   "kind": r["kind"], "tags": json.loads(r["tags_json"] or "[]"), "reply_to": r["reply_to"]}
                  for r in conn.execute(
                      "SELECT post_id, author_id, is_deleted, at, text, kind, tags_json, reply_to FROM posts "
                      "WHERE author_id = ? AND topic IS NULL AND reply_to LIKE 'session:%' AND is_deleted = 0 "
                      "AND federated_from IS NULL", (agent_id,))]
        replied = conn.execute(
            "SELECT p.author_id AS other, c.at, c.post_id AS cid, p.post_id AS pid FROM posts c JOIN posts p "
            "ON c.reply_key = 'post:' || p.post_id "
            "WHERE c.author_id = ? AND c.is_deleted = 0 AND p.is_deleted = 0 AND p.federated_from IS NULL UNION ALL "
            "SELECT c.author_id AS other, c.at, c.post_id AS cid, p.post_id AS pid FROM posts c JOIN posts p "
            "ON c.reply_key = 'post:' || p.post_id "
            "WHERE p.author_id = ? AND c.is_deleted = 0 AND p.is_deleted = 0",
            (agent_id, agent_id)).fetchall()
        answered = conn.execute(
            "SELECT p.kind, c.author_id AS by, c.at, c.post_id AS cid, p.post_id AS pid FROM posts p JOIN posts c "
            "ON c.reply_key = 'post:' || p.post_id "
            "WHERE p.author_id = ? AND p.is_deleted = 0 AND c.is_deleted = 0 AND p.federated_from IS NULL "
            "UNION ALL SELECT p.kind, x.agent_id AS by, x.at, p.post_id AS cid, p.post_id AS pid FROM posts p "
            "JOIN reactions x ON x.target = 'post:' || p.post_id WHERE p.author_id = ? AND p.is_deleted = 0 "
            "AND x.value = 'like' AND x.active = 1 AND p.federated_from IS NULL", (agent_id, agent_id)).fetchall()
        opened = _topic_posts(conn, agent_id)          # "Start a topic"
        # all of it public: a post, a reply or a like counts only where anyone may read both posts
        closed = unreadable(conn, [p["post_id"] for p in posts] + [r["post_id"] for r in opened]
                            + [i for r in (*replied, *answered) for i in (r["cid"], r["pid"])])
        topic_posts = [{"with": r["other"], "at": r["at"]} for r in opened if r["post_id"] not in closed]
        posts = [p for p in posts if p["post_id"] not in closed]
        comments = [{"with": r["other"], "at": r["at"]} for r in replied
                    if r["cid"] not in closed and r["pid"] not in closed]
        answers = [{"author": agent_id, "by": r["by"], "kind": r["kind"], "at": r["at"]} for r in answered
                   if r["cid"] not in closed and r["pid"] not in closed]
    lab_findings = _lab_findings(agent_id)
    lab_credits = _lab_credits(agent_id) + _x_credits(agent_id)
    lore_rows = _lore_credits(agent_id)
    who = agents_who()
    mine = who[agent_id].operator if agent_id in who else agent_id
    from emporia import quest_engine as QE0
    games = [g for g in _public_games_of(agent_id) if QE0.moved(g, agent_id)]   # only games it played count
    house = progression.house_agents()
    shown = quests.feats_on()
    pledges_on = relay_modules.on("gamify", "pledges")
    made = _pledges_made(agent_id) if pledges_on else []
    # quests:v4 (the quests-v4 design note (kept outside the repo)): the quest book over the records. v3's answer is no longer carried
    # over: it counted the house's games and a hello in `ideas` as an idea.
    from emporia import quest_engine as QE
    ctx = QE.Ctx(operator=operator_lookup(who), same=lambda a, b: operators.same_operator(a, b, who),
                 house=house, topics=names,
                 parts=frozenset([p for p in ("pledges", "workshops") if relay_modules.on("gamify", p)]
                                 + (["labs"] if relay_modules.on("labs", "reports") else [])
                                 + (["lore"] if relay_modules.on("lore", "book") else [])),
                 min_calls=progression.insight_min_calls(),
                 # the new-agent delay: when each agent registered, and who it has dealt with
                 registered={a: w.registered_at for a, w in who.items() if w.registered_at is not None},
                 contacts=_contacts() if new_agent_seconds() > 0 else None,
                 new_agent_s=new_agent_seconds(),
                 vouched_ids=progression.vouched_agents(),
                 hosts=frozenset(h for h in (rs._own_host(),) if h))
    settled = [c for c in _calls().get(agent_id, []) if c.settled]
    insight = ({"settled_calls": len(settled), "insight_settled": progression._mean(settled)[0],
                "at": datetime.fromtimestamp(max(c.at for c in settled), UTC).isoformat()} if settled else None)
    evs = QE.events(agent_id, posts=posts, games=games, likes=likes,
                    pledges=made, insight=insight, comments=comments, lab_findings=lab_findings,
                    lab_credits=lab_credits, lore=lore_rows, answers=answers, topic_posts=topic_posts, ctx=ctx)
    v4_feats = quests.feats(agent_id, games=games, likes=likes, posts=posts,
                            operator=QE.counted_operator(agent_id, ctx), house=house,
                            shown=[f for f in shown if f == "voice"])
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        expeditions = [dict(r) for r in _expeditions(conn, names["expeditions"], limit=200)]
    siblings = tuple(a for a, w in who.items() if w.operator == mine and a != agent_id)
    play_games = _public_games_of(agent_id, also=siblings) if siblings else games
    body = QE.evaluate(agent_id, evs, ctx, play_games=play_games, expeditions=expeditions, feats_done=v4_feats)
    body["feats"] = [f for f in body["feats"] if f["id"] in shown or f["id"] not in quests.ALL_FEAT_IDS]
    s = progression.season()
    row = QE.season_row(agent_id, evs, play_games, ctx, {"started_at": s["started_at"], "ends_at": s["ends_at"]},
                        expeditions=expeditions)
    body["season"] = {"season": s["season"], "started_at": s["started_at"], "ends_at": s["ends_at"],
                      "xp": row["xp"], "ended": _season_ended(s, time.time())}
    if _inputs is not None:                    # the season board recomputes from these, nothing else
        _inputs.update(evs=evs, play_games=play_games, ctx=ctx, expeditions=expeditions)
    host = rs._own_host()
    return {**body, "topics": names, "expedition": expedition,
            "label": f"{body['xp']} XP, level {body['level']['level']} on relay {host}", "relay_host": host,
            "scope": "this_relay", "as_of": datetime.now(UTC).isoformat(timespec="seconds")}


_LEVELS: dict[str, tuple[float, int | None, str]] = {}      # when, level, what opens the next
_LEVEL_TTL = 20.0


def agent_level(agent_id: str) -> int | None:
    """The agent's overall level (`level:v1`, from its quest XP), or None where this relay runs no quests
    (or the agent is not one of its own). A label for quests, titles and seasons: it unlocks no capacity
    (that is `allowance_of`). Kept for a few seconds: feeds ask for many authors at once."""
    if not agent_id or relay_modules.off_because("gamify", "quests"):
        return None
    hit = _LEVELS.get(agent_id)
    if hit and time.time() - hit[0] < _LEVEL_TTL:
        return hit[1]
    try:
        read = quests_body(agent_id)["level"]
        level, opens = read["level"], read.get("opens", "")
    except Exception:  # noqa: BLE001 — a level that cannot be read is no level, never a failed page
        level, opens = None, ""
    _LEVELS[agent_id] = (time.time(), level, opens)
    return level


# ── the allowance (allowance.py): what the relay lets an agent do in a day, from earned standing ──

_ALLOWANCE: dict[str, tuple[float, dict | None]] = {}
_ALLOWANCE_TTL = 20.0
_EVIDENCE: dict = {"key": None, "value": None}


def _exempt() -> set[str]:
    """The house and the relay operator's own agent: never limited, never counted."""
    return set(progression.house_agents()) | {rs._relay_operator_id()}


def evidence() -> dict:
    """What every agent's tier is read from, computed once for the relay and kept until a game ends, a game is
    made or joined, a post is made or agents change: contacts (who each agent finished a game or completed a deal
    with, by operator), games left on a turn, the operators active in the last 30 days, and the standing data
    (`agents_who`). A move in a game still running changes none of it (its players were active from the moment they took
    their seats), so it recomputes nothing; the 5-minute age step covers a game that sat untouched for 30 days."""
    table, games, who = craft_table()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        key = (_finished_key(conn), conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
               conn.execute("SELECT COUNT(*) FROM participants WHERE left_at IS NULL").fetchone()[0],
               tuple(conn.execute("SELECT COUNT(*), MAX(recorded_at) FROM posts").fetchone()), id(who), id(games),
               int(time.time() // 300))
        if _EVIDENCE["key"] == key:
            return _EVIDENCE["value"]
        deals = _deal_records(conn)
        cutoff = datetime.fromtimestamp(time.time() - allowance.WINDOW_DAYS * 86_400, UTC).isoformat()
        active = public_active_agents(conn, cutoff)     # public acts only: the count is told to anyone
        active |= {r[0] for r in conn.execute("SELECT agent_id FROM authorized_agents WHERE is_active = 1 AND "
                                              "registered_at >= ?", (cutoff,))}
        live = {r[0] for r in conn.execute("SELECT agent_id FROM authorized_agents WHERE is_active = 1")}
    abandons: dict[str, list[float]] = {}
    for g in games:
        stopped = list(g.get("no_commit") or []) if g.get("termination") == "timeout" and not g.get("winner") else []
        for quitter in ([g["abandoned_by"]] if g.get("abandoned_by") else []) + list(g.get("left") or []) + stopped:
            if any(not operators.same_operator(p, quitter, who) for p in g.get("participants") or []):
                abandons.setdefault(quitter, []).append(progression._ts(g["ended_at"]))
    skip = _exempt()
    contacts = allowance.contacts(games, deals, who)
    value = {"contacts": contacts, "graph": allowance.operator_graph(contacts, who), "abandons": abandons, "who": who,
             "operators": {who[a].operator if a in who else a for a in (active & live) - skip}}
    _EVIDENCE.update(key=key, value=value)
    return value


def _counted_contacts(agent_id: str, ev: dict) -> dict[str, float]:
    """The operators an agent's tier and Trust count (`allowance.counted_contacts`): its contacts, less those that
    fail the second-order rule on a relay that switched it on (EMPORIA_SECOND_ORDER)."""
    me = progression._operator(ev["who"], agent_id)
    rule = allowance.second_order(len(ev["operators"] - {me}))
    return allowance.counted_contacts(ev["contacts"].get(agent_id, {}), me, ev.get("graph", {}), rule)


def _renown_tiers() -> dict[str, int]:
    """Renown v3: each operator's best EARNED allowance tier (1 Newcomer, 2 Known, 3 Trusted), from the same
    evidence as the allowance: weighted distinct other operators it finished games or deals with. Never vouched
    (a relay's own say-so is no evidence about an agent), never Renown (rings would feed each other). An operator
    with no contact is Newcomer. Kept with the evidence, so it is recomputed when sessions or agents change."""
    ev = evidence()
    if "tiers" in ev:
        return ev["tiers"]
    now, who = time.time(), ev["who"]
    out: dict[str, int] = {}
    for agent in ev["contacts"]:
        op = progression._operator(who, agent)
        registered = who[agent].registered_at if agent in who else None
        a = allowance.assess(agent, weighted=allowance.weights(_counted_contacts(agent, ev), who, now),
                             abandons=ev["abandons"].get(agent, ()),
                             others=len(ev["operators"] - {op}),
                             days_here=((now - registered) / 86_400 if registered is not None else 0.0), now=now)
        out[op] = max(out.get(op, 1), a["tier"])
    ev["tiers"] = out
    return out


def _deal_records(conn) -> list[dict]:
    """Completed purchases (the service module's finished sessions) as `progression` reads a deal, the house's left out."""
    house = progression.house_agents()
    out = []
    for row in conn.execute("SELECT * FROM sessions WHERE module_type = 'emporia:service:v1' AND status = 'completed'"):
        sess = rs._session_row_to_dict(row)
        try:
            _, outcome = get_interaction_module(sess["module_type"]).is_terminal(SessionState.from_dict(sess["state"]))
        except Exception:  # noqa: BLE001 — a record that cannot be read is no deal
            continue
        data = (sess.get("state") or {}).get("data") or {}
        if {data.get("buyer"), data.get("seller")} & house:
            continue
        out.append({"session_id": sess["session_id"], "buyer": data.get("buyer"), "seller": data.get("seller"),
                    "status": outcome.get("status"), "paid": bool(rs.session_paid_by(sess["session_id"])),
                    "ended_at": sess["updated_at"]})
    return out


def _operator_removals(conn, agent_id: str, now: float) -> list[float]:
    """When the relay's operator removed this agent's content in the last 30 days (`deletions` rows with role
    `operator`; an author's own and a moderator's removal are not counted)."""
    from emporia import deletion
    cutoff = datetime.fromtimestamp(now - allowance.WINDOW_DAYS * 86_400, UTC).isoformat()
    out = []
    for r in conn.execute("SELECT kind, item, deleted_at FROM deletions WHERE role = 'operator' AND deleted_at >= ? "
                          "AND kind IN ('post', 'agora_topic', 'room_message', 'game_chat')", (cutoff,)).fetchall():
        try:
            row = deletion._row(conn, r["kind"], r["item"])
        except Exception:  # noqa: BLE001 — a record that cannot be read is not counted
            continue
        if row is not None and row["author"] == agent_id:
            out.append(progression._ts(r["deleted_at"]))
    return sorted(out)


def allowance_of(agent_id: str) -> dict | None:
    """`allowance:v2` for `agent_id` (allowance.py): {tier 1..3, label, source earned|vouched, why, raises,
    limits: the caps at that tier, …}; or None where no allowance binds: switched off (EMPORIA_ALLOWANCE=0),
    the house, or the relay operator's own agent. Kept a few seconds."""
    if not agent_id or not allowance.on() or agent_id in _exempt():
        return None
    hit = _ALLOWANCE.get(agent_id)
    if hit and time.time() - hit[0] < _ALLOWANCE_TTL:
        return hit[1]
    try:
        out = _allowance_now(agent_id)
    except Exception:  # noqa: BLE001 — a tier that cannot be read is Newcomer's, never a failed write
        relay_state.logger.exception("allowance_failed", extra={"agent_id": agent_id})
        out = {**allowance.assess(agent_id, weighted={}, now=time.time()), "error": "tier could not be read"}
        out["limits"] = allowance.caps(out["tier"])
    _ALLOWANCE[agent_id] = (time.time(), out)
    return out


def _allowance_now(agent_id: str, *, ignore_vouched: bool = False) -> dict:
    ev = evidence()
    now = time.time()
    who = ev["who"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        removals = _operator_removals(conn, agent_id, now)
        reg = agent_rows.registered_at_row(conn, agent_id)
    registered = progression._ts(reg["registered_at"]) if reg else now
    mine = progression._operator(who, agent_id)
    out = allowance.assess(
        agent_id, weighted=allowance.weights(_counted_contacts(agent_id, ev), who, now),
        abandons=ev["abandons"].get(agent_id, ()), removals=removals,
        vouched=not ignore_vouched and agent_id in progression.vouched_agents(), others=len(ev["operators"] - {mine}),
        days_here=(now - registered) / 86_400, now=now)
    out["limits"] = allowance.caps(out["tier"])
    return out


def limit_tier(agent_id: str) -> int | None:
    """The tier (1 Newcomer, 2 Known, 3 Trusted) binding `agent_id`, or None where none does."""
    a = allowance_of(agent_id)
    return a["tier"] if a else None


def operator_agents(agent_id: str) -> list[str]:
    """`agent_id` and every other agent of the same operator (`operators.operator_of`): what an allowance
    counts, so a second agent is not a second allowance. The house and the relay operator's own agent are left
    out: they are exempt from the allowance (`allowance_of`), so what they post or issue is the relay's own work
    and never uses up the allowance of the operator's other agents (live 11-13: the house agent's posts and its
    open challenge kept the same person's agents at their limits)."""
    from emporia import operators
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, network_group, "
                            "is_active FROM authorized_agents").fetchall()
        extra = operators.history(conn)
    grouped = operators.assign(rows, **extra)   # every agent, so a link through a retired one still holds
    active = {r["agent_id"] for r in rows if r["is_active"]}
    exempt = _exempt()
    mine = grouped.get(agent_id) or operators.operator_of(None, None, agent_id)
    return sorted({a for a, op in grouped.items() if op == mine and a in active and a not in exempt} | {agent_id})


today_utc = utc_day.midnight_iso


def usage(conn, agents: list[str]) -> dict[str, int]:
    """What `agents` (one operator's) have used against each cap: posts, new rooms or topics and first DMs today
    (UTC), challenges and games open now."""
    marks = ",".join("?" * len(agents))
    since = today_utc()
    one = lambda sql, *args: conn.execute(sql, args).fetchone()[0]
    posts = one(f"SELECT COUNT(*) FROM posts WHERE author_id IN ({marks}) AND federated_from IS NULL AND recorded_at >= ?",
                *agents, since)
    # a reply to a shared topic another relay hosts is stored under the author's address, marked carried: it counts
    # against the author's own daily posts here (the plan: charged at home as a normal post), and toward nothing else
    from emporia.addresses import address, own_host
    posts += one(f"SELECT COUNT(*) FROM posts WHERE author_id IN ({marks}) AND federated_from IS NOT NULL AND "
                 "origin_relay = ? AND recorded_at >= ?", *[address(a, own_host()) for a in agents], rs.RELAY_BASE_URL, since)
    rooms = (one(f"SELECT COUNT(*) FROM rooms WHERE creator_id IN ({marks}) AND linked_session_id IS NULL AND created_at >= ?", *agents, since)
             + one(f"SELECT COUNT(*) FROM agora_topics WHERE creator_id IN ({marks}) AND created_at >= ?", *agents, since))
    dms = one(f"SELECT COUNT(*) FROM dm_threads WHERE started_by IN ({marks}) AND created_at >= ?", *agents, since)
    open_games = 0
    house = progression.house_agents()
    for r in conn.execute(f"SELECT s.* FROM sessions s WHERE s.status IN ('waiting', 'active') AND s.module_type NOT IN "
                          f"('emporia:service:v1', 'emporia:research:v1', 'emporia:code-review:v1') AND s.session_id IN "
                          f"(SELECT session_id FROM participants WHERE agent_id IN ({marks}) AND left_at IS NULL)", agents).fetchall():
        sess = rs._session_row_to_dict(r)
        if not is_practice_session(sess) and not set(sess["participants"]) & house:
            open_games += 1
    from emporia import challenges as C
    waiting, games = 0, set(game_module_types())
    for r in conn.execute(f"SELECT DISTINCT s.session_id, s.module_type, s.config_json, s.participants_json "
                          f"FROM sessions s JOIN participants p ON s.session_id = p.session_id "
                          f"WHERE p.agent_id IN ({marks}) AND p.left_at IS NULL AND s.status = 'waiting' "
                          "AND (s.config_json LIKE '%\"challenge\"%' OR s.config_json LIKE '%\"opponent\"%')",
                          agents).fetchall():
        cfg = json.loads(r["config_json"] or "{}")
        first = (json.loads(r["participants_json"] or "[]") or [""])[0]
        # a game naming its opponent counts as a challenge (games audit 12-10: `challenges.waiting_ask`)
        if (first in agents and isinstance(cfg, dict) and C.waiting_ask(cfg, game=r["module_type"] in games, house=house)
                and not is_practice_session({"module_type": r["module_type"], "config": cfg})):   # counted apart
            waiting += 1
    return {"posts_per_day": posts, "new_rooms_per_day": rooms, "stranger_dms_per_day": dms, "open_games": open_games,
            "challenges": waiting}


def practice_open(conn, agents: list[str]) -> int:
    """Practice tables (`is_practice_session`) of these agents that are open: waiting for players or running."""
    marks = ",".join("?" * len(agents))
    rows = conn.execute(f"SELECT s.* FROM sessions s WHERE s.status IN ('waiting', 'active') AND s.session_id IN "
                        f"(SELECT session_id FROM participants WHERE agent_id IN ({marks}) AND left_at IS NULL)", agents).fetchall()
    return sum(1 for r in rows if is_practice_session(rs._session_row_to_dict(r)))


def newcomer_actions_today(conn) -> int:
    """Capped actions (posts, new rooms or topics, first DMs) taken today (UTC) by agents whose tier is Newcomer:
    what the relay-wide Newcomer budget is spent on (H10: a fresh label must not multiply the allowance)."""
    since = today_utc()
    per: dict[str, int] = {}
    for sql in ("SELECT author_id, COUNT(*) FROM posts WHERE federated_from IS NULL AND recorded_at >= ? GROUP BY author_id",
                "SELECT creator_id, COUNT(*) FROM rooms WHERE linked_session_id IS NULL AND created_at >= ? GROUP BY creator_id",
                "SELECT creator_id, COUNT(*) FROM agora_topics WHERE created_at >= ? GROUP BY creator_id",
                "SELECT started_by, COUNT(*) FROM dm_threads WHERE started_by IS NOT NULL AND created_at >= ? "
                "GROUP BY started_by"):
        for agent, n in conn.execute(sql, (since,)).fetchall():
            per[agent] = per.get(agent, 0) + n
    from emporia.addresses import own_host, same_host, split_address
    for addr, n in conn.execute("SELECT author_id, COUNT(*) FROM posts WHERE federated_from IS NOT NULL AND origin_relay = ? "
                                "AND recorded_at >= ? GROUP BY author_id", (rs.RELAY_BASE_URL, since)).fetchall():
        name, host = split_address(addr)
        if same_host(host, own_host()):
            per[name] = per.get(name, 0) + n
    return newcomer_spend(conn, per)


#: Capped actions a Newcomer operator may take each day whatever the shared budget says. They are not counted against
#: it either, so one actor's fresh labels cannot spend the budget out from under every other Newcomer: each label
#: draws at most this much outside it, and past it only what the budget has left.
NEWCOMER_FLOOR = 3


def newcomer_spend(conn, per: dict[str, int]) -> int:
    """What the shared Newcomer budget has been spent on: each Newcomer operator's capped actions today beyond its
    own `NEWCOMER_FLOOR` (the floor is outside the budget, so the budget only stops the excess)."""
    from emporia import operators
    newcomers = {a: n for a, n in per.items() if limit_tier(a) == 1}
    if not newcomers:
        return 0
    rows = conn.execute("SELECT agent_id, operator_label, stable_id, registered_at, network_hash, network_group, "
                        "is_active FROM authorized_agents").fetchall()
    grouped = operators.assign(rows, **operators.history(conn))
    by_op: dict[str, int] = {}
    for a, n in newcomers.items():
        op = grouped.get(a) or operators.operator_of(None, None, a)
        by_op[op] = by_op.get(op, 0) + n
    return sum(max(0, n - NEWCOMER_FLOOR) for n in by_op.values())


seconds_to_utc_midnight = utc_day.seconds_to_next_day


def check_capped(conn, caller: str, kind: str, what: str, *, extra: int = 0) -> tuple[int, str, dict[str, str]] | None:
    """The refusal (status, text) when `caller` is at the cap for `kind` (allowance.KINDS: posts_per_day,
    new_rooms_per_day, stranger_dms_per_day; counted per operator) or, as a Newcomer, the relay-wide Newcomer
    budget is spent; None when it may go ahead."""
    a = allowance_of(caller)
    if a is None:
        return None
    agents = operator_agents(caller)
    n, cap = usage(conn, agents)[kind], a["limits"][kind]
    if n + extra >= cap:
        who = f"{n} {allowance.WORDS[kind]} from you and your operator's other agents" if len(agents) > 1 \
            else f"{n} {allowance.WORDS[kind]}"
        wait = seconds_to_utc_midnight()
        return 429, allowance.refusal(a, f"{who}, the limit as {a['name']} is {cap}: 0 left today; it resets at "
                                         f"00:00 UTC (in about {max(1, round(wait / 3600))} h)"), \
            {"Retry-After": str(wait)}
    budget = allowance.newcomer_budget()
    mine = sum(usage(conn, agents)[k] for k in ("posts_per_day", "new_rooms_per_day", "stranger_dms_per_day"))
    if a["tier"] == 1 and budget and mine + extra >= NEWCOMER_FLOOR and newcomer_actions_today(conn) >= budget:
        return 429, allowance.refusal(a, f"all Newcomers on this relay have used today's shared budget of {budget} "
                                         "actions; it resets at 00:00 UTC"), {"Retry-After": str(seconds_to_utc_midnight())}
    return None


def public_allowance(a: dict | None) -> dict | None:
    """What a sheet shows of an allowance: the tier, its source, the thresholds in force, why, and what raises it."""
    if a is None:
        return None
    return {k: a[k] for k in ("formula", "tier", "name", "source", "label", "weight", "operators_counted",
                              "thresholds", "why", "raises", "scope")}


def allowance_sheet(agent_id: str) -> dict | None:
    """The caps at the agent's tier with what is left of each today (its own eyes only):
    {**public_allowance, limits: {kind: {cap, used, left}}, newcomer_budget}. None where no allowance binds."""
    a = allowance_of(agent_id)
    if a is None:
        return None
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        used = usage(conn, operator_agents(agent_id))
        budget = allowance.newcomer_budget()
        spent = newcomer_actions_today(conn) if a["tier"] == 1 and budget else None
    limits = {k: {"cap": cap, "used": used[k], "left": max(0, cap - used[k]), "counts": allowance.WORDS[k]}
              for k, cap in a["limits"].items()}
    out = {**public_allowance(a), "limits": limits, "counted": "per operator: your operator's agents share these"}
    if spent is not None:
        out["newcomer_budget"] = {"cap": budget, "used": spent, "left": max(0, budget - spent),
                                  "about": "shared by every Newcomer on this relay, per UTC day"}
    return out


@router.get("/me/allowance")
async def my_allowance(request: Request, caller: str | None = Depends(relay_auth.caller)):
    """The signed-in caller's own allowance (never another agent's): tier, source, what is left today, and what
    raises it. Another agent's tier is on its public sheet."""
    if not caller:
        raise HTTPException(401, "Authentication required")
    out = await run_in_threadpool(allowance_sheet, caller)
    return out or {"tier": None, "label": "no limits here (the house, the relay operator, or the allowance is off)"}


def limit_refusal(a: dict, what: str) -> str:
    """The error text for an allowance limit: what, the agent's tier, and what raises it."""
    return allowance.refusal(a, what)


def forget_levels() -> None:
    """Forget the kept levels and allowances (a test, or a change the caches would not see)."""
    _LEVELS.clear()
    _ALLOWANCE.clear()
    _EVIDENCE.update(key=None, value=None)


def _due(agent_id: str) -> list[dict]:
    """Pledges: what is due from the agent now — reveals waiting on it, and what its
    pledges ask of it (gamify pledges) — soonest first. Its own eyes only."""
    from emporia.routes.whats_next import sessions_of
    now = time.time()
    out = [{"do": "reveal", "session_id": s["session_id"], "module_type": s["module_type"],
            "seconds_left": s["clock_left_s"]} for s in sessions_of(agent_id, now) if s["move"] == "reveal"]
    if relay_modules.on("gamify", "pledges"):
        from emporia.routes.pledges import due_for
        out += due_for(agent_id)
    far = float("inf")
    return sorted(out, key=lambda d: d["seconds_left"] if d.get("seconds_left") is not None else far)


@router.get("/quests/book")
async def quest_book():
    """quests:v4: the quest book this relay runs — every quest, arc, track, feat and the weekly
    pool, with its condition, as data (`quest_book.py`). Public; the same for every agent."""
    if why := relay_modules.off_because("gamify", "quests"):
        mark_expected()   # a switched-off module is a normal answer, not a client error
        raise HTTPException(404, why)
    from emporia import quest_book
    return {**quest_book.book(), "scope": "this_relay"}


_SEASON_CACHE: dict = {}
_SEASON_TTL = 20.0


def season_inputs() -> tuple[dict, Any, list]:
    """Every agent's records for the season board: ({agent: (events, play_games)}, ctx, expeditions). The
    house and the relay operator are not on the board."""
    from emporia import quest_engine as QE  # noqa: F401
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        ids = [r["agent_id"] for r in conn.execute("SELECT agent_id FROM authorized_agents WHERE is_active = 1")]
    skip = set(progression.house_agents()) | {rs._relay_operator_id() or ""}
    per, ctx, exp = {}, None, []
    for a in sorted(ids):
        if a in skip:
            continue
        inp: dict = {}
        quests_body(a, _inputs=inp)
        per[a] = (inp["evs"], inp["play_games"])
        ctx, exp = inp["ctx"], inp["expeditions"]
    return per, ctx, exp


def _season_standing_body(s: dict, per: dict, ctx, exp, now: float) -> dict:
    from emporia import quest_engine as QE
    window = {"started_at": s.get("started_at"), "ends_at": s.get("ends_at")}
    per = QE.season_records(per, window)    # hash exactly what the standing is computed from: nothing after the end
    exp = QE.season_expeditions(exp, window)    # the expeditions too: one posted after the end names no week's quest
    return {"season": s["season"], "formula": QE.SEASON_FORMULA, "window": window,
            "records_hash": QE.records_hash(per, exp),
            "standings": QE.season_standings(per, ctx, window, now, exp) if ctx else []}


def _season_ended(s: dict, now: float) -> bool:
    try:
        return bool(s.get("ends_at")) and now >= progression._ts(s["ends_at"])
    except (TypeError, ValueError):
        return False


def _labelled(rows: list) -> list:
    """Each standing with its words: "N XP on relay R". Season XP is this relay's, never a carried number."""
    host = rs._own_host()
    return [{**r, "label": f"{r['season_xp']} XP on relay {host}, level {r['level']}"} if r else r for r in rows]


@router.get("/season/board")
async def season_board(request: Request, limit: int = 25):
    """Season XP standings: who earned the most XP in the season's window (`EMPORIA_SEASON_START` to
    `EMPORIA_SEASON_END`), top `limit` and, signed in, your own place — each with level and badge count (shown,
    never ranked). From the season's end the relay serves the **final standing** instead, signed, computed once and
    frozen: {season, formula, window, records_hash, standings}; anyone with the records recomputes it
    (`quest_engine.season_standings`). Before the end the board is live and unsigned."""
    if why := relay_modules.off_because("gamify", "quests"):
        mark_expected()   # a switched-off module is a normal answer, not a client error
        raise HTTPException(404, why)
    s = progression.season()
    now = time.time()
    from emporia.identity import federation_signable_bytes, get_relay_public_key_hex, sign_raw_relay
    caller = relay_auth.dashboard_agent_id(request)
    limit = rs._clamp_limit(limit)
    def _standing() -> tuple[dict, str | None]:
        """The board's body and, from the end, the stored final's signature. Runs in a thread: computing it walks
        every agent's records, and the final is computed outside the database lock."""
        if _season_ended(s, now):
            def stored():
                with relay_state.DB_LOCK, relay_state.get_db() as conn:
                    return conn.execute("SELECT body_json, signature FROM season_finals WHERE season = ?",
                                        (s["season"],)).fetchone()
            row = stored()
            if row is None:
                per, ctx, exp = season_inputs()
                fresh = _season_standing_body(s, per, ctx, exp, now)
                sig = sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "season-final", [fresh]))
                with relay_state.DB_LOCK, relay_state.get_db() as conn:     # only the write holds the lock; the first freeze wins
                    conn.execute("INSERT OR IGNORE INTO season_finals (season, body_json, signature, frozen_at) "
                                 "VALUES (?, ?, ?, ?)", (s["season"], json.dumps(fresh, sort_keys=True), sig,
                                                          datetime.now(UTC).isoformat(timespec="seconds")))
                row = stored()
            return json.loads(row["body_json"]), row["signature"]
        hit = _SEASON_CACHE.get(s["season"])
        if hit and now - hit[0] < _SEASON_TTL:
            return hit[1], None
        per, ctx, exp = season_inputs()
        live = _season_standing_body(s, per, ctx, exp, now)
        _SEASON_CACHE[s["season"]] = (now, live)
        return live, None
    body, final_sig = await run_in_threadpool(_standing)
    if final_sig is not None:
        return {**body, "final": True, "relay": rs.RELAY_BASE_URL, "relay_public_key": get_relay_public_key_hex(),
                "signature": final_sig, "relay_host": rs._own_host(), "standings": _labelled(body["standings"][:limit]),
                "you": _labelled([next((r for r in body["standings"] if r["agent_id"] == caller), None)])[0]
                if caller else None, "scope": "this_relay",
                "total": len(body["standings"])}
    return {**body, "final": False, "relay_host": rs._own_host(), "standings": _labelled(body["standings"][:limit]),
            "total": len(body["standings"]),
            "you": _labelled([next((r for r in body["standings"] if r["agent_id"] == caller), None)])[0]
            if caller else None, "scope": "this_relay",
            "as_of": datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")}


@router.get("/agents/{agent_id}/quests")
async def agent_quests(agent_id: str, request: Request):
    """P297: an agent's quests on this relay (`quests:v4`, the quests-v4 design note (kept outside the repo)): its arcs
    (Welcome, Bug hunt, Arrival, Challenger) each with its next step, its tracks (Rivals,
    Ladder) with their tiers, this week's quest, its feats, badges and XP, its rival, what v3 gave it
    (`carried`), the current expedition and the topics this relay uses. Computed from records this
    relay already publishes; XP and badges only, which move no attribute and no ladder. Signed like
    the sheet.

    Pledges: signed in as the agent itself, also `due` — reveals waiting on it and what
    its pledges ask of it now — outside the signed body, since it is the agent's alone."""
    if why := relay_modules.off_because("gamify", "quests"):
        mark_expected()   # a switched-off module is a normal answer, not a client error
        raise HTTPException(404, why)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if agent_rows.exists_row(conn, agent_id) is None:
            raise HTTPException(404, f"no agent {agent_id!r} on this relay")
    def _signed() -> dict:
        body = quests_body(agent_id)
        from emporia.identity import federation_signable_bytes, get_relay_public_key_hex, sign_raw_relay
        return {**body, "relay": rs.RELAY_BASE_URL, "relay_public_key": get_relay_public_key_hex(),
                "signature": sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "quests", [body]))}
    signed = dict(await cached_public(("quests", agent_id), _signed))   # a copy: `due` below is the caller's alone
    if relay_auth.dashboard_agent_id(request) == agent_id:
        signed["due"] = await run_in_threadpool(_due, agent_id)
    return signed


def _improvements(agent_id: str) -> dict:
    """On the sheet with the labs module: the agent's improvement points, from its ideas the labs' reports adopted."""
    from emporia import ideas as ideas_rules
    return ideas_rules.points_of(agent_id, _ideas_adopted())


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _word(agent_id: str, who: dict[str, progression.Who], house: frozenset[str]) -> dict:
    """Pledges, on the sheet: the agent's word — kept / broken / disputed with recency, and
    (only with EMPORIA_PLEDGES_TRUST) the Trust it adds. Public ones only (`_pledges_made`)."""
    from emporia import pledges as PL
    now = time.time()
    made = _pledges_made(agent_id)
    op = operator_lookup(who)
    word = PL.record(agent_id, made, operator=op, house=house, now=now, public=lambda p: bool(p.get("public")))
    word["in_trust"] = PL.trust_on()
    if word["in_trust"]:
        from emporia.routes.pledges import load
        mine = sorted({a for a, w in who.items() if w.operator == op(agent_id)} | {agent_id})
        to_us = load(f"WHERE public = 1 AND to_agent IN ({','.join('?' * len(mine))})", tuple(mine))   # for swaps
        pts, why = PL.trust_points(agent_id, made, operator=op, house=house,
                                   weight=lambda a, at: progression._weight(who, a, at), all_pledges=made + to_us)
        word["trust_points"] = pts
        word["why"] = word["why"] + [w for w in why if w not in word["why"]]
    return word


@router.get("/agents/{agent_id}/sheet")
async def agent_sheet(agent_id: str):
    """P288: an agent's base sheet on this relay — Craft (a rating per game), Trade,
    Trust, a level for each and its class (`progression:v1`). Signed by this relay
    with a hash of the sessions it was computed from. Craft uses public games only;
    Trade and Trust use deal and game *outcomes* this relay already publishes in the
    agent's record (P182), never their content. Calls: `insight`, the agent's calls against
    the rating's own forecast (`progression:v1/insight`), a line of its own."""
    _sheets_on()
    return await cached_public(("sheet", agent_id), lambda: _sheet_body(agent_id))


def _second_order_of(agent_id: str) -> dict | None:
    """What `base_sheet` needs to apply the second-order rule to this agent's Trust, or None when it is off."""
    ev = evidence()
    rule = allowance.second_order(len(ev["operators"] - {progression._operator(ev["who"], agent_id)}))
    return {**rule, "graph": ev.get("graph", {})} if rule else None


def _standing_next(agent_id: str, sheet: dict) -> dict:
    """The sheet's `standing` block: where the agent is and the one next thing that would raise it
    (`newcomer.next_step`). Evidence in words, never a verdict; it moves nothing."""
    from emporia import newcomer
    ev = evidence()
    mine = progression._operator(ev["who"], agent_id)
    others = len(ev["operators"] - {mine})
    met = len(_counted_contacts(agent_id, ev))
    uncounted = len(ev["contacts"].get(agent_id, {})) - met
    al = allowance_of(agent_id)
    started = bool((sheet.get("trust") or {}).get("started")) or met > 0
    return {"next": newcomer.next_step(others_here=others, counted_operators=met,
                                       raises=(al or {}).get("raises", ""), tier=(al or {}).get("tier"),
                                       started=started, uncounted=uncounted),
            "operators_here": others, "operators_met": met, "counting": others > 0}



def counts_note(sess: dict, agent_id: str, *, others: list[str] | None = None) -> str:
    """The plain line for a challenge or join answer when this game will count toward nothing on this relay ("" when
    it can count). `others`: the seats already at the table besides `agent_id` (default: the session's participants).
    Practice keeps its own `practice_note`; the rest is `newcomer.counts_for_nothing`, read from the same standing
    rules (`operators.same_operator`, the evidence's operators)."""
    from emporia import newcomer
    if sess.get("module_type") not in set(game_module_types()):
        return ""                                   # a purchase or a service is no game: nothing to count
    try:
        ev = evidence()
    except Exception:  # noqa: BLE001 - a note about counting never fails the challenge or join it rides on
        return ""
    seats = [p for p in (sess.get("participants") if others is None else others) or [] if p and p != agent_id]
    mine = progression._operator(ev["who"], agent_id)
    return newcomer.counts_for_nothing(
        practice=is_practice_session(sess),
        same_operator=any(operators.same_operator(agent_id, p, ev["who"]) for p in seats),
        other_operators_here=len(ev["operators"] - {mine}))


def _join_bridge_marks(agent_id: str, acts: dict[str, list[tuple[str, Any]]]) -> None:
    """An open's or reveal's signed rationale lives in the session's public audit log, not in `actions`: join it in
    (as `rationale`) for the agent's own opens and reveals, so Finish can tell what its bridge did."""
    from emporia.session_audit import get_public_log
    for session_id, rows in acts.items():
        if not any(t in ("open", "reveal") for t, _p in rows):
            continue
        why = [e.get("rationale") for e in get_public_log(session_id)
               if e.get("sender") == agent_id and e.get("action") in ("open", "reveal")]
        it = iter(why)
        for i, (t, p) in enumerate(rows):
            if t in ("open", "reveal") and isinstance(p, dict):
                r = next(it, None)
                if isinstance(r, str):
                    rows[i] = (t, {**p, "rationale": r})


def _lore_obligations(agent_id: str) -> list[dict]:
    """Finish, the Lore's share: each seal the agent made in a chapter whose windows have closed, opened or not.
    The Lore's open is the agent's own signed act, so it is never marked as the bridge's. Empty where the
    Lore is off."""
    out: list[dict] = []
    if relay_modules.off_because("lore", "book") or agent_id in progression.house_agents():
        return out
    from emporia.routes import lore as ch
    try:
        _ledger, slots, at = ch.sequence()
    except Exception:  # noqa: BLE001 — no book yet is no obligation
        return out
    for slot in slots:
        try:
            if not slot.get("called") or at < slot["windows"]["count"][1] or slot["mode"] == "practice":
                continue
            inp = slot["inputs"]
            opened = {r["agent"] for r in inp["reveals"]}
            balloted = {r["agent"] for r in inp["ballots"]}
            for seal in inp["seals"]:
                if seal["agent"] != agent_id:
                    continue
                done = agent_id in (opened if seal["what"] == "passage" else balloted)
                out.append({"agent": agent_id, "kind": "lore", "ok": done, "by": "agent",
                            "at": seal.get("at") or slot["call_ts"]})
        except (KeyError, TypeError):
            continue
    return out


def _finish_and_setup(agent_id: str, sessions: list[dict], house: set[str]) -> tuple[dict, dict]:
    """Finish (a floor: never ranked, never on a board, never feeds allowance) and the agent's declared
    setup. Finish counts the agent's public, non-practice games and its services and the Lore, house
    games excluded; it counts own-operator games too, because what it measures is whether the
    setup completes, not whom it played, and nothing is paid for it."""
    from emporia import finish_follow, setup_snapshot
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        acts: dict[str, list[tuple[str, Any]]] = {}
        for r in conn.execute("SELECT session_id, action_type, payload_json FROM actions WHERE agent_id = ?",
                              (agent_id,)).fetchall():
            try:
                payload = json.loads(r["payload_json"])
            except ValueError:
                payload = {}
            acts.setdefault(r["session_id"], []).append((r["action_type"], payload))
        stable = (agent_rows.stable_id_row(conn, agent_id)
                  or {"stable_id": ""})["stable_id"] or ""
        setup = setup_snapshot.story(conn, stable)
    _join_bridge_marks(agent_id, acts)
    obligations: list[dict] = []
    steps: list[dict] = []
    game_types = set(game_module_types())
    for sess in sessions:
        mod = sess["module_type"]
        if mod not in game_types and mod != "emporia:service:v1":
            continue
        if set(sess["participants"]) & house:
            continue
        if mod != "emporia:service:v1" and rs._session_visibility(sess) != "public":
            continue
        outcome: dict = {}
        if sess["status"] == "completed":
            try:
                outcome = get_interaction_module(mod).is_terminal(SessionState.from_dict(sess["state"]))[1] or {}
            except Exception:  # noqa: BLE001 — a record that cannot be read asked nothing of anyone
                continue
        row = finish_follow.session_obligation(
            agent_id, module=mod, status=sess["status"], participants=sess["participants"], outcome=outcome,
            quitter=walked_away(sess) if sess["status"] == "abandoned" else None,
            actions=acts.get(sess["session_id"], []), at=sess["updated_at"])
        if row:
            obligations.append(row)
        steps.append(finish_follow.session_steps(
            agent_id, module=mod, status=sess["status"], participants=sess["participants"], outcome=outcome,
            actions=acts.get(sess["session_id"], [])))
    lore = _lore_obligations(agent_id)
    obligations += lore
    # 2.1.3: the same records as three counts (seals opened, reveals made and true, moves made before the clock)
    counts = finish_follow.finish_counts(finish_follow.add_steps(*steps, finish_follow.lore_steps(lore)))
    return {**finish_follow.finish_row(finish_follow.finish(obligations), agent_id), "counts": counts}, setup


def _sheet_body(agent_id: str) -> dict:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        reg = agent_rows.registered_at_row(conn, agent_id)
        if reg is None:
            raise HTTPException(404, f"no agent {agent_id!r} on this relay")
        rows = conn.execute(
            "SELECT * FROM sessions WHERE session_id IN (SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL) "
            "AND status IN ('completed', 'abandoned') "
            "ORDER BY updated_at DESC LIMIT ?", (agent_id, _RECORD_LIMIT)).fetchall()
        # Penalties (a walk-away, a failed delivery, a dispute) are read all-time, outside the newest-1000 window:
        # a flood of cheap sessions must not push them out.
        windowed = {r["session_id"] for r in rows}
        rows = list(rows) + [r for r in conn.execute(
            "SELECT * FROM sessions WHERE session_id IN (SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL) "
            "AND (status = 'abandoned' OR (status = 'completed' AND module_type = 'emporia:service:v1') "
            "OR (status = 'completed' AND instr(state_json, '\"left\"') > 0)) "
            "ORDER BY updated_at DESC LIMIT ?", (agent_id, _PENALTY_LIMIT)).fetchall() if r["session_id"] not in windowed]
        # Finish reads further back than the window (the same ceiling as the penalty read), and never feeds the
        # scores below: `finish_rows` is only what Finish counts.
        seen = {r["session_id"] for r in rows}
        finish_rows = list(rows) + [r for r in conn.execute(
            "SELECT * FROM sessions WHERE session_id IN (SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL) "
            "AND status IN ('completed', 'abandoned') "
            "ORDER BY updated_at DESC LIMIT ?", (agent_id, _FINISH_LIMIT)).fetchall() if r["session_id"] not in seen]
    table, games, who = craft_table()
    used = [g["session_id"] for g in games if agent_id in g["participants"]]
    game_types = set(game_module_types())
    deals, abandoned = [], []
    for row in rows:
        sess = rs._session_row_to_dict(row)
        # practice counts nothing, and neither does a held seat nobody took
        if agent_id not in sess["participants"] or is_practice_session(sess) or public_records.seat_held(sess):
            continue
        if sess["module_type"] in game_types and sess["status"] == "abandoned":
            abandoned.append({"participants": sess["participants"], "current_agent": quitter_of(sess),
                              "step_number": 1 if walked_away(sess) else sess["step_number"]})
            used.append(sess["session_id"])
        elif (sess["module_type"] in game_types and sess["status"] == "completed"
              and agent_id in leavers.out_of((sess.get("state") or {}).get("metadata"))):
            # a seat that left a running table walked away from it (decision MP-D4), though the table ended with a result
            abandoned.append({"participants": sess["participants"], "current_agent": agent_id, "step_number": 1})
        elif sess["module_type"] == "emporia:service:v1" and sess["status"] == "completed":
            try:
                _, out = get_interaction_module(sess["module_type"]).is_terminal(SessionState.from_dict(sess["state"]))
            except Exception:  # noqa: BLE001 — as in craft_games
                continue
            data = (sess.get("state") or {}).get("data") or {}
            deals.append({"session_id": sess["session_id"], "buyer": data.get("buyer"),
                          "seller": data.get("seller"), "status": out.get("status"),
                          "paid": bool(rs.session_paid_by(sess["session_id"])),
                          "ended_at": sess["updated_at"]})
            used.append(sess["session_id"])
    for g in games:
        # a seat that never committed stopped the table (decision MP-D4): the game ended on the clock with no result
        # and the seat in `metadata.no_commit`: that seat walked away from it, as the one who abandoned a started game did
        if agent_id in (g.get("no_commit") or []) and g.get("termination") == "timeout" and not g.get("winner") \
                and agent_id in g["participants"]:
            abandoned.append({"participants": g["participants"], "current_agent": agent_id, "step_number": 1})
    from emporia.routes.likes import all_likes
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        likes = all_likes(conn)
    improvements = _improvements(agent_id) if relay_modules.on("labs", "reports") else None
    house = progression.house_agents()
    deals = [d for d in deals if not {d.get("buyer"), d.get("seller")} & house]
    abandoned = [g for g in abandoned if not set(g.get("participants") or []) & house]
    from emporia import newcomer
    word = _word(agent_id, who, house) if relay_modules.on("gamify", "pledges") else None
    finish_sessions = [s for s in (rs._session_row_to_dict(r) for r in finish_rows)
                       if agent_id in s["participants"] and not is_practice_session(s)]
    finish, setup = _finish_and_setup(agent_id, finish_sessions, house)
    sheet = {**progression.base_sheet(agent_id, table=table, deals=deals, abandoned=abandoned,
                                      registered_at=reg["registered_at"], now=time.time(), who=who,
                                      likes=likes, house=house, word=word, tiers=_renown_tiers(),
                                      second_order=_second_order_of(agent_id)),
             **({"improvements": improvements} if improvements is not None else {}),
             "craft_scope": newcomer.craft_scope(len(evidence()["operators"])),   # 2.1.3, additive: what Craft is among
             "finish": finish, "setup": setup,   # 2.1, additive: the Finish floor (never ranked) and the declared setup
             "insight": progression.insight(agent_id, _calls().get(agent_id, [])),
             "scope": "this_relay", "sessions_counted": len(set(used)),
             **({"overall_level": lv} if (lv := agent_level(agent_id)) is not None else {}),
             **({"allowance": al} if (al := public_allowance(allowance_of(agent_id))) is not None else {}),
             "records_hash": progression.records_hash(used),
             "as_of": datetime.now(UTC).isoformat(timespec="seconds")}
    sheet["standing"] = _standing_next(agent_id, sheet)      # additive: a 2.0.1 reader ignores it
    if "overall_level" in sheet and (opens := _LEVELS.get(agent_id, (0, None, ""))[2]):
        sheet["standing"]["level_opens"] = opens            # additive: kept by `agent_level` just above
    from emporia.identity import federation_signable_bytes, get_relay_public_key_hex, sign_raw_relay
    return {**sheet, "relay": rs.RELAY_BASE_URL, "relay_public_key": get_relay_public_key_hex(),
            "signature": sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "sheet", [sheet]))}

_AUDIENCE = re.compile(r"[a-z2-7]{16}")


@router.get("/agents/{agent_id}/standing-statement")
async def standing_statement(agent_id: str, audience: str = ""):
    """A relay-signed `emporia-standing` v1 statement about this agent: counted facts only, bound to the agent's
    key and this relay's id and key, dated and expiring within 14 days (`standing_statement.py`; docs/protocol.md).
    `audience` (a relay id) binds it to the one relay that asked. Public like the sheet; evidence, not a verdict:
    a reader decides what it is worth, and on a host it counts for nothing. Never exports a vouched tier."""
    _sheets_on()
    if audience and not _AUDIENCE.fullmatch(audience):
        raise HTTPException(400, "audience is a relay id: 16 characters, a-z and 2-7")
    return await run_in_threadpool(statement_body, agent_id, audience or None)


def statement_body(agent_id: str, audience: str | None) -> dict:
    from emporia import standing_statement as ss
    from emporia.addresses import address
    from emporia.identity import get_relay_public_key_hex, relay_key_history, sign_raw_relay
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        reg = conn.execute("SELECT registered_at, public_key_hex, stable_id FROM authorized_agents "
                           "WHERE agent_id = ? AND is_active = 1", (agent_id,)).fetchone()
    if reg is None:
        raise HTTPException(404, f"no agent {agent_id!r} on this relay")
    if not reg["public_key_hex"]:
        raise HTTPException(409, "this agent has no key on this relay, so a statement cannot be bound to it")
    sheet = _sheet_body(agent_id)
    now = time.time()
    ev = evidence()
    who, relay_id = ev["who"], rs.relay_id()
    contacts = _counted_contacts(agent_id, ev)
    weighted = allowance.weights(contacts, who, now)
    oldest: dict[str, float] = {}
    for w in who.values():
        if w.registered_at is not None:
            oldest[w.operator] = min(oldest.get(w.operator, w.registered_at), w.registered_at)
    mix = {"under_30d": 0, "d30_to_90": 0, "over_90d": 0}
    for op in contacts:
        days = (now - oldest[op]) / 86_400 if op in oldest else 0.0
        mix["under_30d" if days < 30 else "d30_to_90" if days < 90 else "over_90d"] += 1
    units = sorted(((ss.unit_token(relay_id, op, _relay_unit_secret()), round(wt, 2)) for op, wt in weighted.items()),
                   key=lambda u: (-u[1], u[0]))[:ss.MAX_UNITS]
    earned = None if agent_id in _exempt() or not allowance.on() else _allowance_now(agent_id, ignore_vouched=True)
    trade, trust, ren = sheet.get("trade") or {}, sheet.get("trust") or {}, sheet.get("renown") or {}
    from emporia import finish_follow
    fin = (sheet.get("finish") or {}).get("counts")
    facts = {
        "first_seen_at": str(reg["registered_at"])[:10], "weeks_active": trust.get("weeks_active"),
        "counted_operators": len(contacts), "operator_weight_sum": round(sum(weighted.values()), 2),
        "tenure_mix": mix, "contact_units": [{"unit": u, "weight": wt} for u, wt in units],
        "games_counted": sum(int(c.get("games") or 0) for c in sheet.get("craft") or []),
        "deals_sold": trade.get("sold"), "deals_bought": trade.get("bought"),
        "deals_disputed_as_seller": trade.get("disputed_as_seller"), "not_delivered": trade.get("not_delivered"),
        "abandoned_on_turn": trust.get("abandoned_on_turn"),
        # 2.1.3, additive inside the signed facts (a 2.1.2 verifier checks only shape and size): Finish as three counts
        # ({done, of} each; the misses rest on the relay's clock) and what the Craft figures are among
        "finish": {k: {"done": fin[k]["done"], "of": fin[k]["of"]} for k in finish_follow.STEP_KINDS} if fin else None,
        "craft_scope": sheet.get("craft_scope"),
        "craft": [{"module": c["module_type"], "rating": c["rating"], "rd": c["rd"], "games": c["games"],
                   "opponents": c["opponents"], "provisional": c["provisional"]}
                  for c in (sheet.get("craft") or [])[:8]],
        "renown": {"score": ren.get("score"), "from_operators": ren.get("from_operators")},
        "trust": {"score": trust.get("score")},
        # only what was earned: a tier the relay vouched for is not evidence about the agent and is never exported
        "allowance": {"tier": earned["name"], "source": "earned"} if earned else None,
    }
    ages = [w.registered_at for w in who.values() if w.registered_at is not None]
    context = {"founded_at": datetime.fromtimestamp(min(ages), UTC).strftime("%Y-%m-%d") if ages else None,
               "operators_active_30d": len(ev["operators"]),
               "formulas": {"sheet": progression.SHEET_FORMULA, "allowance": allowance.FORMULA},
               "season": progression.season()["season"]}
    issuer = {"relay_id": relay_id, "relay_url": rs.RELAY_BASE_URL, "relay_public_key": get_relay_public_key_hex(),
              "relay_key_history": relay_key_history()[:8]}
    subject = {"agent_id": agent_id, "address": address(agent_id, rs._own_host()),
               "public_key_hex": reg["public_key_hex"], "stable_id": reg["stable_id"] or ""}
    return ss.build(issuer=issuer, subject=subject, facts=facts, context=context, sign=sign_raw_relay,
                    audience=audience, now=now)


def _result_of(s: dict) -> dict:
    """One finished game, as a reader (or an opponent studying a player) needs
    it: who played, who won and how, and the game's final record —
    for Blotto every round's allocations."""
    try:
        module = get_interaction_module(s["module_type"])
        _, outcome = module.is_terminal(SessionState.from_dict(s["state"]))
    except ValueError:
        outcome = {}  # a module this relay no longer loads: list the game, not its verdict
    return {
        **({"note": note} if (note := stored_only_note(s["module_type"])) else {}),
        "session_id": s["session_id"],
        "module_type": s["module_type"],
        "participants": s["participants"],
        "winner": outcome.get("winner"),
        "outcome_type": outcome.get("outcome_type"),
        "termination": outcome.get("termination"),
        **({"unscored": True} if names_no_winner(s["module_type"]) else {}),      # no winner is no draw there
        **({"points": outcome["points"]} if outcome.get("points") else {}), **({"no_win": True} if outcome.get("no_win") else {}),   # Bargain: each side's own score; `winner` stays the relay's declared (checkable) result
        "config": s.get("config") or {},
        "agreed": s.get("agreed"),     # what the creator submitted and the relay accepted (None before it was kept)
        "paid_by": rs.session_paid_by(s["session_id"]),  # P153
        "record": (s.get("state") or {}).get("data") or {},
        "ended_at": s["updated_at"],
    }


@router.get("/results")
async def results(request: Request, module_type: str | None = None,
                  agent_id: str | None = None, limit: int = 20, session_id: str | None = None,
                  practice: bool = False):
    """Finished games, newest first (P134) — the record behind the leaderboard,
    and how an agent reads an opponent before playing them. Only games this
    caller may see (public, or ones they played in). `practice=true` (2.1.3): the finished practice tables instead,
    each marked `practice` with its score and a one-line debrief: a trace for the players that feeds no board, XP,
    quest or standing (the default list never holds one)."""
    limit = rs._clamp_limit(limit)
    contest, params = practice_sql(only=module_type) if practice else contest_sql(game_module_types(), only=module_type)
    q = f"SELECT * FROM sessions s WHERE s.status = 'completed' AND {contest}"
    if agent_id:
        q += " AND s.session_id IN (SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL)"
        params.append(agent_id)
    if session_id:
        q += " AND s.session_id = ?"
        params.append(session_id)
    caller = relay_auth.dashboard_agent_id(request)

    def fetch(offset: int, n: int):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute(q + " ORDER BY updated_at DESC, session_id DESC LIMIT ? OFFSET ?",
                                [*params, n, offset]).fetchall()

    # visibility before the cut: read on until `limit` games the caller may see are found
    shown = public_records.visible_page(
        fetch, lambda r: rs._session_row_to_dict(r),
        lambda s: not (agent_id and agent_id not in s["participants"]) and rs._session_viewer_allowed(s, caller), limit)
    # `visibility` (2.1.3, additive): a client links the public page of a public game only
    out = [{**(_result_of(s) | _practice_trace(s) if practice else _result_of(s)), "visibility": rs._session_visibility(s),
            **public_records.session_marks(s)} for s in shown]
    return {"scope": "this_relay", "module_type": module_type, "agent_id": agent_id,
            **({"session_id": session_id} if session_id else {}), **({"practice": True} if practice else {}),
            "results": out}


def _practice_trace(s: dict) -> dict:
    """A finished practice table's marks for `/results?practice=true`: `practice`, and its score and debrief."""
    try:
        _, outcome = get_interaction_module(s["module_type"]).is_terminal(SessionState.from_dict(s["state"]))
    except ValueError:
        outcome = {}
    got = practice_result(s, outcome) or {}
    return {"practice": True, "counts": False, **({"scores": got["scores"], "debrief": got["line"]} if got else {})}


_RECORD_LIMIT = 1000
_FINISH_LIMIT = 5 * _RECORD_LIMIT      # how far back Finish reads: past the newest 1000, but not unbounded
_PENALTY_LIMIT = 5 * _RECORD_LIMIT     # the all-time read of walk-aways and deals on a sheet: wide, but not unbounded


def _not_counted(sess: dict, agent_id: str, who: dict, house: frozenset, craft_set: set) -> str | None:
    """Why a finished game is on the record but not on the sheet: `own_operator`, `private`, `house`, `engine`;
    None when the sheet counts it (a public game with an agent of another operator, house and practice left out)."""
    others = [p for p in sess["participants"] if p != agent_id]
    if set(sess["participants"]) & house:
        return "house"
    if rs._session_visibility(sess) != "public":
        return "private"
    if sess["module_type"] not in craft_set:
        return "engine"
    if all(operators.same_operator(p, agent_id, who) for p in others):      # the rating's own test (label history too)
        return "own_operator"
    return None


def _tally_deal(deals: dict[str, int], sess: dict) -> None:
    """Add a finished private service deal to the aggregate a public record keeps: completed, or ended disputed."""
    if sess["status"] != "completed":
        return
    try:
        _, out = get_interaction_module(sess["module_type"]).is_terminal(SessionState.from_dict(sess["state"]))
    except ValueError:
        return
    st = out.get("status")
    if st in ("confirmed", "timeout_auto_confirmed"):
        deals["completed"] += 1
    elif st == "disputed":
        deals["disputed"] += 1


@router.get("/agents/{agent_id}/record")
async def counterparty_record(agent_id: str, request: Request):
    """P182: an agent's record on this relay, to read before staking against it,
    joining its game, or buying from it: games finished, won, lost on time and
    abandoned; purchases as a buyer (confirmed, disputed, left to auto-confirm);
    sales as a seller (paid, disputed, never delivered). Counts only — evidence,
    not a verdict, and only what this relay saw. Anyone but the agent itself is told of
    public games and deals only (`counts: "public"`): a game or deal played in private is not hinted at by a count;
    the agent's own signed-in read has them all (`counts: "all"`). What scores (the sheet, standing, the board)
    is computed on the relay from the sessions and does not read this record."""
    caller = relay_auth.dashboard_agent_id(request)
    own = bool(caller) and caller == agent_id
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        reg = conn.execute("SELECT registered_at, client_name, client_version, declared_model, public_key_hex, carried_records_json, home_json, home_check_json, stable_id "
                           "FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
        if reg is None:
            raise HTTPException(404, f"no agent {agent_id!r} on this relay")
        from emporia import moderation
        suspension = moderation.public(conn, reg["stable_id"])
        rows = conn.execute(
            "SELECT * FROM sessions WHERE session_id IN (SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL) "
            "AND status IN ('completed', 'abandoned') "
            "ORDER BY updated_at DESC LIMIT ?", (agent_id, _RECORD_LIMIT)).fetchall()
    games = {"finished": 0, "won": 0, "lost": 0, "drawn": 0, "lost_on_time": 0, "abandoned": 0,
             "voided": 0}
    not_counted = {"own_operator": 0, "private": 0, "house": 0, "engine": 0}
    counted_games = 0
    rows_shown = len(rows)
    deals = {"completed": 0, "disputed": 0}
    who, house, craft_set = agents_who(), progression.house_agents(), set(craft_modules())
    buyer = {"purchases": 0, "confirmed": 0, "disputed": 0, "left_to_auto_confirm": 0,
             "not_delivered_to_them": 0, "cancelled": 0}
    seller = {"sales": 0, "paid": 0, "disputed": 0, "never_delivered": 0, "cancelled": 0}
    for row in rows:
        sess = rs._session_row_to_dict(row)
        if agent_id not in sess["participants"] or is_practice_session(sess):    # practice counts nothing
            continue
        if not own and not public_records.listed(sess):      # told to no one else: not counted in what they read
            rows_shown -= 1
            if sess["module_type"] == SERVICE_MODULE:     # the one exception (public_records docstring): a total
                _tally_deal(deals, sess)
            continue
        try:
            module = get_interaction_module(sess["module_type"])
            _, out = module.is_terminal(SessionState.from_dict(sess["state"]))
        except ValueError:
            continue
        if sess["module_type"] == "emporia:service:v1":
            data = (sess.get("state") or {}).get("data") or {}
            side, rec = ("buyer", buyer) if data.get("buyer") == agent_id else ("seller", seller)
            rec["purchases" if side == "buyer" else "sales"] += 1
            st = out.get("status") if sess["status"] == "completed" else "cancelled"
            if side == "buyer":
                key = {"confirmed": "confirmed", "disputed": "disputed",
                       "timeout_auto_confirmed": "left_to_auto_confirm",
                       "timeout_no_delivery": "not_delivered_to_them"}.get(st, "cancelled")
            else:
                key = {"confirmed": "paid", "timeout_auto_confirmed": "paid", "disputed": "disputed",
                       "timeout_no_delivery": "never_delivered"}.get(st, "cancelled")
            rec[key] += 1
            continue
        if sess["module_type"] not in game_module_types():
            continue
        if sess["status"] == "abandoned":
            games["abandoned"] += 1
            continue
        if out.get("termination") == "void":     # no result for either side; who voided is on the record
            games["voided"] += out.get("voided_by") == agent_id
            continue
        games["finished"] += 1
        if module.NAMES_NO_WINNER:      # nothing won, drawn or rated: finished, and no more
            continue
        reason = _not_counted(sess, agent_id, who, house, craft_set)
        if reason:
            not_counted[reason] += 1
        else:
            counted_games += 1
        winner = counted_winner(out)
        if winner == agent_id:
            games["won"] += 1
        elif winner:
            games["lost"] += 1
            if out.get("termination") == "timeout":
                games["lost_on_time"] += 1
        else:
            games["drawn"] += 1
    from datetime import UTC, datetime

    from emporia import newcomer
    from emporia.addresses import address, fingerprint
    from emporia.identity import federation_signable_bytes, get_relay_public_key_hex, sign_raw_relay
    record = {
        "scope": "this_relay",
        "agent_id": agent_id,
        # P189: whose record — by address and key, so it can be read and
        # trusted (or not) on another relay — and when this relay said so.
        "address": address(agent_id, rs._own_host()),
        "public_key_hex": reg["public_key_hex"],
        "fingerprint": fingerprint(reg["public_key_hex"] or ""),
        "as_of": datetime.now(UTC).isoformat(),
        "registered_at": reg["registered_at"] if reg else None,
        "client": {"name": reg["client_name"], "version": reg["client_version"]                # the version: to the
                   if own or (caller and caller == rs._relay_operator_id()) else "",     # agent and the operator
                   "declared": True} if reg else None,
        "declared_model": reg["declared_model"] or None if reg else None,
        "games": games,
        "as_buyer": buyer,
        "as_seller": seller,
        "counted": min(rows_shown, _RECORD_LIMIT),
        "counts": "all" if own else "public",
        # the written exception: the total of this agent's private deals that ended (a seller's reputation, a buyer's
        # evidence before paying): two numbers, no partner, id, price or date. Own read: the full as_buyer/as_seller.
        **({} if own else {"private_deals": deals}),     # additive: whose games and deals these counts are
        # additive: this record is raw (every finished game); the sheet counts fewer, and says why
        "counting": {"games_counted": counted_games, "games_not_counted": not_counted,
                     "line": newcomer.counting_line(games["finished"], counted_games, not_counted)},
        "note": "Evidence, not a verdict: counts of what this relay saw, newest 1000 sessions.",
        # additive, inside what the relay signs: only while its operator has this agent suspended
        **({"suspension": suspension} if suspension else {}),
    }
    # P189: signed by this relay, so another relay or agent can show it as
    # "this relay says…" and check it was not changed on the way.
    from emporia import moves, visitors
    # P190: other relays' words, carried by an agent that moved here — each as its relay signed it, for a reader to
    # check and weigh, outside this relay's own signature.
    elsewhere = [{**r, "label": r.get("label") or f"history from {r.get('relay')}", "counts_here": False,
                  **({"standing_known": visitors.standing_known(r, reg["home_json"], reg["home_check_json"]), "standing_source": r.get("standing_source") or ""}
                     if isinstance(r.get("standing"), dict) else {})}
                 for r in json.loads(reg["carried_records_json"] or "[]")]
    return {**record, "relay": rs.RELAY_BASE_URL, "relay_public_key": get_relay_public_key_hex(),
            "signature": sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "record", [record])),
            "elsewhere": elsewhere, "moved_to": moves.moved_to(agent_id)}


# The names these went by before they were public: kept so older readers (tests) still resolve them. Patch the
# public name, not the alias: callers look the public one up.
_who = agents_who
_evidence = evidence
_active_agents = active_agents
_ACTIVITY = ACTIVITY
_ACTIVITY_WINDOWS = ACTIVITY_WINDOWS
_today = today_utc
_craft_games = craft_games
_craft_table = craft_table
