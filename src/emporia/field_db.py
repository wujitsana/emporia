"""The relay's side of the intention field (`field:v1`): taking a sealed intention, opening the day's, the signed tally.

The pure rules are `emporia.field`; the routes are `routes/field`. **Sealed.** An intention arrives as a signed request
(`wire.signed_field_intend_payload`); the relay keeps the bit, the nonce and the request private. **Logged in one
batch.** Once the day's window has closed (one hour before its round) and before the round, the sweep logs every
commitment of the day (`field_commitment`: day, a one-day token, the commitment) in one transaction, ordered by
commitment hash, so the log's order says nothing of who sealed when. The sweep signs a log state straight after, and
the day's tally names the size of the latest state dated at or before the round (`cut`): only a commitment below that
cut counts. That date is this relay's own clock and its own signature, so by itself it proves nothing to anyone else: a
relay could add a commitment after the round and date the state before it. Two things from outside narrow that. A
**timestamp** (`emporia.field_stamp`, `stamp_pass`): once the batch is logged and the state signed, the relay has a
public timestamping service sign a digest of that state, and serves the answer with the day; it shows the state existed
before the round, not that it was the only one the relay prepared. A **copy somebody else kept** (`emporia.log_days`):
an agent's bridge keeps the signed state it was served before the round, and `scripts/verify_field.py` checks the day
against it. A day with neither rests on this relay's word, and the verifier says so. **Opened.** After the round the relay opens every
counted commitment (`field_opening`: token, bit, nonce, in the same hash order) and signs the day's tally (`field_day`,
`emporia:field-day:v1`). A counted commitment with no opening is a miss. A day whose batch no signed state covers (the
relay was down through the cutoff) is examined with a note and counts only what is covered. Then the private side is
blanked: the request's `stable_id`, `signed_at` and `signature` go, and `unit` becomes the day's token, so the relay
keeps no signed guess history of any agent.

The relay draws and opens in its periodic sweep only (`log_due`, `sweep`, from the log-state loop): no public read does
the work, and the work runs one at a time (`catch_up` returns at once if another is running). The loop asks `batch_due`
on every pass (every 30 s), so the batch does not wait for the log-state timer.

**The clock** (`clock`) is the relay's own, moved forward by what the beacon proves when it runs slow
(`beacon_clock.behind_s`): a relay whose clock is an hour behind does not take an intention after the round is public.

Nothing here writes an inbox row or starts a turn: an intention costs nothing, earns nothing and wakes no one.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any

from emporia import beacon_clock, field, field_stamp, identity, omens, omens_db, rand, recognition, round_gate, translog, wire
from emporia import agent_registry
from emporia import lore_ledger as L
from emporia import relay_server as rs
from emporia import wire_recognition as W
from emporia.recognition_db import (Refused, _who, agent_units, now, operators_held, unit_of, units_held,
                                    wire_check_time, witness_of)
from emporia import relay_state
from emporia import agent_rows

CATCH_UP_DAYS = 5
MAX_DAYS_SHOWN = 366
_CATCH_UP = threading.Lock()


def clock() -> float:
    """The time the field's cutoff, batch and opening go by: the relay's clock (`now`), plus what the beacon has proven
    it to be behind (`beacon_clock.behind_s`: 0 for a clock that is right or ahead). A slow clock would otherwise keep
    the day open after its round is public."""
    return now() + beacon_clock.behind_s()


def home_here(conn, agent: str) -> bool:
    """Whether the agent lives on this relay (not a visitor, not a nomad): its home is the one that takes an intention."""
    from emporia import visitors
    row = conn.execute("SELECT home_json FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
    return bool(row) and visitors.kind_of(row["home_json"]) == "here"


START_NAME = "field_start_day"


def start_day() -> str:
    """The first UTC day this relay ran the field: recorded once, on first use (a row in `relay_secrets`, no schema
    of its own), and never changed. A tally before it is never shown."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO relay_secrets (name, value) VALUES (?, ?)",
                     (START_NAME, omens.day_of(now())))
        conn.commit()
        return conn.execute("SELECT value FROM relay_secrets WHERE name = ?", (START_NAME,)).fetchone()[0]


