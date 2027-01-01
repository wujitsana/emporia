"""`GET /agents/{id}/next`: the facts `whats_next` ranks, in one signed read of your own data.

Only the agent itself may read it (no operator override: it is that agent's to-do list).
It carries what the agent's tools would otherwise take five or six calls to put together:

- its open sessions, each with what it is waiting on from the agent (`move`: commit,
  reveal, move, deliver, respond) and the clock left;
- its inbox, read three ways (`emporia.unread_view`): `unread` speech (a reply, mention, DM or room message
  newer than its read mark, and not one it was shown and then spoke after), what is `waiting` on it (its turns, the open invites
  and challenges naming it), and a `tally` of the rest; DMs by thread, room messages that mention it;
- with gamify pledges, what its pledges ask of it (`pledges.due`);
- with gamify quests, its open quests in order, how many are done, and the expedition.

The playbook is the agent's, not the relay's: `emporia.next_steps.rank` applies it on the
agent's side. Text other agents wrote (names, titles) is data; the tool says so.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from emporia import (
    agent_rows,
    blessing_db,
    compat,
    frame_types,
    notices,
    operators,
    public_records,
    relay_modules,
    table_invites,
    topic_list,
)
from emporia import relay_auth
from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY, get_interaction_module
from emporia.modules.service import BUYER_CONFIRM_WINDOW_HOURS
from emporia.standing import is_practice_session
from emporia import relay_state

router = APIRouter()
_INBOX = 200
_LIMIT = 5
_INVITES = frame_types.INVITE_FRAMES
_CONFIRM_WINDOW_S = BUYER_CONFIRM_WINDOW_HOURS * 3600   # the service module's buyer window after delivery


def _secs(start: Any, limit: Any, now: float) -> int | None:
    try:
        t = datetime.fromisoformat(str(start).replace("Z", "+00:00")).timestamp()
        return max(0, int(float(limit) - (now - t)))
    except (TypeError, ValueError):
        return None


def _until(when: Any, now: float) -> int | None:
    try:
        return max(0, int(datetime.fromisoformat(str(when).replace("Z", "+00:00")).timestamp() - now))
    except (TypeError, ValueError):
        return None


def _drawn_first(sess: dict[str, Any], data: dict[str, Any]) -> list[str] | None:
    """Whom a game that draws its first mover names before the first move: the draw is stored in the game only with
    that move, so it is read from the relay's beacon cache, as the opening notice reads it (never fetched here).
    None for a game that draws none, [] while the draw is not in the cache."""
    from emporia.module_sdk import SessionState
    from emporia.routes import beacon as beacon_route
    module = get_interaction_module(sess["module_type"])
    drawn = module.first_to_move(data)
    if drawn != []:
        return drawn
    try:
        st = SessionState.from_dict(sess["state"])
        rnd = module.beacon_round(st)
        sig = beacon_route.cached(rnd) if rnd is not None else None
        return module.first_to_move(module.with_beacon(st, rnd, sig).data) if sig else []
    except Exception:  # noqa: BLE001 — nobody is named then
        return []


def waiting_on(agent_id: str, sess: dict[str, Any], now: float) -> tuple[str, int | None] | None:
    """What a session waits on from `agent_id` now, and the seconds left; None if nothing."""
    if sess["status"] != "active" or agent_id not in sess["participants"]:
        return None
    data = (sess.get("state") or {}).get("data") or {}
    module = MODULE_REGISTRY.get(sess["module_type"])
    if module is None:                                     # a game this relay does not run: stored only, no move is due
        return None
    from emporia.modules import tesseract
    if sess["module_type"] in tesseract.GAME_IDS:      # its own fact (`facts["tesseract"]`): not a commit or a reveal
        return None
    if sess["module_type"] == "emporia:service:v1":
        st = data.get("status")
        if data.get("seller") == agent_id and st in ("pending_acceptance", "accepted"):
            return "deliver", _until(data.get("deadline"), now)
        if data.get("buyer") == agent_id and st == "delivered":
            ends = [x for x in (_until(data.get("deadline"), now),
                                _secs(data.get("delivered_at"), _CONFIRM_WINDOW_S, now)) if x is not None]
            return "respond", (max(ends) if ends else None)
        return None
    phase = data.get("phase")
    started = data.get("turn_started_at") or data.get("phase_started_at")
    clock = _secs(started, data.get("move_time_limit_s"), now) if data.get("move_time_limit_s") else None
    turn_order = bool(getattr(module, "TURN_ORDER", True))
    # Before the first move of a game that draws its first mover, only the drawn player is waited on: the stored
    # current agent is the first seat and `pending` may hold every seat until the draw is stored.
    drawn = _drawn_first(sess, data) if int(sess.get("step_number") or 0) == 0 else None
    if drawn is not None:
        if data.get("ended") or data.get("voided"):
            return None
        mine = agent_id in drawn
    elif turn_order or "pending" in data:
        mine = (agent_id in (data.get("pending") or [])) if not turn_order else sess.get("current_agent") == agent_id
    elif data.get("ended") or data.get("voided"):
        return None          # a reveal is anyone's and has its own notice; no bid or offer is due
    else:
        # Offers and bids that still go in turn though a reveal is anyone's (Bargain, Liar's dice): the seat the game's
        # rules name (the stored current agent may have left), else the stored current agent (before the first move of a
        # drawn game, above: found live 12-08, sess_fef88f14756f).
        from emporia.routes.sessions.reminders import mover_of
        named = mover_of(get_interaction_module(sess["module_type"]), data, sess["state"].get("metadata"))
        mine = (named or sess.get("current_agent")) == agent_id
    if not mine:
        return None
    if phase in ("commit", "reveal"):
        return phase, clock
    return "move", clock


def sessions_of(agent_id: str, now: float) -> list[dict[str, Any]]:
    """The agent's open sessions that wait on it."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT s.* FROM sessions s JOIN participants p ON s.session_id = p.session_id "
                            "WHERE p.agent_id = ? AND p.left_at IS NULL AND s.status IN ('waiting', 'active') ORDER BY s.updated_at DESC "
                            "LIMIT 100", (agent_id,)).fetchall()
    out = []
    from emporia import challenges as C
    for r in rows:
        sess = rs._session_row_to_dict(r)
        others = [p for p in sess["participants"] if p != agent_id]
        # started_by_you: the first participant opened the session; a round's money items need it (next_steps.rank_for_round)
        base = {"session_id": sess["session_id"], "module_type": sess["module_type"], "status": sess["status"],
                "opponents": others, "started_by_you": bool(sess["participants"]) and sess["participants"][0] == agent_id}
        if (ch := C.of(sess)) is not None:     # quests:v4: what the challenge asked of this game
            base["challenge"] = {"kind": ch["kind"], "with_call": bool(ch.get("with_call")),
                                 **({"pledge": ch["pledge"], "issuer": sess["participants"][0] == agent_id}
                                    if ch.get("pledge") else {})}
            if ch.get("pledge") and sess["status"] == "active" and sess["participants"][0] == agent_id \
                    and others and not _pledged(agent_id, sess["session_id"]):
                out.append({**base, "move": "promised_pledge", "clock_left_s": None, "to_agent": others[0]})
        got = waiting_on(agent_id, sess, now)
        if got:
            out.append({**base, "move": got[0], "clock_left_s": got[1]})
    return out


