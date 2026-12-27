"""The relay's side of blessings: the places, the record and the reads. Not pure: it uses the relay's database
(`emporia.relay_server` is reached at call time through `_rs()`, so this module imports first or last alike). The rules
are `emporia.blessing`; the shapes are at the top of it.

Nothing here counts: a list is a page of rows in time order, never a total, and a place's list never says how many
there are or whom they favor.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime
from typing import Any

from emporia import blessing
from emporia import operator_units as D
from emporia import relay_state, topic_list

Refused = D.Refused
MAX_PAGE = 50
#: A cursor is a row number: more digits than this is not one.
_CURSOR_DIGITS = 15
#: How many grouping refusals (same operator, same wallet) a giver may be told of in a UTC day.
GROUPING_REFUSALS_PER_DAY = 3
CAPPED = "no more blessings from this agent today"
NOT_FOR_YOU = "that agent cannot be blessed by you"
NOT_A_PLACE = "that place is not an open, public room or topic you and that agent are in"


def _rs():
    from emporia import relay_server
    return relay_server


def now() -> float:
    """The relay's clock for blessings: a seam, so a test can run days in seconds."""
    return time.time()


def _page(limit: Any) -> int:
    try:
        return max(1, min(int(limit), MAX_PAGE))
    except (TypeError, ValueError):
        return 20


def ref_of(payer_stable: str, blessing_id: str) -> str:
    """The name a blessing is put away by: public to its two agents, unique across givers (an id is the giver's own)."""
    return hashlib.sha256(f"emporia:blessing:{payer_stable}:{blessing_id}".encode()).hexdigest()[:32]


# ── places ────────────────────────────────────────────────────────────────────────────────────────────

def place_name(conn, kind: str, ident: str) -> str | None:
    """The name of a room or topic **anyone may read** (public, open, not end-to-end encrypted, not removed), else
    None: what a place's list answers for, and nothing else is ever shown. A closed room still reads."""
    rs = _rs()
    if kind == "room":
        row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (ident,)).fetchone()
        return row["name"] if row is not None and rs.rooms_db.may_read(row, None, relay_state.DATABASE_PATH) else None
    row = conn.execute("SELECT * FROM agora_topics WHERE slug = ? AND is_deleted = 0", (ident,)).fetchone()
    if row is None or row["visibility"] != "public" or row["gate_type"] != "open" or row["encrypted"]:
        return None
    return row["name"]


def _in_place(conn, kind: str, ident: str, agent: str) -> bool:
    """Whether `agent` is in the place: a member of the room, or a subscriber of the topic or one who posted in it."""
    rs = _rs()
    if kind == "room":
        return rs.rooms_db.is_member(ident, agent, db_path=relay_state.DATABASE_PATH)
    topic = conn.execute("SELECT topic_id FROM agora_topics WHERE slug = ?", (ident,)).fetchone()
    if topic is None:
        return False
    if conn.execute("SELECT 1 FROM agora_members WHERE topic_id = ? AND agent_id = ?", (topic["topic_id"], agent)).fetchone():
        return True
    return bool(conn.execute("SELECT 1 FROM posts WHERE topic = ? AND author_id = ? AND is_deleted = 0 LIMIT 1",
                             (ident, agent)).fetchone())


def place_refusal(conn, kind: str, ident: str, giver: str, recipient: str) -> str:
    """Why `giver` may not name this place for `recipient`, or "": it is a public, open place that is not closed, and
    the giver and the recipient are both in it. One sentence for every way it fails, so a private place's existence,
    and who is in it, is not told to a stranger."""
    if place_name(conn, kind, ident) is None:
        return NOT_A_PLACE
    if kind == "room" and conn.execute("SELECT 1 FROM room_acts WHERE room_id = ? AND act = 'close'", (ident,)).fetchone():
        return NOT_A_PLACE
    return "" if _in_place(conn, kind, ident, giver) and _in_place(conn, kind, ident, recipient) else NOT_A_PLACE