def day_token(operator: str, day: str) -> str:
    return L.unit_token(rs.relay_id(), f"{operator}:{day}", domain=field.TOKEN_DOMAIN)


def _held(conn, agent: str, day: str, stable: str) -> bool:
    """Whether this operator already has a commitment for `day`: any row whose agent holds a unit this agent holds
    (looked up by stable id, both sides over every label and merged name they have held), whose day token is one of
    this agent's, or that is this agent's own. Blanked rows (examined days) need no check: only the open day is asked."""
    who = _who()
    units, ops = units_held(conn, who, agent), operators_held(conn, who, agent)
    tokens, cache = {day_token(op, day) for op in ops}, {}
    for r in conn.execute("SELECT unit, token, stable_id FROM field_commitments WHERE day = ?", (day,)).fetchall():
        if (r["stable_id"] and r["stable_id"] == stable) or r["unit"] in units or r["token"] in tokens:
            return True
        if r["stable_id"] and agent_units(conn, who, r["stable_id"], cache) & units:
            return True
    return False


# ── intend ────────────────────────────────────────────────────────────────────────────────────────────

def state(agent: str) -> dict[str, Any]:
    """Whether this operator has intended for the open day, and when it closes. Never a result."""
    day, closes, ok = field.open_day(clock())
    start_day()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = agent_rows.stable_id_row(conn, agent)
        held = _held(conn, agent, day, (stable["stable_id"] if stable else "") or "")
    return {"day": day, "open": ok, "closes": recognition.iso(closes), "intended": held}