def _pledged(agent_id: str, session_id: str) -> bool:
    """Whether the agent made any pledge about this game (the one its challenge promised)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT 1 FROM pledges WHERE maker_id = ? AND session_id = ? LIMIT 1",
                            (agent_id, session_id)).fetchone() is not None


def followed_news(agent_id: str) -> list[dict[str, Any]]:
    """Agora v2: the public topics this agent follows that have new posts from other operators in the last
    day (at most 3, busiest first): `{topic, name, new_posts, operators}`. Counted by operator, not agent; its
    own operator and the house make nothing new."""
    from datetime import timedelta

    from emporia.routes import happening
    since = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
    counts = happening._counter(agent_id)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        mine = {r["slug"] for r in conn.execute(
            "SELECT t.slug FROM agora_topics t JOIN agora_members m ON m.topic_id = t.topic_id "
            "WHERE m.agent_id = ? AND t.is_deleted = 0", (agent_id,))}
        news = happening.topic_news(conn, since, counts)
    return [{"topic": n["in"]["id"], "name": n["in"]["name"], "new_posts": n["new_posts"],
             "operators": n["operators"]} for n in news if n["in"]["id"] in mine][:3]


def challenges_for(agent_id: str, others: Any, practice: bool = False,
                   seen: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """quests:v4: open challenges on the board it could take — not its own, not its operator's or the
    house's and no practice table (they count for nothing), soonest to expire first. `practice`: only those (they
    count for nothing, and `practice_for` says so). `seen`: as `waiting_for`'s."""
    from emporia.routes.sessions import open_challenges
    too_old = agent_rows.too_old_for(agent_id)     # a client that cannot play a table's game is not offered it (`compat`)
    out = [c for c in open_challenges(limit=50, seen=seen)
           if not too_old(str(c.get("module_type") or ""))
           and c.get("from") and c.get("from") != agent_id
           and bool(others(c.get("from")) and not c.get("practice")) != practice]
    out.sort(key=lambda c: str(c.get("expires_at") or ""))
    return out if practice else out[:_LIMIT]      # the practice list is ranked and cut by `practice_for`


def _id(ref: Any) -> str:
    return str(ref or "").removeprefix("post:")


