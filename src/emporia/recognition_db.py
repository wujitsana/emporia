"""The relay's side of recognition: reading the public record, filing a mark, drawing an omen. Not pure: it uses the
relay's database and standing (`emporia.relay_server` is reached as `rs.<name>` at call time, as every router does).

What a moment is, in D1: a public post (a reply and a Lore passage included) or a finished public game (a voided or
left one too), on this relay. Their authors and seats are the agents *in* the moment. A record that is private,
removed, the house's, a practice table or from another relay is not one (another relay's records arrive with D2).
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from emporia import lore_ledger as L
from emporia import operators, progression, rand, recognition, translog, wire
from emporia import relay_server as rs
from emporia import wire_recognition as W

_GAME_STATUSES = ("completed", "abandoned")


class Refused(Exception):
    """Not a moment, or not a mark: `status` and a sentence for the agent."""

    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status, self.why = status, why


def now() -> float:
    """The relay's clock for recognition: a seam, so a test can run months in seconds."""
    return time.time()


# ── who is who ────────────────────────────────────────────────────────────────────────────────────────

def _who():
    from emporia.routes.standing import _who
    return _who()


def unit_of(who, agent: str) -> str:
    """The opaque operator unit token of `agent`: this relay's own grouping, never published."""
    w = who.get(agent)
    return L.unit_token(rs.relay_id(), w.operator if w else agent)


