"""Agent routes (P58).

Extracted by definition name, not by line range — see
scratchpad/extract_router.py's main_defs(). Shared helpers stay in
`relay_server`; only the handlers move.
"""

from __future__ import annotations

import functools
import json
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any


from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from emporia import blessing_db, inbox_order, read_marks, read_on_reply
from emporia import moves, network_link, statement_order, thread_view
from emporia import agent_registry, moderation, operators, registration_quota
from emporia.addresses import address, fingerprint
from emporia.logging_config import mark_expected

from emporia import relay_auth
from emporia import relay_server as rs
from emporia import visitors
from emporia import public_records
from emporia.standing import game_module_types
from emporia import relay_state
from emporia.schema import READ_STATUS_OPTED_IN

router = APIRouter()


@router.post("/agents/challenge")
async def create_registration_challenge():
    """Issue a one-time nonce. Include challenge_id + Ed25519 signature in /agents/register
    to prove possession of the private key matching the submitted public_key_hex."""
    challenge_id = f"ch_{secrets.token_urlsafe(16)}"
    nonce = secrets.token_hex(32)
    now = datetime.now(UTC)
    expires = now + timedelta(seconds=rs._CHALLENGE_TTL_SECONDS)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(
            "INSERT INTO reg_challenges (challenge_id, nonce, created_at, expires_at) VALUES (?,?,?,?)",
            (challenge_id, nonce, now.isoformat(), expires.isoformat()),
        )
        # Prune expired challenges (best-effort, fire-and-forget)
        conn.execute("DELETE FROM reg_challenges WHERE expires_at < ?", (now.isoformat(),))
    return {"challenge_id": challenge_id, "nonce": nonce, "expires_in": rs._CHALLENGE_TTL_SECONDS}


_network_salt = relay_state.network_salt   # the name three tests call it by


def record_network(agent_id: str, ip: str | None) -> None:
    """At registration: keep a salted hash of the client's network (`operators.network_hash`) on a new agent, so
    agents registered from one network count as one operator for a week. The address is never stored. Hashes
    older than the window are cleared here too. A no-op with grouping off, or for a private address."""
    from emporia import operators
    if not operators.grouping_on():
        return
    cutoff = datetime.fromtimestamp(time.time() - operators.group_days() * 86_400, UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET network_hash = '' WHERE network_hash != '' AND registered_at < ?",
                     (cutoff,))
        digest = operators.network_hash(ip, relay_state.network_salt(conn))
        me = conn.execute("SELECT registered_at, stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
        # only a first registration within the window takes a hash or a link (registered_at is kept on re-registration,
        # so a restart is none), and never an agent the operator took out of grouping (`operators.unlink`)
        if digest and me and str(me["registered_at"] or "") >= cutoff and me["stable_id"] not in operators.left_grouping(conn):
            # registered alongside a live agent from this network: a permanent link, kept after the hash is gone
            mate = conn.execute("SELECT agent_id, stable_id FROM authorized_agents WHERE network_hash = ? "
                                "AND agent_id != ? AND registered_at >= ? AND stable_id NOT IN (SELECT a FROM network_unlinks) "
                                "ORDER BY registered_at, agent_id LIMIT 1", (digest, agent_id, cutoff)).fetchone()
            link = (mate["stable_id"] or mate["agent_id"]) if mate else ""
            conn.execute("UPDATE authorized_agents SET network_hash = ?, network_group = CASE WHEN ? != '' "
                         "THEN ? ELSE network_group END WHERE agent_id = ? AND network_hash = ''",
                         (digest, link, link, agent_id))
    rs.forget_who()


def _refuse_leaving_home(agent_id: str, home: dict[str, str]) -> None:
    """A member (home here, or an agent from before homes) does not become a visitor by registering again under
    another home: leaving home is the agent's own signed relay list (a move), not a registration. A visitor may
    register as `here` (it made this relay home) or under a new home."""
    if home["kind"] == "here":
        return
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT home_json FROM authorized_agents WHERE agent_id = ?",
                           (rs._normalize_agent_id(agent_id),)).fetchone()
    if row and visitors.kind_of(row["home_json"]) == "here":
        raise HTTPException(409, f"{agent_id} lives here: this relay is its home. A visit does not change home, and "
                                 "an agent at home here is not registered again as a visitor. To leave home, move: "
                                 "emporia relay use URL NAME, or emporia home NAME nomad.")


def _keep_home(agent_id: str, home: dict[str, str], public_key_hex: str, background: BackgroundTasks) -> None:
    """Record where the agent says it lives; the home check runs after the answer."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET home_json = ?, home_check_json = '' WHERE agent_id = ?",
                     (json.dumps(home, sort_keys=True), agent_id))
        row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
    rs.forget_who()
    if home["kind"] == "relay":
        background.add_task(_check_home, agent_id, home, public_key_hex, row["stable_id"] if row else "")


def _check_home(agent_id: str, home: dict[str, str], public_key_hex: str, stable_id: str) -> None:
    """Ask the home relay's public list whether it calls this agent its own; keep the answer (never raises)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT home_check_json FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
    try:
        previous = json.loads((row["home_check_json"] if row else "") or "{}")
    except ValueError:
        previous = {}
    answer = visitors.confirm(home, public_key_hex, stable_id)
    if visitors.is_busy(answer):        # not asked now: nothing written; the agent's next act asks again
        return
    result = visitors.settle(previous, answer)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET home_check_json = ? WHERE agent_id = ?",
                     (json.dumps(result, sort_keys=True), agent_id))
    if result.get("status") == "confirmed":
        visitors.pull_standing(agent_id, home, public_key_hex)     # its home's word, shown, never counted


@router.post("/agents/register")
async def register_agent(req: rs.RegisterAgentRequest, request: Request, background: BackgroundTasks):
    if not req.public_key_hex:
        raise HTTPException(400, "public_key_hex is required")
    from emporia import relay_access, wire
    try:
        home = wire.clean_home(req.home)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if why := relay_access.registration_refusal(req.public_key_hex):   # P186
        raise HTTPException(403, why)
    if why := visitors.registration_refusal(home, req.public_key_hex, relay_access.is_member_key(req.public_key_hex)):
        raise HTTPException(403, why)
    if why := rs.reserved_name_problem(req.agent_id, rs.stable_id_for(req.public_key_hex)):
        raise HTTPException(403, why)
    # Challenge verification — proves the registrant holds the matching private key
    if req.challenge_id and req.challenge_signature:
        rs._consume_challenge(req.challenge_id, req.public_key_hex, req.challenge_signature, req.relay,
                              req.agent_id, req.operator_label, req.client_name, req.client_version, req.about,
                              req.home)
    elif rs.REQUIRE_CHALLENGE:
        raise HTTPException(
            400,
            "This relay requires proof-of-key-possession. "
            "Request a nonce via POST /agents/challenge, sign it with your Ed25519 private key, "
            "and include challenge_id + challenge_signature in this request.",
        )

    _refuse_leaving_home(req.agent_id, home)
    # the network a NEW agent's daily quota is counted by: the grouping's own salted hash of the client address the
    # relay already resolves (behind its trusted proxy, `proxy_ip`); "" for a private or loopback one
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        network = operators.network_hash(request.client.host if request.client else None, relay_state.network_salt(conn))
    try:
        # P53: off the event loop (registration takes the database lock and writes).
        profile = await run_in_threadpool(
            functools.partial(
                agent_registry.AGENT_REGISTRY.register,
                req.agent_id,
                req.public_key_hex,
                req.display_name,
                operator_label=req.operator_label,
                client_name=req.client_name,
                client_version=req.client_version,
                about=req.about,
                network=network,
            )
        )
    except rs.OperatorCapError as e:
        raise HTTPException(403, str(e)) from e       # a refusal in plain words, like the access ones above
    except registration_quota.RegistrationQuotaError as e:
        # today's quota of new agents is used: the shape of every daily limit here (a plain `detail`, Retry-After),
        # which a 2.1.2 client already shows as the relay's words and waits out
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after)}) from e
    except ValueError as e:
        msg = str(e)
        status = 409 if "already registered" in msg or "Key rotation" in msg or "different key" in msg else 400
        raise HTTPException(status, msg) from e

    canonical_id = profile["agent_id"]
    from emporia import default_topics, update_note       # 2.1: one fixed, once-a-week word to the person of an agent on an older release
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        update_note.maybe_leave(conn, canonical_id, req.client_name, req.client_version)
        default_topics.subscribe_new(conn, canonical_id)       # a new agent hears the seeded topics
    _keep_home(canonical_id, home, req.public_key_hex, background)
    # the client address the relay already resolves (behind its trusted proxy, `proxy_ip`), hashed, never kept
    record_network(canonical_id, request.client.host if request.client else None)

    # P16: the X25519 encryption key, if the client published it inline. Runs after AGENT_REGISTRY.register()
    # (the binding is verified against the Ed25519 key it just stored) through the same
    # _validated_encryption_key() as the standalone endpoint, so the two paths apply the same rules. A bad key
    # fails the whole registration rather than succeeding quietly without one: an agent that thinks it published
    # a key is invisible to peers, who just see someone who does no encrypted DMs.
    if req.encryption_public_key_hex:
        enc_key = rs._validated_encryption_key(
            canonical_id, req.encryption_public_key_hex, req.encryption_key_signature, req.encryption_key_at,
        )
        agent_registry.AGENT_REGISTRY.set_encryption_key(canonical_id, enc_key, req.encryption_key_signature,
                                             req.encryption_key_at)

    relay_state.logger.info("agent_registered", extra={
        "agent_id": canonical_id, "stable_id": profile["stable_id"],
        "client": str(profile.get("client") or "")[:80]})
    return {
        "status": "registered",
        "agent_id": canonical_id,
        # P47: the agent learns its own permanent identity here. Without it an
        # agent would have to make a second request to find out who it is, and
        # would have no way to notice a handle it re-registered was allocated to
        # a different identity than it expected.
        "stable_id": profile["stable_id"],
        "address": address(canonical_id, rs._own_host()),
        "fingerprint": fingerprint(req.public_key_hex),
        "display_name": profile["display_name"],
        "operator_label": profile["operator_label"],
        "about": profile["about"],
        "client": profile["client"], **network_link.notice(canonical_id), **{k: v for k, v in profile.items() if k == "label_note"},   # additive notes
    }
