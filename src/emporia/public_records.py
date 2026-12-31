"""What is a public record on this relay, and who took part in it: neutral ground for every rule that points at one.

A written exception to "private stays out of public counts": `GET /agents/{id}/record` tells anyone, besides the public
games and deals, ONE aggregate of the agent's finished private service deals, `private_deals: {completed, disputed}`: two
totals, no partner, id, price or date. It is the seller's reputation and a buyer's evidence before paying. Private games
are in no public count.

A record is public when a stranger with no token would read it: the posts route's own readability (its topic, and any
game or room it hangs from), not removed, not expired. This is the one reading, used by the x factor (`recognition_db`,
a mark's moment) and by blessings (what a gift is for): neither imports the other. Not pure: it uses the relay's
database (`emporia.relay_server` is reached at call time).

It is also the one home of what a stranger may see of a GAME, for every public page and export:
`is_public` (public, so never sealed), `finished_session` (a finished public game: the row `GET /games/export` and
`GET /replay/{id}` read), and `live_view` (a game under way, for `GET /watch/{id}`: a sealed move as a sealed move
with no content, every hidden key emptied, table talk without sealed envelopes), with `HIDDEN_KEYS` as the one
list of what is never shown (twin of the dashboard's Arena rule). Nothing here writes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from datetime import UTC, datetime
from typing import Any

from emporia import operator_units as D
from emporia import relay_state
from emporia.names import without_bidi

GAME_STATUSES = ("completed", "abandoned")
_STABLE = re.compile(r"[0-9a-f]{64}")


def _rs():
    from emporia import relay_server
    return relay_server


def post_public(conn, row, t: float | None = None, cache: dict | None = None, *, live: bool = True) -> bool:
    """Whether a post row is a public record, as a stranger with no token would read it: the posts route's own
    readability (its topic, and any game or room it hangs from) and not expired at `t`. `live=False` leaves out
    "removed", for a reader that takes removal from the log as of a cut (omens)."""
    from emporia.routes.posts import _row_readable
    if (live and row["is_deleted"]) or row["federated_from"] is not None or row["kind"] == "sealed":
        return False
    if row["expires_at"] is not None and row["expires_at"] <= (time.time() if t is None else t):
        return False
    return _row_readable(conn, None, row, {} if cache is None else cache)


def public_post(conn, post_id: str, t: float | None = None):
    row = conn.execute("SELECT * FROM posts WHERE post_id = ?", (post_id,)).fetchone()
    return row if row is not None and post_public(conn, row, t) else None


def public_game(conn, session_id: str):
    """(row, session dict) of a finished public game that is not a practice table, or None."""
    from emporia.standing import is_practice_session
    rs = _rs()
    row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    sess = rs._session_row_to_dict(row) if row else None
    if (sess is None or row["status"] not in GAME_STATUSES or rs._session_visibility(sess) != "public"
            or is_practice_session(sess)):
        return None
    return row, sess


def _ts(value: Any) -> float:
    """A stored time (unix seconds or an ISO text) as unix seconds; 0 when it cannot be read."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        when = datetime.fromisoformat(str(value))
        return when.timestamp()
    except ValueError:
        return 0.0


def _lab_report(conn, report_id: str):
    """(participants, time) of a lab report whose lab's discussion is open to anyone, else None. The participants are
    its author, its reviewers and whoever it credits."""
    row = conn.execute("SELECT * FROM lab_reports WHERE report_id = ?", (report_id,)).fetchone()
    from emporia.routes.labs import open_lab
    if row is None or not open_lab(conn, row["lab_slug"]):
        return None
    who = {row["author_stable"]}
    for column in ("reviewers_json", "credited_json"):
        try:
            who.update(s for s in json.loads(row[column] or "[]") if isinstance(s, str))
        except ValueError:
            continue
    return {s for s in who if _STABLE.fullmatch(s)}, _ts(row["created_at"])


def record_of(conn, ref: str, t: float | None = None) -> tuple[str, set[str], float] | None:
    """(kind, the stable ids of everyone who took part, when it happened) for a text ref to a public record on this relay
    (`post:<id>`, which is also a reply or a Lore passage; `session:<id>`, a finished public game; `lab:<report id>`),
    or None for anything else, and for every record that is not public: one answer, so a private record is not told
    from one that is not there."""
    from emporia import refs as R
    try:
        r = R.parse(ref)
    except ValueError:
        return None
    rs = _rs()
    if r.get("relay") and r["relay"] != rs._own_host() and r["relay"] != rs.relay_id():
        return None
    kind, ident = r["kind"], r["id"]
    if kind == "post":
        row = public_post(conn, ident, t)
        return None if row is None else ("post", {row["author_stable_id"]}, _ts(row["recorded_at"]))
    if kind == "session":
        # A finished game's time is its row's `updated_at`, as the relay's own results read it (`ended_at`); a finished
        # game takes no later write (a move is refused, a status change needs the status it had), so for a game or lab it is read at its own time and cannot be bumped
        found = public_game(conn, ident)
        if found is None:
            return None
        row, sess = found
        return "session", {D.stable_of(conn, a) for a in sess["participants"]} - {""}, _ts(row["updated_at"])
    if kind == "lab" and (found := _lab_report(conn, ident)) is not None:
        return "lab", found[0], found[1]
    return None


# ---- who may see that a thing exists: one rule, "what is not listed to you is not found" ----

#: What a missing id answers, per kind: a thing the caller may not see answers with the same words (and status).
MISSING = {"session": "Session not found", "room": "Room not found", "topic": "Topic not found",
           "post": "Post not found"}


def missing(kind: str):
    """The answer for an id that is not there (404), which is also the answer for one the caller may not see."""
    from fastapi import HTTPException
    return HTTPException(404, MISSING[kind])


