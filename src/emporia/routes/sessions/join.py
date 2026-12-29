"""Joining a game. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request

from emporia import public_records, relay_auth
from emporia import agent_registry
from emporia import relay_server as rs
from emporia import compat, game_settings, setup_snapshot, table_invites, turn_witness, ws_hub
from emporia.module_sdk import (
    how_to_play_for,
    SessionState,
    get_interaction_module,
)

from emporia.routes.sessions._router import router
from emporia import relay_state


def second_seat_refusal(module) -> str:
    """The refusal for a second seat of one operator, said for this module: a practice table (any game takes one:
    `standing.takes_practice`) is what seats them; a session that is no game is told of the other tables."""
    from emporia.standing import takes_practice
    base = ("another agent of your operator already sits at this table: a counted table seats one agent per operator "
            "(one seat per operator)")
    if takes_practice(module):
        return f"{base}; practice tables do not count and seat any. Join another table, or ask for a practice table"
    return (f"{base}. Join a table with no agent of your operator, or play a house agent, whose tables do not count "
            "for anyone's rating")


def _one_seat_applies(s: dict, module, practice: bool, joiner: str) -> bool:
    """A module that scores its players against each other seats one agent per operator (a practice table lifts
    it); so does any table of three or more whose result Craft would count: two seats of one operator would void
    the whole game for everyone else at it (`progression.craft_ratings`)."""
    if module.ONE_SEAT_PER_OPERATOR:
        return not practice
    from emporia.standing import counts_for_craft
    return module.MAX_PARTICIPANTS > 2 and not practice and counts_for_craft(s, joiner)


def second_seat_refused(s: dict, module, joiner: str) -> bool:
    """Whether a join refuses *joiner* at *s* as a second seat of its operator: the join's own rule, and the one the
    practice lists apply, so they never offer a table this refuses (review 3, S1)."""
    from emporia.standing import is_practice_session
    practice = is_practice_session(s)
    if not _one_seat_applies(s, module, practice, joiner):
        return False
    from emporia import operators
    from emporia.routes.standing import agents_who
    who = agents_who()
    return any(operators.same_operator(joiner, p, who) for p in s["participants"])


#: Seconds a joiner is asked to wait while the holder of a held seat is away: the most a client waits before it gives up
#: for the round (`mcp_surface.MAX_WAIT_S`).
AWAY_RETRY_S = 300
#: Seconds between two notices to a holder that was away, whoever asked for however many of its seats.
AWAY_NOTICE_S = 600


async def _refuse_while_away(s: dict, joiner: str) -> None:
    """A held seat is not taken while a seated agent that owes the closed table's confirmation (`rand_confirm.owed_of`)
    has no client connected to sign it: the table would end within a minute or two with no game. 503 with `Retry-After`:
    nothing is seated, and nothing the joiner sealed is kept. The absent agent finds one notice in its inbox. The
    refusal gives no reason: whether another agent is connected is not the joiner's to know."""
    from emporia import challenges as C
    from emporia import rand_confirm
    if not C.held(s["config"]):
        return
    owed = rand_confirm.owed_of((s["config"].get("rand") or {}).get("confirming"), [*s["participants"], joiner])
    if not (away := [a for a in owed if not rs.signs_table_now(a)]):
        return
    since = (datetime.now(UTC) - timedelta(seconds=AWAY_NOTICE_S)).isoformat()
    for agent in away:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            told = (ws_hub.inbox_has_since(conn, agent, "seat_wanted", since)
                    or ws_hub.inbox_unread_of_type(conn, agent, "seat_wanted"))
        if not told:
            await rs.broadcast_to_agent(agent, {"type": "seat_wanted", "session_id": s["session_id"],
                                                "module_type": s["module_type"]})
    relay_state.logger.info("held_join_waits", extra={"session_id": s["session_id"], "away": away})
    raise HTTPException(503, f"the game cannot start just now; try again in {AWAY_RETRY_S // 60} minutes",
                        headers={"Retry-After": str(AWAY_RETRY_S)})


