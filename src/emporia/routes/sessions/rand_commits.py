"""`emporia:rand:v1`: a player's commitment, the recorded result and the beacon draw. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from emporia import agent_rows, beacon_clock, compat
from emporia import public_records
from emporia import agent_registry
from emporia import rand_confirm
from emporia import relay_auth
from emporia import relay_server as rs
from emporia import attempt_store
from emporia import translog
from emporia.routes import beacon as beacon_route
from emporia.module_sdk import (
    SessionState,
)
from emporia.routes.sessions._router import router
from emporia import relay_state


def _seen_differs(held: dict[str, Any], seat: int, seen: str) -> bool:
    """Whether a signed `seen` is not `rand.seen_hash` of the commitments this relay holds for the seats before
    `seat` (`held`: the table's stored commitments, by agent)."""
    from emporia import rand
    return seen != rand.seen_hash(held.values(), seat)


def chain_commit(module: Any, commit: Any) -> Any:
    """The commitment a create or join carries, for a game that commits to a hash chain (`COMMIT_CHAIN`): a client
    that does not say it made one could never show a number, so it is told to update and nothing is seated. The
    word `chain` is taken off before the commitment is read. Every other game's commitment is returned as it is."""
    links = getattr(module, "COMMIT_CHAIN", 0)
    if not links:
        return commit
    if not isinstance(commit, dict) or commit.get("chain") != links:
        raise HTTPException(400, compat.NEEDS_CHAIN)
    return {k: v for k, v in commit.items() if k != "chain"}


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
    from emporia.routes.agents import signed_at
    c = commit if isinstance(commit, dict) else {}
    if not c:
        if agent_rows.is_older_than(agent_id, compat.NEWER_RULES_FROM):     # a 2.1.2 client has no such commitment to send: say why, not what to carry
            raise HTTPException(400, compat.needs_update(compat.NEWER_RULES_FROM))
        raise HTTPException(400, ("this game draws from the randomness service: carry rand_commit "
                                  "{hash, beacon_round, at, signature} - a commitment sha256(s || nonce) to a "
                                  "secret you keep, naming a drand round (your Emporia tools add it)"))
    if set(c) != {"hash", "beacon_round", "at", "signature"} or not rand.is_hex(c["hash"], 32) \
            or not isinstance(c["at"], str) or not isinstance(c["signature"], str):
        raise HTTPException(400, "rand_commit is {hash: 64 hex, beacon_round: int, at: ISO time, signature}")
    if any(isinstance(h, dict) and h.get("hash") == c["hash"] for a, h in (held or {}).items() if a != agent_id):
        # a commitment is to a secret of the signer's own: the hash of another seat's is a copy (its own, sent again
        # after an answer that was lost, is not another seat's)
        raise HTTPException(400, "rand_commit carries the hash of a commitment another seat of this table made: "
                                 "commit to a secret of your own (your Emporia tools make one). Nothing was seated")
    signed_at(c["at"])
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
    if not agent_registry.AGENT_REGISTRY.verify_signature(agent_id, wire.signed_rand_commit_payload(
            session_id, agent_registry.AGENT_REGISTRY.get_stable_id(agent_id) or "", seat, c["hash"], c["beacon_round"],
            c["at"]), c["signature"]):
        raise HTTPException(403, "rand_commit's signature does not verify over this game, seat and your key")
    kept = {}
    if seen is not None:
        if not agent_registry.AGENT_REGISTRY.verify_signature(agent_id, wire.signed_rand_seen_payload(
                session_id, agent_registry.AGENT_REGISTRY.get_stable_id(agent_id) or "", seat, c["hash"], seen["seen"]),
                seen["signature"]):
            raise HTTPException(403, "rand_seen's signature does not verify over this game, seat, commitment "
                                     "and your key")
        kept = {"seen": seen["seen"], "seen_signature": seen["signature"]}
    return {"seat": seat, "stable_id": agent_registry.AGENT_REGISTRY.get_stable_id(agent_id) or "",
            **{k: c[k] for k in ("hash", "beacon_round", "at", "signature")}, **kept}


def _take_join_commit(session_id: str, agent_id: str, participants: list[str], r: dict[str, Any],
                      commit: dict[str, Any] | None, seen: dict[str, Any] | None = None) -> dict[str, Any]:
    """A joiner's commitment, for the next seat; refused when the seats already signed are out of order."""
    from emporia import rand_game
    if r.get("commits") and (why := rand_game.seat_problem(participants, r["commits"])):
        raise HTTPException(409, f"this table's seats are out of order ({why}): ask its creator to abandon it")
    return _take_rand_commit(session_id, agent_id, len(participants), commit, seen, r.get("commits") or {})


def refuse_near_round(r: dict[str, Any], players: list[str]) -> None:
    """B-COMMIT-6: refuse (400 `wire.ERR_ROUND_NEAR`, nothing seated) the join that closes a table whose seats owe a
    confirmation when its round would leave them less than `rand_confirm.MIN_WINDOW_S` (`rand_confirm.near_round`, the
    rule; this relay's beacon-corrected clock, as for the commitment itself). `r`: the table's `config.rand` with the
    joiner's commitment and declaration in, `players`: the seats with the joiner last. The joiner is told the round to
    name and this relay's round, so its next join passes whichever clock is off."""
    from emporia import rand, wire
    now = beacon_clock.now()
    least = rand_confirm.near_round(r.get("commits") or {}, players, r.get("confirming"), now) if rand.RELAY_CLOCK_CHECK else 0
    if least:
        raise HTTPException(400, {"code": wire.ERR_ROUND_NEAR, "name_round": least, "relay_round": rand.round_at(now),
                                  "message": (
            f"this join would close the table too near its drand round: the seats that confirm the closed table are "
            f"given {rand_confirm.MIN_WINDOW_S} s before it. Name drand round {least} or later (this relay's clock reads "
            f"round {rand.round_at(now)} now; your Emporia tools name a later round on your next join). Nothing was "
            "seated: join again")})


def refuse_far_round(r: dict[str, Any]) -> None:
    """Refuse (400 `wire.ERR_ROUND_FAR`, nothing seated) the join that fills a table whose round is further off than a
    full table may wait (`round_gate.far`, the rule; this relay's beacon-corrected clock). `r`: the table's
    `config.rand` with the joiner's commitment in. The table stays open and fills once its round is near enough."""
    from emporia import rand, round_gate, wire
    now = beacon_clock.now()
    if rnd := round_gate.far(r.get("commits"), now):
        raise HTTPException(400, {"code": wire.ERR_ROUND_FAR, "round": rnd, "relay_round": rand.round_at(now),
                                  "message": "this join would fill the table, and " + round_gate.far_words(rnd, now)})


def declared_confirming(current: Any, agent_id: str, flag: Any) -> dict[str, Any]:
    """The `confirming` entry of a table's `config.rand` after `agent_id`'s create or join (B-COMMIT-6): the seats that
    declared they sign the closed-table confirmation by themselves, `current` plus `agent_id` when `flag` is true. `{}`
    while nobody has, so a table with no declaration reads exactly as before."""
    names = [a for a in (current or []) if isinstance(a, str)]
    if flag is True and agent_id not in names:
        names.append(agent_id)
    return {"confirming": names} if names else {}


def _record_rand_commits(session_id: str, config: dict[str, Any]) -> None:
    """Keep each player's signed commitment as a row, so it is logged like every other signed act."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for agent, c in (((config or {}).get("rand") or {}).get("commits") or {}).items():
            # A seat that signed a new commitment (it left the table and joined again, or a join whose session save
            # never landed was tried again): the row it had (marked or not) is copied whole to rand_commits_earlier
            # and the live row takes the new one, so both signed words survive. The same commitment again changes nothing.
            conn.execute("INSERT INTO rand_commits_earlier (session_id, agent_id, seat, hash, beacon_round, at, "
                         "signature, left_at, superseded_at) SELECT session_id, agent_id, seat, hash, beacon_round, "
                         "at, signature, left_at, ? FROM rand_commits WHERE session_id = ? AND agent_id = ? "
                         "AND (left_at IS NOT NULL OR signature != ?)",
                         (datetime.now(UTC).isoformat(), session_id, agent, c["signature"]))
            conn.execute("UPDATE rand_commits SET seat = ?, hash = ?, beacon_round = ?, at = ?, signature = ?, "
                         "left_at = NULL WHERE session_id = ? AND agent_id = ? AND (left_at IS NOT NULL OR signature != ?)",
                         (c["seat"], c["hash"], c["beacon_round"], c["at"], c["signature"], session_id, agent,
                          c["signature"]))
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
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO rand_results (session_id, beacon_round, beacon_signature, termination, "
                     "winner, outcome_hash, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (session_id, int(r.get("round") or 0), r.get("beacon_sig") or "",
                      str(outcome.get("termination") or ""), outcome.get("winner") or "",
                      translog.content_hash(json.dumps(outcome, sort_keys=True, default=str)),
                      datetime.now(UTC).isoformat()))


#: The rounds one look at a table may read: enough for the longest chain a game's rules can need with no act in between, the
#: table's round and one for each of Tesseract's five rounds, with room. What a look reads is kept only with an act or an end, so
#: a smaller number than the chain never finishes it: a table where every seat had stopped sat until the 24-hour idle rule
#: abandoned it with no result (it was 3; found 12-23).
ROUNDS_AT_ONCE = 10


async def _with_beacon(module, session_id: str, state: SessionState, *, fetch: bool = True) -> SessionState:
    """`state` with the drand round(s) the module needs now, once published and verified (the relay is a
    cache: every client checks the same signature). `module.with_beacon` stores each; a module that draws
    per turn may name a further round once one is stored, so this asks again (at most `ROUNDS_AT_ONCE`).
    Unchanged when not needed or not there. `fetch` False: only rounds this relay already keeps, nothing is asked outside."""
    read = beacon_route.signature if fetch else beacon_route.cached
    seen: set[int] = set()
    for _ in range(ROUNDS_AT_ONCE):
        rnd = module.beacon_round(state)
        if rnd is None or rnd in seen:
            break
        seen.add(rnd)
        sig = await run_in_threadpool(read, rnd)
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
    here = asyncio.get_running_loop()
    tasks = [t for t in list(_KEEPING) + list(_CONFIRM_WATCH) if not t.done() and not t.get_loop().is_closed()]
    for t in tasks:          # (one left by a loop that is already closed cannot be cancelled: asking it raises)
        t.cancel()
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
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                     (json.dumps(attempt_store.carried(conn, session_id, state.to_dict())), session_id))


# ── the closed-table confirmation (B-COMMIT-6; the rules are `emporia.rand_confirm`) ─────────────────────────────

_CONFIRM_WATCH: set[asyncio.Task] = set()


def state_the_rule(state: SessionState, config: dict[str, Any], participants: list[str]) -> SessionState:
    """`state` with the table's closed-table rule in its metadata (never in `data`), when a seat declared one: stated at
    the table's start, once every commitment is in. `state` itself when none did (a table of older clients)."""
    r = config.get("rand") or {}
    stated = rand_confirm.rule(r.get("commits") or {}, participants, r.get("confirming"))
    if stated is None:
        return state
    return SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                        metadata={**state.metadata, rand_confirm.RULE_KEY: stated})