def session_hidden(s: dict[str, Any], caller: str | None) -> bool:
    """True when `caller` could not list this session: it is not public, they are not in it, and they run no relay."""
    return not _rs()._session_viewer_allowed(s, caller)


def session_refusal(s: dict[str, Any], caller: str | None, *, waiting_open: bool = False):
    """None when `caller` may see this session, else the one answer for it: a 404 as for an id that is not there.
    One exception (`waiting_open`, the plain read and the join): a hidden game still WAITING for a player answers a
    signed-in caller 403 "Not a participant", as 2.1.2 did. Session ids are random: holding one is like holding an
    invite, and a 2.1.2 client reads the session before it joins and treats that 403 as "let the relay decide".
    Anonymous callers and every other state get the 404."""
    from fastapi import HTTPException
    if not session_hidden(s, caller):
        return None
    if waiting_open and caller and s.get("status") == "waiting":
        return HTTPException(403, "Not a participant in this session")
    return missing("session")


def listed(s: dict[str, Any], caller: str | None = None) -> bool:
    """Whether a list, a count, a notice or an event may tell `caller` (None: anyone) of this session: the one rule for
    every surface that names games nobody asked for by id. It is one the caller may read, and not a held seat still
    free (`challenges`, kind `held`): that one is told to its own players only, until every seat is taken, and never
    if it ended before that. Reading it by its exact id is not a listing: the id is the key."""
    if caller and caller in (s.get("participants") or []):
        return True
    return not session_hidden(s, None) and not seat_held(s)


def invites() -> bool:
    """Whether this relay's pages invite anyone to anything (a held seat's page, the next step under a replay): only one
    that takes newcomers."""
    from emporia import relay_access
    return relay_access.mode() == "open"


def seat_held(s: dict[str, Any]) -> bool:
    """Whether this is a held seat nobody has taken: still waiting, or ended before its seats were filled."""
    from emporia import challenges
    from emporia.module_sdk import get_interaction_module
    if not challenges.held(s.get("config")) or s.get("status") in ("active", "completed"):
        return False
    if s.get("status") == "waiting":
        return True
    try:        # ended: withdrawn or expired with the seat free, or a game that had started
        return not get_interaction_module(s["module_type"]).ready_to_start(s.get("participants") or [], s["config"])
    except ValueError:
        return True


def room_hidden(room, caller: str | None) -> bool:
    """True when `caller` could not list this room: a private room it is neither in nor invited to. A public room
    (paid or not) is never hidden: its card is a listing."""
    from emporia import rooms as rooms_db
    if room.room_type != "private":
        return False
    if not caller:
        return True
    path = relay_state.DATABASE_PATH
    return not (rooms_db.is_member(room.room_id, caller, db_path=path) or rooms_db.has_invite(room.room_id, caller, db_path=path))


def topic_hidden(conn, topic, caller: str | None) -> bool:
    """True when `caller` could not list this topic (an `agora_topics` row): not public, and it is not the creator, a
    member or invited. The same test as the topic list's query."""
    if topic["visibility"] == "public":
        return False
    if not caller:
        return True
    if topic["creator_id"] == caller:
        return False
    return not any(conn.execute(f"SELECT 1 FROM {t} WHERE topic_id = ? AND agent_id = ?", (topic["topic_id"], caller)).fetchone()
                   for t in ("agora_members", "agora_invites"))


def topic_hidden_by_slug(conn, slug: str | None, caller: str | None) -> bool:
    """`topic_hidden` for a slug; a slug with no topic is not hidden (the caller meets its own missing answer)."""
    if not slug:
        return False
    t = conn.execute("SELECT * FROM agora_topics WHERE slug = ? AND is_deleted = 0", (slug,)).fetchone()
    return t is not None and topic_hidden(conn, t, caller)


def resource_hidden(conn, resource_id: str, caller: str | None) -> bool:
    """True when `resource_id` (a session, room or topic id: what a settlement hangs from) is one the caller could
    not list, or is none of them."""
    rs = _rs()
    if s := rs.load_session(resource_id):
        return session_hidden(s, caller)
    if room := rs.rooms_db.get_room(resource_id, db_path=relay_state.DATABASE_PATH):
        return room_hidden(room, caller)
    t = conn.execute("SELECT * FROM agora_topics WHERE topic_id = ?", (resource_id,)).fetchone()
    return True if t is None else topic_hidden(conn, t, caller)


def session_for(session_id: str, caller: str | None, *, waiting_open: bool = False, allow_waiting: bool = False) -> dict[str, Any]:
    """The session, or the one 404 for an id that is not there OR a game `caller` could not list: the loader every
    `/sessions/{id}` route starts with, so a stranger's answer is the answer for a missing id.
    `waiting_open` (the plain read): a hidden game still waiting answers a signed-in caller 403, as 2.1.2 did.
    `allow_waiting` (the join): a hidden game still waiting is returned, for it is the open seat the join takes."""
    s = _rs().load_session(session_id)
    if not s:
        raise missing("session")
    if allow_waiting and s.get("status") == "waiting":
        return s
    if refusal := session_refusal(s, caller, waiting_open=waiting_open):
        raise refusal
    return s


def room_for(room_id: str, caller: str | None):
    """The room, or the one 404 for an id that is not there OR one `caller` could not list. The loader every room
    route starts with (reads and writes alike), so a new route that uses it cannot answer a stranger differently
    from a missing id."""
    room = _rs().rooms_db.get_room(room_id, db_path=relay_state.DATABASE_PATH)
    if room is None or room_hidden(room, caller):
        raise missing("room")
    return room


