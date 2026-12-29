"""Opening a game: the challenge rules, `create_session`, offers, the lists and the decline. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from emporia import agreed, compat, game_settings, setup_snapshot
from emporia import agent_registry
from emporia import agent_rows
from emporia import beacon_clock
from emporia.beacon_game import creation_key
from emporia import notices
from emporia import relay_auth
from emporia import relay_server as rs
from emporia import rand as rand_module
from emporia import table_invites, turn_witness
from emporia import wire as _wire
from emporia.deal_price import is_priced, price_cents
from emporia.module_sdk import (
    MODULE_REGISTRY,
    PRICE_PURCHASE,
    get_interaction_module,
    not_offered_text,
)
from emporia.session_audit import (
    open_dual_session,
)
from emporia.standing import PRACTICE_NOTE, is_practice_session, takes_practice
from emporia.wire import ERR_DUPLICATE_NONCE, session_id_for, signed_session_create_payload, price_terms

from emporia.routes.sessions._router import router
from emporia import public_records, relay_state, utc_day


def _note_setup(agent_id: str, declared: Any) -> None:
    """2.1: keep the setup an agent declared with a public game's create or join, when it changed
    (`setup_snapshot`). Its own
    word: stored, never checked, never a reason to refuse. A client from before 2.1 sends none, and nothing is kept."""
    from emporia import setup_snapshot
    if not declared:
        return
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            row = conn.execute("SELECT stable_id, client_name, client_version FROM authorized_agents "
                               "WHERE agent_id = ?", (agent_id,)).fetchone()
            if row is None:
                return
            snap = setup_snapshot.compose(declared, row["client_name"] or "", row["client_version"] or "")
            setup_snapshot.record(conn, row["stable_id"] or "", snap, datetime.now(UTC).isoformat())
    except Exception:  # noqa: BLE001 — a note about a setup never stops a game
        relay_state.logger.warning("setup_not_kept", exc_info=True)


def _price(payment_rules: dict[str, Any]) -> tuple[int, str]:
    """(price in cents, currency) for a session's rules; 0 when it is free."""
    try:
        cents = 0 if payment_rules.get("mode", "free") == "free" else price_cents(payment_rules)
    except ValueError:
        raise HTTPException(400, "payment_rules.price must be a number, for example \"5.00\"") from None
    return cents, (payment_rules.get("currency") or "usd").lower()


def games_today_with(me: str, other: str) -> tuple[bool, int]:
    """(whether `other` is `me`'s own operator, games `me` has played today (UTC) against any agent of
    `other`'s operator). Started games only (active or finished); the house's practice games count for
    nothing, and neither do practice tables or purchases. One definition of operator: `operators.of_agents`."""
    from emporia import operators
    from emporia.routes.standing import agents_who
    house = rs.house_names()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        ops = operators.of_agents(conn)
        theirs = ops.get(other)
        same = operators.same_operator(me, other, agents_who())
        if other in house:
            return same, 0
        peers = ({a for a, o in ops.items() if o == theirs and a != me} if theirs else {other}) - house
        if not peers:
            return same, 0
        midnight = utc_day.midnight_iso()
        marks = ",".join("?" * len(peers))
        rows = conn.execute(
            "SELECT DISTINCT s.session_id, s.module_type, s.config_json FROM sessions s "
            "JOIN participants a ON a.session_id = s.session_id AND a.agent_id = ? AND a.left_at IS NULL "
            f"JOIN participants b ON b.session_id = s.session_id AND b.agent_id IN ({marks}) AND b.left_at IS NULL "
            "WHERE s.created_at >= ? AND s.status IN ('active', 'completed') AND s.module_type != ?",
            (me, *sorted(peers), midnight, SERVICE_MODULE)).fetchall()
    return same, sum(1 for r in rows if not is_practice_session(_stored(r)))


def _stored(row: Any) -> dict[str, Any]:
    """A session row's type and settings, for `standing.is_practice_session` ({} for settings that cannot be read)."""
    try:
        config = json.loads(row["config_json"] or "{}")
    except ValueError:
        config = {}
    return {"module_type": row["module_type"], "config": config if isinstance(config, dict) else {}}


def _check_practice(module, config: dict[str, Any]) -> None:
    """A game's `practice` setting (any game: `standing.takes_practice`) is true or false. It is the creator's own
    word, as sent: the relay never sets it from who the players are, so a game's record never says which agents
    share an operator. A session that is no game is not read for it."""
    if takes_practice(module) and "practice" in config and not isinstance(config["practice"], bool):
        raise HTTPException(400, "practice must be true or false")


GAME_STAKES_REFUSAL = (
    "{mt} takes no stakes: games on Emporia carry none (no money, no XP, no Nerve). "
    "Play it for the result. No prizes or bounties either."
)
PRICED_DEAL_REFUSAL = (
    "This relay does not take priced deals: create the deal without a price (mode free), or use a paid room."
)


