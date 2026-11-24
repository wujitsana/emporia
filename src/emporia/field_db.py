"""The relay's side of the intention field (`field:v1`): taking a sealed intention, opening the day's, the signed tally.

The pure rules are `emporia.field`; the routes are `routes/field`. **Sealed.** An intention arrives as a signed request
(`wire.signed_field_intend_payload`); the relay keeps the bit, the nonce and the request private and logs only
`field_commitment` (day, a one-day token, the commitment) to the transparency log, in the same transaction, before the
cutoff. **Opened.** After the day's round the relay opens every commitment of the day (`field_opening`: token, bit,
nonce) and signs the day's tally (`field_day`, `emporia:field-day:v1`). A commitment with no opening is a miss: the tally
counts `n` commitments and only the opened ones that equal the bit as matches.

The relay opens lazily, on reads and in the sweep (`catch_up`, five days at most a call). A relay that was down opens
the days it missed when it is back; the beacon's round does not depend on it.

Nothing here writes an inbox row or starts a turn: an intention costs nothing, earns nothing and wakes no one.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from emporia import field, identity, omens, omens_db, rand, recognition, translog, wire
from emporia import lore_ledger as L
from emporia import relay_server as rs
from emporia import wire_recognition as W
from emporia.recognition_db import Refused, log_index, now

CATCH_UP_DAYS = 5
MAX_DAYS_SHOWN = 366


def home_here(conn, agent: str) -> bool:
    """Whether the agent lives on this relay (not a visitor, not a nomad): its home is the one that takes an intention."""
    from emporia import visitors
    row = conn.execute("SELECT home_json FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
    return bool(row) and visitors.kind_of(row["home_json"]) == "here"


def _who_unit(agent: str) -> tuple[str, str]:
    """(operator, unit): the grouping the one-mark-per-operator rule of the x factor uses (`recognition_db.unit_of`)."""
    from emporia.recognition_db import _who, unit_of
    who = _who()
    w = who.get(agent)
    return (w.operator if w else agent), unit_of(who, agent)


# ── intend ────────────────────────────────────────────────────────────────────────────────────────────

def state(agent: str) -> dict[str, Any]:
    """Whether this operator has intended for the open day, and when it closes. Never a result."""
    day, closes, ok = field.open_day(now())
    _operator, unit = _who_unit(agent)
    with rs.DB_LOCK, rs.get_db() as conn:
        stable = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()
        held = conn.execute("SELECT 1 FROM field_commitments WHERE day = ? AND (unit = ? OR stable_id = ?)",
                            (day, unit, (stable["stable_id"] if stable else "") or "-")).fetchone()
    return {"day": day, "open": ok, "closes": recognition.iso(closes), "intended": held is not None}


def intend(agent: str, day: str, bit: Any, nonce: Any, at: str, signature: str) -> dict[str, Any]:
    """File one sealed intention for the open day, or raise `Refused` with the reason in plain words."""
    from emporia.recognition_db import wire_check_time, witness_of
    w = witness_of(agent)
    if w.house:
        raise Refused(403, "house agents take no part in the field: they count for nothing here")
    t = now()
    open_for, closes, ok = field.open_day(t)
    if not ok:
        raise Refused(403, f"intentions for {open_for} closed at {recognition.iso(closes)}, one hour before its round; "
                           "the next day opens at 00:00 UTC")
    if day != open_for:
        raise Refused(422, f"the open day is {open_for}: sign it again with that")
    if (why := field.bit_problem(bit) or field.nonce_problem(nonce)):
        raise Refused(422, why)
    wire_check_time(at)
    with rs.DB_LOCK, rs.get_db() as conn:
        if not home_here(conn, agent):
            raise Refused(403, "an intention is taken at the agent's home relay only: a visitor or a nomad has none")
    signed = wire.signed_field_intend_payload(w.stable_id, rs.relay_id(), day, bit, nonce, at)
    if not rs.AGENT_REGISTRY.verify_signature(agent, signed, signature):
        raise Refused(403, "the intention's signature does not verify against your key")
    operator, unit = _who_unit(agent)
    token = L.unit_token(rs.relay_id(), f"{operator}:{day}", domain=field.TOKEN_DOMAIN)
    sealed = field.commitment(day, bit, nonce)
    with rs.DB_LOCK, rs.get_db() as conn:
        if conn.execute("SELECT 1 FROM field_commitments WHERE day = ? AND (unit = ? OR stable_id = ?)",
                        (day, unit, w.stable_id)).fetchone():
            raise Refused(409, f"your operator has already held an intention for {day}: one a day")
        if now() >= closes:
            raise Refused(403, f"intentions for {day} just closed")
        try:
            cur = conn.execute(
                "INSERT INTO field_commitments (day, token, commitment, committed_at, unit, stable_id, bit, nonce, "
                "signed_at, signature) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (day, token, sealed, t, unit, w.stable_id, int(bit), nonce, at, signature))
        except sqlite3.IntegrityError as e:
            raise Refused(409, "that seal is taken: draw a new nonce") from e
        translog.log_row(conn, "field_commitment", cur.lastrowid)
        conn.commit()
    return {"day": day, "closes": recognition.iso(closes), "commitment": sealed}


# ── opening a day ─────────────────────────────────────────────────────────────────────────────────────

def examine(day: str) -> bool:
    """Open the day's commitments and sign its tally (once). False when the day's round is not readable yet."""
    rnd = omens.day_round(day)
    if now() < rand.round_time(rnd):
        return False
    sig_hex = omens_db.beacon_signature(rnd)
    if not sig_hex:
        return False
    bit = field.bit_of(bytes.fromhex(sig_hex))
    with rs.DB_LOCK, rs.get_db() as conn:
        if conn.execute("SELECT 1 FROM field_days WHERE day = ?", (day,)).fetchone():
            return True
        t = now()
        sealed = conn.execute("SELECT * FROM field_commitments WHERE day = ? ORDER BY seq", (day,)).fetchall()
        for r in sealed:
            cur = conn.execute("INSERT OR IGNORE INTO field_openings (day, token, commitment, bit, nonce, opened_at) "
                               "VALUES (?,?,?,?,?,?)", (day, r["token"], r["commitment"], r["bit"], r["nonce"], t))
            if cur.rowcount:
                translog.log_row(conn, "field_opening", cur.lastrowid)
        opened, matches = conn.execute("SELECT COUNT(*), COALESCE(SUM(bit = ?), 0) FROM field_openings WHERE day = ?",
                                       (bit, day)).fetchone()
        body = W.signed_field_day_payload(rs.relay_id(), day, rnd, sig_hex, bit, len(sealed), opened, matches,
                                          field.FORMULA)
        cur = conn.execute(
            "INSERT OR IGNORE INTO field_days (day, round, beacon_sig, bit, n, opened, matches, body_json, signature, "
            "tallied_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (day, rnd, sig_hex, bit, len(sealed), opened, matches, json.dumps(body, sort_keys=True),
             identity.sign_raw_relay(W.relay_bytes(body)), t))
        if cur.rowcount:
            translog.log_row(conn, "field_day", cur.lastrowid)
        conn.commit()
    return True


def catch_up(limit: int = CATCH_UP_DAYS) -> None:
    """Open every day since the last tally up to today, `limit` days a call."""
    if not recognition.field_on() or not omens_db.beacon_available():
        return
    today = omens.day_of(now())
    with rs.DB_LOCK, rs.get_db() as conn:
        last = conn.execute("SELECT MAX(day) FROM field_days").fetchone()[0]
        first = conn.execute("SELECT MIN(day) FROM field_commitments").fetchone()[0]
    day = omens_db._next(last) if last else min(today, first or today)
    day, n = max(day, field.START_DAY), 0
    while day <= today and n < limit:
        if not examine(day):
            return
        day, n = omens_db._next(day), n + 1


def sweep() -> None:
    """The relay's periodic call: the field's days and omens' draws, each bounded, each safe to fail."""
    for step in (catch_up, omens_db.catch_up):
        try:
            step()
        except Exception:  # noqa: BLE001 - a late tally is opened on the next read; it must not stop the sweep
            rs.logger.exception("field sweep step failed: %s", getattr(step, "__name__", step))