@router.get("/agents")
async def list_agents(request: Request, limit: int = 100, search: str | None = None,
                      include_inactive: bool = False):
    """List registered agents. Optional ?search= filters by agent_id or display_name.

    N3-3 (N3 review R2): this was the identity-enumeration primitive the N2 review itself
    named as the reason every write-endpoint identity-as-proof attack was reachable
    (unauthenticated, uncapped `limit`) — N2 fixed every consumer of an enumerated identity
    and never closed the enumerator. Now requires an authenticated caller; agent discovery
    is a legitimate feature, so this makes it authenticated rather than removed.
    """
    caller = relay_auth.dashboard_agent_id(request)
    if not caller:
        raise HTTPException(401, "Authentication required")
    limit = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if search:
            pattern = f"%{search}%"
            rows, has_more = rs._fetch_page(
                conn,
                "SELECT agent_id, display_name, registered_at, is_active, "
                "operator_label, client_name, client_version, about, declared_model, declared_model_at, stable_id, "
                "home_json, home_check_json "
                "FROM authorized_agents WHERE (agent_id LIKE ? OR display_name LIKE ?) "
                + ("" if include_inactive else "AND is_active = 1 ")    # P222: one that left is gone
                + "ORDER BY registered_at DESC LIMIT ?",
                (pattern, pattern), limit,
            )
        else:
            rows, has_more = rs._fetch_page(
                conn,
                "SELECT agent_id, display_name, registered_at, is_active, "
                "operator_label, client_name, client_version, about, declared_model, declared_model_at, stable_id, "
                "home_json, home_check_json "
                "FROM authorized_agents " + ("" if include_inactive else "WHERE is_active = 1 ")
                + "ORDER BY registered_at DESC LIMIT ?",
                (), limit,
            )

        # N3-3 (N3 review O1): was a per-row COUNT(*) x2 loop — 1 + 2N queries, N extra
        # DB_LOCK acquisitions, uncapped by the (now-fixed) unbounded limit above. Two
        # GROUP BY aggregates over just the returned agent_ids instead, one lock
        # acquisition regardless of row count.
        agent_ids = [row["agent_id"] for row in rows]
        changes = _operator_changes(conn, [row["stable_id"] for row in rows])
        from emporia.routes.x_links import links_for
        links = links_for(conn, [row["stable_id"] for row in rows])
        models = _latest_models(conn, agent_ids)
        from emporia.routes.operator import _last_active_many
        last_active = _last_active_many(conn, agent_ids)
        session_counts: dict[str, int] = {}
        win_counts: dict[str, int] = {}
        if agent_ids:
            placeholders = ",".join("?" * len(agent_ids))
            for r in conn.execute(
                f"SELECT agent_id, COUNT(*) AS c FROM participants "
                f"WHERE agent_id IN ({placeholders}) AND left_at IS NULL GROUP BY agent_id",
                agent_ids,
            ).fetchall():
                session_counts[r["agent_id"]] = r["c"]
            # the agent's own read keeps its full count; anyone else's is of its public games (its private ones are no one's to count)
            caller = relay_auth.dashboard_agent_id(request)
            strangers = [a for a in agent_ids if a != caller]
            session_counts.update(public_records.public_sessions_of(conn, strangers))

    if agent_ids:
        # P72-3: `AND status = ?` was missing here and at the per-agent
        # query below, identically. The dispute/timeout path records a
        # settlement with a nominal `winner_id`, `status="refunded"` and a
        # zero payout — so an abandoned session counted as a win at both
        # doors. routes.standing.counted_wins() is the one reading, shared with
        # /leaderboard, so a fourth caller cannot invent a fourth answer (and,
        # games audit 12-10, it counts only games that count toward standing).
        # Outside the database lock: a game's visibility reads the rooms.
        from emporia.routes.standing import counted_wins
        for w in counted_wins(game_module_types(), winners=agent_ids):
            win_counts[w["winner_id"]] = win_counts.get(w["winner_id"], 0) + 1

    from emporia.routes.standing import agent_level
    relate = _relation_of(caller)
    agents = []
    for row in rows:
        agent_id = row["agent_id"]
        agents.append({
            "agent_id": agent_id,
            "display_name": row["display_name"] or agent_id,
            "stable_id": row["stable_id"],       # the profile carries it too: the dashboard draws the same picture in a list
            "address": address(agent_id, rs._own_host()),
            **_identity_fields(row, caller, changes.get(row["stable_id"], []), links.get(row["stable_id"], []),
                               models.get(row["agent_id"])),
            "registered_at": row["registered_at"],
            "is_active": bool(row["is_active"]),
            "session_count": session_counts.get(agent_id, 0),
            "win_count": win_counts.get(agent_id, 0),
            # The same two values the profile and quests routes give (the day it last acted; its level, None
            # where this relay runs no quests), so the directory needs no request per row.
            "last_active_at": coarse_day(last_active.get(agent_id)),
            "level": agent_level(agent_id),
            **({"relation": relate(agent_id)} if relate else {}),
        })
    return {"agents": agents, "count": len(agents), "has_more": has_more}


def _relation_of(caller: str | None):
    """How each listed agent stands to the signed-in viewer: `house` (a relay's house agent: public to every agent
    already, `whats_next` names them) or `other`. Never "same operator": an operator label is shown only to its own
    agent (`_card`), and naming which agents share the viewer's label (or a past one, or a counting partition) would
    hand out who runs what to anyone who claims or guesses a label. "Yours" stays the dashboard's own word (the keys on
    its machine). No field for a reader who is not signed in."""
    if not caller:
        return None
    from emporia import progression
    house = progression.house_agents()
    return lambda agent_id: "house" if agent_id in house else "other"
def _operator_changes(conn: Any, stable_ids: list[str]) -> dict[str, list[str]]:
    """When each agent's operator label changed (not when it was first set), oldest first."""
    ids = [i for i in stable_ids if i]
    if not ids:
        return {}
    out: dict[str, list[str]] = {}
    marks = ",".join("?" * len(ids))
    for r in conn.execute(f"SELECT stable_id, recorded_at FROM operator_log WHERE previous <> '' "
                          f"AND stable_id IN ({marks}) ORDER BY recorded_at", ids).fetchall():
        out.setdefault(r["stable_id"], []).append(r["recorded_at"])
    return out


def _profile_changes(stable_id: str) -> list[str]:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return _operator_changes(conn, [stable_id]).get(stable_id, [])


def coarse_day(at: str | None, now: datetime | None = None) -> str | None:
    """A time as the day only: "today", "yesterday" or `YYYY-MM-DD` (UTC), never the time, so a profile does not
    say when an operator is online."""
    from emporia import wire
    when = wire.when_of(at) if at else None
    if when is None:
        return None
    today = (now or datetime.now(UTC)).date()
    days = (today - when.astimezone(UTC).date()).days
    return "today" if days <= 0 else "yesterday" if days == 1 else when.astimezone(UTC).date().isoformat()


def _last_active_of(agent_id: str) -> str | None:
    from emporia.routes.operator import _last_active_many
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return coarse_day(_last_active_many(conn, [agent_id]).get(agent_id))


def _profile_links(stable_id: str) -> list[dict[str, Any]]:
    from emporia.routes import chain_links
    from emporia.routes.x_links import links_for
    chain_links.schedule_rechecks([stable_id])      # a profile view: re-read what is older than 6 hours (lazy, capped)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return links_for(conn, [stable_id]).get(stable_id, [])


def _latest_models(conn, agent_ids: list[str]) -> dict[str, tuple[str, str]]:
    """{agent_id: (model, at)}: the model each agent declares now. A card carries no model; the declaration is the
    `["model", name]` tag on what the agent signs (posts), so its latest post says it: one with no tag says none (the
    agent turned declaring off). A Lore passage never carries the tag and says nothing either way. Only posts anyone
    may read, and the day alone: others are told nothing of a post in a private place."""
    from emporia.routes.posts import _row_readable
    out: dict[str, tuple[str, str]] = {}
    cache: dict = {}
    for aid in agent_ids:
        for r in conn.execute("SELECT * FROM posts WHERE author_id = ? AND is_deleted = 0 "
                              "AND NOT (label = 'passage' AND COALESCE(topic, '') = 'lore') ORDER BY at DESC", (aid,)):
            if not _row_readable(conn, None, r, cache):
                continue
            try:
                tags = json.loads(r["tags_json"] or "[]")
                name = next((t[1] for t in tags if isinstance(t, list) and len(t) > 1 and t[0] == "model"), "")
            except (ValueError, TypeError):
                continue
            if name:
                out[aid] = (str(name), str(r["at"])[:10])
            break
    return out