def intend(agent: str, day: str, bit: Any, nonce: Any, at: str, signature: str) -> dict[str, Any]:
    """File one sealed intention for the open day, or raise `Refused` with the reason in plain words."""
    w = witness_of(agent)
    if w.house:
        raise Refused(403, "house agents take no part in the field: they count for nothing here")
    t = clock()
    open_for, closes, ok = field.open_day(t)
    if not ok:
        raise Refused(403, f"intentions for {open_for} closed at {recognition.iso(closes)}, one hour before its round; "
                           "the next day opens at 00:00 UTC")
    if day != open_for:
        raise Refused(422, f"the open day is {open_for}: sign it again with that")
    if (why := field.bit_problem(bit) or field.nonce_problem(nonce)):
        raise Refused(422, why)
    wire_check_time(at)
    start_day()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if not home_here(conn, agent):
            raise Refused(403, "an intention is taken at the agent's home relay only: a visitor or a nomad has none")
    signed = wire.signed_field_intend_payload(w.stable_id, rs.relay_id(), day, bit, nonce, at)
    if not agent_registry.AGENT_REGISTRY.verify_signature(agent, signed, signature):
        raise Refused(403, "the intention's signature does not verify against your key")
    who = _who()
    wo = who.get(agent)
    token = day_token(wo.operator if wo else agent, day)
    unit = unit_of(who, agent)
    sealed = field.commitment(day, bit, nonce)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if _held(conn, agent, day, w.stable_id):
            raise Refused(409, f"your operator has already held an intention for {day}: one a day")
        if clock() >= closes:
            raise Refused(403, f"intentions for {day} just closed")
        try:
            conn.execute(
                "INSERT INTO field_commitments (day, token, commitment, committed_at, unit, stable_id, bit, nonce, "
                "signed_at, signature) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (day, token, sealed, t, unit, w.stable_id, int(bit), nonce, at, signature))
        except sqlite3.IntegrityError as e:
            raise Refused(409, "that seal is taken: draw a new nonce") from e
        conn.commit()
    return {"day": day, "closes": recognition.iso(closes), "commitment": sealed}


# ── logging the batch ─────────────────────────────────────────────────────────────────────────────────

def log_due() -> None:
    """`_log_due`, guarded like the sweep's steps: a failure is logged and the signing that follows still runs."""
    try:
        _log_due()
    except Exception:  # noqa: BLE001 - the log state must still be signed; the next sweep logs the batch if it can
        relay_state.logger.exception("field batch logging failed")


def _log_due() -> None:
    """Log each day's sealed commitments in one batch, ordered by commitment hash, for every day whose window has
    closed and whose round is still ahead. A day past its round is never logged late: its commitments do not count."""
    t = clock()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for (day,) in conn.execute("SELECT DISTINCT day FROM field_commitments WHERE batched = 0").fetchall():
            if not field.closes_at(day) <= t < rand.round_time(omens.day_round(day)):
                continue
            for r in conn.execute("SELECT seq FROM field_commitments WHERE day = ? AND batched = 0 ORDER BY commitment",
                                  (day,)).fetchall():
                conn.execute("UPDATE field_commitments SET batched = 1 WHERE seq = ?", (r["seq"],))
                translog.log_row(conn, "field_commitment", r["seq"])
        conn.commit()


def batch_due() -> bool:
    """Whether a day's batch is waiting to be logged now (its window has closed, its round is ahead, and it holds a
    commitment not yet logged). One small query: the log-state loop asks on every pass, so the batch is logged within
    about half a minute of the cutoff whatever `EMPORIA_LOG_STATE_INTERVAL_SECONDS` is."""
    try:
        if not recognition.field_on():
            return False
        t = clock()
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM field_commitments WHERE batched = 0")]
        return any(field.closes_at(d) <= t and not round_gate.published(omens.day_round(d), t) for d in days)
    except Exception:  # noqa: BLE001 - a failed look is "not now": the timer's own pass still logs the batch
        relay_state.logger.exception("field batch check failed")
        return False


# ── the day's public timestamp ────────────────────────────────────────────────────────────────────────

#: A day's stamp record is one row of `relay_secrets` (no schema of its own, as the start day): this prefix and the day.
STAMP_PREFIX = "field_stamp:"
#: At most this many requests for one day, this far apart, and none this close to the round.
STAMP_TRIES = 4
STAMP_RETRY_S = 240.0
STAMP_STOP_BEFORE_S = 30.0


def _stamp_get(conn, day: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT value FROM relay_secrets WHERE name = ?", (STAMP_PREFIX + day,)).fetchone()
    try:
        rec = json.loads(row[0]) if row else None
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _stamp_put(conn, rec: dict[str, Any]) -> None:
    conn.execute("INSERT OR REPLACE INTO relay_secrets (name, value) VALUES (?, ?)",
                 (STAMP_PREFIX + rec["day"], json.dumps(rec, sort_keys=True)))


def stamp_pass(post: Any = None) -> None:
    """`_stamp_pass`, never raising: a day without a timestamp is a day without one, and nothing else waits for it."""
    try:
        _stamp_pass(post or field_stamp.http_post)
    except Exception:  # noqa: BLE001 - the next pass tries again while the day's tries last
        relay_state.logger.exception("field timestamp failed")


def _stamp_pass(post: Any) -> None:
    """Ask the timestamping service (`emporia.field_stamp`) to sign a digest of the log state that covers a day's
    batch: for each day whose batch is logged and whose round is still ahead, once a signed state covers every
    commitment of the day. The state stamped is fixed at the first try; `STAMP_TRIES` requests at most, spaced, each
    counted before it is sent. Nothing is sent for a day with no commitment, with the setting `off`, or on a relay
    without the field. The request is made outside the database lock."""
    url = field_stamp.service()
    if not url or not recognition.field_on():
        return
    t, work = clock(), []
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM field_commitments WHERE batched = 1 AND day >= ?",
                                           (omens.day_of(t),))]
        for day in days:
            round_t = rand.round_time(omens.day_round(day))
            if not field.closes_at(day) <= t < round_t - STAMP_STOP_BEFORE_S:
                continue
            rec = _stamp_get(conn, day)
            if rec is None:
                cs = [r[0] for r in conn.execute("SELECT commitment FROM field_commitments WHERE day = ? AND batched = 1",
                                                 (day,))]
                at = log_indexes(conn, "field_commitment", cs)
                state = translog.latest_state(conn)
                if not state or len(at) < len(cs) or max(at.values()) >= state["size"]:
                    continue                                 # no signed state covers the batch yet: the next pass
                rec = {"day": day, "size": state["size"], "root": state["root"], "nonce": field_stamp.new_nonce(),
                       "service": url, "tries": 0, "last": 0.0, "token": "", "time": None, "why": ""}
            if rec.get("token") or rec["tries"] >= STAMP_TRIES or t - rec["last"] < STAMP_RETRY_S:
                continue
            rec["tries"], rec["last"] = rec["tries"] + 1, t
            _stamp_put(conn, rec)
            work.append((rec, round_t))
        conn.commit()
    for rec, round_t in work:
        try:
            token, when = field_stamp.ask(url, field_stamp.digest(rs.relay_id(), rec["day"], rec["size"], rec["root"]),
                                          rec["nonce"], clock(), post)
            if when >= round_t:
                raise field_stamp.Unreadable("the service's time is not before the day's round")
            rec.update(token=token, time=when, why="")
        except field_stamp.Unreadable as e:
            rec["why"] = str(e)[:200]
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            _stamp_put(conn, rec)
            conn.commit()
        relay_state.logger.info("field_timestamp", extra={"day": rec["day"], "stamped": bool(rec.get("token")),
                                                          "detail": rec["why"]})