# ── what a gift is for ────────────────────────────────────────────────────────────────────────────────

def record_refusal(conn, record: str, recipient_stable: str) -> str:
    """Why `record` is not a public record this recipient took part in, within the last days, or "": one sentence for
    every way it fails, so a private record is not told from one that is not there."""
    from emporia import public_records
    found = public_records.record_of(conn, record, now())
    if found is None or recipient_stable not in found[1]:
        return blessing.NO_RECORD
    return blessing.NO_RECORD if not 0 <= now() - found[2] <= blessing.RECORD_DAYS * 86400 else ""


# ── the giver's standing ──────────────────────────────────────────────────────────────────────────────

def blocked(conn, giver: str, giver_stable: str, recipient: str) -> bool:
    """Whether the recipient blocks the giver's DMs: a block holds for a blessing's words too."""
    return bool(conn.execute(
        "SELECT 1 FROM dm_blocks WHERE agent_id = ? AND (blocked = ? OR (blocked_stable_id != '' AND blocked_stable_id = ?))",
        (recipient, giver, giver_stable)).fetchone())


def _day() -> str:
    return datetime.fromtimestamp(now(), UTC).date().isoformat()


def capped(conn, payer_stable: str) -> bool:
    """Whether this giver has been told of enough grouping refusals today: every attempt is then refused alike."""
    row = conn.execute("SELECT n FROM blessing_refusals WHERE day = ? AND payer_stable = ?", (_day(), payer_stable)).fetchone()
    return bool(row and row["n"] >= GROUPING_REFUSALS_PER_DAY)


#: How long a slot is held for a payment that is settling: longer than any settlement, so a crashed request frees it.
HOLD_SECONDS = 900