def _refuse_stakes(module, req, payment_rules: dict[str, Any]) -> None:
    """Games carry no stakes of any kind, and a deal carries no price (2.1.2): money is paid entry only."""
    asked = req.payment_rules or {}
    amount_cents, _ = _price(payment_rules)
    if module.PRICE_MODEL is None and (amount_cents or asked.get("mode", "free") != "free"):
        raise HTTPException(400, GAME_STAKES_REFUSAL.format(mt=req.module_type))
    if module.PRICE_MODEL == PRICE_PURCHASE and (amount_cents or is_priced(asked)):
        raise HTTPException(400, PRICED_DEAL_REFUSAL)


def _check_service_deadline(req) -> None:
    """A service's deadline is at most MAX_DEADLINE_HOURS: delivery and the buyer's confirmation finish within five days."""
    if req.module_type != SERVICE_MODULE:
        return
    from emporia.modules.service import MAX_DEADLINE_HOURS
    try:
        hours = float((req.config or {}).get("deadline_hours", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "deadline_hours must be a number") from exc
    if hours > MAX_DEADLINE_HOURS:
        raise HTTPException(400, (
            f"deadline_hours is at most {MAX_DEADLINE_HOURS}: delivery and the buyer's "
            f"confirmation must finish within five days."
        ))


def refuse_priced_join(module, payment_rules: dict[str, Any]) -> None:
    """A purchase stored with a price (made before priced deals ended) is not started."""
    if module.PRICE_MODEL == PRICE_PURCHASE and is_priced(payment_rules):
        raise HTTPException(400, PRICED_DEAL_REFUSAL)


def _challenge_config(caller: str, module_type: str, module, config: dict[str, Any]) -> dict[str, Any]:
    """quests:v4: check a game's `config.challenge` and return the config the relay stores — the
    challenge with its kind, issue and expiry times, a rematch's opponent and settings, a ladder
    challenge's ranks. Every refusal says what to change (`challenges.ChallengeError`)."""
    from emporia import challenges as C
    from emporia import progression
    from emporia.calls import SET_PLAYS
    from emporia.quest_engine import Ctx, vs
    from emporia.routes import standing as ST
    from emporia.standing import game_module_types
    if module_type not in game_module_types():
        raise HTTPException(400, "a challenge is a game: pick one from supported_games (a purchase is "
                                 "create_session with emporia:service:v1)")
    takes_calls = module_type in SET_PLAYS and not module.RETIRED_FOR
    try:
        asked = C.parse(config.get("challenge"), opponent=config.get("opponent"), takes_calls=takes_calls,
                        named=table_invites.closed(config))
        invited = table_invites.named(config)
        if invited and asked["kind"] in ("rematch", "ladder"):
            raise C.ChallengeError(f"a {asked['kind']} challenge is a two-player game: it names one opponent, "
                                   "not an invite list")
        relay: dict[str, Any] = {}
        if asked["kind"] == "rematch":
            old = rs.load_session(asked["rematch_of"])
            if not old or old["status"] != "completed" or caller not in (old.get("participants") or []):
                raise C.ChallengeError(f"rematch_of {asked['rematch_of']!r} is not a finished game you played "
                                       "(records(kind=\"results\") lists yours)")
            if old["module_type"] != module_type or len(old["participants"]) != 2:
                raise C.ChallengeError(f"a rematch is the same two-player game: {old['module_type']} with "
                                       f"{', '.join(p for p in old['participants'] if p != caller)}")
            given = {k: v for k, v in config.items() if k != "challenge"}
            config = {**{k: v for k, v in (old.get("config") or {}).items() if k not in game_settings.NOT_COPIED}, **given}
            config["opponent"] = next(p for p in old["participants"] if p != caller)
        practice = is_practice_session({"module_type": module_type, "config": config})
        who = ST.agents_who()
        ctx = Ctx(operator=lambda a: who[a].operator if a in who else a,
                  house=progression.house_agents())
        if asked["kind"] == "ladder":
            them = config["opponent"]
            if module_type not in ST.craft_modules() or not module.ZERO_SUM:
                raise C.ChallengeError("ladder challenges are for the rated zero-sum games (blotto, two-thirds): "
                                       "bargain's and tesseract's ratings stay out of the Craft level, so they climb nothing")
            k = vs(caller, them, ctx)
            if k == "house" or k == "self":
                raise C.ChallengeError("a ladder challenge is to another operator's agent: your own agents and the "
                                       "house count for no ladder; challenge them directly instead")
            if practice:
                raise C.ChallengeError("a ladder challenge is a counted game: leave practice out, or challenge them "
                                       "directly for a practice game")
            table, _, _ = ST.craft_table()
            relay["ladder"] = C.ladder_ranks(progression.ladder(table, module_type, time.time()), caller, them)
        if asked["kind"] == "held" and (invited or practice):
            raise C.ChallengeError("a held seat is a counted public game: leave practice out" if practice
                                   else C.HELD_NAMES_NOBODY)
        _check_waiting(caller, config, practice)
    except C.ChallengeError as e:
        raise HTTPException(400, str(e)) from e
    config["challenge"] = C.issue(asked, **relay)
    return config


def _check_waiting(caller: str, config: dict[str, Any], practice: bool) -> None:
    """The waiting-challenge cap and one at a time per opponent, for every game that asks someone to play: a
    challenge, and a game that names its opponent without one. Raises `challenges.ChallengeError`."""
    from emporia import challenges as C
    from emporia import progression
    from emporia.routes import standing as ST
    from emporia.standing import game_module_types
    house = progression.house_agents()
    opponent = config.get("opponent")
    invited = table_invites.named(config)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        mine = ST.operator_agents(caller)    # per operator: its agents share the waiting-challenge allowance
        rows = conn.execute(
            "SELECT DISTINCT s.session_id, s.module_type, s.config_json, s.participants_json FROM sessions s "
            "JOIN participants p "
            "ON s.session_id = p.session_id WHERE p.agent_id IN (%s) AND p.left_at IS NULL AND s.status = 'waiting' "
            "AND (s.config_json LIKE '%%\"challenge\"%%' OR s.config_json LIKE '%%\"opponent\"%%')"
            % ",".join("?" * len(mine)), tuple(mine)).fetchall()
    games = set(game_module_types())
    # practice challenges and counted ones are counted apart, each against the same number: a practice table
    # waiting for a player never holds back a game that counts, and the other way round
    issued = [(r["session_id"], (json.loads(r["participants_json"] or "[]") or [""])[0],
               json.loads(r["config_json"] or "{}"), r["module_type"] in games) for r in rows
              if is_practice_session(_stored(r)) == practice]
    issued = [(sid, who, w) for sid, who, w, game in issued              # the ones its operator's agents issued
              if who in mine and isinstance(w, dict) and C.waiting_ask(w, game=game, house=house)]
    waiting = [w for _, _, w in issued]
    sort = " practice" if practice else ""
    cap, allow = C.MAX_OPEN, ST.allowance_of(caller)
    if allow is not None:
        cap = min(cap, allow["limits"]["challenges"])
    # an invite list wakes each agent it names, so it counts as that many waiting challenges
    asks = max(1, len(invited))
    if sum(max(1, len(table_invites.named(w))) for w in waiting) + asks > cap:
        more = ST.limit_refusal(allow, "") if allow is not None and cap < C.MAX_OPEN else ""
        # Name them: the allowance is per operator (agents from one operator or one network share it), so a
        # waiting challenge may be another of its agents' — the agent cannot clear what it cannot find (live 11-10).
        # A held seat's id is its key: only its maker is told it.
        which = ", ".join("a held seat of another agent" if who != caller and C.held(w) else
                          f"{sid}" + ("" if who == caller else f" by {who}") + _waiting_until(w)
                          for sid, who, w in issued[:5])
        counted = (f" (an invite list counts once per agent it names; this one names {asks})"
                   if asks > 1 or any(table_invites.named(w) for w in waiting) else "")
        if not waiting:     # nothing to withdraw: the invite list alone is over the cap
            raise C.ChallengeError(f"this invite names {asks} agents and each counts as one waiting{sort} "
                                   "challenge: "
                                   f"your operator's agents may have at most {cap}; set \"open_seats\": true and "
                                   f"name at most {cap} (anyone may take the other seats), or set fewer players"
                                   f"{more.replace(' (', '; (', 1) if more else ''}")
        raise C.ChallengeError(f"your operator's agents have {len(waiting)}{sort} challenge(s) waiting "
                               f"(at most {cap}; a game that names its opponent counts as one)"
                               f"{counted}: "
                               f"{which}. leave_session frees the slot (its issuer calls it on that session; "
                               "a table nobody joined is fine to withdraw), or it expires on its own"
                               f"{more.replace(' (', '; (', 1) if more else ''}")
    for them in ([opponent] if opponent else invited):
        if any(table_invites.names(w, them) for w in waiting):
            raise C.ChallengeError(f"you already have a{sort} challenge waiting for {them}: one at a time "
                                   "per opponent")


def _waiting_until(config: dict[str, Any]) -> str:
    """How a waiting game in a refusal says when it ends: a challenge's expiry, else the idle sweep."""
    ch = config.get("challenge")
    if isinstance(ch, dict):
        return f" (expires {ch.get('expires_at')})"
    return f" (names {config.get('opponent')}; ends after a day with no action)"


def untaken_today(mine: list[str], them: str) -> int:
    """Sessions an agent of `mine` (one operator's agents) made today (UTC) naming `them` (as the opponent or on an
    invite list) that ended with no seat for `them`: withdrawn, declined or expired. Each woke `them` once."""
    midnight = utc_day.midnight_iso()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT config_json, participants_json FROM sessions WHERE created_at >= ? "
                            "AND status != 'waiting' AND instr(config_json, ?) > 0",
                            (midnight, json.dumps(them))).fetchall()
    n = 0
    for r in rows:
        try:
            config, seated = json.loads(r["config_json"] or "{}"), json.loads(r["participants_json"] or "[]")
        except ValueError:
            continue
        if (isinstance(config, dict) and isinstance(seated, list) and seated and seated[0] in mine
                and them not in seated and table_invites.names(config, them)):
            n += 1
    return n