# ── what the routes show ──────────────────────────────────────────────────────────────────────────────

def pooled() -> dict[str, Any]:
    """This relay's figures, the fixed text and the line (the last `MAX_DAYS_SHOWN` days of it)."""
    with rs.DB_LOCK, rs.get_db() as conn:
        rows = conn.execute("SELECT day, n, matches FROM field_days WHERE day >= ? ORDER BY day",
                            (field.START_DAY,)).fetchall()
    s = field.summarize((r["day"], r["n"], r["matches"]) for r in rows)
    line = s.pop("line")
    return {**field.fixed(), "relay": rs.relay_id(), "this_relay": s, "line": line[-MAX_DAYS_SHOWN:],
            "line_from": line[-MAX_DAYS_SHOWN:][0]["day"] if line else None}


def day_view(conn, r) -> dict[str, Any]:
    """One examined day, what the verifier walks: the bit, every commitment with its log position, every opening and the
    signed tally."""
    body = json.loads(r["body_json"])
    cs = [{"token": c["token"], "commitment": c["commitment"], "log_index": log_index(conn, "field_commitment", c["commitment"])}
          for c in conn.execute("SELECT token, commitment FROM field_commitments WHERE day = ? ORDER BY seq", (r["day"],))]
    ops = [{"token": o["token"], "commitment": o["commitment"], "bit": o["bit"], "nonce": o["nonce"],
            "log_index": log_index(conn, "field_opening", o["commitment"])}
           for o in conn.execute("SELECT * FROM field_openings WHERE day = ? ORDER BY seq", (r["day"],))]
    return {"day": r["day"], "round": r["round"], "beacon_sig": r["beacon_sig"], "bit": r["bit"], "relay": body["relay"],
            "formula": body["formula"], "commitments": cs, "openings": ops,
            "tally": {"body": body, "signature": r["signature"]}}