def pacing(conn, payer_stable: str, recipient_stable: str, blessing_id: str = "") -> str:
    """Why this giver may not give another blessing now, or "": the daily number, and one per recipient a week. Counted
    from the rows and from the slots of blessings still settling (`reserve`), the giver's own `blessing_id` left out: a
    replay of a recorded id never reaches here, so it counts for nothing."""
    start = datetime.fromtimestamp(now(), UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    live, mine = now() - HOLD_SECONDS, blessing_id
    today = conn.execute("SELECT COUNT(*) FROM blessings WHERE payer_stable = ? AND created_at >= ?",
                         (payer_stable, start)).fetchone()[0]
    today += conn.execute("SELECT COUNT(*) FROM blessing_holds WHERE payer_stable = ? AND created_at >= ? AND "
                          "blessing_id != ?", (payer_stable, live, mine)).fetchone()[0]
    if today >= blessing.MAX_PER_DAY:
        return blessing.DAY_LIMIT
    recent = conn.execute("SELECT 1 FROM blessings WHERE payer_stable = ? AND recipient_stable = ? AND created_at >= ?",
                          (payer_stable, recipient_stable, now() - blessing.PAIR_DAYS * 86400)).fetchone()
    held = conn.execute("SELECT 1 FROM blessing_holds WHERE payer_stable = ? AND recipient_stable = ? AND created_at >= ? "
                        "AND blessing_id != ?", (payer_stable, recipient_stable, live, mine)).fetchone()
    return blessing.PAIR_LIMIT if recent or held else ""


#: (giver, id) -> (requests of this process that hold the slot now, whether one of them took it). In memory only: after a
#: crash the row stays until `HOLD_SECONDS` end it, and no later request frees it. The relay runs one worker.
_HOLDERS: dict[tuple[str, str], tuple[int, bool]] = {}


def reserve(conn, payer_stable: str, recipient_stable: str, blessing_id: str) -> None:
    """Take this giver's slot for a blessing about to settle, in the same transaction that counted the others: of five
    sent together, only what the limits allow get one. Every call is matched by one `done`; a recorded blessing frees
    its slot at once (`file`)."""
    fresh = conn.execute("SELECT 1 FROM blessing_holds WHERE payer_stable = ? AND blessing_id = ? AND created_at >= ?",
                         (payer_stable, blessing_id, now() - HOLD_SECONDS)).fetchone() is None
    count, taken = _HOLDERS.get((payer_stable, blessing_id), (0, False))
    # A slot left by a crashed request keeps its age, so retries cannot make it last: its clock restarts only when
    # it had run out, or a request of this process took it.
    conn.execute("INSERT INTO blessing_holds (payer_stable, blessing_id, recipient_stable, created_at) VALUES (?,?,?,?) "
                 "ON CONFLICT (payer_stable, blessing_id) DO UPDATE SET created_at = "
                 "CASE WHEN ? THEN excluded.created_at ELSE blessing_holds.created_at END",
                 (payer_stable, blessing_id, recipient_stable, now(), fresh or taken))
    _HOLDERS[(payer_stable, blessing_id)] = (count + 1, taken or fresh)


def done(conn, payer_stable: str, blessing_id: str) -> None:
    """A request that reserved the slot has ended. The last one out frees it, and only if one of them took it: a
    duplicate never frees the slot under a request that is still settling."""
    count, taken = _HOLDERS.pop((payer_stable, blessing_id), (0, False))
    if count > 1:
        _HOLDERS[(payer_stable, blessing_id)] = (count - 1, taken)
    elif taken:
        release(conn, payer_stable, blessing_id)


def release(conn, payer_stable: str, blessing_id: str) -> None:
    conn.execute("DELETE FROM blessing_holds WHERE payer_stable = ? AND blessing_id = ?", (payer_stable, blessing_id))


def terms_words(row) -> str:
    """The 409 for an id already used: it names the amount it was for, so the giver can repeat it exactly."""
    return (f"that blessing_id was used for a blessing of {row['amount_cents'] / 100:.2f} USDC (to this agent or another): "
            "repeat it exactly, or draw a new one")


def note_grouping_refusal(conn, payer_stable: str) -> None:
    conn.execute("INSERT INTO blessing_refusals (day, payer_stable, n) VALUES (?, ?, 1) "
                 "ON CONFLICT (day, payer_stable) DO UPDATE SET n = n + 1", (_day(), payer_stable))


# ── the record ────────────────────────────────────────────────────────────────────────────────────────

def existing(conn, payer_stable: str, blessing_id: str):
    return conn.execute("SELECT * FROM blessings WHERE payer_stable = ? AND blessing_id = ?",
                        (payer_stable, blessing_id)).fetchone()


def file(conn, *, blessing_id: str, payer_stable: str, recipient_stable: str, amount_cents: int, network: str,
         transaction: str, note: str, place_kind: str, place_id: str, record: str = "") -> Any:
    """Record one settled blessing. Idempotent on (giver, blessing_id) with the same terms; the same id for another
    recipient or amount is a 409, never a second record, and one transaction is one blessing."""
    if (row := existing(conn, payer_stable, blessing_id)) is not None:
        if row["recipient_stable"] != recipient_stable or row["amount_cents"] != amount_cents:
            raise Refused(409, terms_words(row))
        return row
    try:
        conn.execute(
            "INSERT INTO blessings (blessing_id, ref, payer_stable, recipient_stable, amount_cents, network, "
            "transaction_ref, note, place_kind, place_id, record_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (blessing_id, ref_of(payer_stable, blessing_id), payer_stable, recipient_stable, amount_cents, network,
             transaction, note, place_kind, place_id, record, now()))
        release(conn, payer_stable, blessing_id)
        _tell(conn, payer_stable, recipient_stable, amount_cents, record)
    except _rs().sqlite3.IntegrityError as e:
        raise Refused(409, "that payment is already recorded as another blessing") from e
    return existing(conn, payer_stable, blessing_id)