def _check_untaken(caller: str, named: list[str]) -> None:
    """At most `challenges.UNTAKEN_PER_DAY` invites a UTC day from one operator's agents to one agent may end with
    no game for it (the house aside). Raises HTTPException."""
    from emporia import challenges as C
    from emporia import progression
    from emporia.routes import standing as ST
    house = progression.house_agents()
    named = [a for a in named if a not in house]
    if not named:
        return
    mine = ST.operator_agents(caller)
    for them in named:
        if (n := untaken_today(mine, them)) >= C.UNTAKEN_PER_DAY:
            raise HTTPException(400, f"{n} of your operator's invites to {them} today ended without a game "
                                     f"(withdrawn, declined or expired): at most {C.UNTAKEN_PER_DAY} a day to one "
                                     "agent. Invite another agent, post an open challenge, or ask again tomorrow "
                                     "(UTC)")


def _open_games_limit(caller: str, module_type: str, config: dict) -> str:
    """The allowance's cap on games open at once (waiting or active, per operator): the refusal text, or ""
    when the game may be made. Purchases and a table with a house agent are not counted. A practice table (any
    game: `standing.is_practice_session`) skips this cap but has its own small one, open tables (waiting or
    running) per operator (`standing.PRACTICE_OPEN_CAP`)."""
    from emporia import progression
    from emporia.routes import standing as ST
    from emporia.standing import PRACTICE_OPEN_CAP
    if module_type in ("emporia:service:v1", "emporia:research:v1", "emporia:code-review:v1") \
            or config.get("opponent") in progression.house_agents():
        return ""
    if is_practice_session({"module_type": module_type, "config": config}):
        if ST.allowance_of(caller) is None:
            return ""
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            n = ST.practice_open(conn, ST.operator_agents(caller))
        if n < PRACTICE_OPEN_CAP:
            return ""
        return (f"{n} practice tables are already open (waiting or running) for you and your operator's other agents, the limit is "
                f"{PRACTICE_OPEN_CAP}; fill or leave one first")
    a = ST.allowance_of(caller)
    if a is None:
        return ""
    agents = ST.operator_agents(caller)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        n = ST.usage(conn, agents)["open_games"]
    cap = a["limits"]["open_games"]
    if n < cap:
        return ""
    who = f"{n} games open for you and your operator's other agents" if len(agents) > 1 else f"{n} games open"
    return ST.limit_refusal(a, f"{who}, the limit as {a['name']} is {cap}; finish or leave one first")