def _update_metadata(session_id: str, change, then=None) -> bool:
    """Apply `change(metadata) -> metadata` to the stored state of an active session, in one locked read-and-write
    (the state's `data` and step are untouched, like `_persist_beacon`). `then(conn)` runs in the same transaction.
    False when the session is not active."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT state_json, status FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        if not row or row["status"] != "active":
            return False
        state = json.loads(row["state_json"])
        state["metadata"] = change(dict(state.get("metadata") or {}))
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?",
                     (json.dumps(attempt_store.carried(conn, session_id, state)), session_id))
        if then:
            then(conn)
    return True


class RandConfirmRequest(BaseModel):
    """`wire.signed_rand_confirm_payload`'s fields, as a seat sends them (the session and the seat are the route's)."""
    closed: str
    round: int
    witness: dict
    signature: str


@router.post("/sessions/{session_id}/rand_confirm")
async def post_rand_confirm(session_id: str, req: RandConfirmRequest, request: Request):
    """B-COMMIT-6: an owed seat's confirmation of the closed table. Not a game move (no step, no module action); an act
    of the log like any other, so it is taken under the table's move lock and its witness's `prev` must be the head."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    public_records.session_for(session_id, caller)       # a game the caller could not list is not found
    relay_auth.enforce_agent_rate_limit(caller)
    from emporia.routes.sessions.action import _one_move_at_a_time

    async def locked(sid: str) -> dict[str, Any]:
        return take_confirmation(sid, caller, req.model_dump())
    return await _one_move_at_a_time(locked)(session_id)


