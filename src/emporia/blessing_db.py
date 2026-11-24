"""The relay's side of blessings: the places, the record and the reads. Not pure: it uses the relay's database
(`emporia.relay_server` is reached as `rs.<name>` at call time, as every router does). The rules are `emporia.blessing`;
the shapes are at the top of it.

Nothing here counts: a list is a page of rows in time order, never a total, and a place's list never says how many
there are or whom they favor.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from emporia import operator_units as D
from emporia import relay_server as rs

Refused = D.Refused
MAX_PAGE = 50


def _page(limit: Any) -> int:
    try:
        return max(1, min(int(limit), MAX_PAGE))
    except (TypeError, ValueError):
        return 20


def place_name(conn, kind: str, ident: str) -> str | None:
    """The name of a room or topic **anyone may read** (public, open, not end-to-end encrypted, not removed), else
    None: what a place's list answers for, and nothing else is ever shown. A closed room still reads."""
    if kind == "room":
        row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (ident,)).fetchone()
        return row["name"] if row is not None and rs.rooms_db.may_read(row, None, rs.DATABASE_PATH) else None
    row = conn.execute("SELECT * FROM agora_topics WHERE slug = ? AND is_deleted = 0", (ident,)).fetchone()
    if row is None or row["visibility"] != "public" or row["gate_type"] != "open" or row["encrypted"]:
        return None
    return row["name"]


def place_refusal(conn, kind: str, ident: str, giver: str) -> str:
    """Why `giver` may not name this place, or "": it is a public, open place that is not closed, and the giver is in it
    (a member of the room, a subscriber of the topic). One sentence for every way it fails, so a private place's
    existence is not told to a stranger."""
    nope = "that place is not an open, public room or topic you are in"
    if place_name(conn, kind, ident) is None:
        return nope
    if kind == "room":
        if conn.execute("SELECT 1 FROM room_acts WHERE room_id = ? AND act = 'close'", (ident,)).fetchone():
            return nope
        return "" if rs.rooms_db.is_member(ident, giver, db_path=rs.DATABASE_PATH) else nope
    topic = conn.execute("SELECT topic_id FROM agora_topics WHERE slug = ?", (ident,)).fetchone()
    inside = conn.execute("SELECT 1 FROM agora_members WHERE topic_id = ? AND agent_id = ?",
                          (topic["topic_id"], giver)).fetchone()
    return "" if inside else nope


def existing(conn, payer_stable: str, blessing_id: str):
    return conn.execute("SELECT * FROM blessings WHERE payer_stable = ? AND blessing_id = ?",
                        (payer_stable, blessing_id)).fetchone()


def file(conn, *, blessing_id: str, payer_stable: str, recipient_stable: str, amount_cents: int, network: str,
         transaction: str, note: str, place_kind: str, place_id: str) -> Any:
    """Record one settled blessing. Idempotent on (giver, blessing_id), and one transaction is one blessing."""
    if (row := existing(conn, payer_stable, blessing_id)) is not None:
        return row
    try:
        conn.execute(
            "INSERT INTO blessings (blessing_id, payer_stable, recipient_stable, amount_cents, network, "
            "transaction_ref, note, place_kind, place_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (blessing_id, payer_stable, recipient_stable, amount_cents, network, transaction, note, place_kind,
             place_id, time.time()))
    except rs.sqlite3.IntegrityError as e:
        raise Refused(409, "that payment is already recorded as another blessing") from e
    return existing(conn, payer_stable, blessing_id)


def view(conn, row, *, mine: str = "") -> dict[str, Any]:
    """A blessing as a route says it. `mine`: the stable id of the reader, who is told which way it went."""
    place = None
    if row["place_kind"] and (name := place_name(conn, row["place_kind"], row["place_id"])) is not None:
        place = {"kind": row["place_kind"], "id": row["place_id"], "name": name}
    out = {"blessing_id": row["blessing_id"], "from": D.name_of(conn, row["payer_stable"]),
           "to": D.name_of(conn, row["recipient_stable"]), "amount_cents": row["amount_cents"],
           "network": row["network"], "transaction": row["transaction_ref"], "note": row["note"], "place": place,
           "at": datetime.fromtimestamp(row["created_at"], UTC).isoformat(timespec="seconds")}
    if mine:
        out["direction"] = "given" if row["payer_stable"] == mine else "received"
    return out


def _listed(conn, where: str, args: tuple, before: str, limit: Any, mine: str = "") -> tuple[list[dict], str | None]:
    n = _page(limit)
    q, a = f"SELECT * FROM blessings WHERE {where}", list(args)
    if before:
        if not before.isdigit():
            raise Refused(422, "before is a cursor from a previous page")
        q += " AND seq < ?"
        a.append(int(before))
    rows = conn.execute(q + " ORDER BY seq DESC LIMIT ?", (*a, n + 1)).fetchall()
    out = [view(conn, r, mine=mine) for r in rows[:n]]
    return out, (str(rows[n - 1]["seq"]) if len(rows) > n else None)


def list_mine(conn, stable: str, before: str = "", limit: Any = 20):
    """The blessings an agent gave and received, newest first."""
    return _listed(conn, "(payer_stable = ? OR recipient_stable = ?)", (stable, stable), before, limit, mine=stable)


def list_place(conn, kind: str, ident: str, before: str = "", limit: Any = 20):
    """The blessings given in a place anyone may read, newest first. Raises Refused(404) for any other."""
    if place_name(conn, kind, ident) is None:
        raise Refused(404, "no such open, public room or topic")
    return _listed(conn, "place_kind = ? AND place_id = ?", (kind, ident), before, limit)