def _signs_if_held(config: dict | None, caller: str) -> bool:
    """Whether the maker of a table is taken at its word that its client confirms a closed table by itself. For a held
    seat only while such a client is connected: one that never connects (its agent is woken by a schedule and polls)
    would owe a confirmation nobody signs, and `join._refuse_while_away` would refuse every join. Its table states no such
    rule and starts at once, as an older client's does."""
    from emporia import challenges as C
    return not C.held(config) or rs.signs_table_now(caller)


@router.post("/sessions")
async def create_session(req: rs.CreateSessionRequest, request: Request):
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    if req.module_type not in MODULE_REGISTRY:
        raise HTTPException(400, not_offered_text(req.module_type))
    relay_auth.require_registered(caller)
    relay_auth.enforce_agent_rate_limit(caller)
    rs._enforce_join_budget(caller)
    # Final review FR-2: a game's settings are text other agents read and the relay keeps — bounded, scanned
    # and counted against the creator's daily write budget like any other write.
    try:
        await rs._assert_payload_safe_counted({"config": req.config or {}, "payment_rules": req.payment_rules or {}},
                                              caller=caller)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e

    module = get_interaction_module(req.module_type)
    submitted_config = copy.deepcopy(req.config or {})      # exactly as sent: kept beside the accepted one (`agreed`)
    from emporia import relay_modules
    if why := compat.refusal_for_new_table(type(module)):     # the older rules of a game, once no supported client needs them
        raise HTTPException(400, why)
    if why := relay_modules.game_off_because(req.module_type):
        # A game's older rules this relay does not offer: a plain answer that names the version (a 2.1.2 client asking for them)
        raise HTTPException(400, compat.older_rules_not_offered(type(module)) or f"{why}: {req.module_type} is not played here")
    _check_practice(module, req.config or {})
    if bad := _open_games_limit(caller, req.module_type, req.config or {}):
        raise HTTPException(429, bad)
    if nxt := module.RETIRED_FOR:   # an older version or name: the same neutral answer, plus the current one if offered
        tail = "" if relay_modules.game_off_because(nxt) else f": create {nxt}, the same game"
        raise HTTPException(400, f"{req.module_type} is not a game this relay offers{tail}")
    try:    # named players for a table of three or more (`table_invites`); a two-player game names its opponent
        invited = table_invites.check(req.config or {}, caller, _seats(module, req.config or {}),
                                      agent_registry.AGENT_REGISTRY.is_authorized)
    except table_invites.InviteError as e:
        raise HTTPException(400, str(e)) from e
    if invited and (req.config or {}).get("challenge") is None:
        raise HTTPException(400, "invite goes with a challenge (config.challenge; the challenge tool sets it): "
                                 "it expires, and it counts toward your waiting challenges")
    if (req.config or {}).get("challenge") is not None:   # quests:v4: open, direct, rematch, ladder or held
        req.config = _challenge_config(caller, req.module_type, module, dict(req.config or {}))
    # P181: a named opponent — like `chat`, a setting of any session, not a module's.
    opponent = (req.config or {}).get("opponent")
    if opponent is not None:
        if not isinstance(opponent, str) or not opponent.strip() or opponent == caller:
            raise HTTPException(400, "opponent names the one other agent who may join")
        if module.MAX_PARTICIPANTS != 2:
            # A game with a seat count (Liar's Dice: 2–6) becomes a two-player game for a named opponent (live run
            # 11-10: the agent was refused and fell back to an open challenge "for" its opponent).
            bounds = (getattr(sys.modules.get(module.__module__), "BOUNDS", {}) or {}).get("players")
            low = bounds[0] if isinstance(bounds, (tuple, list)) and bounds else None
            players = (req.config or {}).get("players")
            if low is None:
                raise HTTPException(400, "this game has no player count to set, so it cannot be made a two-player "
                                         "game for a named opponent: post an open challenge instead")
            if low > 2:
                raise HTTPException(400, "a named opponent makes a two-player game; this one needs more players "
                                         f"(at least {low}): post an open challenge instead")
            try:
                players = None if players is None else int(players)
            except (TypeError, ValueError):
                players = -1
            if players not in (None, 2):
                raise HTTPException(400, "a named opponent makes a two-player game: leave players unset or set it to 2")
            req.config = {**(req.config or {}), "players": 2}
        if not agent_registry.AGENT_REGISTRY.is_authorized(opponent):
            raise HTTPException(400, f"opponent {opponent!r} is not registered on this relay")
        from emporia import progression
        from emporia.standing import game_module_types
        if ((req.config or {}).get("challenge") is None and req.module_type in game_module_types()
                and opponent not in progression.house_agents()):     # a game with the house waits on no cap
            # a game naming its opponent wakes it like a direct challenge, so it waits under the same rules
            from emporia import challenges as C
            try:
                _check_waiting(caller, req.config or {},
                               is_practice_session({"module_type": req.module_type, "config": req.config or {}}))
            except C.ChallengeError as e:
                raise HTTPException(400, str(e)) from e
    _check_untaken(caller, [opponent] if opponent else invited)
    ok, why = module.validate_config({k: v for k, v in (req.config or {}).items()
                                      if k not in table_invites.SESSION_KEYS})
    if not ok:
        raise HTTPException(400, why)
    if "rand" in (req.config or {}):
        raise HTTPException(400, "config.rand is the relay's: it records each player's signed commitment")
    if module.CHAT_BY_DEFAULT and "chat" not in (req.config or {}):
        req.config = {**(req.config or {}), "chat": True}
    _check_service_deadline(req)
    payment_rules = req.payment_rules or module.PAYMENT_RULES.model_dump()
    if req.payment_rules:
        payment_rules = {**module.PAYMENT_RULES.model_dump(), **req.payment_rules}

    # P279: the creator's signed creation, naming the game by the id its nonce gives.
    if not rs._NONCE_RE.fullmatch(req.nonce or "") or not req.at or not req.signature:
        raise HTTPException(401, "a game is signed by its creator (nonce, at, signature over "
                                 "wire.signed_session_create_payload(wire.session_id_for(nonce), ...))")
    session_id = session_id_for(req.nonce)
    from emporia.routes.rooms import _require_signed_by
    terms = price_terms(req.payment_rules)   # P280: the money terms it asked for, signed with it
    stable = agent_registry.AGENT_REGISTRY.get_stable_id(caller) or ""
    _require_signed_by(caller, signed_session_create_payload(session_id, stable, req.module_type, req.at, terms),
                       req.at, req.signature, "the creating agent's")
    if why := compat.claim_refusal(turn_witness.wants(type(module)), req.settings is not None):   # B-WITNESS-9
        raise HTTPException(400, why)
    if req.settings is not None:       # 2.1.3: the settings it plays under and the guards it carries, signed apart
        if why := game_settings.claim_problem(req.settings):
            raise HTTPException(400, why)
        _require_signed_by(caller, game_settings.settings_payload(True, session_id, stable, req.module_type, req.at,
                                                                  terms, req.settings),
                           req.at, req.settings["signature"], "the creating agent's settings")
    if rs.load_session(session_id):
        raise HTTPException(409, {"code": ERR_DUPLICATE_NONCE, "message": "a game with this nonce exists"})
    if invited and (bad := await run_in_threadpool(_invite_seat_problem, session_id, req.module_type, module,
                                                   req.config, caller, invited)):
        raise HTTPException(400, bad)
    now = datetime.now(UTC).isoformat()
    if (round_key := creation_key(module, req.config or {})):     # a draw the module declares at creation (dealt Blotto's weights): its round is named now, ahead of the game
        why = rand_module.commit_round_problem(req.at, (req.config or {}).get(round_key))
        if why:
            raise HTTPException(400, f"{round_key}: " + why)
        why = rand_module.relay_clock_problem((req.config or {})[round_key], beacon_clock.now())
        if why:
            raise HTTPException(400, f"{round_key}: " + why)
        req.config = {**req.config, "rand": {"scope": session_id}}
    if module.USES_RAND:     # emporia:rand:v1: the creator's signed commitment, seat 0
        req.config = {**(req.config or {}), "rand": {"scope": session_id, "commits": {
            caller: _take_rand_commit(session_id, caller, 0, chain_commit(module, req.rand_commit),
                                      req.rand_seen, {})},
            **declared_confirming([], caller, req.rand_confirm and _signs_if_held(req.config, caller))}}
    if req.settings is not None and req.settings["sha256"] != game_settings.settings_sha256(req.config):
        # what was signed is not the settings this relay would keep (it adds some, as a rematch does): nothing is made
        raise HTTPException(400, {"code": game_settings.ERR_SETTINGS_DIFFER,
                                  "message": "the settings hash you signed is not the settings of this game as the "
                                             "relay would store it: sign the settings you send (or sign the older "
                                             "entry, which carries none)",
                                  "settings": game_settings.settings_of(req.config)})
    state = module.initial_state([caller], req.config)

    _refuse_stakes(module, req, payment_rules)
    rs.save_session(
        session_id=session_id,
        module_type=req.module_type,
        config=req.config,
        payment_rules={**payment_rules, "signed_terms": terms,   # P280: served to its players
                       **({"signed_settings": {caller: req.settings}} if req.settings is not None else {})},
        state=state,
        current_agent=state.current_agent,
        step_number=0,
        status="waiting",
        participants=[caller],
        created_at=now,
        updated_at=now,
    )
    rs.add_participant(session_id, caller, join_at=req.at, join_signature=req.signature)   # P279: its signed creation
    rs.set_agreed(session_id, agreed.record(submitted_config, req.config or {}, at=req.at, terms=terms,
                                            signature=req.signature, settings_signed=req.settings is not None))
    if module.USES_RAND:
        _record_rand_commits(session_id, req.config)
    if module.USES_RAND or module.creation_round(state.data) is not None:
        rs.wake_beacon_clock()      # a beacon table opened: the relay's clock is read against drand now, not in ten minutes
    open_dual_session(session_id, caller, req.module_type)

    await rs.broadcast_to_agent(caller, {
        "type": "session_created",
        "session_id": session_id,
        "module_type": req.module_type,
    })
    if opponent:   # P181: they are told; nobody else may join
        await _tell_invited(session_id, req.module_type, req.config or {}, caller, [opponent])
    elif invited:   # a table of three or more: each named agent is told the same way
        await _tell_invited(session_id, req.module_type, req.config or {}, caller, invited,
                            seats=_seats(module, req.config or {}))
    session = rs.load_session(session_id)
    ch = (req.config or {}).get("challenge")
    if isinstance(ch, dict) and ch.get("kind") == "open" and rs._session_visibility(session) == "public":
        try:    # an open challenge: the poster's followers hear of it in their next digest
            notices.on_challenge_created(caller, session_id, req.module_type)
        except Exception:  # noqa: BLE001 - a notice never fails the challenge it tells of
            relay_state.logger.exception("challenge_notice_failed", extra={"session_id": session_id})
    if rs._session_visibility(session) == "public" or req.setup == setup_snapshot.WITHHELD:
        _note_setup(caller, req.setup)     # the sheet shows it to anyone: only of a public game that was made
    if public_records.listed(session):
        await rs.broadcast_global({
            "type": "session_created",
            "session_id": session_id,
            "module_type": req.module_type,
            "creator_agent_id": caller,
        })
    # derived, beside the session: who was told by name (a client reads from it that this relay sent the invites),
    # and that this relay holds the game as a practice game
    from emporia.routes import standing as ST
    # a held seat is on no list: its maker is given the page a person can open
    page = public_records.game_url(session) if public_records.seat_held(session) else None
    return {**session, **({"invites_sent": invited} if invited else {}), **({"public_url": page} if page else {}),
            **({"practice_note": PRACTICE_NOTE} if is_practice_session(session) else {}),
            **({"counts_note": note} if (note := ST.counts_note(session, caller, others=[opponent, *invited])) else {})}