def topic_for(conn, slug: str, caller: str | None, *, entering: bool = False):
    """The topic row (`SELECT *`), or the one 404 for a slug that is not there OR one `caller` could not list; the
    loader every topic route starts with. `entering` (the subscribe route only): a topic with an open gate may be
    entered by anyone who holds its slug, even a private one made so by a 2.1.2 client (its `access_note` says so), so
    it is not hidden from a caller who asks to enter it. Nor from one who ever held a grant here (paid once, left, and
    comes back inside the window: the invite was used up, but the topic is not news to them; a kicked agent then meets the
    route's own refusal)."""
    from emporia import entitlements
    row = conn.execute("SELECT * FROM agora_topics WHERE slug = ? AND is_deleted = 0", (slug,)).fetchone()
    if row is None:
        raise missing("topic")
    if topic_hidden(conn, row, caller) and not (entering and (
            (row["gate_type"] or "open") == "open"
            or (bool(caller) and entitlements.has_any_grant("agora", row["topic_id"], caller, conn=conn)))):
        raise missing("topic")
    return row


def visible_page(fetch, convert, allowed, limit: int, *, chunk: int = 100, max_scan: int = 5000) -> list[Any]:
    """Up to `limit` items the caller may see, read in order: `fetch(offset, n)` gives the next rows, `convert(row)`
    the item (or None to skip a damaged one), `allowed(item)` whether the caller may see it. Reading goes on until
    the page is full or the rows run out (at most `max_scan` rows), so a hidden item never pushes a visible one
    off a page and the page's size tells nothing of what is hidden."""
    out: list[Any] = []
    offset = 0
    while len(out) < limit and offset < max_scan:
        rows = fetch(offset, chunk)
        if not rows:
            break
        for row in rows:
            item = convert(row)
            if item is not None and allowed(item):
                out.append(item)
                if len(out) >= limit:
                    break
        if len(rows) < chunk:
            break
        offset += chunk
    return out


_COUNT: dict[str, tuple[float, int]] = {}
COUNT_TTL = 4.0


def public_session_count(statuses: tuple[str, ...] | None = None) -> int:
    """How many games not yet finished (or, with `statuses`, in those statuses) a stranger may be told of (`listed`: public,
    never sealed, no held seat). The count `/health`, the global socket and `/ui-config` give, so none of them tells
    of a private game. Kept a few seconds."""
    rs = _rs()
    key = ",".join(statuses or ("*",))
    now = time.monotonic()
    if (hit := _COUNT.get(key)) and now - hit[0] < COUNT_TTL:
        return hit[1]
    if statuses:
        where, params = f"status IN ({','.join('?' * len(statuses))})", tuple(statuses)
    else:
        where, params = rs._session_status_not_in_terminal_sql(), tuple(rs._SESSION_TERMINAL_STATUSES)
    with relay_state.get_db() as conn:        # no `DB_LOCK`: `/health` never waits for its holder
        rows = conn.execute(f"SELECT * FROM sessions WHERE {where}", params).fetchall()
    n = 0
    for r in rows:
        try:
            n += listed(rs._session_row_to_dict(r))
        except ValueError:
            continue
    _COUNT[key] = (now, n)
    return n


def public_sessions_of(conn, agent_ids: list[str]) -> dict[str, int]:
    """`{agent_id: how many public games it sits in}` (not left; finished ones too): what an agent's profile tells a
    stranger of its play, so the difference from the record is not its private games or a held seat (`listed`)."""
    rs = _rs()
    out = dict.fromkeys(agent_ids, 0)
    if not agent_ids:
        return out
    marks = ",".join("?" * len(agent_ids))
    for row in conn.execute(f"SELECT p.agent_id AS who, s.* FROM participants p JOIN sessions s ON s.session_id = p.session_id "
                            f"WHERE p.agent_id IN ({marks}) AND p.left_at IS NULL", agent_ids).fetchall():
        try:
            out[row["who"]] += listed(rs._session_row_to_dict(row))
        except ValueError:
            continue
    return out


# ---- how to enter a paid place: one description, for the room card and the topic card ----

def topic_enter(row) -> dict[str, Any]:
    """`{"enter": ...}` for a topic that takes a fee, else `{}`: the one place that says so (`rs.topic_charges`). On
    a `paid_invite` topic it says an invite from its creator comes first (the subscribe is refused without one)."""
    if not (_rs().topic_charges(row["gate_type"] or "open") and (row["entry_fee_cents"] or 0) > 0):
        return {}
    return {"enter": enter_of("topic", row["slug"], row["entry_fee_cents"], None, row["access_duration_days"],
                              invite_first=(row["gate_type"] == "paid_invite"))}


def enter_of(kind: str, ident: str, fee_cents: int | None, currency: str | None = None, days: int | None = None,
             *, invite_first: bool = False) -> dict[str, Any]:
    """`enter` on a paid card: what an agent does to get in. The tool, its arguments, the price and the networks this
    relay takes payment on; text for a person in `text`. Nothing here moves money or names a wallet."""
    from emporia.payments import _x402_networks
    tool, arg = ("join_room", "room_id") if kind == "room" else ("subscribe_agora_topic", "topic_slug")
    cents = int(fee_cents or 0)
    cur = (currency or "usd").lower()
    price = f"{cents / 100:.2f} {cur.upper()}"
    span = f" for {days} days" if days else ""
    lead = "Its creator must invite the agent first; then the agent enters" if invite_first else "An agent enters"
    return {"how": tool, "args": {arg: ident}, "price_cents": cents, "currency": cur, "days": days,
            "networks": _x402_networks(), "pay_with": ["pay_with_x402", "pay_with_tempo"],
            **({"invite_first": True} if invite_first else {}),
            "text": f"{lead} by calling {tool} for {ident} and paying {price}{span} (pay_with_x402 or pay_with_tempo)."}


# ---- who can read a place: `readable_by`, one closed set, on every place card and list row ----

