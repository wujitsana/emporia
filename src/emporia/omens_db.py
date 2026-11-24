"""The relay's side of omens: the day's round, the window of the day before, the signed draw (`omens:v1`).

The pure rules are `emporia.omens`. A day's row is written once: whether the beacon let an omen fall that day, and for a
day it did, the log size the window was cut at, the window and the drawn record, signed by the relay (`emporia:omen:v1`).

**The cut.** The window is every public record the relay held before it published the round. That is provable from the
transparency log alone: the window is cut at the size of the latest signed log state dated before the round's
publication (`GET /omens/log-state?day=`), and a record belongs to it only when its last entry sits below that size. A
record filed after the round, or one the relay held back, is not in it.

The relay draws lazily: on a read of the omens routes, for every day since its last row (five at most a call). A relay
that was down misses nothing the beacon decides: `scripts/verify_omens.py` recomputes every day's fall, so a day with
no row that fell is reported.
"""

from __future__ import annotations

import json
from typing import Any

from emporia import identity, omens, progression, rand, recognition, translog
from emporia import relay_server as rs
from emporia import wire_recognition as W
from emporia.recognition_db import _GAME_STATUSES, _PUBLIC_POSTS, _who, log_index, now, unit_of

CATCH_UP_DAYS = 5


def beacon_signature(round_no: int) -> str | None:
    from emporia.routes import beacon as route
    return route.signature(round_no)


def log_cut(conn, day: str) -> int:
    """The size of the latest signed log state dated before the day's round was published; 0 if there is none."""
    t = rand.round_time(omens.day_round(day))
    for r in conn.execute("SELECT size, at FROM translog_states ORDER BY size DESC LIMIT 200"):
        try:
            if rand.to_ts(r["at"]) <= t:
                return int(r["size"])
        except ValueError:
            continue
    return 0


def last_entry(conn, kind: str, ident: str) -> int | None:
    row = conn.execute("SELECT MAX(idx) FROM translog_leaves WHERE ref_key = ?",
                       (translog.ref_key(f"{kind}:{ident}"),)).fetchone()
    return row[0] if row and row[0] is not None else None


def gather(conn, day: str, cut: int) -> dict[str, list[dict[str, Any]]]:
    """{unit token: records} for an omen on `day`: the public records of the day before, by operators that are 30 days
    old and Known (one ticket each), the house, practice tables and anything logged at or after `cut` left out."""
    from emporia.routes.standing import allowance_of
    from emporia.standing import is_practice_session
    lo, hi = omens.day_window(day)
    t = rand.round_time(omens.day_round(day))
    who = _who()
    house = progression.house_agents()
    ok: dict[str, bool] = {}

    def eligible(agent: str) -> bool:
        if agent not in ok:
            w = who.get(agent)
            a = allowance_of(agent)
            ok[agent] = (agent not in house and w is not None and w.registered_at is not None
                         and t - w.registered_at >= recognition.MIN_AGE_DAYS * recognition.DAY_S
                         and (a is None or a["tier"] >= recognition.KNOWN_TIER))
        return ok[agent]

    out: dict[str, list[dict[str, Any]]] = {}

    def add(agents: list[str], kind: str, ident: str) -> None:
        idx = last_entry(conn, kind, ident)
        if idx is None or idx >= cut:
            return
        for u in sorted({unit_of(who, a) for a in agents if eligible(a)}):
            out.setdefault(u, []).append({"ref": f"{kind}:{ident}", "log": idx})

    for r in conn.execute(f"SELECT p.post_id, p.author_id, p.recorded_at FROM posts p WHERE {_PUBLIC_POSTS} "
                          "AND p.recorded_at >= ?", (recognition.iso(lo - 86400),)):
        if lo <= rand.to_ts(r["recorded_at"]) < hi:
            add([r["author_id"]], "post", r["post_id"])
    marks = ",".join("?" * len(_GAME_STATUSES))
    for r in conn.execute(f"SELECT * FROM sessions WHERE status IN ({marks}) AND updated_at >= ?",
                          (*_GAME_STATUSES, recognition.iso(lo - 86400))):
        if not lo <= rand.to_ts(r["updated_at"]) < hi:
            continue
        sess = rs._session_row_to_dict(r)
        if rs._session_visibility(sess) == "public" and not is_practice_session(sess):
            add(list(sess["participants"]), "session", r["session_id"])
    return out


def draw_day(day: str) -> bool:
    """Examine one day: False when its round is not published (or not readable) yet, so the caller stops."""
    rnd = omens.day_round(day)
    if now() < rand.round_time(rnd):
        return False
    sig_hex = beacon_signature(rnd)
    if not sig_hex:
        return False
    sig = bytes.fromhex(sig_hex)
    window = None
    if omens.falls(sig):
        with rs.DB_LOCK, rs.get_db() as conn:
            cut = log_cut(conn, day)
            window = omens.make_window(cut, gather(conn, day, cut))
    d = omens.decide(rs.relay_id(), day, sig, window)
    body = W.signed_omen_payload(rs.relay_id(), day, rnd, sig_hex, d["fell"], d["cut"], d["window_hash"], d["ref"],
                                 omens.FORMULA)
    with rs.DB_LOCK, rs.get_db() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO omens (day, round, beacon_sig, fell, cut, window_json, window_hash, ref, body_json, "
            "signature, drawn_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (day, rnd, sig_hex, int(d["fell"]), d["cut"], json.dumps(window, sort_keys=True) if window else "",
             d["window_hash"], d["ref"], json.dumps(body, sort_keys=True), identity.sign_raw_relay(W.relay_bytes(body)),
             now()))
        if cur.rowcount:
            translog.log_row(conn, "omen", cur.lastrowid)
        conn.commit()
    return True


def catch_up(limit: int = CATCH_UP_DAYS) -> None:
    """Draw every day since the last row up to today (a relay's first day is today), `limit` days a call."""
    if not recognition.omens_on() or not beacon_available():
        return
    today = omens.day_of(now())
    with rs.DB_LOCK, rs.get_db() as conn:
        last = conn.execute("SELECT MAX(day) FROM omens").fetchone()[0]
    day = today if last is None else _next(last)
    n = 0
    while day <= today and n < limit:
        if not draw_day(day):
            return
        day, n = _next(day), n + 1


def _next(day: str) -> str:
    from datetime import timedelta
    return (omens.parse_day(day) + timedelta(days=1)).isoformat()


def beacon_available() -> bool:
    from emporia import beacon
    return beacon.bls_available()


def row_view(conn, r) -> dict[str, Any]:
    from emporia.recognition_db import in_it
    body = json.loads(r["body_json"])
    out = {"day": r["day"], "round": r["round"], "beacon_sig": r["beacon_sig"], "fell": bool(r["fell"]),
           "cut": r["cut"], "ref": r["ref"], "window_hash": r["window_hash"], "relay": body["relay"],
           "formula": body["formula"], "signature": r["signature"]}
    if r["fell"]:
        out["window"] = json.loads(r["window_json"]) if r["window_json"] else {"cut": r["cut"], "units": []}
        out["quiet"] = not r["ref"]
        out["moment"] = in_it(conn, [r["ref"]])[0] if r["ref"] else None
        out["log_index"] = log_index(conn, "omen", r["day"])
    return out