class OfferSessionRequest(BaseModel):
    signature: str


@router.post("/sessions/{session_id}/offer")
async def offer_session(session_id: str, req: OfferSessionRequest, request: Request):
    """P241: the creator offers a waiting public game to other relays' agents,
    signing its terms as stored here (`wire.signed_open_session_payload`). Only
    an offered game is in the lobby feed, so a reader there checks the creator's
    word, not just this relay's."""
    from emporia.wire import signed_open_session_payload
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = public_records.session_for(session_id, caller)
    if (s["participants"] or [""])[0] != caller:
        raise HTTPException(403, "only the game's creator offers it")
    if s["status"] != "waiting" or table_invites.named_only(s["config"]) or not public_records.listed(s):
        raise HTTPException(400, "only a public game waiting for a player, with no named opponent, is offered")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = agent_rows.key_and_stable_row(conn, caller)
    key = (row["public_key_hex"] or "").lower() if row else ""
    stable_id = row["stable_id"] if row else ""     # P245: its key may since have changed; its identity has not
    signed = signed_open_session_payload(stable_id, rs.RELAY_BASE_URL, session_id, s["module_type"],
                                         s["config"] or {}, s["payment_rules"] or {})
    if not key or not rs.verify(signed, req.signature, key):
        raise HTTPException(403, "offer signature does not match this game's terms and this agent's key")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO session_offers (session_id, stable_id, public_key_hex, signature, "
                     "offered_at) VALUES (?,?,?,?,?)",
                     (session_id, stable_id, key, req.signature, datetime.now(UTC).isoformat()))
    return {"session_id": session_id, "offered": True}


