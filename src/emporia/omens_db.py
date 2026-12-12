"""The relay's side of omens: the day's round, the window of the day before, the signed draw (`omens:v1`).

The pure rules are `emporia.omens`. A day's row is written once: whether the beacon let an omen fall that day, and for a
day it did, the log size the window was cut at, the window and the drawn record, signed by the relay (`emporia:omen:v1`).

**Posts only.** In this release an omen draws a post (a reply and a Lore passage included), never a game: the log
holds a session only as a salted commitment, so no record of a game can be shown to sit below a cut.

**The cut.** The window is every public post the relay held before it published the round. That is provable from the
transparency log alone: the window is cut at the size of the latest signed log state dated at or before the round's
publication (`GET /omens/log-state?day=`). Membership is decided *as of the cut*: a post counts by its last log entry
below the cut, and is in the window when that entry says it was not removed. A post filed, removed or changed after
the round moves nothing, and the verifier uses the same rule, so an honest relay never fails it.

**The unit token.** Each operator unit in the window is named by a token of its own for the day (domain
`emporia-omen-unit:v1`, over the operator and the day), never the Lore's stable unit token: a reader cannot match the
window's grouping with the Lore's, and two days' windows share no token.

The relay draws in its periodic sweep only (run from the log-state loop): no public read starts a draw.
A relay that was down misses nothing the beacon decides: `scripts/verify_omens.py` recomputes every day's fall, so a
day with no row that fell is reported.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from typing import Any

from emporia import identity, omens, progression, rand, recognition, translog
from emporia import lore_ledger as L
from emporia import relay_server as rs
from emporia import wire_recognition as W
from emporia.recognition_db import _who, age_start, log_index, now, post_public, stable_of
from emporia import relay_state

CATCH_UP_DAYS = 5
#: The domain of the per-day operator token a window names its units by.
UNIT_DOMAIN = "emporia-omen-unit:v1"
_CATCH_UP = threading.Lock()


def beacon_signature(round_no: int) -> str | None:
    from emporia.routes import beacon as route
    return route.signature(round_no)


def cut_before(conn, t: float) -> int:
    """The size of the latest signed log state dated at or before unix time `t`; 0 if there is none."""
    row = conn.execute("SELECT size FROM translog_states WHERE at <= ? ORDER BY size DESC LIMIT 1",
                       (datetime.fromtimestamp(t, UTC).isoformat(),)).fetchone()
    return int(row["size"]) if row else 0


def log_cut(conn, day: str) -> int:
    """The size of the latest signed log state dated at or before the day's round was published; 0 if there is none."""
    return cut_before(conn, rand.round_time(omens.day_round(day)))


def last_entry(conn, kind: str, ident: str, below: int | None = None) -> tuple[int, dict[str, Any]] | None:
    """(index, record) of the record's last log entry, below `below` when given: what the log said as of a cut."""
    q, args = "SELECT idx, record FROM translog_leaves WHERE ref_key = ?", [translog.ref_key(f"{kind}:{ident}")]
    if below is not None:
        q += " AND idx < ?"
        args.append(below)
    row = conn.execute(q + " ORDER BY idx DESC LIMIT 1", args).fetchone()
    return (int(row["idx"]), json.loads(row["record"])) if row else None


def gather(conn, day: str, cut: int) -> dict[str, list[dict[str, Any]]]:
    """{day token of an operator unit: records} for an omen on `day`: the public posts of the day before, by operators
    that are 30 days old and Known (one ticket each), the house and anything not in the log below `cut`, or removed
    as of it, left out. Posts only (see the module docstring). Age is a witness's age (`age_start`): a change of
    operator label before the day's round starts the 30 days again, as for a witness."""
    from emporia.routes.standing import allowance_of
    lo, hi = omens.day_window(day)
    t = rand.round_time(omens.day_round(day))
    who = _who()
    house = progression.house_agents()
    ok: dict[str, bool] = {}
    cache: dict = {}

    def eligible(agent: str) -> bool:
        if agent not in ok:
            w = who.get(agent)
            a = allowance_of(agent)
            since = age_start(conn, stable_of(conn, agent), w.registered_at, before=t) if w is not None else None
            ok[agent] = (agent not in house and since is not None
                         and t - since >= recognition.MIN_AGE_DAYS * recognition.DAY_S
                         and (a is None or a["tier"] >= recognition.KNOWN_TIER))
        return ok[agent]

    out: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT * FROM posts WHERE federated_from IS NULL AND kind != 'sealed' AND "
                          "recorded_at >= ? AND recorded_at < ?",
                          (recognition.iso(lo - 86400), recognition.iso(hi + 86400))):
        author = r["author_id"]
        if not lo <= rand.to_ts(r["recorded_at"]) < hi or not eligible(author):
            continue
        last = last_entry(conn, "post", r["post_id"], cut)
        if last is None or last[1].get("is_deleted") or not post_public(conn, r, t, cache, live=False):
            continue
        token = L.unit_token(rs.relay_id(), f"{who[author].operator}:{day}", domain=UNIT_DOMAIN)
        out.setdefault(token, []).append({"ref": f"post:{r['post_id']}", "log": last[0]})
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
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            cut = log_cut(conn, day)
            window = omens.make_window(cut, gather(conn, day, cut))
    d = omens.decide(rs.relay_id(), day, sig, window)
    body = W.signed_omen_payload(rs.relay_id(), day, rnd, sig_hex, d["fell"], d["cut"], d["window_hash"], d["ref"],
                                 omens.FORMULA)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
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
    """Draw every day since the last row up to today (a relay's first day is today), `limit` days a call. Run by the
    sweep only; a call while another is running does nothing."""
    if not recognition.omens_on() or not beacon_available() or not _CATCH_UP.acquire(blocking=False):
        return
    try:
        _catch_up(limit)
    finally:
        _CATCH_UP.release()


def _catch_up(limit: int) -> None:
    today = omens.day_of(now())
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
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