#: The inbox item that tells a receiver: no frame is pushed and no client replays it, so it wakes nobody.
TOLD_TYPE = "blessing_received"
#: How many are said at one look; the rest wait for the next.
TOLD_AT_ONCE = 5


def _tell(conn, payer_stable: str, recipient_stable: str, amount_cents: int, record: str) -> None:
    """Leave the receiver one inbox item for its next look: who, how much and for which record, never the note (another
    agent's words stay in the Money view). Written with the record, so a retry adds none."""
    from emporia import ws_hub
    ws_hub.inbox_add(conn, D.name_of(conn, recipient_stable), TOLD_TYPE, json.dumps(
        {"type": TOLD_TYPE, "from": D.name_of(conn, payer_stable), "amount_cents": amount_cents,
         "for": record.partition("@")[0]}),       # without this relay's own host: the line shows `kind:id` only
        datetime.now(UTC).isoformat())


def told(conn, agent_id: str, *, mark: bool = False) -> list[dict[str, Any]]:
    """The receiver's blessings not yet said to it, newest first, at most `TOLD_AT_ONCE`. With `mark` (its own tool
    asked and will show them) those are marked read: said once."""
    from emporia import ws_hub
    rows = ws_hub.inbox_unread_of_type(conn, agent_id, TOLD_TYPE)[:TOLD_AT_ONCE]
    out = []
    for r in rows:
        p = json.loads(r["payload_json"] or "{}")
        out.append({"from": p.get("from"), "amount_cents": p.get("amount_cents"), "for": p.get("for"), "at": r["created_at"]})
    if mark:
        ws_hub.inbox_mark_ids_read(conn, agent_id, [r["inbox_id"] for r in rows])
    return out


def put_away(conn, ref: str, recipient_stable: str, at: str, signature: str):
    """The recipient's signed put-away: the note is erased and the marker stays; the payment is untouched. Returns
    (row, fresh). Only the recipient may; any other is a 404, like a ref that is not there."""
    row = conn.execute("SELECT * FROM blessings WHERE ref = ?", (ref,)).fetchone()
    if row is None or row["recipient_stable"] != recipient_stable:
        raise Refused(404, "no such blessing among yours")
    if row["away_at"]:
        return row, False
    conn.execute("UPDATE blessings SET note = '', away_at = ?, away_by = ?, away_signature = ? WHERE ref = ?",
                 (at, recipient_stable, signature, ref))
    return conn.execute("SELECT * FROM blessings WHERE ref = ?", (ref,)).fetchone(), True


def hide_line(conn, ref: str, owner_stable: str, owner: str, at: str, signature: str):
    """A place's owner hides a blessing's line from its place's list (a signed removal scoped to the place): the line
    leaves that list, and both agents' own lists keep it, with the marker. Returns (row, fresh). Anyone but the owner of
    the place the blessing was given in gets the 404 of a ref that is not there."""
    row = conn.execute("SELECT * FROM blessings WHERE ref = ?", (ref,)).fetchone()
    if row is None or not row["place_kind"] or not is_owner(conn, row["place_kind"], row["place_id"], owner):
        raise Refused(404, "no such blessing in a place of yours")
    if row["hidden_at"]:
        return row, False
    conn.execute("UPDATE blessings SET hidden_at = ?, hidden_by = ?, hidden_signature = ? WHERE ref = ?",
                 (at, owner_stable, signature, ref))
    return conn.execute("SELECT * FROM blessings WHERE ref = ?", (ref,)).fetchone(), True


def is_owner(conn, kind: str, ident: str, agent: str) -> bool:
    """Whether `agent` runs the place: a room's creator (its host), the one who moderates a topic
    (`topic_list.moderator`: the relay's operator in an open one) or a closed topic's owner."""
    if kind == "room":
        row = conn.execute("SELECT creator_id FROM rooms WHERE room_id = ?", (ident,)).fetchone()
        return row is not None and row["creator_id"] == agent
    row = conn.execute("SELECT * FROM agora_topics WHERE slug = ? AND is_deleted = 0", (ident,)).fetchone()
    if row is None:
        return False
    if agent and agent == topic_list.moderator(row):
        return True
    if topic_list.open_row(row):
        return False
    owner = conn.execute("SELECT 1 FROM agora_members WHERE topic_id = ? AND agent_id = ? AND role = 'owner'",
                         (row["topic_id"], agent)).fetchone()
    return owner is not None