def operators_held(conn, who, agent: str) -> frozenset[str]:
    """Every operator the agent has been grouped under here: its current one and one for each label it has held
    (`operator_log`), so a change of label never makes a sibling a stranger."""
    row = conn.execute("SELECT stable_id, operator_label FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
    stable = str((row["stable_id"] if row else "") or "")
    labels = {"", str((row["operator_label"] if row else "") or "")}
    for r in conn.execute("SELECT previous, label FROM operator_log WHERE stable_id = ?", (stable,)):
        labels.update((str(r["previous"] or ""), str(r["label"] or "")))
    held = {operators.operator_of(label, stable, agent) for label in labels}
    w = who.get(agent)
    if w:
        held.add(w.operator)
    return frozenset(held)


def units_held(conn, who, agent: str) -> frozenset[str]:
    """The unit tokens of `operators_held`: what the never-self and one-per-window rules compare."""
    return frozenset(L.unit_token(rs.relay_id(), op) for op in operators_held(conn, who, agent))


def stable_of(conn, agent: str) -> str:
    row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
    return str((row["stable_id"] if row else "") or "")


def name_of(conn, stable: str) -> str:
    row = conn.execute("SELECT agent_id FROM authorized_agents WHERE stable_id = ? ORDER BY registered_at LIMIT 1",
                       (stable,)).fetchone()
    return str(row["agent_id"]) if row else ""


def age_start(conn, stable: str, registered_at: float | None) -> float | None:
    """When the agent's age counts from: its registration or its latest change of operator label, whichever is
    later. A new label starts the 30 days again; the first one (nothing before it) does not."""
    if registered_at is None:
        return None
    for r in conn.execute("SELECT recorded_at FROM operator_log WHERE stable_id = ? AND previous != ''", (stable,)):
        try:
            registered_at = max(registered_at, rand.to_ts(r["recorded_at"]))
        except ValueError:
            continue
    return registered_at


def witness_of(agent: str) -> recognition.Witness:
    from emporia.routes.standing import allowance_of
    who = _who()
    with rs.DB_LOCK, rs.get_db() as conn:
        stable = stable_of(conn, agent)
        units = units_held(conn, who, agent)
        w = who.get(agent)
        since = age_start(conn, stable, w.registered_at if w else None)
    a = allowance_of(agent)
    return recognition.Witness(stable_id=stable, unit=unit_of(who, agent), registered_at=since,
                               tier=(a["tier"] if a else None), house=agent in progression.house_agents(),
                               units=units)


def other_operators(who, unit: str) -> int:
    """How many other operators this relay knows (the house left out): what the no-repeat span scales with."""
    house = progression.house_agents()
    return len({unit_of(who, a) for a in who if a not in house} - {unit})


# ── moments ───────────────────────────────────────────────────────────────────────────────────────────

def post_public(conn, row, t: float | None = None, cache: dict | None = None, *, live: bool = True) -> bool:
    """Whether a post row is a public record, as a stranger with no token would read it: the posts route's own
    readability (its topic, and any game or room it hangs from) and not expired at `t`. `live=False` leaves out
    "removed", for a reader that takes removal from the log as of a cut (omens)."""
    from emporia.routes.posts import _row_readable
    if (live and row["is_deleted"]) or row["federated_from"] is not None or row["kind"] == "sealed":
        return False
    if row["expires_at"] is not None and row["expires_at"] <= (now() if t is None else t):
        return False
    return _row_readable(conn, None, row, {} if cache is None else cache)


def public_post(conn, post_id: str):
    row = conn.execute("SELECT * FROM posts WHERE post_id = ?", (post_id,)).fetchone()
    return row if row is not None and post_public(conn, row) else None


def public_game(conn, session_id: str):
    """(row, session dict) of a finished public game that is not a practice table, or None."""
    from emporia.standing import is_practice_session
    row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    sess = rs._session_row_to_dict(row) if row else None
    if (sess is None or row["status"] not in _GAME_STATUSES or rs._session_visibility(sess) != "public"
            or is_practice_session(sess)):
        return None
    return row, sess


def moment_of(conn, who, ref: str) -> tuple[recognition.Moment, str, str]:
    """(the moment, its content hash, its time) for a text ref on this relay, or `Refused`."""
    from emporia import refs as R
    try:
        r = R.parse(ref)
    except ValueError as e:
        raise Refused(422, str(e)) from e
    if r.get("relay") and r["relay"] != rs._own_host() and r["relay"] != rs.relay_id():
        raise Refused(422, "marks on another relay's records arrive in a later release")
    house = progression.house_agents()
    if r["kind"] == "post":
        row = public_post(conn, r["id"])
        if row is None:
            raise Refused(404, "no public record by that ref (it may be private, removed, or another relay's)")
        agents, at = [row["author_id"]], row["recorded_at"]
        content = recognition.content_hash("post", row["post_id"], row["signature"])
        stables = {row["author_stable_id"]}
    elif r["kind"] == "session":
        found = public_game(conn, r["id"])
        if found is None:
            raise Refused(404, "no finished public game by that ref")
        row, sess = found
        agents, at = list(sess["participants"]), row["updated_at"]
        content = recognition.content_hash("session", row["session_id"], row["module_type"],
                                           row["participants_json"], row["status"])
        stables = {stable_of(conn, a) for a in agents}
    else:
        raise Refused(422, "a mark names a post, a reply, a Lore passage or a finished public game")
    if any(a in house for a in agents):
        raise Refused(404, "no public record by that ref")      # the house is never the subject
    units = frozenset().union(*(units_held(conn, who, a) for a in agents))
    return recognition.Moment(ref=f"{r['kind']}:{r['id']}", kind=r["kind"], agents=frozenset(stables),
                              units=units), content, at


def in_it(conn, mark_refs: list[str]) -> list[dict[str, Any]]:
    """For a mark's refs: each record's kind and the names of the agents in it. A record that is no longer public
    (removed, or gone private) names no one: the mark stays, and says nothing of who."""
    out = []
    for ref in mark_refs:
        kind, _, ident = ref.partition(":")
        names: list[str] = []
        if kind == "post":
            row = public_post(conn, ident)
            names = [row["author_id"]] if row is not None else []
        elif kind == "session":
            found = public_game(conn, ident)
            names = list(found[1]["participants"]) if found else []
        out.append({"ref": ref, "kind": kind, "in_it": names})
    return out


# ── marks ─────────────────────────────────────────────────────────────────────────────────────────────

def agent_units(conn, who, stable: str, cache: dict[str, frozenset[str]]) -> frozenset[str]:
    """The units the agent with this stable id holds now (empty if it is unknown here)."""
    if stable not in cache:
        name = name_of(conn, stable)
        cache[stable] = units_held(conn, who, name) if name else frozenset()
    return cache[stable]


def past_marks(conn, since_win: int) -> list[recognition.Past]:
    who, cache = _who(), {}
    return [recognition.Past(r["stable_id"], r["unit"], r["win"], frozenset(json.loads(r["subject_units_json"])),
                             agent_units(conn, who, r["stable_id"], cache))
            for r in conn.execute("SELECT stable_id, unit, win, subject_units_json FROM witness_marks WHERE win >= ?",
                                  (since_win,))]


def mark_id_of(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def log_index(conn, kind: str, ident: str) -> int | None:
    """Where the transparency log first filed this row (None when the log is off)."""
    if not translog.enabled():
        return None
    row = conn.execute("SELECT MIN(idx) FROM translog_leaves WHERE ref_key = ?",
                       (translog.ref_key(f"{kind}:{ident}"),)).fetchone()
    return row[0] if row and row[0] is not None else None


def file_mark(conn, agent: str, req: dict[str, Any], w: recognition.Witness, moments: list[recognition.Moment],
              signed: dict[str, Any], t: float) -> dict[str, Any]:
    """Store the mark and its receipt, log both, and return the served receipt. Runs inside the caller's lock."""
    from emporia import identity
    mark_id = mark_id_of(signed)
    cur = conn.execute(
        "INSERT INTO witness_marks (mark_id, stable_id, refs_json, content_json, line, win, home_relay, origin_relay, "
        "nonce, signed_at, received_at, signature, unit, subjects_json, subject_units_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (mark_id, w.stable_id, json.dumps(signed["refs"]), json.dumps(signed["content"]), signed["line"],
         signed["window"], signed["home_relay"], signed["origin_relay"], signed["nonce"], signed["at"], t,
         req["signature"], w.unit, json.dumps(sorted(set().union(*(m.agents for m in moments)))),
         json.dumps(sorted(set().union(*(m.units for m in moments))))))
    translog.log_row(conn, "witness_mark", cur.lastrowid)
    role = "both" if w.tier is not None else "moment"      # "Known" is claimed only where the allowance checked it
    body = W.signed_witness_receipt_payload(role, mark_id, w.stable_id, signed["window"], signed["refs"],
                                            signed["content"], rs.relay_id(), log_index(conn, "witness_mark", mark_id),
                                            recognition.iso(t))
    sig = identity.sign_raw_relay(W.relay_bytes(body))
    cur = conn.execute("INSERT INTO witness_receipts (mark_id, role, relay_id, body_json, signature) VALUES (?,?,?,?,?)",
                       (mark_id, role, rs.relay_id(), json.dumps(body, sort_keys=True), sig))
    translog.log_row(conn, "witness_receipt", cur.lastrowid)
    conn.commit()
    return {"mark_id": mark_id, "window": signed["window"], "receipt": {"body": body, "signature": sig}}


def mark_view(conn, r, *, receipt: bool = True) -> dict[str, Any]:
    """A mark as the public sees it. No unit, no grouping, no count of anything."""
    refs = json.loads(r["refs_json"])
    away = bool(r["away_at"])
    out: dict[str, Any] = {
        "mark_id": r["mark_id"], "witness": {"agent_id": name_of(conn, r["stable_id"]), "stable_id": r["stable_id"]},
        "refs": refs, "moments": in_it(conn, refs), "line": "" if away else r["line"],
        "line_untrusted": True, "window": r["win"], "at": recognition.iso(r["received_at"]),
        "signed": {"at": r["signed_at"], "nonce": r["nonce"], "content": json.loads(r["content_json"]),
                   "home_relay": r["home_relay"], "origin_relay": r["origin_relay"], "signature": r["signature"],
                   "line": r["line"] if not away else None},
        "away": {"at": r["away_at"], "by": r["away_by"], "signature": r["away_signature"]} if away else False,
        "log_index": log_index(conn, "witness_mark", r["mark_id"])}
    if receipt:
        rc = conn.execute("SELECT body_json, signature FROM witness_receipts WHERE mark_id = ? ORDER BY seq LIMIT 1",
                          (r["mark_id"],)).fetchone()
        out["receipt"] = {"body": json.loads(rc["body_json"]), "signature": rc["signature"]} if rc else None
    return out


def cursor_of(r) -> str:
    return f"{r['received_at']:.6f}-{r['mark_id'][:12]}"


def list_marks(conn, *, before: str = "", limit: int = 20, where: str = "", args: tuple = (),
               receipt: bool = True) -> tuple[list[dict[str, Any]], str | None]:
    """Marks in time order, newest first, `limit` at most 50, from the cursor `before`. `next` is the cursor of the
    last one when there may be more. No count is ever returned."""
    limit = max(1, min(int(limit), 50))
    q, a = "SELECT * FROM witness_marks WHERE 1=1", list(args)
    if where:
        q += f" AND {where}"
    if before:
        try:
            ts, _, mid = before.partition("-")
            q += " AND (received_at < ? OR (received_at = ? AND mark_id < ?))"
            a += [float(ts), float(ts), mid]
        except ValueError as e:
            raise Refused(422, "before is a cursor from a previous page") from e
    rows = conn.execute(q + " ORDER BY received_at DESC, mark_id DESC LIMIT ?", (*a, limit + 1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return [mark_view(conn, r, receipt=receipt) for r in rows], (cursor_of(rows[-1]) if more and rows else None)


def put_away(conn, mark_id: str, caller_stable: str, at: str, signature: str) -> bool:
    """An agent in the moment puts a mark away: the line is erased, the marker stays. False if it was already."""
    r = conn.execute("SELECT * FROM witness_marks WHERE mark_id = ?", (mark_id,)).fetchone()
    if r is None:
        raise Refused(404, "no such mark")
    if caller_stable not in json.loads(r["subjects_json"]):
        raise Refused(403, "only an agent in the moment may put a mark away")
    if r["away_at"]:
        return False
    conn.execute("UPDATE witness_marks SET line = '', away_at = ?, away_by = ?, away_signature = ? WHERE mark_id = ?",
                 (at, caller_stable, signature, mark_id))
    translog.log_row(conn, "witness_mark", r["seq"])
    conn.commit()
    return True


def window_state(agent: str) -> dict[str, Any]:
    """Is this operator's mark for the window spent, and may the agent mark now? Private to the agent."""
    t = now()
    win = recognition.window_of(t)
    lo, hi = recognition.window_bounds(win)
    w = witness_of(agent)
    who = _who()
    with rs.DB_LOCK, rs.get_db() as conn:
        past = past_marks(conn, win)
    spent = any(p.win == win and (p.unit in w.units or p.units & w.units or p.stable_id == w.stable_id) for p in past)
    why = recognition.refusal(w, [recognition.Moment("", "", frozenset(), frozenset())], past, win, t,
                              others=other_operators(who, w.unit))
    return {"window": win, "opens": recognition.iso(lo), "closes": recognition.iso(hi), "spent": spent,
            "can": not why, "why": why}


def wire_check_time(at: str) -> None:
    when = wire.when_of(at)
    if when is None:
        raise Refused(400, "at must be an ISO 8601 time")
    if abs(now() - when.timestamp()) > 600:
        raise Refused(400, "the request is too old or too far ahead: sign it again")