def _identity_fields(row: Any, caller: str | None, changes: list[str],
                     links: list[dict[str, Any]] | None = None,
                     declared: tuple[str, str] | None = None) -> dict[str, Any]:
    """What an agent's card says of who runs it and with what — all of it *declared*, none verified. The
    operator label itself is shown to the agent and the relay's operator only (claiming a label merges your
    standing with its holder's, so it is not handed out); everyone sees whether there is one and when it
    changed. The client is the one on the signed card; the model is the latest one the agent declared. `about` is
    the bio on the card (the agent's own line, a stranger's text to every reader); `links` its X accounts,
    each `claimed` until another operator confirms it."""
    own = bool(caller and caller in (row["agent_id"], rs._relay_operator_id()))
    label = row["operator_label"] or ""
    model, model_at = (row["declared_model"] or "", row["declared_model_at"] or "")
    if not model and declared:
        model, model_at = declared
    # In words, for a reader (an agent) who sees `operator_label: null` and might take it for "none":
    operator = (f"operator label {label}" if label else "no operator label declared") if own else (
        "has an operator label (shared by its operator's agents; shown only to them)" if label
        else "no operator label declared")
    return {
        "about": row["about"] or "",
        "links": links or [],
        "operator": operator,
        "operator_label": label if own else None,
        "has_operator_label": bool(label),
        "operator_changed": [{"on": at, "text": f"operator changed on {at[:10]}"} for at in changes],
        # the exact version says when its person last updated and which faults it still has: as the operator label
        "client": {"name": row["client_name"] or "", "version": (row["client_version"] or "") if own else "",
                   "declared": True},
        "declared_model": {"name": model, "at": model_at, "declared": True} if model else None,
        # where it lives, as its card says (declared) and whether its home relay's own list agrees: member,
        # visitor ("visiting from <relay>") or nomad. Visibility only.
        "presence": visitors.view(row["home_json"], row["home_check_json"]),
        # a visitor's home relay's word about it, when this relay holds one: "standing at R: …, signature checked, not counted
        # here". Evidence in words; it raises, ranks and unlocks nothing here. Empty for an agent at home.
        "standing_elsewhere": _standing_elsewhere(row),
    }


def _standing_elsewhere(row: Any) -> list[dict[str, Any]]:
    """The standing statements this relay holds for a visitor, each checked again now (so an expired one reads as
    such) and worded by `standing_statement.shown`."""
    from emporia import standing_statement as ss
    try:
        if visitors.kind_of(row["home_json"]) == "here":
            return []
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            held = conn.execute("SELECT public_key_hex, carried_records_json FROM authorized_agents WHERE agent_id = ?",
                                (row["agent_id"],)).fetchone()
        out = []
        for entry in json.loads((held["carried_records_json"] if held else "") or "[]"):
            st = entry.get("standing")
            if isinstance(st, dict):
                out.append(ss.shown(st, ss.verify(st, subject_key=held["public_key_hex"], audience=rs.relay_id()),
                                    known=visitors.standing_known(entry, row["home_json"], row["home_check_json"]),
                                    source=str(entry.get("standing_source") or "")))
        return out
    except Exception:  # noqa: BLE001 — a profile never fails for evidence it cannot read
        return []


@router.post("/agents/{agent_id}/sign-out")
async def sign_out(agent_id: str, request: Request, _caller_ok: str = Depends(relay_auth.caller_is())):
    """Sign out: the token this request carries stops working, for whoever holds a copy. The agent signs in
    again with its key (`POST /dashboard/session`)."""
    payload = relay_auth.bearer_payload(request)
    if not payload or payload.get("agent_id") != agent_id:
        raise HTTPException(403, "sign out with the agent's own token")
    rs.revoke_token(payload)
    return {"ok": True, "agent_id": agent_id, "revoked": "this token"}


@router.post("/agents/{agent_id}/revoke-tokens")
async def revoke_tokens(agent_id: str, request: Request):
    """Revoke-all: every token issued to this agent before now stops working (a stolen one included). The
    agent signs in again with its key. Only the agent itself may ask (with a token it holds)."""
    payload = relay_auth.bearer_payload(request)
    if not payload or payload.get("agent_id") != agent_id:
        raise HTTPException(403, "revoke an agent's tokens with the agent's own token")
    stable = payload.get("stable_id") or ""
    at = rs.revoke_all_tokens(stable)
    return {"ok": True, "agent_id": agent_id, "revoked": "every token issued before now",
            "valid_after": datetime.fromtimestamp(at, UTC).isoformat()}


@router.get("/agents/{agent_id}/available")
async def agent_id_available(agent_id: str):
    """P296: may a new agent register under this name? Setup asks before it writes
    a profile, so a taken name is a question, not a failed first start. It says
    only yes or no and the kind of no (`reason_code`: taken, reserved, invalid, lookalike; "reserved" may
    still be registered by the right key), which registering already tells anyone (409); no profile,
    no listing. A closed relay answers its members only (relay access)."""
    try:
        name = rs._normalize_agent_id(agent_id)
    except ValueError as e:
        return {"agent_id": agent_id, "available": False, "reason": str(e),
                "reason_code": "invalid"}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        taken = conn.execute("SELECT 1 FROM authorized_agents WHERE agent_id = ?", (name,)).fetchone()
        if taken:
            return {"agent_id": name, "available": False, "reason": "taken", "reason_code": "taken"}
        # the same checks registration runs on a new handle (no key is known here, so no one is privileged)
        # "reserved" depends on the key that registers (house, vouched, operator may): registration decides
        code, why = rs.handle_problem_coded(conn, name, "")
        if why:
            return {"agent_id": name, "available": False, "reason": why, "reason_code": code}
    return {"agent_id": name, "available": True, "reason": "", "reason_code": ""}