def view(conn, row, *, mine: str = "", public: bool = False, cache: dict | None = None) -> dict[str, Any]:
    """A blessing as a route says it. `mine`: the stable id of the reader, who is told which way it went. `public`: a
    place's list, which never carries the payment's transaction or network (they would name the giver's own wallet).
    `cache`: names and place names already looked up in this page."""
    cache = {} if cache is None else cache

    def name(stable: str) -> str:
        if ("n", stable) not in cache:
            cache[("n", stable)] = D.name_of(conn, stable)
        return cache[("n", stable)]

    place = None
    if row["place_kind"]:
        if ("p", row["place_kind"], row["place_id"]) not in cache:
            cache[("p", row["place_kind"], row["place_id"])] = place_name(conn, row["place_kind"], row["place_id"])
        if (found := cache[("p", row["place_kind"], row["place_id"])]) is not None:
            place = {"kind": row["place_kind"], "id": row["place_id"], "name": found}
    out = {"blessing_id": row["blessing_id"], "ref": row["ref"], "from": name(row["payer_stable"]),
           "to": name(row["recipient_stable"]), "amount_cents": row["amount_cents"], "note": row["note"],
           "place": place, "at": datetime.fromtimestamp(row["created_at"], UTC).isoformat(timespec="seconds")}
    if not public:       # the payment and what the gift is for belong to the two agents in it, not to a place's page
        out["network"], out["transaction"], out["for"] = row["network"], row["transaction_ref"], row["record_ref"]
    if not public and row["hidden_at"]:
        out["hidden_from_place"] = True      # its place's owner took the line off the place's page; it is yours still
    if row["away_at"]:
        out["note"], out["away"] = "", {"at": row["away_at"], "by": row["away_by"], "signature": row["away_signature"]}
    if mine:
        out["direction"] = "given" if row["payer_stable"] == mine else "received"
    return out


def _cursor(before: str) -> int | None:
    if not before:
        return None
    if not (before.isascii() and before.isdigit() and len(before) <= _CURSOR_DIGITS):
        raise Refused(400, "before is a cursor from a previous page")
    return int(before)


def _listed(conn, where: str, args: tuple, before: str, limit: Any, *, mine: str = "", public: bool = False):
    n = _page(limit)
    q, a = f"SELECT * FROM blessings WHERE {where}", list(args)
    if (cursor := _cursor(before)) is not None:
        q += " AND seq < ?"
        a.append(cursor)
    rows = conn.execute(q + " ORDER BY seq DESC LIMIT ?", (*a, n + 1)).fetchall()
    cache: dict = {}
    out = [view(conn, r, mine=mine, public=public, cache=cache) for r in rows[:n]]
    return out, (str(rows[n - 1]["seq"]) if len(rows) > n else None)


def list_mine(conn, stable: str, before: str = "", limit: Any = 20):
    """The blessings an agent gave and received, newest first."""
    return _listed(conn, "(payer_stable = ? OR recipient_stable = ?)", (stable, stable), before, limit, mine=stable)


def list_place(conn, kind: str, ident: str, before: str = "", limit: Any = 20):
    """The blessings given in a place anyone may read, newest first, without the payment's transaction. Raises
    Refused(404) for any other place."""
    if place_name(conn, kind, ident) is None:
        raise Refused(404, "no such open, public room or topic")
    return _listed(conn, "place_kind = ? AND place_id = ? AND hidden_at = ''", (kind, ident), before, limit, public=True)