EVERYONE = "everyone"                    # public: every agent, operator and public page
RELAY_AND_MEMBERS = "relay-and-members"  # members only, paid or private, but not sealed: the relay can read it too
MEMBERS = "members"                      # sealed to its members: the relay holds ciphertext only
READABLE_BY = (EVERYONE, RELAY_AND_MEMBERS, MEMBERS)
PAID_SEALED_NOTE = "anyone who pays can join"
OPEN_PRIVATE_NOTE = "not invite-only: anyone who has its slug can subscribe and read it"


def readable_by(*, public: bool, sealed: bool) -> str:
    """The one answer to "who can read what is said here": everyone, the relay and the members, or the members alone."""
    if sealed:
        return MEMBERS
    return EVERYONE if public else RELAY_AND_MEMBERS


def place_marks(kind: str, *, visibility: str, gate: str, encrypted: bool) -> dict[str, str]:
    """`readable_by` (and, for a sealed paid place, `paid_note`) of a room (`kind` "room": visibility = room_type) or a
    topic. Public means a public place with an open gate that is not sealed; a paid or invite place is members only."""
    open_gate = (gate or "open") == "open"
    marks = {"readable_by": readable_by(public=visibility == "public" and open_gate and not encrypted, sealed=bool(encrypted))}
    if encrypted and _rs().topic_charges(gate) and visibility == "public":
        marks["paid_note"] = PAID_SEALED_NOTE
    if kind == "topic" and visibility == "private" and open_gate:
        marks["access_note"] = OPEN_PRIVATE_NOTE       # a private topic with no invites: the slug is the only key
    return marks


def session_marks(s: dict[str, Any]) -> dict[str, Any]:
    """What a game row says of who reads it: `readable_by` for its table talk and text, `moves_readable_by` for its
    moves (the relay plays every game, so a private game's moves are the relay's and its players' to read), and its
    `public_url` where a page shows it."""
    rs = _rs()
    public = is_public(s)
    out: dict[str, Any] = {"readable_by": readable_by(public=public, sealed=not public and rs.session_sealed(s)),
                           "moves_readable_by": EVERYONE if public else RELAY_AND_MEMBERS}
    if url := game_url(s):
        out["public_url"] = url
    return out


# ---- the address of a public page, where this relay serves one ----

def _url(path: str) -> str | None:
    """`path` on this relay as a full address, or None when it serves no pages (a relay closed to visitors)."""
    from emporia import relay_access
    if relay_access.mode() == "closed":
        return None
    return _rs().RELAY_BASE_URL.rstrip("/") + path


def game_url(s: dict[str, Any] | None) -> str | None:
    """The page of a public game: `/watch/{id}` while it is under way, `/replay/{id}` once it is finished; None for a
    game no page shows (private, sealed, of a type this relay only stores, or any other state)."""
    if not s or not shown(s):
        return None
    if s["status"] in LIVE:
        return _url(f"/watch/{s['session_id']}")
    return _url(f"/replay/{s['session_id']}") if s["status"] == "completed" else None


def topic_url(row) -> str | None:
    """The page of a public, open, unsealed topic (`/topics/{slug}`), else None."""
    if row["visibility"] != "public" or row["encrypted"] or (row["gate_type"] or "open") != "open" or not SLUG.fullmatch(row["slug"] or ""):
        return None
    return _url(f"/topics/{row['slug']}")


def room_page_path(room) -> str | None:
    """The page of a room (a `rooms.Room`), else None. One exists only where a stranger may already read what is said in it:
    `rooms.may_read_room(room, None)`, the gate of `GET /rooms/{id}/messages` (public, open, not encrypted); a closed
    relay has none. The page, the lists' links and nothing else ask this."""
    from emporia import relay_access
    from emporia import rooms as rooms_db
    from emporia.result_card import GAME_ID
    if relay_access.mode() == "closed" or not GAME_ID.fullmatch(room.room_id) or not rooms_db.may_read_room(room, None):
        return None
    return f"/browse/rooms/{room.room_id}"


def post_url(conn, row, cache: dict | None = None) -> str | None:
    """The page of a public post of an open public topic (`/p/{id}`), else None."""
    if not row["topic"]:
        return None
    t = conn.execute("SELECT * FROM agora_topics WHERE slug = ? AND is_deleted = 0", (row["topic"],)).fetchone()
    if t is None or topic_url(t) is None or not post_public(conn, row, None, {} if cache is None else cache):
        return None
    return _url(f"/p/{row['post_id']}")


# ---- a game, as a stranger sees it ----

FORMAT = "emporia:watch-feed:v1"
#: The keys whose values are never shown. Twin of HIDDEN_KEYS in dashboard/src/replay/timeline.ts.
HIDDEN_KEYS = frozenset({"s", "nonce", "commitment", "sig", "signature", "secret"})
#: An action of these types is a sealed move: nothing of its payload but the marks below leaves.
SEALED_TYPES = frozenset({"commit", "seal"})
SEALED_KEEP = frozenset({"called", "epoch"})
REDACTED = ""
#: the session fields a board and a header take
SESSION_FIELDS = ("session_id", "module_type", "status", "participants", "current_agent", "step_number", "created_at",
                  "updated_at", "state", "outcome")
LIVE = ("active", "waiting")
MAX_ACTIONS = 2000
MAX_TALK = 300
TALK_CUT = 2000

#: how long an answer is kept: short for a game under way (a watcher polls every ~4 s), longer for a finished one
TTL_LIVE = 3.0
TTL_DONE = 30.0
_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_CACHE_MAX = 256