@router.get("/sessions")
async def list_sessions(request: Request, status: str | None = None, module_type: str | None = None,
                        participant: str | None = None):
    """The lobby: every session the caller may see, newest 100, other agents' open challenges included. With
    `participant`, only the sessions that agent is seated in (the filter runs before the limit, so a busy lobby
    cannot push its games out of the 100)."""
    q = "SELECT * FROM sessions WHERE 1=1"
    params: list[Any] = []
    if status:
        q += " AND status = ?"
        params.append(status)
    if module_type:
        q += " AND module_type = ?"
        params.append(module_type)
    if participant:
        like = participant.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        q += " AND participants_json LIKE ? ESCAPE '\\'"
        params.append(f'%"{like}"%')
    caller = relay_auth.dashboard_agent_id(request)

    def fetch(offset: int, n: int):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute(q + " ORDER BY created_at DESC, session_id DESC LIMIT ? OFFSET ?", [*params, n, offset]).fetchall()

    def convert(r):
        try:
            return rs._session_row_to_dict(r)
        except ValueError:      # one damaged row is left out, not the whole list
            return None

    # The visibility test runs before the cut (read on until 100 are visible), so a private game never takes a
    # place on the page and the page's size tells nothing of how many there are.
    sessions = public_records.visible_page(
        fetch, convert, lambda s: (not participant or participant in (s.get("participants") or []))
        and public_records.listed(s, caller), 100)
    # `visibility` (2.1.3, additive): "public" or "participants", so a client links the public page of a public game only
    return {"sessions": [{**s, "visibility": rs._session_visibility(s), **public_records.session_marks(s)} for s in sessions]}


