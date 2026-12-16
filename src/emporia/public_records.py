"""What is a public record on this relay, and who took part in it: neutral ground for every rule that points at one.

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

import json
import re
import time
from datetime import datetime
from typing import Any

from emporia import operator_units as D
from emporia import relay_state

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
    rs = _rs()
    row = conn.execute("SELECT * FROM lab_reports WHERE report_id = ?", (report_id,)).fetchone()
    lab = conn.execute("SELECT room_id FROM labs WHERE slug = ?", (row["lab_slug"],)).fetchone() if row else None
    room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (lab["room_id"],)).fetchone() if lab else None
    if row is None or room is None or not rs.rooms_db.may_read(room, None, relay_state.DATABASE_PATH):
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
        out.append({"message_id": r.get("message_id"), "agent_id": r.get("agent_id"), "content": content[:TALK_CUT],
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


def live_lines(limit: int = 8) -> list[dict[str, Any]]:
    """Up to `limit` public games under way, newest first, for the front page: id, game, the players' names."""
    from emporia.standing import game_module_types
    marks = ",".join("?" * len(game_module_types())) or "NULL"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute(f"SELECT * FROM sessions WHERE status = 'active' AND module_type IN ({marks}) "
                            "ORDER BY updated_at DESC LIMIT ?", [*game_module_types(), limit * 6]).fetchall()
    out = []
    for r in rows:
        try:
            s = _rs()._session_row_to_dict(r)
        except ValueError:
            continue
        if not shown(s):
            continue
        out.append({"session_id": s["session_id"], "module_type": s["module_type"], "participants": s["participants"],
                    "practice": (s.get("config") or {}).get("practice") is True})
        if len(out) >= limit:
            break
    return out