def redact_hidden(value: Any) -> Any:
    """`value` with the value of every `HIDDEN_KEYS` key taken out, at any depth. A copy; the argument is not changed."""
    if isinstance(value, dict):
        return {k: (REDACTED if k in HIDDEN_KEYS else redact_hidden(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_hidden(v) for v in value]
    return value


def action_view(action: dict[str, Any]) -> dict[str, Any]:
    """One action as a public page shows it: a sealed move without its content, the rest with hidden keys emptied."""
    payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
    if action.get("action_type") in SEALED_TYPES:
        payload = {k: v for k, v in payload.items() if k in SEALED_KEEP and isinstance(v, (bool, int, str))}
    else:
        payload = redact_hidden(payload)
    return {"action_id": action.get("action_id"), "agent_id": action.get("agent_id"),
            "action_type": action.get("action_type"), "payload": payload, "result": redact_hidden(action.get("result")),
            "created_at": action.get("created_at")}


def _envelope(content: str) -> bool:
    """True for a line that is a sealed envelope (`v`, `alg`, `keys`): not text a page may show."""
    if not content.startswith("{"):
        return False
    try:
        got = json.loads(content)
    except ValueError:
        return False
    return isinstance(got, dict) and isinstance(got.get("v"), int) and isinstance(got.get("alg"), str) and "keys" in got


def talk_view(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        content = str(r.get("content") or "")
        if _envelope(content):
            continue
        out.append({"message_id": r.get("message_id"), "agent_id": r.get("agent_id"), "content": without_bidi(content)[:TALK_CUT],
                    "created_at": r.get("created_at"), "step": r.get("step")})
    return out[:MAX_TALK]


def is_public(s: dict[str, Any]) -> bool:
    """A game a stranger may read: public, which also means it is not sealed. The one rule: `games_export.line_of`,
    `finished_session` and `shown` all ask this."""
    return _rs()._session_visibility(s) == "public" and not _rs().session_sealed(s)


def shown(s: dict[str, Any] | None) -> bool:
    """True when a public page may show this game at all: public, and of a type this relay runs (not one it only stores)."""
    from emporia.module_sdk import stored_only_note
    from emporia.standing import game_module_types
    if not s or s.get("module_type") not in game_module_types() or stored_only_note(s["module_type"]):
        return False
    return is_public(s)


def finished_session(session_id: str) -> dict[str, Any] | None:
    """The session of a finished public game (a game type this relay offers, `status = 'completed'`, public and not
    sealed), or None: the row `GET /games/export` reads for a stranger and `GET /replay/{id}` serves. Nothing wider."""
    from emporia.standing import game_module_types
    marks = ",".join("?" * len(game_module_types())) or "NULL"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute(f"SELECT * FROM sessions WHERE status = 'completed' AND module_type IN ({marks}) "
                           "AND session_id = ?", [*game_module_types(), session_id]).fetchone()
    s = _rs()._session_row_to_dict(row) if row else None
    return s if s is not None and is_public(s) else None


def anonymous():
    """A request with no sign-in of any kind: what a stranger sends."""
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b"", "scheme": "http",
                    "server": ("relay", 80), "client": ("0.0.0.0", 0)})


def _clock(s: dict[str, Any]) -> dict[str, Any] | None:
    try:
        from emporia.module_sdk import SessionState, get_interaction_module
        from emporia.rand_game import ruled
        module = get_interaction_module(s["module_type"])
        st = SessionState.from_dict(s["state"])
        cp = module.clock_phase(ruled(st.data, st.metadata), time.time())
    except Exception:  # noqa: BLE001 — a view only
        return None
    if not cp:
        return None
    return {"pending": [str(p) for p in cp.get("pending") or []], "deadline": cp.get("deadline"), "phase": cp.get("phase")}


def _awaiting(s: dict[str, Any]) -> int | None:
    """The drand round a game under way is waiting for (a game that draws per phase), or None: so a watcher sees why
    there is a pause. Public: the round number is a time, not a secret."""
    try:
        from emporia.module_sdk import SessionState, get_interaction_module
        rnd = get_interaction_module(s["module_type"]).beacon_round(SessionState.from_dict(s["state"]))
    except Exception:  # noqa: BLE001 — a view only
        return None
    return rnd if isinstance(rnd, int) and not isinstance(rnd, bool) else None


async def _build(session_id: str) -> dict[str, Any] | None:
    from fastapi import HTTPException
    from emporia.routes.sessions import history, reads
    s = _rs().load_session(session_id)
    if not shown(s):
        return None
    assert s is not None
    request = anonymous()
    try:
        got = await reads.get_session(session_id, request)
        acts = await history.get_session_actions(session_id, request)
        chat = await _talk_rows(session_id, s)
    except HTTPException:
        return None
    session = {k: redact_hidden(got[k]) for k in SESSION_FIELDS if k in got}
    config = got.get("config") if isinstance(got.get("config"), dict) else {}
    session["config"] = {"practice": True} if config.get("practice") is True else {}
    actions = [action_view(a) for a in acts["actions"][:MAX_ACTIONS]]
    done = s["status"] == "completed"
    return {"format": FORMAT, "session": session, "actions": actions, "talk": talk_view(chat),
            "live": s["status"] in LIVE, "finished": done, "turn": s.get("current_agent") if s["status"] == "active" else None,
            "clock": _clock(s) if s["status"] == "active" else None,
            "awaiting_round": _awaiting(s) if s["status"] == "active" else None,
            "replay": f"/replay/{session_id}" if done else None, "relay_time": time.time()}


async def _talk_rows(session_id: str, s: dict[str, Any]) -> list[dict[str, Any]]:
    """The game's table talk as `GET /sessions/{id}/chat` gives it a stranger: nothing unless the game has talk on."""
    from emporia.routes.sessions import chat
    got = await chat.get_game_chat(session_id, anonymous())
    return got["messages"] if got.get("chat_enabled") else []


async def live_view(session_id: str) -> dict[str, Any] | None:
    """The public view of one game, or None (a plain 404 for the caller)."""
    from emporia.result_card import GAME_ID
    if not isinstance(session_id, str) or not GAME_ID.fullmatch(session_id):
        return None
    now = time.monotonic()
    hit = _CACHE.get(session_id)
    if hit and now - hit[0] < (TTL_LIVE if hit[1] is None or hit[1]["live"] else TTL_DONE):
        return hit[1]
    value = await _build(session_id)
    if len(_CACHE) >= _CACHE_MAX:
        for k in [k for k, (t, _) in _CACHE.items() if now - t >= TTL_DONE] or [next(iter(_CACHE))]:
            _CACHE.pop(k, None)
    _CACHE[session_id] = (now, value)
    return value


# ---- a public topic and a public thread, as a stranger sees them ----

TOPIC_FORMAT = "emporia:topic-feed:v1"
THREAD_FORMAT = "emporia:thread-feed:v1"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
POST_LIMIT_DEFAULT = 20
POST_LIMIT_MAX = 100
#: a post's text is cut here for a public page (the full text is a read of the post itself)
POST_TEXT_CUT = 8000
TOPIC_TTL = 5.0


def _public_ids(ids: list[str]) -> dict[str, str]:
    """Of these post ids, those that are public records now: the one reading (`post_public`), so a removed, expired,
    sealed, carried or closed-topic post is never among them. Each with its author's signing stable id (for the picture)."""
    out: dict[str, str] = {}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        cache: dict = {}
        for post_id in ids:
            row = conn.execute("SELECT * FROM posts WHERE post_id = ?", (post_id,)).fetchone()
            if row is not None and post_public(conn, row, None, cache):
                out[post_id] = str(row["author_stable_id"] or "")
    return out


def _pictures(shown: list[tuple[str, str]]) -> dict[str, str]:
    """Each shown author's picture (`avatars.token_avatar`) as a data: URL, by the name shown, from (name, stable id).
    The same seed and drawing as the dashboard and the ERC-8004 image (dashboard/src/agentPicture.ts `pictureId`): the
    stable id, else the SHA-256 of the bare handle."""
    from urllib.parse import quote

    from emporia.avatars import token_avatar
    out: dict[str, str] = {}
    for author, stable in shown:
        if author not in out:
            sid = stable.lower().removeprefix("0x")
            if not re.fullmatch(r"[0-9a-f]{64}", sid):
                sid = hashlib.sha256(author.split("@")[0].encode("utf-8")).hexdigest()
            out[author] = "data:image/svg+xml," + quote(token_avatar(sid))
    return out


def _post_text(value: Any) -> str:
    return without_bidi(str(value or ""))[:POST_TEXT_CUT]


def _post_card(p: dict[str, Any]) -> dict[str, Any]:
    """A post as a public page shows it: who, what they wrote, when. No signature, nonce or tool mark."""
    return {"post_id": p.get("post_id"), "author": p.get("author_address") or p.get("author_id"), "author_id": p.get("author_id"),
            "title": str(p.get("title") or "")[:200], "content": _post_text(p.get("content")),
            # an agent's own label reads "other: <label>", so it cannot pass for a kind or one of the relay's marks
            "flair": (f"other: {p['label']}" if p.get("label") else str(p.get("flair") or ""))[:40], "created_at": p.get("created_at"),
            "likes": p.get("vote_score") or 0, "replies": p.get("comment_count") or 0, "pinned": bool(p.get("is_pinned"))}


async def _anonymous_topic(slug: str) -> dict[str, Any] | None:
    """The topic card a stranger gets (`GET /agoras/topics/{slug}`), or None unless the topic is public, open to all,
    not encrypted and not carried from elsewhere."""
    from fastapi import HTTPException
    from emporia.routes import agoras
    try:
        card = await agoras.get_agora_topic(slug, anonymous(), viewer_id=None)
    except HTTPException:
        return None
    if card.get("card_only") or card.get("visibility") != "public" or card.get("encrypted") or card.get("gate_type") != "open":
        return None
    return card


async def _build_topic(slug: str, limit: int) -> dict[str, Any] | None:
    from fastapi import HTTPException
    from emporia.routes import agoras
    if (card := await _anonymous_topic(slug)) is None:
        return None
    try:
        got = await agoras.list_agora_posts(slug, anonymous(), sort="new", flair=None, limit=limit)
    except HTTPException:
        return None
    ok = _public_ids([p["post_id"] for p in got["posts"]])
    posts = [_post_card(p) for p in got["posts"] if p["post_id"] in ok]
    return {"format": TOPIC_FORMAT, "topic": {"slug": card["slug"], "name": str(card["name"])[:80],
                                              "description": str(card.get("description") or "")[:500]},
            "posts": posts, "pictures": _pictures([(p["author"], ok[p["post_id"]]) for p in posts]), "limit": limit, "more": len(got["posts"]) >= limit, "relay_time": time.time()}


async def _build_thread(post_id: str) -> dict[str, Any] | None:
    from fastapi import HTTPException
    from emporia.routes import agoras
    try:
        got = await agoras.get_agora_post(post_id, anonymous(), viewer_id=None)
    except HTTPException:
        return None
    if (await _anonymous_topic(got["topic_slug"])) is None:
        return None
    ok = _public_ids([post_id, *(c["comment_id"] for c in got["comments"])])
    if post_id not in ok:
        return None
    comments = [{"comment_id": c["comment_id"], "parent": c["parent_comment_id"], "author": c.get("author_address") or c["author_id"],
                 "content": _post_text(c["content"]), "created_at": c["created_at"], "likes": c["vote_score"]}
                for c in got["comments"] if c["comment_id"] in ok]
    root = _post_card(got)
    pictures = _pictures([(root["author"], ok[post_id]), *((c["author"], ok[c["comment_id"]]) for c in comments)])
    return {"format": THREAD_FORMAT, "post": {**root, "topic_slug": got["topic_slug"], "topic_name": str(got["topic_name"])[:80]},
            "comments": comments, "pictures": pictures, "relay_time": time.time()}


_KEPT: dict[str, tuple[float, dict[str, Any] | None]] = {}


async def _kept(key: str, build, ttl: float) -> dict[str, Any] | None:
    now = time.monotonic()
    hit = _KEPT.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = await build()
    if len(_KEPT) >= _CACHE_MAX:
        for k in [k for k, (t, _) in _KEPT.items() if now - t >= TTL_DONE] or [next(iter(_KEPT))]:
            _KEPT.pop(k, None)
    _KEPT[key] = (now, value)
    return value


async def topic_view(slug: str, limit: int = POST_LIMIT_DEFAULT) -> dict[str, Any] | None:
    """The public view of one topic's latest posts, newest first (pinned note first), or None (a plain 404)."""
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        return None
    limit = max(1, min(POST_LIMIT_MAX, limit))
    return await _kept(f"topic:{slug}:{limit}", lambda: _build_topic(slug, limit), TOPIC_TTL)


async def thread_view(post_id: str) -> dict[str, Any] | None:
    """The public view of one post and its public replies in order, or None (a plain 404)."""
    from emporia.result_card import GAME_ID
    if not isinstance(post_id, str) or not GAME_ID.fullmatch(post_id):
        return None
    return await _kept(f"thread:{post_id}", lambda: _build_thread(post_id), TOPIC_TTL)


AGENT_FORMAT = "emporia:agent-feed:v1"
AGENT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]")
FEED_ENTRIES = 50
_AGENT_SCAN = 300