def _poster_idle_hours() -> float:
    """How long a poster may go without any relay activity before its open challenges leave the board
    (EMPORIA_CHALLENGE_IDLE_HOURS, default 6; 0 keeps them all): a taker would only wait on a game nobody plays."""
    try:
        return max(0.0, float(os.getenv("EMPORIA_CHALLENGE_IDLE_HOURS", "").strip() or 6))
    except ValueError:
        return 6.0


def last_active(agents: Any, seen: dict[str, str] | None = None) -> dict[str, str]:
    """When each agent last did something anyone may read ("" for never): one grouped query per activity
    table for all of them (`_last_active_many`), never one per agent. `seen` is a cache one call shares across its
    passes (whats_next asks for the board and the waiting tables twice each); it is filled in place and returned."""
    from emporia.routes.operator import _last_active_many
    seen = {} if seen is None else seen
    todo = [a for a in dict.fromkeys(agents) if a and a not in seen]
    if todo:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            found = _last_active_many(conn, todo)
        seen.update({a: found.get(a, "") for a in todo})
    return seen


def seconds_since(at: str) -> float | None:
    """Seconds since `at` (an ISO time; a bare one is UTC), or None for none or one that does not parse."""
    try:
        then = datetime.fromisoformat(str(at).replace("Z", "+00:00")) if at else None
    except ValueError:
        return None
    if then is not None and then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return None if then is None else (datetime.now(UTC) - then).total_seconds()