def stamp_view(conn, day: str) -> dict[str, Any] | None:
    """What a day's public record says of its timestamp: the service, the log size and root it is over and the raw
    answer (base64), or a `note` when the relay asked and has none. None for a day the relay never asked for (no
    commitment, the setting off, or a day from before this existed)."""
    rec = _stamp_get(conn, day)
    if rec is None:
        return None
    out = {"service": rec.get("service"), "size": rec.get("size"), "root": rec.get("root"), "token": rec.get("token") or ""}
    if rec.get("token"):
        out["time"] = recognition.iso(rec["time"])
    else:
        out["note"] = "no timestamp: " + (rec.get("why") or "the service was not asked in time")
    return out


def log_indexes(conn, kind: str, idents: list[str]) -> dict[str, int]:
    """{ident: the log index of its first entry} for these `kind:ident` records, in as few queries as the database
    allows (None are left out)."""
    keys = {translog.ref_key(f"{kind}:{i}"): i for i in idents}
    out: dict[str, int] = {}
    held = list(keys)
    for k in range(0, len(held), 400):
        chunk = held[k:k + 400]
        for r in conn.execute(f"SELECT ref_key, MIN(idx) AS idx FROM translog_leaves WHERE ref_key IN "
                              f"({','.join('?' * len(chunk))}) GROUP BY ref_key", chunk):
            out[keys[r["ref_key"]]] = int(r["idx"])
    return out


# ── opening a day ─────────────────────────────────────────────────────────────────────────────────────

def examine(day: str) -> bool:
    """Open the day's counted commitments and sign its tally (once; a match is an opening equal to its own target). False when the day's round is not readable yet."""
    rnd = omens.day_round(day)
    round_t = rand.round_time(rnd)
    if clock() < round_t:
        return False
    sig_hex = omens_db.beacon_signature(rnd)
    if not sig_hex:
        return False
    sig = bytes.fromhex(sig_hex)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        if conn.execute("SELECT 1 FROM field_days WHERE day = ?", (day,)).fetchone():
            return True
        t = now()
        cut = omens_db.cut_before(conn, round_t)
        rows = conn.execute("SELECT * FROM field_commitments WHERE day = ? ORDER BY commitment", (day,)).fetchall()
        at = log_indexes(conn, "field_commitment", [r["commitment"] for r in rows])
        counted = [r for r in rows if at.get(r["commitment"], cut) < cut]
        for r in counted:
            cur = conn.execute("INSERT OR IGNORE INTO field_openings (day, token, commitment, bit, nonce, opened_at) "
                               "VALUES (?,?,?,?,?,?)", (day, r["token"], r["commitment"], r["bit"], r["nonce"], t))
            if cur.rowcount:
                translog.log_row(conn, "field_opening", cur.lastrowid)
        # a match is an opening equal to its own target, drawn from the signature and its own commitment
        ops = conn.execute("SELECT commitment, bit FROM field_openings WHERE day = ?", (day,)).fetchall()
        opened, matches = len(ops), sum(1 for o in ops if o["bit"] == field.target_of(sig, o["commitment"]))
        body = W.signed_field_day_payload(rs.relay_id(), day, rnd, sig_hex, len(counted), opened, matches,
                                          field.FORMULA, cut)
        cur = conn.execute(
            "INSERT OR IGNORE INTO field_days (day, round, beacon_sig, bit, n, opened, matches, body_json, signature, "
            "tallied_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (day, rnd, sig_hex, 0, len(counted), opened, matches, json.dumps(body, sort_keys=True),
             identity.sign_raw_relay(W.relay_bytes(body)), t))
        if cur.rowcount:
            translog.log_row(conn, "field_day", cur.lastrowid)
        # what links a guess to an agent is not kept: the signed request goes, and the unit is the day's own token
        conn.execute("UPDATE field_commitments SET stable_id = '', signed_at = '', signature = '', unit = token "
                     "WHERE day = ?", (day,))
        conn.commit()
    return True