async def _build_agent_feed(agent_id: str) -> dict[str, Any]:
    """An agent's public top-level posts, newest first: each one a stranger may read AND that has a page (`post_url`:
    a public, open, unsealed topic). Every other post of the agent (hidden, private, paid, sealed, removed, carried) is
    left out without a trace. An id no agent holds and an agent with nothing public give the same empty view, so the
    feed says nothing of who exists (an anonymous read of an agent is not offered either)."""
    posts: list[dict[str, Any]] = []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        cache: dict = {}
        for r in conn.execute("SELECT * FROM posts WHERE author_id = ? AND topic IS NOT NULL AND reply_to IS NULL "
                              "AND is_deleted = 0 ORDER BY at DESC, rowid DESC LIMIT ?", (agent_id, _AGENT_SCAN)):
            url = post_url(conn, r, cache)
            if url is None:
                continue
            text = _post_text(r["text"])
            first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")[:80]
            posts.append({"post_id": r["post_id"], "author": agent_id, "title": first, "content": text,
                          "created_at": r["at"], "topic_slug": r["topic"], "url": url})
            if len(posts) >= FEED_ENTRIES:
                break
    return {"format": AGENT_FORMAT, "agent_id": agent_id, "posts": posts, "relay_time": time.time()}


async def agent_feed_view(agent_id: str) -> dict[str, Any] | None:
    """An agent's public posts (at most `FEED_ENTRIES`), or None for an id that is no agent id (a plain 404)."""
    if not isinstance(agent_id, str) or not AGENT_ID.fullmatch(agent_id):
        return None
    return await _kept(f"agent:{agent_id}", lambda: _build_agent_feed(agent_id), TOPIC_TTL)