def take_confirmation(session_id: str, agent_id: str, body: Any) -> dict[str, Any]:
    """`POST /sessions/{id}/rand_confirm`: keep an owed seat's confirmation in the table's metadata. The relay's checks
    come first (`rand_confirm.payload_problem`: owed, the table's closed set and round, the witness's reading), then the
    witness's place (`check_witness`: its `prev` is the log's head, or 409 `table_changed` and the seat signs again), the
    signature over `wire.signed_rand_confirm_payload` and the signed time. The first one wins; the same body again
    answers the same, another body for the same set is answered as taken (the first stands), a different set is refused
    (409). Never a game move: `data` and the step do not change."""
    from emporia import wire
    from emporia.module_sdk import get_interaction_module
    from emporia.routes.sessions.action import check_witness
    s = rs.load_session(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    if s["status"] != "active" or agent_id not in s["participants"]:
        raise HTTPException(409, "this table is not running, or you are not a seat at it")
    meta = (s.get("state") or {}).get("metadata") or {}
    r = rand_confirm.rule_of(meta)
    held = ((r or {}).get("confirms") or {}).get(agent_id)
    if held is not None:
        if isinstance(body, dict) and held.get("closed") == body.get("closed") and held.get("round") == body.get("round"):
            return {"success": True, "confirmed": True, "session_id": session_id}
        raise HTTPException(409, "you confirmed this table already, with other words")
    code, why = rand_confirm.payload_problem(r, agent_id, body, beacon_clock.now())
    if code:
        raise HTTPException(code, why)
    check_witness(get_interaction_module(s["module_type"]), s, body["witness"])
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(agent_id) or ""
    seat = int((((s.get("config") or {}).get("rand") or {}).get("commits") or {}).get(agent_id, {}).get("seat", -1))
    signed = wire.signed_rand_confirm_payload(session_id, stable, seat, body["closed"], body["round"], body["witness"])
    if not agent_registry.AGENT_REGISTRY.verify_signature(agent_id, signed, body["signature"]):
        raise HTTPException(403, "the confirmation's signature does not verify over this game, seat and your key")
    kept = rand_confirm.stored(body, seat, stable, datetime.now(UTC).isoformat())
    # the signed confirmation joins the public log, as a leave does: the evidence a reader checks (not a move: no step)
    from emporia.game_kit import leavers
    from emporia.routes.sessions.owed import act_line, append_line, note_owed
    # sender "table", as a signed leave is (a 2.1.2 verifier reads an entry with no step as "unchecked", never a failure);
    # the seat's name rides in the payload beside the signed fields, and the signature is the seat's own
    line = act_line(leavers.CONFIRM, leavers.logged_act(signed, agent_id), body["signature"])
    if not _update_metadata(session_id, lambda m: rand_confirm.with_confirm(m, agent_id, kept),
                            then=lambda conn: note_owed(conn, session_id, line)):
        raise HTTPException(409, "this table is not running")
    append_line(session_id, line)
    return {"success": True, "confirmed": True, "session_id": session_id}


async def end_unconfirmed(session_id: str) -> bool:
    """End a table with no loser when an owed seat has no confirmation by `round_gate.confirm_by`: nothing is dealt
    yet, so no seat has a hand to walk away from. The seats are named in the table's metadata (`unconfirmed`), and the
    end is `_abandon` with no `abandoned_by`: not a walk-away, no play for quests. True when it ended the table. The
    timer set at the table's start calls it, and so do the deadline sweep and the action route (a restart loses
    timers)."""
    s = rs.load_session(session_id)
    if not s or s["status"] != "active":
        return False
    names = rand_confirm.missing(rand_confirm.rule_of((s.get("state") or {}).get("metadata")), beacon_clock.now())
    if not names:
        return False
    from emporia.routes.sessions.owed import owes_line      # here: loaded first, it would change the routes' order
    if owes_line(session_id):       # a confirmation still owes its line: nothing ends the table before it is written
        return False
    _update_metadata(session_id, lambda m: rand_confirm.with_unconfirmed(m, names))
    from emporia.routes.sessions.finish import _abandon
    return await _abandon(s, reason=("closed table not confirmed before the table's drand round by: "
                                     + ", ".join(names)), by=None) is not None


async def _watch_confirm(session_id: str, rnd: int, sleep=asyncio.sleep) -> None:
    from emporia import round_gate
    try:
        for _ in range(4):
            await sleep(max(0.0, round_gate.confirm_by(rnd) - beacon_clock.now()) + 0.5)
            if await end_unconfirmed(session_id):
                return
            s = rs.load_session(session_id)
            r = rand_confirm.rule_of(((s or {}).get("state") or {}).get("metadata"))
            if not s or s["status"] != "active" or not r or not round_gate.confirm_in_time(beacon_clock.now(), rnd):
                return
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - the lazy checks (sweep, action route) end the table if this timer fails
        logging.getLogger(__name__).warning("emporia: closed-table check of %s failed: %s", session_id, e)


def watch_confirmation(session_id: str, state: SessionState) -> asyncio.Task | None:
    """At a table's start: a timer that ends the table when an owed seat has not confirmed by the cutoff. None when
    the table states no rule."""
    r = rand_confirm.rule_of(state.metadata)
    if not r:
        return None
    task = asyncio.get_running_loop().create_task(_watch_confirm(session_id, int(r["round"])))
    _CONFIRM_WATCH.add(task)
    task.add_done_callback(_CONFIRM_WATCH.discard)
    return task


async def sweep_unconfirmed(limit: int = 200) -> int:
    """The lazy twin of the timer: end every running table that states the rule and whose owed seat has none."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT session_id FROM sessions WHERE status = 'active' AND "
                            "instr(state_json, ?) > 0 LIMIT ?", (f'"{rand_confirm.RULE_KEY}"', limit)).fetchall()
    return sum([1 for r in rows if await end_unconfirmed(r["session_id"])])