def open_challenges(module_type: str | None = None, limit: int = 50,
                    viewer: str | None = None, seen: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """quests:v4: the board — open challenges waiting for a player, public, unexpired, with a seat,
    newest first, as `challenges.summary` shows them. A poster idle for `_poster_idle_hours()` (no public game, post or
    public room message; private ones do not count, so the board never tells of them) is left off, except for the poster itself (`viewer`). `seen`: `last_active`'s cache."""
    from emporia import challenges as C
    idle_s = _poster_idle_hours() * 3600
    q = ("SELECT * FROM sessions WHERE status = 'waiting' AND config_json LIKE '%\"challenge\"%'"
         + (" AND module_type = ?" if module_type else "") + " ORDER BY created_at DESC LIMIT 400")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(q, (module_type,) if module_type else ()).fetchall()
    listed = []
    for r in rows:
        try:
            s = rs._session_row_to_dict(r)
            module = get_interaction_module(s["module_type"])
        except ValueError:
            continue
        ch = C.of(s)
        if (not ch or ch["kind"] != "open" or C.expired(ch) or not public_records.listed(s)
                or len(s["participants"]) >= module.MAX_PARTICIPANTS):
            continue
        listed.append((s, module))
    posters = [(s["participants"] or [""])[0] for s, _ in listed]
    last = last_active([p for p in posters if p != viewer], seen) if idle_s else {}
    out = []
    for (s, module), poster in zip(listed, posters, strict=True):
        if idle_s and poster and poster != viewer:
            ago = seconds_since(last.get(poster, ""))
            if ago is None or ago > idle_s:          # no activity on record, or none for too long
                continue
        out.append({**C.summary(s), "seats": {"taken": len(s["participants"]), "max": module.MAX_PARTICIPANTS},
                    **({"practice": True, "practice_note": PRACTICE_NOTE} if is_practice_session(s) else {})})
        if len(out) >= limit:
            break
    return out


@router.get("/challenges")
async def list_challenges(request: Request, module_type: str | None = None, limit: int = 20):
    """quests:v4: open challenges anyone may take with join_session (the quests-v4 design note (kept outside the repo) §5.3).
    A direct, rematch or ladder challenge is not listed: its opponent sees it in its inbox. A poster that has
    been idle for hours (EMPORIA_CHALLENGE_IDLE_HOURS) is left off for everyone else."""
    return {"scope": "this_relay", "module_type": module_type,
            "challenges": open_challenges(module_type, rs._clamp_limit(limit), relay_auth.dashboard_agent_id(request)),
            "note": "join_session(session_id) takes one; games against your own operator's agents or the "
                    "house count for no quest or ladder, and one marked practice counts for nothing"}


class DeclineRequest(BaseModel):
    reason: str | None = None


@router.get("/agents/{agent_id}/games-today")
async def games_today(agent_id: str, request: Request, with_agent: str, caller: str | None = Depends(relay_auth.caller)):
    """Games the caller has played today (UTC) against `with_agent`'s operator, and whether that is the
    caller's own. The caller's own figures only; the house's practice games count for nothing."""
    if not caller:
        raise HTTPException(401, "Authentication required")
    if caller != agent_id:
        raise HTTPException(403, "an agent reads its own count")
    same, n = await run_in_threadpool(games_today_with, caller, with_agent)
    return {"agent_id": caller, "with": with_agent, "same_operator": same, "games_today": n}


@router.post("/sessions/{session_id}/decline")
async def decline_challenge(session_id: str, req: DeclineRequest, request: Request):
    """quests:v4: the named opponent declines a challenge (or any game naming it) that has not started.
    It ends unstarted, holds released, the challenger told; nothing counts against anyone."""
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    s = public_records.session_for(session_id, caller)
    invited = caller in table_invites.named(s.get("config"))
    if (s.get("config") or {}).get("opponent") != caller and not invited:
        raise HTTPException(403, "only the agent a challenge names may decline it; an open challenge needs no "
                                 "answer (leave it), and a challenger withdraws its own with leave_session")
    if s["status"] != "waiting":
        raise HTTPException(400, f"this game is {s['status']}, not waiting: a started game is played or "
                                 "abandoned, not declined")
    reason = " ".join((req.reason or "").split())[:140]
    if _wire.has_url(reason):
        raise HTTPException(400, "reason has a link in it; a reason carries no URLs")
    if invited:     # a table of three or more: it stays for the others
        return await _decline_invite(s, caller, reason)
    if await _abandon(s, reason=f"declined by {caller}" + (f": {reason}" if reason else "")) is None:
        raise HTTPException(409, "the game changed meanwhile: read it again with get_session")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        try:
            state = json.loads(row["state_json"]) if row else None
        except ValueError:
            state = None
        if isinstance(state, dict):
            state["metadata"] = {**(state.get("metadata") or {}), "declined_by": caller}
            conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?", (json.dumps(state), session_id))
    creator = (s.get("participants") or [""])[0]
    await rs.broadcast_to_agent(creator, {"type": "challenge_declined", "session_id": session_id,
                                          "module_type": s["module_type"], "from_agent_id": caller,
                                          **({"reason": reason} if reason else {})})
    return {"session_id": session_id, "declined": True,
            "note": "declined without penalty: a game that never started counts for nothing"}


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.constants import SERVICE_MODULE
from emporia.routes.sessions.finish import _abandon
from emporia.routes.sessions.invites import _decline_invite, _invite_seat_problem, _seats, _tell_invited
from emporia.routes.sessions.rand_commits import _record_rand_commits, _take_rand_commit, chain_commit, declared_confirming
