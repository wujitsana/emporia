"""What is a public record on this relay, and who took part in it: neutral ground for every rule that points at one.

A record is public when a stranger with no token would read it: the posts route's own readability (its topic, and any
game or room it hangs from), not removed, not expired. This is the one reading, used by the x factor (`recognition_db`,
a mark's moment) and by blessings (what a gift is for): neither imports the other. Not pure: it uses the relay's
database (`emporia.relay_server` is reached at call time).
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