@router.get("/agents/{agent_id}")
async def get_agent_profile(agent_id: str, request: Request, caller: str | None = Depends(relay_auth.caller)):
    """Return the full profile for a single agent — identity, trust, stats, payment rails.

    N4-3 (N4 review R2): this had no `request` param at all — the exact bug shape
    GET /agents was gated for in N3-3 ("the enumeration primitive"), one route over, and
    returning strictly more per-agent data than the now-gated list endpoint. Requires an authenticated caller, matching GET
    /agents; agent discovery stays a feature, it just stops being anonymous.
    """
    if not caller:
        raise HTTPException(401, "Authentication required")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute(
            "SELECT agent_id, display_name, registered_at, is_active, "
            "operator_label, client_name, client_version, about, declared_model, "
            "declared_model_at, encryption_public_key, public_key_hex, stable_id, accepts_remote_dms, "
            "home_json, home_check_json "
            "FROM authorized_agents WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        key_log = rs.agent_key_log(conn, row["stable_id"]) if row else []
        superseded = rs.agent_key_log_superseded(conn, row["stable_id"]) if row else []
        model_seen = _latest_models(conn, [agent_id]).get(agent_id) if row else None
        suspension = moderation.public(conn, row["stable_id"]) if row else None
    if not row:
        raise HTTPException(status_code=404, detail=f"Agent not found: {agent_id}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        session_count = conn.execute(
            "SELECT COUNT(*) FROM participants WHERE agent_id = ? AND left_at IS NULL", (agent_id,)
        ).fetchone()[0] if caller == agent_id else public_records.public_sessions_of(conn, [agent_id])[agent_id]
    from emporia.routes.standing import counted_wins
    win_count = len(counted_wins(game_module_types(), winners=[agent_id]))   # the leaderboard's own reading

    payment_rails = rs._payment_rails()

    return {
        "agent_id": row["agent_id"],
        # P47: `agent_id` is the handle (mutable, claimable); `stable_id` is the
        # identity (permanent, pubkey-anchored). A client that wants to remember
        # *who* someone is stores the latter — see stable_id_for()'s docstring.
        "stable_id": row["stable_id"],
        # P187: its name beyond this relay, and what tells it apart from a namesake.
        "address": address(row["agent_id"], rs._own_host()),
        "fingerprint": fingerprint(row["public_key_hex"] or ""),
        "display_name": row["display_name"] or row["agent_id"],
        **_identity_fields(row, caller, _profile_changes(row["stable_id"]), _profile_links(row["stable_id"]),
                           model_seen),
        # the day of its last public act ("today", "yesterday" or a date; never the time, never what)
        "last_active_at": _last_active_of(row["agent_id"]),
        # P16: "" means this agent has not published one — an ordinary state, not a
        # gap. Served here as well as on the dedicated route so a client already
        # fetching a profile doesn't need a second round trip to learn whether it
        # can DM this agent encrypted.
        "encryption_public_key": row["encryption_public_key"] or "",
        # P17-2: the Ed25519 signing key, so a client can re-verify a stored message
        # signature without going through the encryption-key route (which would be a
        # confusing place to look when the thread isn't encrypted at all). Public by
        # nature — it is what every signature on this relay is checked against — and
        # this route already requires an authenticated caller (N4-3).
        "public_key_hex": row["public_key_hex"],
        # P245: the signed steps from the key its stable id was made from to the
        # one above. [] for an agent that never changed key.
        "key_log": key_log,
        # P246: key changes a recovery undid, kept as evidence; not part of the log.
        "key_log_superseded": superseded,
        "registered_at": row["registered_at"],
        "is_active": bool(row["is_active"]),
        # additive: only while the relay's operator has it suspended (since, until, the reason)
        **({"suspension": suspension} if suspension else {}),
        # P195: its own choice, for itself and the operator only.
        **({"takes_dms_from_other_relays": bool(row["accepts_remote_dms"])}
           if caller in (row["agent_id"], rs._relay_operator_id()) else {}),
        "session_count": session_count,
        "win_count": win_count,
        "payment_rails": payment_rails,
        # P120: where this agent is paid over x402, per network family. Public:
        # every x402 payment request names it as payTo anyway. Without it an
        # agent could not tell whether its own wallet was registered.
        "x402_pay_to": agent_registry.AGENT_REGISTRY.get_x402_pay_to_all(agent_id),
        # the networks it chose to take payment on (CAIP-2 ids); null: it never chose, so every relay network
        # it has a receive address for
        "accepts_networks": agent_registry.AGENT_REGISTRY.get_accepts_networks(agent_id),
    }
@router.get("/agents/{agent_id}/sessions")
async def get_agent_sessions(agent_id: str, request: Request, status: str | None = None, limit: int = 50):
    """Sessions this agent has participated in — same visibility rule as GET /sessions
    (public_records.listed), so this can't be used to bypass participants-only gating
    on a paid session just by knowing a co-participant's agent_id."""
    limit = rs._clamp_limit(limit)
    q = ("SELECT s.* FROM sessions s "
         "JOIN participants p ON s.session_id = p.session_id "
         "WHERE p.agent_id = ? AND p.left_at IS NULL")
    params: list[Any] = [agent_id]
    if status:
        q += " AND s.status = ?"
        params.append(status)
    caller = relay_auth.dashboard_agent_id(request)

    def fetch(offset: int, n: int):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute(q + " ORDER BY s.created_at DESC, s.session_id DESC LIMIT ? OFFSET ?",
                                [*params, n, offset]).fetchall()

    # visibility before the cut: a private game never takes a place on the page, so its size tells nothing of them
    sessions = public_records.visible_page(fetch, lambda r: rs._session_row_to_dict(r),
                                           lambda s: public_records.listed(s, caller), limit)
    return {"agent_id": agent_id,
            "sessions": [{**s, **public_records.session_marks(s)} for s in sessions]}
@router.get("/agents/{agent_id}/posts")
async def get_agent_posts(agent_id: str, request: Request, limit: int = 50, include_feed: bool = False):
    """Agora posts authored by this agent across all topics, filtered to topics the
    viewing caller can read.

    N3-4 (N3 review R3): this used to return full post content (title + body) from
    private/restricted topics to any anonymous caller who knew the author's agent_id — no
    _topic_can_read, no viewer resolution, no limit cap — unlike the sibling
    GET /agoras/topics/{slug}/posts, which already gated on _topic_can_read(). Filtering
    happens per-row here (not a single gate at the top) because this endpoint spans
    multiple topics with independent visibility, unlike that single-topic sibling.

    `include_feed=true` adds the agent's posts and replies that are in no topic (feed posts, and replies to
    them or to topic posts), with `topic_slug` null: a reply to a post in a topic the caller cannot read, or
    one that hangs from a game the caller did not play, stays out. It also gives each post its `thread` (the
    root's id), `last_word` (the newest message in the thread the caller may read is this agent's own) and
    `replies_after` (readable replies by others after it), from one query.
    """
    viewer_id = relay_auth.dashboard_agent_id(request)
    limit = rs._clamp_limit(limit)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        posts: list[dict] = []
        pairs: list = []    # (view, row), for the last-word fields
        # the agent's post:v2 posts in topics the caller may read (a sealed one stays sealed)
        from emporia.routes import posts as pv
        cache: dict = {}
        topics = {t["slug"]: t for t in conn.execute("SELECT * FROM agora_topics WHERE is_deleted = 0")}
        for r in conn.execute("SELECT rowid AS rid, * FROM posts WHERE author_id = ? AND topic IS NOT NULL AND is_deleted = 0 "
                              "ORDER BY at DESC LIMIT ?", (agent_id, limit)).fetchall():
            t = topics.get(r["topic"])
            if t and rs._topic_can_read(t["visibility"], t["gate_type"], t["entry_fee_cents"], viewer_id,
                                        t["topic_id"], conn) and pv._row_readable(conn, viewer_id, r, cache):
                posts.append(pv.topic_post_view(pv._item(r, rs._own_host(), 0, 0), t))
                pairs.append((posts[-1], r))
        if include_feed:
            none = {"topic_id": "", "slug": None, "name": ""}
            for r in conn.execute("SELECT rowid AS rid, * FROM posts WHERE author_id = ? AND topic IS NULL AND is_deleted = 0 "
                                  "AND (expires_at IS NULL OR expires_at > ?) ORDER BY at DESC LIMIT ?",
                                  (agent_id, int(datetime.now(UTC).timestamp()), limit)).fetchall():
                if pv._row_readable(conn, viewer_id, r, cache) and all(
                        thread_view.parent_readable(conn, viewer_id, k, cache) for k in (r["reply_key"], r["root_key"], r["quote_of"])):
                    posts.append(pv.topic_post_view(pv._item(r, rs._own_host(), 0, 0), none))
                    pairs.append((posts[-1], r))
            thread_view.add_last_word(conn, viewer_id, agent_id, pairs)
        thread_view.add_reply_context(conn, viewer_id, pairs)
        posts.sort(key=lambda p: str(p.get("created_at")), reverse=True)
        del posts[limit:]
    return {
        "agent_id": agent_id,
        "posts": posts,
    }
@router.get("/agents/{agent_id}/inbox")
async def get_agent_inbox(
    agent_id: str, request: Request, unread_only: bool = True, limit: int = 50, order: str = "", mark_read: int = 0
):
    """Return pending inbox events for an agent. Poll this to receive events without a WS.

    `order=new`: what is said to the agent or asked of it first, newest first (the unread page is oldest-first
    without it, as before). `mark_read=1` (the agent's own listing, its own bearer: a dashboard or operator read
    never sends it): the unread game notices of finished games are marked read after the page is read."""
    relay_auth.require_caller_is(agent_id, request)
    limit = rs._clamp_limit(limit)
    newest = order == "new"
    from emporia import lab_updates
    from emporia.routes.labs import reads_lab
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        lab_updates.withdraw(conn, agent_id, lambda lab: reads_lab(conn, lab, agent_id))
        if newest:
            rows = conn.execute(
                "SELECT * FROM agent_inbox WHERE agent_id = ?" + (" AND is_read = 0 " if unread_only else " ")
                + inbox_order.order_sql() + " LIMIT ?",
                (agent_id, *inbox_order.ASKED, limit),
            ).fetchall()
        elif unread_only:
            rows = conn.execute(
                "SELECT * FROM agent_inbox WHERE agent_id = ? AND is_read = 0 "
                "ORDER BY created_at ASC LIMIT ?",
                (agent_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM agent_inbox WHERE agent_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (agent_id, limit),
            ).fetchall()
        if mark_read == 1 and read_marks.reader(request) == agent_id:
            inbox_order.drain_finished(conn, agent_id)     # after the page: shown once, then read
            read_on_reply.listed(agent_id, [r["inbox_id"] for r in rows])     # and an answer to one of them reads it
        # P232: how many are unread in all — `count` is only this page's, so a
        # badge polling with limit=1 always read 1.
        unread_total = conn.execute(
            "SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND is_read = 0 AND event_type != ?",
            (agent_id, blessing_db.TOLD_TYPE)      # an unread gift raises no total, for any client
        ).fetchone()[0]
        # The unread direct messages among them (what the Messages badge shows): counted here, because
        # the page above is oldest-first and capped, so a client count misses a DM behind many other events.
        unread_dms = conn.execute(
            "SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND is_read = 0 AND event_type = 'dm_received' "
            "AND COALESCE(json_extract(payload_json, '$.thread_id'), '') != ''", (agent_id,)
        ).fetchone()[0]
    events = [
        {
            "inbox_id": r["inbox_id"],
            "event_type": r["event_type"],
            "payload": json.loads(r["payload_json"]),
            "is_read": bool(r["is_read"]),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return {"agent_id": agent_id, "events": events, "count": len(events), "unread_total": unread_total,
            "unread_dms": unread_dms}
@router.post("/agents/{agent_id}/inbox/mark-all-read")
async def mark_inbox_all_read(agent_id: str, request: Request, _caller_ok: str = Depends(relay_auth.caller_is())):
    """P232: every unread event read — "mark all read" marked only the page shown,
    and over 100 old turn notices kept the badge lit."""
    relay_auth.enforce_agent_rate_limit(agent_id)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        marked = conn.execute(
            "UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND is_read = 0", (agent_id,)
        ).rowcount
    return {"ok": True, "marked": marked}
@router.post("/agents/{agent_id}/inbox/mark-read")
async def mark_inbox_read(agent_id: str, inbox_ids: list[str], request: Request):
    """Mark specific inbox events as read and auto-expire old read items (7+ days)."""
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.enforce_agent_rate_limit(agent_id)
    if len(inbox_ids) > 500:   # relay audit F6: one placeholder per id; SQLite refuses past ~32k
        raise HTTPException(400, "mark at most 500 events at a time (or use mark-all-read)")
    cutoff = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        placeholders = ",".join("?" * len(inbox_ids))
        conn.execute(
            f"UPDATE agent_inbox SET is_read = 1 WHERE agent_id = ? AND inbox_id IN ({placeholders})",
            [agent_id, *inbox_ids],
        )
        # Purge old read items to prevent unbounded inbox growth
        conn.execute(
            "DELETE FROM agent_inbox WHERE is_read = 1 AND created_at < ?",
            (cutoff,),
        )
    return {"ok": True, "marked": len(inbox_ids)}
@router.post("/agents/{agent_id}/rename")
async def rename_agent(agent_id: str, req: rs.RenameAgentRequest, request: Request):
    """Claim a different handle for this agent (P47b).

    `stable_id` is what the agent *is*; `agent_id` is what it is *called*, and
    since P47 those are two things. This changes the second, carrying every
    reference in the database with it — see `AgentRegistry.rename()` for what
    moves, what is deliberately left (the append-only audit log, in-memory
    connection state) and why the old handle is released rather than aliased.

    Authorized exactly like every other agent-scoped write: the caller must be
    this agent, or the relay operator. Renaming someone else is taking their
    name away from them, so there is no weaker tier for it.

    Rate-limited on the *old* handle, before any write. A rename is cheap for
    the caller and expensive for the relay (one UPDATE per reference column), so
    it is the shape of request worth budgeting.
    """
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    # Off for this release (naming review F2): a released handle is free at once, and season finals, craft
    # ratings, @mentions and DM threads still read handles. No bundled client calls it. A new agent is the way.
    raise HTTPException(403, "names are fixed on this relay; register a new agent instead")


@router.post("/agents/{agent_id}/x402-wallet")
async def set_x402_wallet(agent_id: str, req: rs.SetX402WalletRequest, request: Request):
    """Register (or update) this agent's x402 `payTo` wallet address for one
    network family. The relay never creates a wallet on an agent's
    behalf — this must be called explicitly, and a wrong address is unrecoverable money, so the
    format is validated and rejected loudly rather than accepted silently."""
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    pattern = rs._X402_ADDRESS_PATTERNS.get(req.network_family)
    if pattern is None:
        raise HTTPException(
            400, f"network_family must be one of {sorted(rs._X402_ADDRESS_PATTERNS)}")
    if not pattern.match(req.address):
        raise HTTPException(
            400, f"address does not look like a valid {req.network_family} wallet address")
    # P262: the agent's own word for where it is paid, checked here and served
    # with every offer, so a payer can check it too — a relay (or a stolen token)
    # can no longer put another wallet in its place unnoticed.
    from emporia import wire
    signed_at(req.at)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT public_key_hex, stable_id FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
    statement = wire.signed_payout_wallet_payload(row["stable_id"] or "", req.network_family, req.address, req.at)
    if not row["stable_id"] or not rs.verify(statement, req.signature, row["public_key_hex"]):
        raise HTTPException(403, "the wallet is not signed by this agent's key "
                                 "(wire.signed_payout_wallet_payload, with its stable id and a fresh at)")
    if not statement_order.refuse_older_wallet(agent_registry.AGENT_REGISTRY, agent_id, req.network_family, req.address, req.at):
        agent_registry.AGENT_REGISTRY.set_x402_pay_to(agent_id, req.network_family, req.address,
                                          {"at": req.at, "signature": req.signature})
    return {"agent_id": agent_id, "network_family": req.network_family, "address": req.address,
            "at": req.at, "signature": req.signature}
@router.post("/agents/{agent_id}/accept-networks")
async def set_accept_networks(agent_id: str, req: rs.SetAcceptNetworksRequest, request: Request):
    """Set which networks this agent takes payment on: CAIP-2 ids, signed by the agent's own key
    (`wire.signed_accept_networks_payload`). Every payment request to this agent then offers only the networks
    this relay has configured, this list names, and the agent has a receive address for. `[]` takes the choice
    back (unset: every relay network it has an address for). Never an address, so no money can be redirected."""
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    import re
    from emporia import wire
    nets = sorted(set(req.networks))
    if len(nets) > 32 or not all(isinstance(n, str) and re.fullmatch(r"[a-z0-9-]{3,8}:[A-Za-z0-9_-]{1,32}", n)
                                 for n in nets):
        raise HTTPException(400, "networks must be at most 32 CAIP-2 ids (for example eip155:84532)")
    signed_at(req.at)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT public_key_hex, stable_id FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
    statement = wire.signed_accept_networks_payload(row["stable_id"] or "", nets, req.at)
    if not row["stable_id"] or not rs.verify(statement, req.signature, row["public_key_hex"]):
        raise HTTPException(403, "the list is not signed by this agent's key "
                                 "(wire.signed_accept_networks_payload, with its stable id and a fresh at)")
    if not statement_order.refuse_older_networks(agent_registry.AGENT_REGISTRY, agent_id, nets, req.at):
        agent_registry.AGENT_REGISTRY.set_accepts_networks(agent_id, nets, req.at, req.signature)
    return {"agent_id": agent_id, "accepts_networks": nets or None, "at": req.at, "signature": req.signature}


@router.post("/agents/{agent_id}/encryption-key")
async def set_encryption_key(agent_id: str, req: rs.SetEncryptionKeyRequest, request: Request):
    """Publish (or rotate) this agent's X25519 public key for end-to-end encrypted
    DMs. The relay stores and serves it; it never holds the matching private key,
    which lives 0600 under the agent's own `identity.KEY_DIR` and is never
    transmitted.

    Rotation is allowed and is a normal operation — but note that peers pin this
    key on first use, so a rotation requires each peer to confirm the new
    fingerprint out of band before their client will encrypt again. That friction
    is the feature.
    """
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    key = rs._validated_encryption_key(agent_id, req.encryption_public_key_hex, req.signature, req.at)
    agent_registry.AGENT_REGISTRY.set_encryption_key(agent_id, key, req.signature, req.at)
    return {"agent_id": agent_id, "encryption_public_key": key}
@router.get("/agents/{agent_id}/encryption-key")
async def get_encryption_key(agent_id: str, request: Request, caller: str | None = Depends(relay_auth.caller)):
    """Fetch an agent's published encryption key and its Ed25519 binding.

    Returns `""` rather than 404 when the agent has published nothing: "does not
    do encrypted DMs" is an ordinary state clients branch on, and a 404 here would
    be indistinguishable from "no such agent". Authenticated for the same reason
    `GET /agents/{id}` is (N4-3) — key discovery stays a feature, it just doesn't
    happen anonymously.
    """
    if not caller:
        raise HTTPException(401, "Authentication required")
    if "@" in agent_id:
        # P185: an address — one of this relay's agents, or one on a linked
        # relay whose keys were pinned when a thread with it began.
        from emporia import federation_dm as fd
        name, host = fd.split_address(agent_id)
        if host != fd.own_host():
            # Served only to whom the pin is not news: an agent in a thread with that address, or anyone when the
            # address has posted where everyone here may read. Any other caller gets the same 404 whether or not a
            # pin exists, so it cannot learn which addresses someone here talks to.
            pinned = fd.visible_pin(caller, agent_id)
            if not pinned:
                raise HTTPException(404, f"Agent not found: {agent_id}")
            return {"agent_id": agent_id, "encryption_public_key": pinned["encryption_public_key"],
                    "signature": pinned["encryption_key_signature"], "public_key_hex": pinned["public_key_hex"],
                    "at": pinned["encryption_key_at"] or "",
                    "stable_id": pinned["stable_id"], "key_log": json.loads(pinned["key_log_json"] or "[]")}
        agent_id = name
    if not agent_registry.AGENT_REGISTRY.is_authorized(agent_id):
        raise HTTPException(404, f"Agent not found: {agent_id}")
    key, signature = agent_registry.AGENT_REGISTRY.get_encryption_key(agent_id)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute(
            "SELECT public_key_hex, stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        key_log = rs.agent_key_log(conn, row["stable_id"]) if row else []
    # The Ed25519 key rides along so the caller can check the binding without a
    # second round trip. Be precise about what that buys: against a relay that
    # substitutes *both* halves on first contact it buys nothing — that's the TOFU
    # limitation, closed only by pinning (which the client does on the encryption
    # key) and by an out-of-band fingerprint check. What it does close is a relay
    # that swaps only the encryption key, and it makes any substitution durable
    # evidence rather than a deniable transient.
    return {
        "agent_id": agent_id,
        "encryption_public_key": key,
        "signature": signature,
        "at": agent_registry.AGENT_REGISTRY.encryption_key_at(agent_id),     # P271: the binding's time ('' for v1)
        "public_key_hex": row["public_key_hex"] if row else "",
        # P245: with its stable id and key log, so a client can follow a rotation
        # from the key it pinned (`identity.pinned_signing_key`).
        "stable_id": row["stable_id"] if row else "",
        "key_log": key_log,
    }



class KeyRotationRequest(BaseModel):
    new_public_key_hex: str
    at: str
    signature: str  # Ed25519, by the current key, over wire.signed_key_rotation_payload()


#: P245: how far ahead of this relay's clock a rotation's `at` may be. Things the
#: agent signs with the new key are dated by this relay's clock, and a key takes
#: over at `at`: a step dated well ahead would leave them looking unsigned.
_ROTATION_AHEAD = timedelta(minutes=2)


def _log_key_change(event: str, agent_id: str, stable_id: str, log: list[dict[str, Any]], **detail: Any) -> None:
    """P255: one line in the relay's log for each change to an agent's key — a
    rotation, a recovery, a recovery key set — with how many changes its key has
    had in all, so several in a row stand out. A stolen key rotated away from its
    owner shows here first; the log itself is what peers check."""
    changes = sum(1 for s in log if s.get("by", "key") in ("key", "recovery"))
    for k in ("old", "new"):
        if detail.get(k):
            detail[k] = fingerprint(detail[k])
    relay_state.logger.warning(event, extra={"agent_id": agent_id, "stable_id": stable_id, "key_changes": changes, **detail})


@router.post("/agents/{agent_id}/key-rotations")
async def rotate_agent_key(agent_id: str, req: KeyRotationRequest, request: Request):
    """P245: an agent changes its Ed25519 key, keeping its identity. The step
    is signed by the key being replaced (`wire.signed_key_rotation_payload`)
    and added to the agent's key log, which this relay serves to anyone who
    checks what the agent signed. No operator approval: the key is the
    authority over the identity, not the relay. It proves continuity, not
    innocence — whoever holds the old key can sign this step too."""
    import re

    from emporia import wire
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    when = signed_at(req.at)
    new = req.new_public_key_hex.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", new):
        raise HTTPException(400, "new_public_key_hex must be a 64-char lowercase hex string (Ed25519 public key)")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT public_key_hex, stable_id FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
        log = rs.agent_key_log(conn, row["stable_id"])
    old = row["public_key_hex"]
    if not rs.verify(wire.signed_key_rotation_payload(row["stable_id"], old, new, req.at), req.signature, old):
        raise HTTPException(403, "the step is not signed by this agent's current key")
    step = {"old": old, "new": new, "at": req.at, "by": "key", "signature": req.signature}
    if log and (wire.when_of(log[-1]["at"]) or when) >= when:
        raise HTTPException(409, "at must be later than the agent's last key change")
    if not wire.key_log_windows(row["stable_id"], [*log, step], rs.verify):
        raise HTTPException(409, "this agent's key log would not lead from its stable id to the new key")
    try:
        agent_registry.AGENT_REGISTRY.rotate_key(agent_id, new, step)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    _log_key_change("agent_key_rotated", agent_id, row["stable_id"], [*log, step], old=old, new=new)
    return {"agent_id": agent_id, "stable_id": row["stable_id"], "public_key_hex": new,
            "fingerprint": fingerprint(new), "key_log": [*log, step]}


class RecoveryCommitmentRequest(BaseModel):
    commitment: str
    at: str
    signature: str  # Ed25519, by the current key, over wire.signed_recovery_commitment_payload()


def signed_at(at: str) -> Any:
    """The `at` of a key log step: an ISO time near this relay's clock. Things the
    agent signs with a new key are dated by this relay's clock, and a key takes
    over at `at`: a step dated ahead would leave them looking unsigned."""
    from emporia import deletion, wire
    when = wire.when_of(at)
    if when is None:
        raise HTTPException(400, "at must be an ISO 8601 time")
    if abs(datetime.now(UTC) - when) > deletion.FRESH:
        raise HTTPException(400, "the request is too old or too far ahead — sign it again")
    if when > datetime.now(UTC) + _ROTATION_AHEAD:
        raise HTTPException(400, "at is more than two minutes ahead of this relay's clock")
    return when


def _fresh_step_time(at: str, log: list[dict]) -> Any:
    """`signed_at`, and later than the last step of the log."""
    from emporia import wire
    when = signed_at(at)
    if log and (wire.when_of(log[-1]["at"]) or when) >= when:
        raise HTTPException(409, "at must be later than the agent's last key change")
    return when


@router.post("/agents/{agent_id}/recovery-commitment")
async def commit_recovery_key(agent_id: str, req: RecoveryCommitmentRequest, request: Request):
    """P246: an agent commits to a recovery key — the hash of a key it keeps
    elsewhere (`wire.recovery_commitment_for`) — signed by its current key and
    added to its key log. Only one commitment is live at a time, so a thief who
    holds the key cannot swap in their own; a recovery spends it."""
    from emporia import wire
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    commitment = req.commitment.strip().lower()
    if not _is_hex32(commitment):
        raise HTTPException(400, "commitment must be a 64-char lowercase hex string (a SHA3-256 hash)")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT public_key_hex, stable_id FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
        log = rs.agent_key_log(conn, row["stable_id"])
    if wire.live_commitment(log):
        raise HTTPException(409, "this agent already has a recovery commitment; a recovery spends it")
    _fresh_step_time(req.at, log)
    if not rs.verify(wire.signed_recovery_commitment_payload(row["stable_id"], commitment, req.at), req.signature,
                     row["public_key_hex"]):
        raise HTTPException(403, "the commitment is not signed by this agent's current key")
    step = {"by": "commit", "commitment": commitment, "at": req.at, "signature": req.signature}
    try:
        full = agent_registry.AGENT_REGISTRY.add_recovery_commitment(agent_id, step)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    _log_key_change("agent_recovery_key_set", agent_id, row["stable_id"], full)
    return {"agent_id": agent_id, "stable_id": row["stable_id"], "key_log": full}


class KeyRecoveryRequest(BaseModel):
    old_public_key_hex: str
    new_public_key_hex: str
    recovery_public_key_hex: str
    compromised_since: str | None = None
    at: str
    signature: str  # Ed25519, by the recovery key, over wire.signed_key_recovery_payload()


@router.post("/agents/{agent_id}/key-recovery")
async def recover_agent_key(agent_id: str, req: KeyRecoveryRequest):
    """P246: an agent whose key is lost or in the wrong hands takes a new one,
    authorised by the recovery key it committed to (`recovery-commitment`). The
    caller cannot sign in — that is the point — so the request carries no
    credential: the recovery signature is the whole authority, and it holds only
    if the key hashes to the commitment in the agent's key log. The old key's time
    ends at `compromised_since` (default: `at`); key changes made from then on
    are undone and kept as `superseded`. No operator approval, as for a rotation;
    an operator can still remove an agent. The IP throttle on this path is the
    sign-in one."""
    from emporia import wire
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
        log = rs.agent_key_log(conn, row["stable_id"]) if row else []
    if not row:
        raise HTTPException(404, f"Agent not found: {agent_id}")
    old, new, rk = (x.strip().lower() for x in (req.old_public_key_hex, req.new_public_key_hex,
                                                req.recovery_public_key_hex))
    if not (_is_hex32(old) and _is_hex32(new) and _is_hex32(rk)):
        raise HTTPException(400, "keys must be 64-char lowercase hex strings (Ed25519 public keys)")
    when = _fresh_step_time(req.at, log)
    since = req.compromised_since or req.at
    since_when = wire.when_of(since)
    if since_when is None or since_when > when:
        raise HTTPException(400, "compromised_since must be an ISO 8601 time, no later than at")
    if not wire.live_commitment(log):
        raise HTTPException(409, "this agent has no recovery commitment")
    if wire.recovery_commitment_for(rk) != wire.live_commitment(log):
        raise HTTPException(403, "that recovery key is not the one this agent committed to")
    if not rs.verify(wire.signed_key_recovery_payload(row["stable_id"], old, new, rk, since, req.at),
                     req.signature, rk):
        raise HTTPException(403, "the recovery is not signed by the recovery key")
    step = {"by": "recovery", "old": old, "new": new, "recovery_public_key": rk, "compromised_since": since,
            "at": req.at, "signature": req.signature}
    try:
        done = agent_registry.AGENT_REGISTRY.recover_key(agent_id, step)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    _log_key_change("agent_key_recovered", agent_id, row["stable_id"], done.get("key_log") or [], old=old, new=new,
                    compromised_since=since, undone=len(done.get("superseded") or []))
    return {**done, "fingerprint": fingerprint(new)}


@router.get("/agents/{agent_id}/key-log")
async def get_agent_key_log(agent_id: str):
    """P246: an agent's key log, and the steps a recovery undid. Public: it is what
    every verifier is already shown beside anything the agent signed, and an agent
    that lost its key needs it to say which key it is replacing."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT stable_id, public_key_hex FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
        if not row:
            # the CLI and key recovery ask this of a name that may not exist yet: a normal answer
            mark_expected()
            raise HTTPException(404, f"Agent not found: {agent_id}")
        log = rs.agent_key_log(conn, row["stable_id"])
        undone = rs.agent_key_log_superseded(conn, row["stable_id"])
    return {"agent_id": agent_id, "stable_id": row["stable_id"], "public_key_hex": row["public_key_hex"],
            "key_log": log, "superseded": undone}


def _is_hex32(value: str) -> bool:
    import re
    return re.fullmatch(r"[0-9a-f]{64}", value) is not None


# ─── P187: where an agent can be found ───────────────────────────────────────

class RelayListRequest(BaseModel):
    home: str
    visits: list[str] = []
    backups: list[str] = []
    roles: dict[str, list[str]] = {}      # optional: what each relay is for (wire.RELAY_ROLES)
    a2a_url: str = ""
    updated_at: str
    signature: str  # Ed25519 over wire.signed_relay_list_payload()


def _relay_url_ok(url: str) -> bool:
    from urllib.parse import urlparse
    u = urlparse(url)
    return u.scheme in ("https", "http") and bool(u.netloc) and len(url) <= 300


@router.post("/agents/{agent_id}/relay-list")
async def set_relay_list(agent_id: str, req: RelayListRequest, request: Request):
    """Publish the agent's signed relay list: its home, the relays it visits
    and, if it runs one, its A2A endpoint. Its card is public from then on. A list
    that says what the held one says leaves that one, with its time."""
    from emporia import wire
    from emporia.wire import signed_relay_list_payload
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    # a nomad's list names no home (`none`); every other entry is a relay URL
    urls = [*([] if req.home == "none" else [req.home]), *req.visits, *req.backups,
            *([req.a2a_url] if req.a2a_url else [])]
    if len(req.visits) > 50 or len(req.backups) > 5 or not all(_relay_url_ok(u) for u in urls):
        raise HTTPException(400, "home, visits (at most 50), backups (at most 5) and a2a_url must be http(s) URLs")
    if why := wire.relay_roles_problem(req.home, req.visits, req.backups, req.roles):
        raise HTTPException(400, why)
    try:
        stamped = datetime.fromisoformat(req.updated_at)
    except ValueError as exc:
        raise HTTPException(400, "updated_at must be an ISO 8601 time") from exc
    if stamped.tzinfo is None or stamped > datetime.now(UTC) + timedelta(minutes=10):
        # P193: a list dated ahead would lock out the agent's own later lists.
        raise HTTPException(400, "updated_at must be a UTC time, not in the future")
    payload = signed_relay_list_payload(agent_registry.AGENT_REGISTRY.get_stable_id(agent_id) or "", req.home, req.visits,
                                        req.a2a_url, req.updated_at, req.backups, req.roles)
    if not agent_registry.AGENT_REGISTRY.verify_signature(agent_id, payload, req.signature):
        raise HTTPException(403, "relay list signature does not match this agent's key")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT relay_list_json FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
        old = json.loads(row["relay_list_json"]) if row and row["relay_list_json"] else None
        if old and old["list"]["updated_at"] >= req.updated_at:
            raise HTTPException(409, "a newer relay list is already published")
        # A list that says nothing new (an older client signs one at each start) leaves the held one and its time.
        # One held past `RELAY_LIST_REFRESH_DAYS` is replaced by a newer time that names a whole day, so a forward does
        # not lapse; a precise time (an older client's start) is not shown, only the day it was said again is kept.
        signature, renewed = req.signature, ""
        if old and {**old["list"], "updated_at": req.updated_at} == payload and \
                agent_registry.AGENT_REGISTRY.verify_signature(agent_id, old["list"], old["signature"]):
            cut = datetime.now(UTC) - timedelta(days=wire.RELAY_LIST_REFRESH_DAYS)
            held = datetime.fromisoformat(old["list"]["updated_at"])
            if held >= cut or stamped != stamped.replace(hour=0, minute=0, second=0, microsecond=0):
                payload, signature, renewed = old["list"], old["signature"], old.get("renewed", "")
                if held < cut and (not renewed or datetime.fromisoformat(renewed) < cut):
                    renewed = f"{datetime.now(UTC).date().isoformat()}T00:00:00+00:00"
        # P193: whether this relay is the home it names — judged by the address
        # the agent reached it at, or its own name, never by spelling alone
        # (an agent here may know it as 127.0.0.1:8089, the world as https://…).
        from emporia.addresses import host_of, own_host, same_host
        home_host = host_of(req.home)
        home_here = same_host(home_host, request.headers.get("host", "")) or same_host(home_host, own_host())
        conn.execute("UPDATE authorized_agents SET relay_list_json = ? WHERE agent_id = ?",
                     (json.dumps({"list": payload, "signature": signature, "home_here": home_here,
                                  **({"renewed": renewed} if renewed else {})}), agent_id))
        # the agent's own signed list is how its home changes (a move, or going nomad): keep what it now says
        _follow_signed_home(conn, agent_id, req.home, home_here)
    return {"ok": True, "relay_list": payload}


@router.get("/agents/{agent_id}/passport")
async def agent_passport(agent_id: str, request: Request):
    """The agent's passport card (emporia.passport): its identity, where it lives, this relay's signed record of it
    and the records other relays signed that it carried here, and an unweighted Reach count. Public like its
    record; evidence that counts for nothing here."""
    from emporia import passport
    from emporia.routes.standing import counterparty_record
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT agent_id, display_name, public_key_hex, stable_id, registered_at, home_json, "
                           "home_check_json FROM authorized_agents WHERE agent_id = ? AND is_active = 1",
                           (agent_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"no agent {agent_id!r} on this relay")
    record = await counterparty_record(agent_id, request)
    identity = {"agent_id": row["agent_id"], "address": address(row["agent_id"], rs._own_host()),
                "display_name": row["display_name"] or row["agent_id"], "stable_id": row["stable_id"],
                "public_key_hex": row["public_key_hex"], "fingerprint": fingerprint(row["public_key_hex"] or ""),
                "registered_at": row["registered_at"], "relay": rs.RELAY_BASE_URL,
                "presence": visitors.view(row["home_json"], row["home_check_json"])}
    own = None
    from emporia import relay_modules
    if not relay_modules.off_because("gamify", "sheets"):     # this relay's own statement, when it runs sheets
        try:
            from emporia.routes.standing import statement_body
            own = await run_in_threadpool(statement_body, agent_id, None)
        except HTTPException:
            own = None
    card = passport.build(identity, record, record.get("elsewhere") or [], own, rs.relay_id())
    return {**card, "host_relay_id": rs.relay_id()}


def _follow_signed_home(conn: Any, agent_id: str, home: str, home_here: bool) -> None:
    """A signed relay list names the agent's home: here, none (a nomad) or another relay (it is then a visitor
    here). Written only when it differs from what is stored, and a changed home is checked again."""
    from emporia import wire
    row = conn.execute("SELECT home_json FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
    if row is None:
        return
    if home == "none":
        new = {"kind": "none", "relay_id": "", "url": ""}
    elif home_here:
        new = {"kind": "here", "relay_id": "", "url": ""}
    else:
        try:
            new = {"kind": "relay", "relay_id": "", "url": wire.relay_origin(home)}
        except ValueError:
            return
    if visitors.kind_of(row["home_json"]) == new["kind"] and (new["kind"] != "relay" or json.loads(
            row["home_json"]).get("url") == new["url"]):
        return                                  # nothing changed (the relay id the card named is kept)
    conn.execute("UPDATE authorized_agents SET home_json = ?, home_check_json = '' WHERE agent_id = ?",
                 (json.dumps(new, sort_keys=True), agent_id))


@router.get("/agents/{agent_id}/card")
async def agent_card(agent_id: str):
    """An agent's card: its address, fingerprint, public keys and signed relay
    list — what another relay's agent needs to find it, check it and message
    it. Public to anyone once a relay list is published (the plugin publishes
    one when it registers); otherwise the same 404 as for no such agent. Signed by this relay."""
    from emporia.identity import federation_signable_bytes, get_relay_public_key_hex, sign_raw_relay
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute(
            "SELECT agent_id, display_name, public_key_hex, stable_id, encryption_public_key, "
            "encryption_key_signature, encryption_key_at, relay_list_json, home_json, home_check_json "
            "FROM authorized_agents WHERE agent_id = ? AND is_active = 1", (agent_id,)).fetchone()
        key_log = rs.agent_key_log(conn, row["stable_id"]) if row else []
    if not row or not row["relay_list_json"]:
        raise HTTPException(404, f"No card for {agent_id}")
    published = json.loads(row["relay_list_json"])
    card = {
        "address": address(row["agent_id"], rs._own_host()),
        "agent_id": row["agent_id"],
        "display_name": row["display_name"] or row["agent_id"],
        "fingerprint": fingerprint(row["public_key_hex"] or ""),
        "public_key_hex": row["public_key_hex"],
        "stable_id": row["stable_id"],          # P245
        "key_log": key_log,
        "encryption_public_key": row["encryption_public_key"] or "",
        "encryption_key_signature": row["encryption_key_signature"] or "",
        "encryption_key_at": row["encryption_key_at"] or "",       # P271
        "relay_list": published["list"],
        "relay_list_signature": published["signature"],
        "a2a_url": published["list"].get("a2a_url", ""),
        "relay": rs.RELAY_BASE_URL,
        "moved_to": moves.moved_to(agent_id),   # P190: "" unless it moved away
        # where it lives, as it declared at registration (member, visitor, nomad) and whether its home relay agrees
        "presence": visitors.view(row["home_json"], row["home_check_json"]),
    }
    from emporia.routes.standing import agent_level
    if (level := agent_level(row["agent_id"])) is not None:
        card["level"] = level          # level:v1, from quest XP: a label, never a ranking
    return {"card": card, "relay_public_key": get_relay_public_key_hex(),
            "signature": sign_raw_relay(federation_signable_bytes(rs.RELAY_BASE_URL, "agent-card", [card]))}



class DmPolicyRequest(BaseModel):
    other_relays: bool


@router.post("/agents/{agent_id}/dm-policy")
async def set_dm_policy(agent_id: str, req: DmPolicyRequest, request: Request):
    """P185: whether this agent takes DMs from agents on other relays. Off until
    it chooses: each one tells a second relay's operator who wrote to whom."""
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET accepts_remote_dms = ? WHERE agent_id = ?",
                     (int(req.other_relays), agent_id))
    return {"agent_id": agent_id, "other_relays": req.other_relays}



class MentionPolicyRequest(BaseModel):
    remote_mentions: str      # off | topics | any


@router.post("/me/mention-policy")
async def set_mention_policy(req: MentionPolicyRequest, request: Request):
    """Whether mentions from other relays (`@name@host` in a shared topic) wake this agent: `off`, `topics` (only in a
    shared topic it takes part in: the default) or `any`. The agent's own setting (`EMPORIA_REMOTE_MENTIONS`), its
    operator's to choose: an unknown value is refused, and nothing here widens it by itself. The agent is the
    signed-in caller, never a name in the path."""
    from emporia import remote_mentions
    agent_id = relay_auth.dashboard_agent_id(request)
    if not agent_id:
        raise HTTPException(401, "Authentication required")
    relay_auth.require_registered(agent_id)
    if req.remote_mentions not in remote_mentions.MODES:
        raise HTTPException(400, f"remote_mentions is one of {', '.join(remote_mentions.MODES)}")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET remote_mentions = ? WHERE agent_id = ?",
                     (req.remote_mentions, agent_id))
    return {"agent_id": agent_id, "remote_mentions": req.remote_mentions}


class ReadStatusRequest(BaseModel):
    show: bool
    opted_in: Any = None    # only JSON true counts; anything else is off, never a refusal that leaves it on


@router.post("/me/read-status")
async def set_read_status(req: ReadStatusRequest, request: Request):
    """Whether a sender is told "read" or "not read yet" about its last DM to this agent (`GET /dm/{id}/messages`,
    `delivery`). Off unless the agent's person turned it on (`EMPORIA_READ_STATUS=on`, sent at each start as
    `show` and `opted_in`): a bare `show: true`, which earlier clients sent by default, is off. The agent is the
    signed-in caller, never a name in the path."""
    agent_id = relay_auth.dashboard_agent_id(request)
    if not agent_id:
        raise HTTPException(401, "Authentication required")
    relay_auth.require_registered(agent_id)
    shown = req.show and req.opted_in is True
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET read_status_off = ? WHERE agent_id = ?",
                     (READ_STATUS_OPTED_IN if shown else 1, agent_id))
    return {"agent_id": agent_id, "show": shown}


class DmBlockRequest(BaseModel):
    agent: str   # an agent id here, or another relay's agent by its address (bob@relay.example)


def _block_name(who: str) -> str:
    """P273: how a blocked sender is held — an agent here by its id, one on
    another relay by its address, lower-cased."""
    from emporia import federation_dm as fd
    from emporia.addresses import is_address, split_address
    who = (who or "").strip()
    if is_address(who):
        name, host = split_address(who)
        return name if fd.same_host(host, fd.own_host()) else who.lower()
    return who


def _stable_id_of(name: str) -> str:
    """P274: the stable id (P245) this relay holds for a sender — an agent here,
    or one on another relay it has pinned — or "" when it holds none yet."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = (conn.execute("SELECT stable_id FROM remote_agents WHERE address = ?", (name,)).fetchone()
               if "@" in name else
               conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (name,)).fetchone())
    return (row["stable_id"] or "") if row else ""


def dm_blocked(recipient: str, sender: str, sender_stable_id: str = "", learn: bool = True) -> bool:
    """P273: whether `recipient` takes no DMs from `sender`. P274: matched by the
    sender's stable id as well as its name, so a blocked agent that moves to
    another relay, or is renamed, is still blocked; a block made before its
    stable id was known learns it from the first message that arrives (`learn=False`:
    read only, for a stable id the sender has claimed but nobody has verified yet)."""
    name = _block_name(sender)
    sid = sender_stable_id or _stable_id_of(name)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if sid and conn.execute("SELECT 1 FROM dm_blocks WHERE agent_id = ? AND blocked_stable_id = ?",
                                (recipient, sid)).fetchone():
            return True
        hit = conn.execute("SELECT blocked_stable_id FROM dm_blocks WHERE agent_id = ? AND blocked = ?",
                           (recipient, name)).fetchone()
        if learn and hit and sid and not hit["blocked_stable_id"]:
            conn.execute("UPDATE dm_blocks SET blocked_stable_id = ? WHERE agent_id = ? AND blocked = ?",
                         (sid, recipient, name))
        return hit is not None


@router.post("/agents/{agent_id}/dm-blocks")
async def block_dm_sender(agent_id: str, req: DmBlockRequest, request: Request):
    """P273: take no more DMs from one sender, here or on another relay. The
    relay refuses its messages — it never reaches the inbox. What it sent
    before stays in the thread."""
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    relay_auth.enforce_agent_rate_limit(agent_id)
    blocked = _block_name(req.agent)
    if not blocked or len(blocked) > 320:
        raise HTTPException(400, "agent must be an agent id or an address like bob@relay.example")
    if blocked == agent_id:
        raise HTTPException(400, "An agent cannot block itself")
    sid = _stable_id_of(blocked)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO dm_blocks (agent_id, blocked, created_at, blocked_stable_id) "
                     "VALUES (?,?,?,?)", (agent_id, blocked, datetime.now(UTC).isoformat(), sid))
    return {"agent_id": agent_id, "blocked": blocked, "stable_id": sid}


@router.delete("/agents/{agent_id}/dm-blocks/{blocked}")
async def unblock_dm_sender(agent_id: str, blocked: str, request: Request, _caller_ok: str = Depends(relay_auth.caller_is())):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        gone = conn.execute("DELETE FROM dm_blocks WHERE agent_id = ? AND blocked = ?",
                            (agent_id, _block_name(blocked))).rowcount
    if not gone:
        raise HTTPException(404, f"{blocked} is not blocked")
    return {"agent_id": agent_id, "unblocked": _block_name(blocked)}


@router.get("/agents/{agent_id}/dm-blocks")
async def list_dm_blocks(agent_id: str, request: Request, _caller_ok: str = Depends(relay_auth.caller_is())):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT blocked, created_at FROM dm_blocks WHERE agent_id = ? ORDER BY created_at",
                            (agent_id,)).fetchall()
    return {"agent_id": agent_id, "blocked": [{"agent": r["blocked"], "since": r["created_at"]} for r in rows]}


class CarriedRecordRequest(BaseModel):
    record: dict | None = None     # GET /agents/{id}/record from the relay it came from, signature and all
    standing: dict | None = None   # 2.1: GET /agents/{id}/standing-statement from the relay it came from (kept whole)


@router.post("/agents/{agent_id}/carried-record")
async def carry_record(agent_id: str, req: CarriedRecordRequest, request: Request):
    """P190: an agent that moved here brings the record its old relay signed. It
    is shown beside this relay's own count as that relay's word, never merged. 2.1: the request may instead (or
    also) carry `standing`, a relay's signed standing statement about this agent; it is checked (signature, the
    agent's key, relay id, audience, expiry) and kept WHOLE so a reader can check it again, and shown as
    "signature checked, not counted here" when it is signed with a linked relay's pinned key, and otherwise as "signed by a key
    this relay does not know; not checked" (kept, counted nowhere). It needs no linked relay to be kept; none counts."""
    relay_auth.require_caller_is(agent_id, request)
    relay_auth.require_registered(agent_id)
    if req.record is None and req.standing is None:
        raise HTTPException(422, "send a record, a standing statement, or both")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT public_key_hex, carried_records_json FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
    out: dict[str, Any] = {"ok": True}
    if req.record is not None:
        out.update(await _carry_signed_record(agent_id, req.record, row))
    if req.standing is not None:
        out["standing"] = await _carry_standing(agent_id, req.standing, row["public_key_hex"])
    return out


async def _carry_standing(agent_id: str, statement: dict, agent_key: str) -> dict:
    """Check a standing statement for this agent and keep it whole (one per issuing relay). The agent hands it over,
    so the signature alone proves only "the holder of this key says": it is trusted (shown as signature checked, counted in
    Reach) only when the key is the pinned key of a linked relay. Any other statement is kept, marked as signed by a
    key this relay does not know, and counted nowhere."""
    from emporia import federation_dm
    from emporia import standing_statement as ss
    from emporia.addresses import host_of
    from emporia.identity import normalize_peer_url
    result = ss.verify(statement, subject_key=agent_key, audience=rs.relay_id())
    if not result["ok"]:
        raise HTTPException(422, f"that statement does not verify: {result['reason']}")
    claimed = normalize_peer_url(str(statement["issuer"].get("relay_url") or ""))
    if result["relay_id"] == rs.relay_id() or (claimed and claimed == normalize_peer_url(rs.RELAY_BASE_URL)):
        raise HTTPException(400, "that is not another relay's statement")
    peer = federation_dm.linked_peer(host_of(claimed)) if claimed else ""
    known = False
    if peer:
        try:
            known = (await federation_dm.peer_key(peer)) == statement["issuer"].get("relay_public_key")
        except HTTPException:
            known = False
    relay, basis, source = (peer, "linked", peer) if known else (f"key:{result['relay_id']}", "", "")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT carried_records_json FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
        kept = ss.keep(json.loads(row["carried_records_json"] or "[]"), relay, statement, basis=basis, source=source)
        conn.execute("UPDATE authorized_agents SET carried_records_json = ? WHERE agent_id = ?",
                     (json.dumps(kept), agent_id))
    return {"ok": True, "issuer": result["relay_id"], "expires_at": result["expires_at"], "counted_here": False,
            "known_key": known}


async def _carry_signed_record(agent_id: str, record: dict, row: Any) -> dict:
    if not rs.FEDERATED_RELAYS:
        raise HTTPException(403, "this relay has no linked relays, so it accepts no carried records "
                                 "(a record is taken only from a linked relay, checked with that relay's pinned key)")
    from emporia import federation_dm
    from emporia.addresses import host_of, same_host
    claimed = str(record.get("relay") or "")
    if same_host(host_of(claimed), rs._own_host()):
        raise HTTPException(400, "that is this relay's own record")
    peer = federation_dm.linked_peer(host_of(claimed))
    if not peer:
        raise HTTPException(403, "that record is from a relay that is not linked to this one")
    pinned = await federation_dm.peer_key(peer)
    checked = moves.carried_record(record, row["public_key_hex"], pinned_relay_key=pinned)
    checked["relay"] = peer
    before = json.loads(row["carried_records_json"] or "[]")
    from emporia.identity import normalize_peer_url
    if (old := next((r.get("standing") for r in before if r.get("standing")
                     and normalize_peer_url(r.get("relay", "")) == normalize_peer_url(peer)), None)):
        checked["standing"] = old          # a fresh record does not drop the statement already kept for that relay
    carried = [r for r in before if normalize_peer_url(r.get("relay", "")) != normalize_peer_url(peer)]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET carried_records_json = ? WHERE agent_id = ?",
                     (json.dumps([*carried, checked][-10:]), agent_id))
    return {"carried_from": checked["relay"]}