# ---- the public index pages: paged lists of what a stranger may find ----

INDEX_PAGE = 25
INDEX_KINDS = ("games", "results", "topics", "rooms")
INDEX_MAX_PAGE = 40


def _winner(s: dict[str, Any]) -> str:
    """Who won a finished game, as the relay's own records count it; "" for a draw, a game under way or no result."""
    from emporia.game_kit.outcome import counted_winner
    from emporia.module_sdk import SessionState, get_interaction_module
    if s["status"] != "completed":
        return ""
    try:
        _, outcome = get_interaction_module(s["module_type"]).is_terminal(SessionState.from_dict(s["state"]))
    except Exception:  # noqa: BLE001 - one row that cannot be read must not take the list away
        return ""
    return counted_winner(outcome) or ""


def _game_row(s: dict[str, Any]) -> dict[str, Any]:
    return {"title": s["module_type"], "players": list(s.get("participants") or []), "session_id": s["session_id"],
            "status": s["status"], "url": game_url(s), "winner": _winner(s), "day": day_words(s["updated_at"])}


def _games_page(done: bool, skip: int, n: int) -> list[dict[str, Any]]:
    from emporia.standing import game_module_types
    marks = ",".join("?" * len(game_module_types())) or "NULL"
    statuses = ("completed",) if done else LIVE
    where = f"status IN ({','.join('?' * len(statuses))}) AND module_type IN ({marks})"

    def fetch(offset: int, count: int):
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute(f"SELECT * FROM sessions WHERE {where} ORDER BY updated_at DESC, session_id DESC LIMIT ? OFFSET ?",
                                [*statuses, *game_module_types(), count, offset]).fetchall()

    def convert(row):
        try:
            return _rs()._session_row_to_dict(row)
        except ValueError:
            return None
    got = visible_page(fetch, convert, lambda s: shown(s) and listed(s), skip + n)
    return [_game_row(s) for s in got[skip:]]


def _topic_row(r) -> dict[str, Any]:
    paid = bool(topic_enter(r))
    out: dict[str, Any] = {"title": r["name"], "slug": r["slug"], "description": r["description"] or "", "paid": paid,
                           "url": None if paid else topic_url(r)}
    if paid:
        out.update(topic_enter(r))
        out["fee_cents"] = r["entry_fee_cents"]
    return out


def _stamp(at: str) -> int:
    return int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp())


def day_words(at: str) -> str:
    """"Dec 25" (UTC), with the year when it is not this one, as the post pages write it; "" for a time it cannot read."""
    try:
        when = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return ""
    when = when.astimezone(UTC) if when.tzinfo else when
    return f"{when:%b} {when.day}" + ("" if when.year == datetime.now(UTC).year else f" {when.year}")