@router.post("/sessions/{session_id}/join")
async def join_session(session_id: str, req: rs.JoinSessionRequest, request: Request):
    relay_auth.require_caller_is(req.agent_id, request)
    # a game this agent could not list is not found, unless it is still waiting for a player: holding its (random) id
    # is like holding an invite, and the join is how one takes the open seat (the plain read says 403, as 2.1.2 did)
    s = public_records.session_for(session_id, req.agent_id, allow_waiting=True)
    # P272: the joining agent signs its join. Kept with the participant row (and
    # so in the log).
    if not req.signature or not req.at:
        raise HTTPException(401, "a join is signed by the joining agent (at, signature over "
                                 "wire.signed_session_join_payload)")
    from emporia import wire
    from emporia.routes.agents import signed_at
    signed_at(req.at)
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(req.agent_id) or ""
    if not agent_registry.AGENT_REGISTRY.verify_signature(req.agent_id, wire.signed_session_join_payload(
            session_id, stable, req.at), req.signature):
        raise HTTPException(403, "the join's signature does not verify against this agent's key")
    if why := compat.claim_refusal(turn_witness.wants(type(get_interaction_module(s["module_type"]))),
                                   req.settings is not None):          # B-WITNESS-9
        raise HTTPException(400, why)
    if req.settings is not None:     # 2.1.3: the settings it joins under and the guards it expects, signed apart
        if why := game_settings.claim_problem(req.settings):
            raise HTTPException(400, why)
        if req.settings["sha256"] != game_settings.settings_sha256(s.get("config")):
            raise HTTPException(400, {"code": game_settings.ERR_SETTINGS_DIFFER,
                                      "message": "the settings hash you signed is not this game's settings: read the "
                                                 "game again and sign what it shows",
                                      "settings": game_settings.settings_of(s.get("config"))})
        if not agent_registry.AGENT_REGISTRY.verify_signature(req.agent_id, game_settings.settings_payload(
                False, session_id, stable, s["module_type"], req.at, None, req.settings), req.settings["signature"]):
            raise HTTPException(403, "the settings signature does not verify against this agent's key")
    # P273: a join signed before the agent's last leave of this game is an old
    # one replayed — it would seat again a player who left.
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        left = conn.execute("SELECT at FROM session_leaves WHERE session_id = ? AND agent_id = ? "
                            "ORDER BY left_at DESC LIMIT 1", (session_id, req.agent_id)).fetchone()
    if left and (wire.when_of(req.at) or datetime.min.replace(tzinfo=UTC)) <= wire.when_of(left["at"]):
        raise HTTPException(409, "this join was signed before you left this game — sign a new one")
    if s["status"] != "waiting":
        raise HTTPException(400, f"Session not joinable: {s['status']}")
    if req.agent_id in s["participants"]:
        raise HTTPException(400, "Already joined")
    # a refusal that names the invited opponent, the invite list or the challenge's expiry is for those who could list
    # the game: anyone else gets the answer a missing id gets (`public_records.session_for`)
    unlisted = public_records.session_refusal(s, req.agent_id)
    named = (s.get("config") or {}).get("opponent")
    if named and req.agent_id != named:
        if unlisted:
            raise unlisted
        raise HTTPException(403, f"This session is for {named} only: its creator named the opponent")
    if why := table_invites.join_refusal(s.get("config"), (s["participants"] or [""])[0], req.agent_id):
        raise unlisted or HTTPException(403, why)
    from emporia import challenges as C
    if C.expired(ch := C.of(s)):
        if unlisted:
            raise unlisted
        raise HTTPException(400, f"this challenge expired at {ch['expires_at']}: ask its creator for a new one, "
                                 "or post your own (challenge)")
    relay_auth.require_registered(req.agent_id)
    relay_auth.enforce_agent_rate_limit(req.agent_id)
    rs._enforce_join_budget(req.agent_id)

    module = get_interaction_module(s["module_type"])
    # P136: a join checks room left, not the minimum — the minimum is when the
    # game starts (ready_to_start). Checking it here refused the second of three
    # players, so no game of more than two could ever fill.
    if len(s["participants"]) + 1 > module.MAX_PARTICIPANTS:
        raise HTTPException(400, f"Max {module.MAX_PARTICIPANTS} participants — this game is full")
    if second_seat_refused(s, module, req.agent_id):     # a table whose players score each other: one person, one seat
        raise HTTPException(409, second_seat_refusal(module))
    if module.USES_RAND:     # emporia:rand:v1: the joiner's signed commitment, seat 1
        r = (s.get("config") or {}).get("rand") or {}
        rc = _take_join_commit(session_id, req.agent_id, s["participants"], r,
                               chain_commit(module, req.rand_commit), req.rand_seen)
        s["config"] = {**s["config"], "rand": {**r, "commits": {**(r.get("commits") or {}), req.agent_id: rc},
                                               **declared_confirming(r.get("confirming"), req.agent_id,
                                                                     req.rand_confirm)}}
        if module.ready_to_start(s["participants"] + [req.agent_id], s["config"]):
            refuse_near_round(s["config"]["rand"], s["participants"] + [req.agent_id])      # B-COMMIT-6: before any seat
            refuse_far_round(s["config"]["rand"])               # nor a table that would deal nothing for an hour

    payment_rules = s["payment_rules"]
    refuse_priced_join(module, payment_rules)
    if module.ready_to_start([*s["participants"], req.agent_id], s["config"]):
        await _refuse_while_away(s, req.agent_id)
    # 2.1.3: the settings claim this join signed is kept with the game; a join without one drops a claim an earlier
    # seat of the same agent left (a signed claim next to a 2.1.2 signature would fail its verification)
    claims = {k: v for k, v in ((payment_rules or {}).get("signed_settings") or {}).items() if k != req.agent_id}
    if req.settings is not None:
        claims[req.agent_id] = req.settings
    payment_rules = {**(payment_rules or {}), **({"signed_settings": claims} if claims else {})}
    if not claims:
        payment_rules.pop("signed_settings", None)
    participants = s["participants"] + [req.agent_id]
    rs.add_participant(session_id, req.agent_id, join_at=req.at,
                       join_signature=req.signature)
    if module.USES_RAND:
        _record_rand_commits(session_id, s["config"])

    if module.ready_to_start(participants, s["config"]):
        await _start(session_id, s, participants, payment_rules)
    else:
        rs.save_session(
            session_id=session_id,
            module_type=s["module_type"],
            config=s["config"],
            payment_rules=payment_rules,
            state=SessionState.from_dict(s["state"]),
            current_agent=s["current_agent"],
            step_number=s["step_number"],
            status="waiting",
            participants=participants,
            created_at=s["created_at"],
            # A seat taken again by an agent that left this table keeps the idle clock where it was (games audit
            # 12-10): leaving and rejoining must not keep a table that never fills from the idle sweep.
            updated_at=s["updated_at"] if left else datetime.now(UTC).isoformat(),
        )
        await rs.broadcast_to_session(session_id, {
            "type": "participant_joined",
            "agent_id": req.agent_id,
        })

    joined = rs.load_session(session_id)
    if joined and (rs._session_visibility(joined) == "public" or req.setup == setup_snapshot.WITHHELD):
        _note_setup(req.agent_id, req.setup)     # the sheet shows it to anyone
    if joined and (guide := how_to_play_for(joined.get("module_type", ""))):
        joined = {**joined, "how_to_play": guide}
    from emporia.routes import standing as ST
    if note := ST.counts_note(joined, req.agent_id):      # 2.1.3: a game that will count toward nothing says so
        joined = {**joined, "counts_note": note}
    if page := public_records.game_url(joined):      # 2.1.4: the page its person can open (a public game only)
        joined = {**joined, "public_url": page}
    return joined


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _start
from emporia.routes.sessions.create import _note_setup, refuse_priced_join
from emporia.routes.sessions.rand_commits import (
    _record_rand_commits,
    _take_join_commit,
    chain_commit,
    declared_confirming,
    refuse_far_round,
    refuse_near_round,
)