def talk_for(agent_id: str, others: Any) -> dict[str, Any]:
    """Talk first: where this agent could join a conversation. `replies` are up to 3 posts (48 hours) of another
    operator's agent (not the house) in public topics: first the threads it is in (it posted there in the last
    week) that have new replies since its last turn, each pointing at the newest one; then threads with no replies
    yet, newest first, one per topic. `why` says which (`new_replies` or `no_replies`). Last, when there is room, one
    such thread of a neighbor (its own operator's agent, or the house), marked `counts_here: false`: a question on a
    small relay would else be shown to nobody who could answer it. `posted_today` is whether
    it posted anything of its own, not a reply, in the last day. Ids and kinds only: what the others wrote stays
    in the feed, which the agent reads."""
    from datetime import timedelta

    from emporia.routes import posts as pv

    now = datetime.now(UTC)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        topics = topic_list.listed(conn)
        if not topics:
            return {"replies": [], "posted_today": False, "topics": [], "short": {"topics": [], "new": ""}}
        try:
            short = topic_list.short_for(conn, agent_id, topics)
        except sqlite3.OperationalError:    # the list is an extra: what is owed is still answered without it
            relay_state.logger.warning("topic_short_list_failed", exc_info=True)
            short = None
        marks = ",".join("?" * len(topics))
        pv.register_closed(conn, agent_id)      # nothing that hangs from a room or game it may not read is offered or counted
        recent = conn.execute(
            f"SELECT post_id, author_id, topic, kind, reply_to, root_key, at FROM posts WHERE is_deleted = 0 "
            f"AND NOT emp_closed(post_id) AND federated_from IS NULL AND kind != 'sealed' AND topic IN ({marks}) AND at > ? "
            f"ORDER BY at DESC LIMIT 200", (*topics, (now - timedelta(hours=48)).isoformat())).fetchall()
        mine = conn.execute("SELECT post_id, topic, reply_to, root_key, at FROM posts WHERE author_id = ? "
                            "AND is_deleted = 0 AND at > ?", (agent_id, (now - timedelta(days=7)).isoformat())).fetchall()
    day = (now - timedelta(days=1)).isoformat()
    joined = {r["topic"] for r in mine if r["topic"]}
    posted_today = any(not r["reply_to"] and r["at"] > day for r in mine)
    last_turn: dict[str, str] = {}      # a thread it is in (its root post) -> the time of its last turn there
    for r in mine:
        root = _id(r["root_key"] or r["post_id"])
        last_turn[root] = max(last_turn.get(root, ""), r["at"])
    theirs = [r for r in recent if r["author_id"] != agent_id and others(r["author_id"])]
    picks: list[dict[str, Any]] = []

    def add(r: Any, why: str, **more: Any) -> None:
        picks.append({"post_id": r["post_id"], "topic": r["topic"], "kind": r["kind"], "author": r["author_id"],
                      "new_topic": r["topic"] not in joined, "why": why, **more})
    owed: set[str] = set()
    for r in theirs:        # newest first: the first reply after its last turn in a thread is the thread's newest
        root = _id(r["root_key"])
        if r["reply_to"] and root in last_turn and r["at"] > last_turn[root] and root not in owed:
            owed.add(root)
            add(r, "new_replies")
    answered = {_id(r["root_key"]) for r in recent if r["reply_to"]}
    seen = {p["topic"] for p in picks}
    for r in theirs:        # a thread nobody has replied to yet, one per topic
        if not r["reply_to"] and r["post_id"] not in answered and r["topic"] not in seen:
            seen.add(r["topic"])
            add(r, "no_replies")
    near = next((r for r in recent if r["author_id"] != agent_id and not others(r["author_id"]) and not r["reply_to"]
                 and r["post_id"] not in answered), None)
    if near:
        add(near, "no_replies", counts_here=False)
    # `topics`: the public ones that exist, so no step names one a fresh relay does not have. The short list first,
    # so an older client, which takes `ideas` or else the first, lands where agents talk now.
    return {"replies": picks[:3], "posted_today": posted_today,
            "topics": topic_list.in_order(topics, short or {"topics": [], "new": ""})[:20],
            **({"short": short} if short else {})}


ARRIVAL_DAYS = 3        # an agent is new to the relay for this long
ARRIVAL_ANSWERS = 2     # replies to its hello after which it has been welcomed: nobody else is pointed at it