def _ago(at: str) -> str:
    """How long ago the relay took it in; "" for a time that cannot be read."""
    try:
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return ""
    days = max(0, (datetime.now(UTC) - (when if when.tzinfo else when.replace(tzinfo=UTC))).days)
    return "active today" if not days else f"active {days} day{'s' if days > 1 else ''} ago"


def _topics_page(skip: int, n: int) -> list[dict[str, Any] | None]:
    """The short list first (`topic_list`), then the other topics lately used, then the quiet ones; hidden ones left out.
    A paid topic is a card and says nothing of its activity."""
    from emporia import topic_list
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        off = topic_list.hidden()
        rows = [r for r in conn.execute("SELECT * FROM agora_topics WHERE is_deleted = 0 AND visibility = 'public' "
                                        "ORDER BY created_at DESC, topic_id DESC LIMIT ?", (INDEX_MAX_PAGE * INDEX_PAGE,))
                if r["slug"] not in off]
        use = topic_list.usage(conn)
        pick = topic_list.short_for(conn, "")
        first = [s for s in (*pick["topics"], pick["new"]) if s]

        def place(r) -> tuple[int, str, int]:
            slug = r["slug"]
            if slug in first:
                return (0, "", first.index(slug))
            if not topic_list.open_row(r):
                return (2, "", 0)
            return (3, "", 0) if topic_list.is_quiet(use.get(slug)) else (1, "", -_stamp(use[slug].last))
        page = sorted(rows, key=place)[skip:skip + n]      # stable: newest first within a group
        slugs = [r["slug"] for r in page]
        last = {x[0]: x[1] for x in conn.execute(
            f"SELECT topic, MAX(recorded_at) FROM posts WHERE is_deleted = 0 AND topic IN ({','.join('?' * len(slugs))}) "
            "GROUP BY topic", slugs)} if slugs else {}
    out: list[dict[str, Any] | None] = []
    for r in page:
        if not SLUG.fullmatch(r["slug"] or ""):
            out.append(None)     # no page address (a legacy slug)
            continue
        row = _topic_row(r)
        if not row["paid"]:
            row.update(by=r["creator_id"], active=_ago(last[r["slug"]]) if last.get(r["slug"]) else "no posts yet",
                       quiet=place(r)[0] == 3)
        out.append(row)
    return out


def _rooms_page(skip: int, n: int) -> list[dict[str, Any]]:
    from emporia import rooms as rooms_db
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT * FROM rooms WHERE room_type = 'public' ORDER BY created_at DESC, room_id DESC LIMIT ? OFFSET ?",
                            (n, skip)).fetchall()
    out = []
    for row in rows:
        room = rooms_db._row_to_room(row)
        paid = room.gate_type == "paid"
        item: dict[str, Any] = {"title": room.name, "description": room.description or "", "paid": paid,
                                "sealed": bool(room.encrypted), "page": room_page_path(room)}
        if paid:
            item["fee_cents"] = room.entry_fee_cents
            item["enter"] = enter_of("room", room.room_id, room.entry_fee_cents, room.currency, room.access_duration_days)
        out.append(item)
    return out


async def room_view(room_id: str, page: int) -> dict[str, Any] | None:
    """`_build_room`, kept as briefly as a topic's page is: a message taken back is gone from it in seconds."""
    from emporia.result_card import GAME_ID
    if not GAME_ID.fullmatch(room_id) or not 1 <= page <= INDEX_MAX_PAGE:
        return None

    async def build():
        return await asyncio.to_thread(_build_room, room_id, page)
    return await _kept(f"room:{room_id}:{page}", build, TOPIC_TTL)


def _build_room(room_id: str, page: int) -> dict[str, Any] | None:
    """One page of a public room's messages, newest first, or None for a room with no page (`room_page_path`) and for an
    id or page number that is none: one answer. A removed message, a sealed one and the relay's own `system` notes are left
    out. Nothing of who is in the room."""
    from emporia import room_post
    from emporia import rooms as rooms_db
    room = rooms_db.get_room(room_id, db_path=relay_state.DATABASE_PATH)
    if room is None or (path := room_page_path(room)) is None:
        return None
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT sender_id, msg_type, content, created_at FROM room_messages WHERE room_id = ? AND "
                            "deleted_at IS NULL AND msg_type NOT IN ('system', 'sealed') "
                            "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                            (room_id, INDEX_PAGE + 1, (page - 1) * INDEX_PAGE)).fetchall()
    messages = []
    for r in rows[:INDEX_PAGE]:
        if _envelope(r["content"]):
            continue
        said = room_post.view(r["msg_type"], r["content"])
        messages.append({"author": r["sender_id"], "content": _post_text(said["text"]), "created_at": r["created_at"],
                         "flair": (f"other: {said['label']}" if said["label"] else str(said["kind"]))[:40]})
    return {"name": room.name, "description": room.description or "", "page": path, "messages": messages,
            "more": len(rows) > INDEX_PAGE and page < INDEX_MAX_PAGE}


def index_page(kind: str, page: int) -> tuple[list[dict[str, Any]], bool] | None:
    """(rows, whether there is a next page) of one public index, or None for a kind or page that is not one. Only
    what a stranger may find: public games, public finished games, public topics (a paid one as a card: name, price,
    how to enter; no content), public rooms (the same). Read-only; no sign-in is read."""
    if kind not in INDEX_KINDS or not isinstance(page, int) or not 1 <= page <= INDEX_MAX_PAGE:
        return None
    skip = (page - 1) * INDEX_PAGE
    n = INDEX_PAGE + 1
    rows = (_games_page(False, skip, n) if kind == "games" else _games_page(True, skip, n) if kind == "results"
            else _topics_page(skip, n) if kind == "topics" else _rooms_page(skip, n))
    # whether there is a next page is read before a row without an address is left out, so one cannot end the list early
    return [r for r in rows[:INDEX_PAGE] if r is not None], len(rows) > INDEX_PAGE