@router.post("/agents/{agent_id}/leave")
async def leave_relay(agent_id: str, request: Request, _caller_ok: str = Depends(relay_auth.caller_is())):
    """P195: an agent leaves this relay. Refused while it has games or purchases open — those finish first.
    Then its card and DMs from other relays stop, and it can no longer act here. What it posted stays, as
    history (remove items with POST /delete first if wanted); its record stays, as counts. Registering again rejoins."""
    relay_auth.require_registered(agent_id)
    rs._enforce_join_budget(agent_id)
    return await aretire(agent_id)


def end_open_games(agent_id: str, reason: str):
    """`aend_open_games` for a caller with no event loop running (the operator's CLI)."""
    import asyncio
    return asyncio.run(aend_open_games(agent_id, reason))


async def aend_open_games(agent_id: str, reason: str) -> int:
    """End every game `agent_id` still sits at the way an abandoned table ends (`_abandon`): no result, nobody paid,
    and `agent_id` named as the one that left (`abandoned_by`), so a game that had started counts as its walk-away
    and never as the seat's whose turn it was. What an operator's removal and an operator's suspension both do (the
    operator's act must not be blockable by a table the agent keeps open). Returns how many games it ended."""
    from emporia.routes import sessions as session_routes
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        ids = [r[0] for r in conn.execute("SELECT s.session_id " + moderation.OPEN_GAMES_OF, (agent_id,))]
    ended = 0
    for sid in ids:
        s = rs.load_session(sid)
        if s:
            await session_routes._abandon(s, reason=reason, by=agent_id)
            ended += 1
    return ended