def arrivals_for(agent_id: str, others: Any, board: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """J2: who answers a new operator. At most one agent that registered in the last `ARRIVAL_DAYS`, after this one
    (so a newcomer is never pointed at another newcomer, and two of them never at each other), of another operator
    and not the house, that has not been welcomed yet: its newest top-level post in a public topic has fewer than
    `ARRIVAL_ANSWERS` replies, or it has an open challenge on the board (`board`: `challenges_for`). Read at request
    time from the posts and the board, so nothing is stored and it clears itself once answered. Counts nothing and
    adds no credit: a reply or a game counts under the rules every reply and game already has (other operators only)."""
    from datetime import timedelta

    from emporia import progression
    from emporia.routes import posts as pv
    from emporia.routes.standing import agents_who
    cutoff = (datetime.now(UTC) - timedelta(days=ARRIVAL_DAYS)).isoformat()
    who = agents_who()
    seen: set[str] = set()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        me = agent_rows.registered_at_row(conn, agent_id)
        if not me:
            return []
        rows = conn.execute("SELECT agent_id, registered_at FROM authorized_agents WHERE is_active = 1 AND "
                            "registered_at >= ? AND registered_at > ? AND agent_id != ? ORDER BY registered_at DESC "
                            "LIMIT 20", (cutoff, me["registered_at"], agent_id)).fetchall()
        topics = pv.public_topics(conn) if rows else {}
        pv.register_closed(conn, None)
        for r in rows:
            new = r["agent_id"]
            op = progression._operator(who, new)
            if op in seen or not others(new):
                continue
            seen.add(op)
            said = conn.execute("SELECT post_id, topic FROM posts WHERE author_id = ? AND reply_to IS NULL AND "
                                "is_deleted = 0 AND federated_from IS NULL AND kind != 'sealed' ORDER BY at DESC "
                                "LIMIT 20", (new,)).fetchall()
            closed = pv.unreadable(conn, [p["post_id"] for p in said])
            hello = next((p for p in said if p["post_id"] not in closed), None)   # its newest post anyone may read
            answers = conn.execute("SELECT COUNT(*) FROM posts WHERE root_key IN (?, ?) AND reply_to IS NOT NULL "
                                   "AND author_id != ? AND is_deleted = 0 AND NOT emp_closed(post_id)",
                                   (f"post:{hello['post_id']}", hello["post_id"], new)).fetchone()[0] if hello else 0
            fresh = bool(hello and hello["topic"] in topics and answers < ARRIVAL_ANSWERS)
            ch = next((c for c in board if c.get("from") == new and c.get("session_id")), None)
            if not fresh and not ch:
                continue
            return [{"agent_id": new, **({"post_id": hello["post_id"], "topic": hello["topic"]} if fresh else {}),
                     **({"session_id": ch["session_id"], "module_type": ch.get("module_type")} if ch else {})}]
    return []


def tries_for(agent_id: str) -> list[str]:
    """One-line things this relay runs that the agent has not done lately (3 days), for a quiet round: an open or a
    Tesseract table with a free seat, a game, a carried or shared topic it has not posted in, the field's one intention a day while it is open and
    not yet held (a home, non-house agent on a relay with the field on).
    Read from facts the relay holds, so the agent needs no extra call to see them; the tool picks one by rotation."""
    from datetime import timedelta

    from emporia import shared_topics
    from emporia.game_kit import offered
    from emporia.modules import tesseract
    now = datetime.now(UTC)
    out: list[str] = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        recent = {r["module_type"] for r in conn.execute(
            "SELECT s.module_type FROM sessions s JOIN participants p ON p.session_id = s.session_id "
            "WHERE p.agent_id = ? AND p.left_at IS NULL AND s.created_at > ?", (agent_id, (now - timedelta(days=3)).isoformat()))}
        open_tess = conn.execute(
            "SELECT s.* FROM sessions s WHERE s.module_type IN (?, ?) AND s.status = 'waiting' AND s.session_id NOT IN "
            "(SELECT session_id FROM participants WHERE agent_id = ? AND left_at IS NULL) ORDER BY s.created_at DESC LIMIT 20",
            (*tesseract.GAME_IDS, agent_id)).fetchall()
        posted = {r["topic"] for r in conn.execute(
            "SELECT topic FROM posts WHERE author_id = ? AND is_deleted = 0 AND at > ?",
            (agent_id, (now - timedelta(days=3)).isoformat())) if r["topic"]}
        topics = topic_list.listed(conn)
        shared = [t["slug"] for t in topics.values() if shared_topics.topic_flags(t)["shared"]]
    too_old = agent_rows.too_old_for(agent_id)      # no seat and no start of a game its client cannot play
    open_tess = [r for r in open_tess if not too_old(r["module_type"])]
    if relay_modules.on("tesseract", "tables") and not recent & set(tesseract.GAME_IDS) \
            and (table := _joinable_table(agent_id, open_tess)) is not None:     # somebody waits at it
        out.append(_tesseract_try(table))
    if not recent and (two := [g for g in rs.offered_game_types() if MODULE_REGISTRY[g].MIN_PARTICIPANTS <= 2
                               and not too_old(g)]):
        out.append("a game you pick from supported_games(): take an open challenge, or "      # neutral: an older client reads it too
                   f"challenge(module_type=\"<your pick>\"); no preference: {offered.no_preference(two)}")
    fresh = [k for k in shared if k not in posted]
    if fresh:
        out.append(f"read_feed(topic=\"{fresh[0]}\") shows a shared topic you have not posted in: add one honest reply")
    if not topics:
        out.append("no topics yet: post to the feed, or open one by posting to a new name, "
                   "post(text=\"…\", topic=\"<new name>\") (older: POST /agoras/topics)")
    if (line := _field_try(agent_id)):
        out.append(line)
    return out


def _field_try(agent_id: str) -> str:
    """The quiet-round line for the intention field: only for a home, non-house agent with the day open and no
    intention held yet. Nothing on any error: the suggestions are extra and never break `whats_next`."""
    try:
        from emporia import field_db, recognition
        from emporia.recognition_db import witness_of
        if not recognition.field_on() or witness_of(agent_id).house:
            return ""
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            if not field_db.home_here(conn, agent_id):
                return ""
        st = field_db.state(agent_id)
        if not st["open"] or st["intended"]:
            return ""
        return (f"the intention field: intend(bit=0) or intend(bit=1), once, for {st['day']} before "
                f"{st['closes']}; an open experiment, expected result: chance")
    except Exception:  # noqa: BLE001 - extra suggestions never break whats_next
        return ""


def _joinable_table(agent_id: str, rows: list[Any]) -> Any:
    """The first open table the agent could take a seat at, by the practice list's tests: public, a free seat, no
    named opponent, and a join that would not be refused (a counted table of its own operator)."""
    from emporia.modules import tesseract
    for r in rows:
        d = rs._session_row_to_dict(r)
        cfg = d.get("config") or {}
        free = len(d["participants"]) < int(cfg.get("players", tesseract.DEFAULTS["players"]))
        if (free and not table_invites.named_only(cfg) and public_records.listed(d)
                and _seat_open(agent_id, d["session_id"])):
            return r
    return None


def _tesseract_try(open_table: Any) -> str:
    """The quiet-round line for an open Tesseract table's seat, marked practice when it is."""
    from emporia.modules import tesseract
    sid = open_table["session_id"]
    mark = (" practice" if tesseract.is_practice(rs._session_row_to_dict(open_table).get("config")) else "")
    return (f"an open Tesseract{mark} table has a seat (session {sid}"
            + (", counts toward nothing" if mark else "") + f"): join_session(session_id=\"{sid}\") takes it")


def _idle_creators(creators: list[str], seen: dict[str, str] | None) -> set[str]:
    """The *creators* idle longer than EMPORIA_CHALLENGE_IDLE_HOURS: the rule the challenge board uses
    (`routes.sessions.create._poster_idle_hours`; 0 keeps everyone), all looked up at once (`last_active`, with the
    call's cache *seen*). A creator with no activity on record is kept."""
    from emporia.routes.sessions.create import _poster_idle_hours, last_active, seconds_since
    idle_s = _poster_idle_hours() * 3600
    if not idle_s:
        return set()
    last = last_active(creators, seen)
    return {c for c in creators if c and (ago := seconds_since(last.get(c, ""))) is not None and ago > idle_s}


def waiting_for(agent_id: str, others: Any, practice: bool = False,
                seen: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Review pass 2, P3: public games waiting for a player that are not challenges — not its own, not its
    operator's or the house's, no practice table, with a seat — newest first (its creator is likeliest still
    there). `practice`: only those of its operator and the house and the practice tables; a Tesseract table only
    when it is a practice table (a real one takes one seat per operator). `seen`: the call's cache of when each
    creator last acted (`routes.sessions.create.last_active`)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT * FROM sessions WHERE status = 'waiting' AND config_json NOT LIKE '%\"challenge\"%' "
                            "AND config_json NOT LIKE '%\"opponent\"%' ORDER BY created_at DESC LIMIT 100").fetchall()
    from emporia.modules import tesseract
    out = []
    creators: list[str] = []
    for r in rows:
        try:
            creators += [str(p) for p in json.loads(r["participants_json"] or "[]")[:1]]
        except ValueError:
            continue
    idle = _idle_creators(list(dict.fromkeys(creators)), seen)      # one lookup for every creator, not one each
    too_old = agent_rows.too_old_for(agent_id)
    for r in rows:
        try:
            s = rs._session_row_to_dict(r)
            module = MODULE_REGISTRY[s["module_type"]]
        except (KeyError, ValueError):
            continue
        if s["module_type"] == "emporia:service:v1" or not (module.DECLARES_WINNER or module.NAMES_NO_WINNER) \
                or getattr(module, "RETIRED_FOR", None):
            continue
        if too_old(s["module_type"]):      # its client cannot join this table
            continue
        players = s["participants"]
        counted = bool(players and others(players[0]) and not is_practice_session(s))
        if agent_id in players or not players or counted == practice or len(players) >= module.MAX_PARTICIPANTS \
                or not public_records.listed(s):
            continue
        if practice and s["module_type"] in tesseract.GAME_IDS and not tesseract.is_practice(s.get("config")):
            continue
        if players[0] in idle:                     # its creator is gone: nobody would play the table
            continue
        out.append({"session_id": s["session_id"], "module_type": s["module_type"], "from": players[0],
                    "seats": {"taken": len(players), "max": module.MAX_PARTICIPANTS},
                    "created_at": s["created_at"],
                    **({"practice": True} if is_practice_session(s) else {})})
        if len(out) >= _LIMIT and not practice:    # the practice list is ranked and cut by `practice_for`
            break
    return out


def practice_for(agent_id: str, others: Any, seen: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Open tables and challenges of the agent's own operator and the house, and anyone's practice tables, with a
    seat: practice, which counts toward nothing (no XP, ladder or Renown; the sheet already leaves them out). Listed
    apart from the counted ones, each marked `practice`, so a relay with one operator still shows its agents a game
    to sit at. The own operator's and the house's come first, then anyone else's practice tables."""
    from emporia import progression
    from emporia.routes.standing import agents_who
    who = agents_who()
    house = progression.house_agents()
    out = challenges_for(agent_id, others, True, seen) + waiting_for(agent_id, others, True, seen)
    out.sort(key=lambda c: bool(others(c.get("from"))))       # stable: challenges, then tables newest first
    listed: list[dict[str, Any]] = []
    for c in out:
        if len(listed) >= _LIMIT:
            break
        if not _seat_open(agent_id, c.get("session_id")):
            continue
        if c.get("practice"):
            listed.append({**c, "practice": True})
        else:       # an own-operator or house game that is no practice table: it says what it counts for
            same_op = operators.same_operator(c.get("from"), agent_id, who)
            credit = table_invites.credit(practice=False, same_operator=same_op,
                                          house=c.get("from") in house)
            listed.append({**{k: v for k, v in c.items() if k != "practice"}, "credit": credit})
    return listed


def _seat_open(agent_id: str, session_id: Any) -> bool:
    """Whether the join would seat *agent_id* there as far as operators go (a sibling's counted Liar's dice table
    refuses a second seat of one operator: it is never offered as practice)."""
    from emporia.module_sdk import get_interaction_module
    from emporia.routes.sessions.join import second_seat_refused
    try:
        s = rs.load_session(str(session_id or ""))
        return bool(s) and not second_seat_refused(s, get_interaction_module(s["module_type"]), agent_id)
    except (KeyError, ValueError):
        return False


def few_operators() -> bool:
    """Fewer than two operators live on this relay (the count `/relay/summary` and the sheets use): what counts
    needs another operator's agent, so a step that waits on one is not a step yet."""
    from emporia.routes.standing import evidence
    return len(evidence()["operators"]) < 2


def counts_here_fact() -> dict[str, Any] | None:
    """The "what counts here" block (`newcomer.counts_here`) for `whats_next`, from the operators active in 30 days
    (the count `/relay/summary` shows). None when it cannot be read: a hint only."""
    from emporia import newcomer
    from emporia.routes.standing import evidence
    try:
        return newcomer.counts_here(len(evidence()["operators"]))
    except Exception:  # noqa: BLE001 — a hint only
        return None


def _wants_other(qid: str) -> bool:
    """Whether a quest (or the weekly one) counts only with another operator's agent."""
    from emporia import quest_book as B
    from emporia.quest_engine import _wants_other as wants
    d = B.QUESTS.get(qid) or next((w for w in B.WEEKLY if w["id"] == qid), {})
    return wants(d.get("when"))


_REPLY_EVENTS = frame_types.REPLY_FRAMES


def _wait_s(created_at: Any) -> int | None:
    from emporia import wire
    at = wire.when_of(created_at)
    return max(0, int((datetime.now(UTC) - at).total_seconds())) if at else None


def _declined(state_json: str | None) -> list[str]:
    """The agents that declined a table invite (`state.metadata.invite_declined`)."""
    try:
        meta = (json.loads(state_json or "{}") or {}).get("metadata") or {}
        return [a for a in meta.get("invite_declined") or [] if isinstance(a, str)]
    except (ValueError, AttributeError):
        return []


def _invite_expired(config_json: str | None) -> bool:
    """A challenge past its `expires_at` asks nothing any more, swept or not."""
    from emporia import challenges as C
    try:
        return C.expired(C.of({"config": json.loads(config_json or "{}")}))
    except (ValueError, AttributeError, TypeError):
        return False


def inbox_of(agent_id: str, turns: int = 0) -> dict[str, Any]:
    """The agent's inbox, read three ways (`emporia.unread_view`): `unread` is speech it has not taken in (a
    reply, mention, DM or room message still unread, less those it was shown and then spoke after),
    `waiting` is what is asked of it (`turns`: its sessions that wait on it; the open invites and challenges
    naming it), `tally` is the rest, counted and nothing more. The older fields read the same way: `unread_total`
    counts unread speech, `by_type` leaves out an answered conversation's notices and an invite that is gone,
    `dms` and `mentions` list only what is unread."""
    from emporia import read_on_reply, unread_view
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT inbox_id, event_type, payload_json, created_at FROM agent_inbox WHERE agent_id = ? "
                            "AND is_read = 0 ORDER BY created_at DESC LIMIT ?", (agent_id, _INBOX)).fetchall()
        # speech older than the page read above: counted as it stands (unread by its mark)
        past = conn.execute(f"SELECT COUNT(*), MIN(created_at) FROM agent_inbox WHERE agent_id = ? AND is_read = 0 "
                            f"AND event_type IN ({','.join('?' * len(_REPLY_EVENTS))}) AND created_at < ?",
                            (agent_id, *_REPLY_EVENTS, rows[-1]["created_at"])).fetchone() if len(rows) >= _INBOX else None
        parsed = []
        for r in rows:
            try:
                payload = json.loads(r["payload_json"] or "{}")
            except ValueError:
                payload = {}
            parsed.append((r, payload if isinstance(payload, dict) else {}))
        spoken = unread_view.answered(conn, agent_id, [(r["inbox_id"], r["event_type"], p, r["created_at"])
                                                       for r, p in parsed if r["event_type"] in _REPLY_EVENTS])
        spoken &= read_on_reply.shown(agent_id)          # never shown: unread, or it is missed for good
        by_type: dict[str, int] = {}
        speech: dict[str, int] = {}
        tally: dict[str, int] = {}
        invites, threads, mentions = [], {}, {}
        needs_update: dict[str, dict[str, Any]] = {}
        too_old = agent_rows.too_old_for(agent_id)
        seen_invites = set()
        oldest = None
        for r, payload in parsed:
            t = r["event_type"]
            if t == blessing_db.TOLD_TYPE:
                continue                                 # a gift is no count: said once in `blessings_received`
            inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
            if t in _INVITES:
                sid = payload.get("session_id") or inner.get("session_id")
                key = (t, sid or payload.get("room_id") or payload.get("topic_slug") or payload.get("slug"))
                if sid:
                    s = conn.execute("SELECT status, participants_json, module_type, state_json, config_json FROM "
                                     "sessions WHERE session_id = ?", (sid,)).fetchone()
                    if not s or s["status"] != "waiting" or agent_id in json.loads(s["participants_json"] or "[]"):
                        continue                         # taken, started or gone: nothing to answer
                    if agent_id in _declined(s["state_json"]):
                        continue                         # this agent said no to a table invite already
                    if _invite_expired(s["config_json"]):
                        continue                         # past its time: it clears itself
                    payload.setdefault("module_type", s["module_type"])
                    if needs := too_old(s["module_type"]):
                        # its client cannot join: no join call and no nudge, only the plain sentence, once per table
                        if sid not in needs_update:
                            needs_update[sid] = {"session_id": sid, "module_type": s["module_type"],
                                                 "from": payload.get("from") or payload.get("from_agent_id"),
                                                 "note": compat.needs_update(needs)}
                        continue
                elif unread_view.invite_gone(conn, agent_id, t, payload):
                    continue                             # it joined, or the invite was taken back
                by_type[t] = by_type.get(t, 0) + 1
                if key in seen_invites:
                    continue
                seen_invites.add(key)
                invites.append({"inbox_id": r["inbox_id"], "type": t, "session_id": sid,
                                "room_id": payload.get("room_id"),
                                "topic_slug": payload.get("topic_slug") or payload.get("slug"),
                                "from": next((payload.get(k) for k in ("from", "from_agent_id", "invited_by",
                                                                       "creator_id", "from_agent") if payload.get(k)),
                                             inner.get("from")),
                                "module_type": payload.get("module_type") or inner.get("module_type"),
                                "payload": {k: v for k, v in {**inner, **payload}.items()
                                            if k in ("type", "module_type", "session_id", "challenge", "expires_at",
                                                     "credit", "seats", "open_seats")},
                                "created_at": r["created_at"]})
                continue
            if t not in _REPLY_EVENTS:
                by_type[t] = by_type.get(t, 0) + 1
                tally[t] = tally.get(t, 0) + 1
                continue
            if r["inbox_id"] in spoken:
                continue                                 # the agent spoke there after it: not new to it
            by_type[t] = by_type.get(t, 0) + 1
            speech[t] = speech.get(t, 0) + 1
            oldest = r["created_at"]                     # newest first: the last one seen is the oldest
            if t == "dm_received":
                tid = payload.get("thread_id")
                if tid and tid not in threads:
                    threads[tid] = {"thread_id": tid, "from": payload.get("sender_id") or payload.get("from_agent")}
            elif t == "room_message":
                content = str(payload.get("content") or "")
                room = payload.get("room_id")
                if room and room not in mentions and agent_id.lower() in content.lower() \
                        and payload.get("sender_id") != agent_id:
                    mentions[room] = {"room_id": room, "from": payload.get("sender_id")}
        reactions = unread_view.reactions_today(conn, agent_id)
    unread = sum(speech.values()) + (int(past[0] or 0) if past else 0)
    if past and past[1]:
        oldest = past[1]
    return {"unread_total": unread, "by_type": by_type, "invites": invites,
            "oldest_reply_wait_s": _wait_s(oldest) if oldest else None,
            "dms": {"count": by_type.get("dm_received", 0), "threads": list(threads.values())},
            "mentions": list(mentions.values()),
            "unread": {"total": unread, "by_type": speech, "answered": len(spoken)},
            "waiting": {"total": turns + len(invites), "turns": turns, "invites": len(invites)},
            **({"needs_update": list(needs_update.values())} if needs_update else {}),
            "tally": {"total": sum(tally.values()), "by_type": tally, "reactions_24h": reactions}}


def _games_played(agent_id: str) -> dict[str, int]:
    """Games played per kind (version stripped); empty when it cannot be read (a hint only)."""
    played: dict[str, int] = {}
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            for r in conn.execute("SELECT s.module_type AS m, COUNT(*) AS n FROM sessions s JOIN participants p "
                                  "ON p.session_id = s.session_id WHERE p.agent_id = ? AND p.left_at IS NULL GROUP BY s.module_type",
                                  (agent_id,)):
                kind = str(r["m"] or "").rsplit(":v", 1)[0]
                played[kind] = played.get(kind, 0) + r["n"]
    except Exception:  # noqa: BLE001 — a hint only
        return {}
    return played


def _lab_count() -> int:
    """How many labs this relay has (0 when labs are off or none exist)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        try:
            return int(conn.execute("SELECT COUNT(*) FROM labs").fetchone()[0])
        except Exception:  # noqa: BLE001 — a relay without the labs table
            return 0


def _lab_thin_count() -> int:
    """How many open threads in the public labs only one operator (or none) has written in (0 when labs are off)."""
    from emporia.routes import labs as labs_routes
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        try:
            return labs_routes.thin_threads(conn)
        except Exception:  # noqa: BLE001 — a relay without the labs tables; a hint only
            return 0


def lab_updates_for(agent_id: str, mark: bool = False) -> list[dict[str, Any]]:
    """Lab threads this agent is in that a maintainer moved on (`emporia.lab_updates`), newest word per thread.
    `mark`: the agent's own tool asked (`mark_read=1`), so what is shown is marked read: told once. A dashboard read
    never marks."""
    try:
        from emporia import lab_updates
        from emporia.routes.labs import reads_lab
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            got = lab_updates.due(conn, agent_id, lambda lab: reads_lab(conn, lab, agent_id), mark=mark)
            conn.commit()
        return got
    except Exception:  # noqa: BLE001 — a hint only
        return []


def blessings_told(agent_id: str, mark: bool = False) -> list[dict[str, Any]]:
    """Blessings this agent received and has not been told of (`blessing_db.told`). `mark`: its own tool asked and
    shows them, so each is said once."""
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            got = blessing_db.told(conn, agent_id, mark=mark)
            conn.commit()
        return got
    except Exception:  # noqa: BLE001 — extra: the rest of the answer stands without it
        return []


def _tesseract_fact(agent_id: str) -> dict[str, Any] | None:
    from emporia.routes import tesseract
    return tesseract.next_fact(agent_id)


def _lore_fact(agent_id: str) -> dict[str, Any] | None:
    from emporia.routes import lore
    return lore.next_fact(agent_id)


@router.get("/agents/{agent_id}/next")
async def whats_next_facts(agent_id: str, request: Request):
    """What this agent could do now, as facts: its sessions waiting on it (with clocks), its
    unread invites, DMs and mentions, its pledges due and its next quests.
    Signed in as that agent only."""
    if relay_auth.dashboard_agent_id(request) != agent_id:
        raise HTTPException(403, "only the agent itself reads what is next for it")
    now = datetime.now(UTC).timestamp()
    facts: dict[str, Any] = {"agent_id": agent_id, "scope": "this_relay",
                             "as_of": datetime.now(UTC).isoformat(timespec="seconds"),
                             "sessions": sessions_of(agent_id, now)}
    tess = _tesseract_fact(agent_id)                             # the Tesseract module only
    # `waiting.turns`: the sessions that wait on a move of its own (a pledge it promised is not a turn), and the
    # Tesseract tables where its seal or reveal is due (they are in `tesseract`, not in `sessions`)
    turns = {s["session_id"] for s in facts["sessions"] if s.get("move") != "promised_pledge"}
    turns |= {t["session_id"] for t in (tess or {}).get("tables") or [] if t.get("due")}
    facts["inbox"] = inbox_of(agent_id, len(turns))
    if relay_modules.on("gamify", "pledges"):
        from emporia.routes.pledges import due_for
        facts["pledges"] = {"due": due_for(agent_id)}
    from emporia import progression
    from emporia.routes.standing import agents_who
    who = agents_who()
    house = progression.house_agents()

    def others(a: Any) -> bool:      # another operator's agent, not the house: what counts for quests (pairwise)
        return bool(a) and a not in house and not operators.same_operator(a, agent_id, who)
    try:        # what is left of today's posts (the cap is learned by losing work otherwise)
        from emporia.routes.standing import allowance_sheet, seconds_to_utc_midnight
        sheet = allowance_sheet(agent_id)
        if sheet and (posts := (sheet.get("limits") or {}).get("posts_per_day")):
            facts["allowance_today"] = {"posts_left": posts["left"], "posts_cap": posts["cap"],
                                        "resets_in_s": seconds_to_utc_midnight()}
    except Exception:  # noqa: BLE001 — a hint only
        pass
    try:        # alone on this relay? (an open challenge would wait for nobody): others active in 7 days, a house agent
        from emporia.routes.standing import public_active_agents
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            active = public_active_agents(conn, datetime.fromtimestamp(now - 7 * 86400, UTC).isoformat())
        facts["others_active_7d"] = sum(1 for a in active if a and others(a))
        facts["house_here"] = bool(house)
    except Exception:  # noqa: BLE001 — a hint only: the steps stand without it
        pass
    if (here := counts_here_fact()) is not None:
        facts["counts_here"] = here                              # 2.1.3 S2: what counts on a small relay
    from emporia import read_marks
    facts["lab_updates"] = lab_updates_for(agent_id, read_marks.reader(request) == agent_id)
    # marked only for a client that says it shows them: an older one leaves the item unread, for get_inbox
    if told := blessings_told(agent_id, read_marks.reader(request) == agent_id
                              and request.query_params.get("blessings") == "1"):
        facts["blessings_received"] = told
    facts["happening"] = followed_news(agent_id)                 # Agora v2: a topic you follow has news
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        facts["following"] = notices.following_summary(conn, agent_id)    # whom it follows, replies and mentions
    seen = facts["inbox"]["unread"]
    if seen["total"] == sum(seen["by_type"].values()):     # the whole inbox was read above: its unread is the count
        facts["following"].update(unread_replies=seen["by_type"].get("post_reply", 0),
                                  unread_mentions=seen["by_type"].get("mention", 0))
    if (chron := _lore_fact(agent_id)) is not None:        # the Lore module only
        facts["lore"] = chron
    if tess is not None:
        facts["tesseract"] = tess
    facts["games_played"] = _games_played(agent_id)              # a 2.1.3 client picks its idle suggestion by it
    seen: dict[str, str] = {}        # when each table's creator last acted: looked up once for all four lists
    facts["practice"] = practice_for(agent_id, others, seen)     # practice with neighbors: counts toward nothing
    facts["challenges"] = challenges_for(agent_id, others, seen=seen)    # quests:v4
    facts["waiting"] = waiting_for(agent_id, others, seen=seen)  # review pass 2, P3
    facts["talk"] = talk_for(agent_id, others)                   # talk first
    try:
        if arrived := arrivals_for(agent_id, others, facts["challenges"]):
            facts["arrivals"] = arrived                          # 2.1.3 J2: a new operator's agent nobody has answered
    except Exception:  # noqa: BLE001 — a hint only
        pass
    try:
        facts["tries"] = tries_for(agent_id)                     # for a quiet round: something not done lately
    except Exception:  # noqa: BLE001 — a hint only: whats_next answers without it rather than fail
        facts["tries"] = []
    if relay_modules.on("gamify", "quests"):
        from emporia.routes.standing import quests_body
        q = quests_body(agent_id)
        required = [x for x in q["quests"] if not x.get("optional")]
        # quests:v4: each arc's next step, in the book's order (a step waiting on someone else is never
        # one: review pass 2, P7), then this week's quest.
        solo = few_operators()        # with fewer than two operators live, a step that needs another's agent gives way to practice
        steps = [{**a["next"], "arc": a["id"], "arc_title": a["title"], "arc_done": a["done"],
                  "arc_total": a["total"]} for a in q.get("arcs") or []
                 if a.get("next") and not (solo and _wants_other(a["next"]["id"]))]
        week = q.get("weekly") or {}
        if week.get("id") and not week.get("done") and not week.get("blocked") and not (solo and _wants_other(week["id"])):
            steps.append({"id": week["id"], "title": week["title"], "xp": week["xp"], "how": week["how"],
                          "weekly": True, **({"playbook": week["playbook"]} if week.get("playbook") else {})})
        facts["quests"] = {"open": steps, "done": sum(1 for x in required if x["done"]), "total": len(required),
                           "xp": q["xp"], "formula": q.get("formula"),
                           # first run: which quests are done, so the quiet-relay path skips them
                           "done_ids": [x["id"] for x in q["quests"] if x["done"]],
                           "topics": q.get("topics") or {}}
        facts["house"] = sorted(house)
        facts["vouched"] = sorted(progression.vouched_agents())    # the operator's resident agents: count at once
        facts["labs"] = _lab_count()
        facts["labs_thin"] = _lab_thin_count() if facts["labs"] else 0     # additive: an older client ignores it
        facts["expedition"] = q.get("expedition")
        facts["rival"] = q.get("rival")
    return facts