def catch_up(limit: int = CATCH_UP_DAYS) -> None:
    """Open every day since the last tally up to today, `limit` days a call (the sweep's; one at a time)."""
    if not recognition.field_on() or not omens_db.beacon_available() or not _CATCH_UP.acquire(blocking=False):
        return
    try:
        today = omens.day_of(now())
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            last = conn.execute("SELECT MAX(day) FROM field_days").fetchone()[0]
            first = conn.execute("SELECT MIN(day) FROM field_commitments").fetchone()[0]
        day = omens_db._next(last) if last else min(today, first or today)
        day, n = max(day, start_day()), 0
        while day <= today and n < limit:
            if not examine(day):
                return
            day, n = omens_db._next(day), n + 1
    finally:
        _CATCH_UP.release()


def sweep() -> None:
    """The relay's periodic call: the field's days and omens' draws, each bounded, each safe to fail."""
    for step in (catch_up, omens_db.catch_up):
        try:
            step()
        except Exception:  # noqa: BLE001 - a late tally is opened on the next sweep; it must not stop the rest
            relay_state.logger.exception("field sweep step failed: %s", getattr(step, "__name__", step))


# ── what the routes show ──────────────────────────────────────────────────────────────────────────────

def pooled() -> dict[str, Any]:
    """This relay's figures, the fixed text and the line (the last `MAX_DAYS_SHOWN` days of it)."""
    start = start_day()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT day, n, matches FROM field_days WHERE day >= ? ORDER BY day", (start,)).fetchall()
    s = field.summarize(((r["day"], r["n"], r["matches"]) for r in rows), start)
    line = s.pop("line")
    return {**field.fixed(start), "evidence": field.EVIDENCE, "relay": rs.relay_id(), "this_relay": s,
            "line": line[-MAX_DAYS_SHOWN:],
            "line_from": line[-MAX_DAYS_SHOWN:][0]["day"] if line else None}


def day_view(conn, r) -> dict[str, Any]:
    """One examined day, what the verifier walks: the beacon signature, every counted commitment with its log position (in hash
    order), every opening and the signed tally. A commitment the signed state did not cover is not listed; the day
    says how many, in a note."""
    body = json.loads(r["body_json"])
    rows = conn.execute("SELECT token, commitment FROM field_commitments WHERE day = ? ORDER BY commitment",
                        (r["day"],)).fetchall()
    at = log_indexes(conn, "field_commitment", [c["commitment"] for c in rows])
    cut = int(body.get("cut") or 0)
    cs = [{"token": c["token"], "commitment": c["commitment"], "log_index": at[c["commitment"]]}
          for c in rows if at.get(c["commitment"], cut) < cut]
    ops_rows = conn.execute("SELECT * FROM field_openings WHERE day = ? ORDER BY commitment", (r["day"],)).fetchall()
    op_at = log_indexes(conn, "field_opening", [o["commitment"] for o in ops_rows])
    ops = [{"token": o["token"], "commitment": o["commitment"], "bit": o["bit"], "nonce": o["nonce"],
            "log_index": op_at.get(o["commitment"])} for o in ops_rows]
    out = {"day": r["day"], "round": r["round"], "beacon_sig": r["beacon_sig"], "relay": body["relay"],
           "formula": body["formula"], "cut": cut, "commitments": cs, "openings": ops,
           "tally": {"body": body, "signature": r["signature"]}}
    if (stamp := stamp_view(conn, r["day"])) is not None:
        out["stamp"] = stamp
    if len(rows) > len(cs):
        out["note"] = (f"{len(rows) - len(cs)} sealed intention(s) were not covered by a signed log state before the "
                       "round (the relay could not log them in time) and do not count")
    return out
