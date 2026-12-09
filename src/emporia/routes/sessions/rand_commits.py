"""`emporia:rand:v1`: a player's commitment, the recorded result and the beacon draw. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from emporia import beacon_clock
from emporia import relay_server as rs
from emporia import attempt_store
from emporia import translog
from emporia.routes import beacon as beacon_route
from emporia.module_sdk import (
    SessionState,
)


def _seen_differs(held: dict[str, Any], seat: int, seen: str) -> bool:
    """Whether a signed `seen` is not `rand.seen_hash` of the commitments this relay holds for the seats before
    `seat` (`held`: the table's stored commitments, by agent)."""
    from emporia import rand
    return seen != rand.seen_hash(held.values(), seat)


def _take_rand_commit(session_id: str, agent_id: str, seat: int, commit: dict[str, Any] | None,
                      seen: dict[str, Any] | None = None, held: dict[str, Any] | None = None) -> dict[str, Any]:
    """`emporia:rand:v1`: a player's signed commitment `sha256(s || nonce)` and the drand round it
    names, with its create or join. The relay checks the shape, the signature and the round rule
    (at least 10 rounds after the signing time) and stores it; it never sees the secret. `seen`
    (`rand_seen`, optional) is the player's signed word of the commitments already in: kept with the
    commitment once its signature verifies and it names the commitments held here for the earlier seats
    (`held`). A statement that disagrees with the table is refused, not stored: kept, it would stop the game
    for every other player's client. That is the relay declining an inconsistent statement, never vouching for
    the set: the players' clients and `verify` still check it against what they are shown."""
    from emporia import rand, wire
    from emporia.routes.agents import _signed_at
    c = commit if isinstance(commit, dict) else {}
    if not c:
        raise HTTPException(400, ("this game draws from the randomness service: carry rand_commit "
                                  "{hash, beacon_round, at, signature} - a commitment sha256(s || nonce) to a "
                                  "secret you keep, naming a drand round (your Emporia tools add it)"))
    if set(c) != {"hash", "beacon_round", "at", "signature"} or not rand.is_hex(c["hash"], 32) \
            or not isinstance(c["at"], str) or not isinstance(c["signature"], str):
        raise HTTPException(400, "rand_commit is {hash: 64 hex, beacon_round: int, at: ISO time, signature}")
    _signed_at(c["at"])
    why = rand.commit_round_problem(c["at"], c["beacon_round"])
    if why:
        raise HTTPException(400, why)
    # The relay's own clock too: a backdated `at` must not let a commitment name a round already published. The
    # clock is the beacon-corrected one: a relay whose clock runs slow would take a round that is already out.
    why = rand.relay_clock_problem(c["beacon_round"], beacon_clock.now())
    if why:
        raise HTTPException(400, why)
    if seen is not None:
        if not isinstance(seen, dict) or set(seen) != {"seen", "signature"} or not rand.is_hex(seen["seen"], 32) \
                or not isinstance(seen["signature"], str):
            raise HTTPException(400, "rand_seen is {seen: 64 hex, signature}: the commitments already in, as your "
                                     "Emporia tools sign them with your own (or leave it out)")
        # Before the signatures: a seat taken or given up since the joiner read the table changes the seat its
        # commitment names too, so the plain answer is "the table changed", not a signature that does not verify.
        if _seen_differs(held or {}, seat, seen["seen"]):
            raise HTTPException(409, {"code": wire.ERR_TABLE_CHANGED, "message": (
                f"rand_seen does not name the commitments this table holds ahead of seat {seat}: the table "
                "changed since you read it. Read it and join again (nothing was seated)")})
    if not rs.AGENT_REGISTRY.verify_signature(agent_id, wire.signed_rand_commit_payload(
            session_id, rs.AGENT_REGISTRY.get_stable_id(agent_id) or "", seat, c["hash"], c["beacon_round"],
            c["at"]), c["signature"]):
        raise HTTPException(403, "rand_commit's signature does not verify over this game, seat and your key")
    kept = {}
    if seen is not None:
        if not rs.AGENT_REGISTRY.verify_signature(agent_id, wire.signed_rand_seen_payload(
                session_id, rs.AGENT_REGISTRY.get_stable_id(agent_id) or "", seat, c["hash"], seen["seen"]),
                seen["signature"]):
            raise HTTPException(403, "rand_seen's signature does not verify over this game, seat, commitment "
                                     "and your key")
        kept = {"seen": seen["seen"], "seen_signature": seen["signature"]}
    return {"seat": seat, "stable_id": rs.AGENT_REGISTRY.get_stable_id(agent_id) or "",
            **{k: c[k] for k in ("hash", "beacon_round", "at", "signature")}, **kept}


def _take_join_commit(session_id: str, agent_id: str, participants: list[str], r: dict[str, Any],
                      commit: dict[str, Any] | None, seen: dict[str, Any] | None = None) -> dict[str, Any]:
    """A joiner's commitment, for the next seat; refused when the seats already signed are out of order."""
    from emporia import rand_game
    if r.get("commits") and (why := rand_game.seat_problem(participants, r["commits"])):
        raise HTTPException(409, f"this table's seats are out of order ({why}): ask its creator to abandon it")
    return _take_rand_commit(session_id, agent_id, len(participants), commit, seen, r.get("commits") or {})


def _record_rand_commits(session_id: str, config: dict[str, Any]) -> None:
    """Keep each player's signed commitment as a row, so it is logged like every other signed act."""
    with rs.DB_LOCK, rs.get_db() as conn:
        for agent, c in (((config or {}).get("rand") or {}).get("commits") or {}).items():
            conn.execute("INSERT OR IGNORE INTO rand_commits (session_id, agent_id, seat, hash, beacon_round, at, "
                         "signature) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (session_id, agent, c["seat"], c["hash"], c["beacon_round"], c["at"], c["signature"]))


def _record_rand_result(session_id: str, outcome: Any) -> None:
    """How a game that drew from the beacon ended: logged, with the round and its signature."""
    s = rs.load_session(session_id)
    if s is None or not isinstance(outcome, dict):
        return
    data = (s.get("state") or {}).get("data") or {}
    r = data.get("rand") or {}
    r = {**r, "round": r.get("round") or data.get("weights_round")}     # dealt Blotto names its round at creation
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO rand_results (session_id, beacon_round, beacon_signature, termination, "
                     "winner, outcome_hash, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (session_id, int(r.get("round") or 0), r.get("beacon_sig") or "",
                      str(outcome.get("termination") or ""), outcome.get("winner") or "",
                      translog.content_hash(json.dumps(outcome, sort_keys=True, default=str)),
                      datetime.now(UTC).isoformat()))


async def _with_beacon(module, session_id: str, state: SessionState) -> SessionState:
    """`state` with the drand round(s) the module needs now, once published and verified (the relay is a
    cache: every client checks the same signature). `module.with_beacon` stores each; a module that draws
    per turn may name a further round once one is stored, so this asks again (at most 3 rounds).
    Unchanged when not needed or not there."""
    seen: set[int] = set()
    for _ in range(3):
        rnd = module.beacon_round(state)
        if rnd is None or rnd in seen:
            break
        seen.add(rnd)
        sig = await run_in_threadpool(beacon_route.signature, rnd)
        if not sig:
            break
        state = module.with_beacon(state, rnd, sig)
    return state


#: A table's round is read into the relay's cache when it is published (`keep_round`): this many tries, this far
#: apart, once the round is due. drand serves a round within a second or two of its time.
KEEP_ROUND_TRIES, KEEP_ROUND_WAIT_S = 15, 2.0
_KEEPING: set[asyncio.Task] = set()


async def keep_round(rnd: int, sleep=asyncio.sleep) -> bool:
    """Read drand round `rnd` into this relay's cache once it is published, and say whether it got it. The cache
    only (`beacon_rounds`, what `GET /beacon/{round}` serves whatever the round's age): no game's state is touched,
    so nothing a replay or an earlier release reads moves. Never raises: a round it could not read is asked for
    again by whoever needs it."""
    from emporia import rand
    try:
        wait = rand.round_time(int(rnd)) - beacon_clock.now()
        if wait > rand.MAX_LEAD_ROUNDS * rand.PERIOD_S + 60:       # no table names a round further off than this
            return False
        await sleep(max(0.0, wait))
        for _ in range(KEEP_ROUND_TRIES):
            if await run_in_threadpool(beacon_route.signature, int(rnd)):
                return True
            await sleep(KEEP_ROUND_WAIT_S)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - a courtesy read: the games read what they need themselves
        logging.getLogger(__name__).warning("emporia: round %s was not kept for its table: %s", rnd, e)
    return False


def keep_table_round(module, state: SessionState) -> asyncio.Task | None:
    """At a table's start: keep the round every draw of the game comes from (the latest any commitment names), for
    every game that draws from the beacon. Bargain and the auction read their round only when the game has ended, so
    until then a player whose machine cannot reach drand could not read its hand from this relay once the round was
    ten minutes old (the relay looks up only recent rounds for a reader); the other games stored theirs already.
    Runs in the background; None when the game names no round."""
    rnd = (state.data.get("rand") or {}).get("round") if getattr(module, "USES_RAND", False) else None
    if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd < 1:
        return None
    task = asyncio.get_running_loop().create_task(keep_round(rnd))
    _KEEPING.add(task)
    task.add_done_callback(_KEEPING.discard)
    return task


async def stop_keeping() -> None:
    """At the relay's shutdown: cancel the table rounds still being waited for (`keep_table_round`), so none is left
    pending when the loop closes. A round not kept is read by whoever needs it, as before."""
    tasks = [t for t in list(_KEEPING) if not t.done()]
    for t in tasks:
        t.cancel()
    here = asyncio.get_running_loop()
    for t in tasks:
        if t.get_loop() is here:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - a courtesy read being stopped
                pass


async def _persist_beacon(session_id: str, module) -> None:
    """A finished game keeps the round its result was computed from, in its state, so anyone
    re-checks it without asking. Idempotent."""
    s = rs.load_session(session_id)
    if s is None:
        return
    state = SessionState.from_dict(s["state"])
    if state.data.get("rand", {}).get("beacon_sig"):
        return
    rnd = (state.data.get("rand") or {}).get("round")
    sig = await run_in_threadpool(beacon_route.signature, rnd) if rnd else None
    if not sig:
        return
    state = SessionState(data={**state.data, "rand": {**state.data["rand"], "beacon_sig": sig}},
                         current_agent=state.current_agent, step_number=state.step_number, metadata=state.metadata)
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                     (json.dumps(attempt_store.carried(conn, session_id, state.to_dict())), session_id))