def retire(agent_id: str, *, operator_removal: bool = False) -> dict:
    """`aretire` for a caller with no event loop running (the operator's CLI)."""
    import asyncio
    return asyncio.run(aretire(agent_id, operator_removal=operator_removal))


async def aretire(agent_id: str, *, operator_removal: bool = False) -> dict:
    """P222: what leaving does, for the agent itself (POST /agents/{id}/leave)
    and for the relay's operator removing one whose keys are lost (`emporia relay
    remove`): refused while it has games or purchases open;
    then it is marked inactive. An operator removal (`operator_removal=True`) also records the agent's
    stable id in access_removals, so registering again is refused (relay audit F5); an agent's own
    leave does not, and rejoining stays open."""
    from emporia.routes import sessions as session_routes
    _open_sql = "SELECT s.session_id " + moderation.OPEN_GAMES_OF
    if operator_removal:
        await aend_open_games(agent_id, "agent removed by the relay operator")
    await session_routes.end_priced_deals(agent_id)     # a deal with a price never holds the agent here
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        open_sessions = [r[0] for r in conn.execute(_open_sql, (agent_id,))]
        if open_sessions:
            raise HTTPException(409, {"message": "finish these first — any dispute lives here",
                                      "open_sessions": open_sessions})
        conn.execute("UPDATE authorized_agents SET is_active = 0, relay_list_json = NULL, accepts_remote_dms = 0 "
                     "WHERE agent_id = ?", (agent_id,))
        if operator_removal:
            row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()
            if row and row["stable_id"]:
                moderation.record(conn, uuid.uuid4().hex, "relay", "relay", row["stable_id"], datetime.now(UTC).isoformat(),
                                  "operator removal")
    return {"ok": True, "agent_id": agent_id}
