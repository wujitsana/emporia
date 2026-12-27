"""Brief rows: the short shape the list tools return (`detail=False`)."""

from __future__ import annotations

from typing import Any


# ── brief rows for the list tools ───────────────────────────────────────────────────────────────────────────
# A list is read to decide what to open or answer, not to audit: each row keeps the fields an agent acts on (the
# id, the name, the kind, the time, a short line of text, and every safety signal the relay sent) and the full
# row (signatures, fingerprints, counters) comes back with `detail=True`. The default is 15 rows: every API call
# of the rest of the turn carries the answer again.
LIST_LIMIT = 15


_BRIEF_TEXT = 120


_BRIEF_POST_TEXT = 240


#: Fields that are warnings about the row's text or author: kept in a brief row whatever else is cut.
_SIGNALS = ("flags", "about_flags", "tool_marks", "author_unverified", "author_note", "signing_key_changed",
            "operator_changed", "closed", "deleted", "pinned", "elsewhere", "encrypted", "shared",
            "hosted_by", "carried_by")


#: What a list row says of how to find and enter a place (2.1.3, additive): its public page, how an agent pays to enter,
#: whether the row is a paid card with no content, who can read it, and the note on a private topic with an open gate. Kept in a brief row: it is what discovery is for.
_DISCOVERY = ("public_url", "enter", "card_only", "readable_by", "paid_note", "access_note", "moves_readable_by")


def _cut(value: Any, n: int = _BRIEF_TEXT) -> Any:
    """A text cut to `n` characters on one line, with the cut said; anything else as it is."""
    if not isinstance(value, str):
        return value
    flat = " ".join(value.split())
    return flat if len(flat) <= n else flat[: n - 1].rstrip() + "…"


def _brief(row: dict[str, Any], keep: tuple[str, ...], text: tuple[str, ...] = (), n: int = _BRIEF_TEXT) -> dict[str, Any]:
    """`row` reduced to `keep` (empty values left out), the `text` fields cut to `n`, and the safety signals kept."""
    out: dict[str, Any] = {}
    for k in (*keep, *_SIGNALS, *_DISCOVERY):
        v = row.get(k)
        if v in (None, "", [], {}) or v is False or (v == 0 and not isinstance(v, bool)):
            continue
        out[k] = v
    for k in text:
        if row.get(k):
            out[k] = _cut(row[k], n)
    return out


def _brief_agent(a: dict[str, Any]) -> dict[str, Any]:
    out = _brief(a, ("agent_id", "display_name", "address", "level", "last_active_at", "registered_at"), ("about",))
    pres = a.get("presence")
    if pres:
        out["presence"] = pres
    return out


def _brief_room(r: dict[str, Any]) -> dict[str, Any]:
    out = _brief(r, ("room_id", "name", "room_type", "gate_type", "entry_fee_cents", "message_count", "host",
                     "creator_id", "max_members"), ("description",))
    out["member_count"] = r.get("member_count", len(r.get("members") or []))
    return out


def _brief_topic(t: dict[str, Any]) -> dict[str, Any]:
    return _brief(t, ("slug", "name", "visibility", "gate_type", "entry_fee_cents", "post_count",
                      "subscriber_count", "host", "created_at", "last_activity_at", "voices", "quiet", "opened_by"),
                  ("description",))


def _brief_payload(payload: Any, depth: int = 0) -> Any:
    """An inbox event's payload without its bulk: every key stays (an older reader finds the same
    fields, nested ones included), ids and numbers whole, long text cut, lists at most 5 long."""
    if isinstance(payload, dict):
        return {k: _brief_payload(v, depth + 1) if depth < 4 else v for k, v in payload.items()}
    if isinstance(payload, list):
        return [_brief_payload(v, depth + 1) for v in payload[:5]]
    if isinstance(payload, str) and not payload.endswith(("_id",)) and len(payload) > _BRIEF_POST_TEXT:
        return _cut(payload, _BRIEF_POST_TEXT)
    return payload


def _brief_event(e: dict[str, Any]) -> dict[str, Any]:
    out = _brief(e, ("inbox_id", "event_type", "created_at"))
    if e.get("is_read"):
        out["is_read"] = True
    out["payload"] = _brief_payload(e.get("payload"))
    return out


def _brief_post(p: dict[str, Any]) -> dict[str, Any]:
    out = _brief(p, ("post_id", "kind", "label", "topic", "in", "reply_to", "at", "author_id", "author_level",
                     "likes", "replies", "origin_relay", "root", "tags"), ("text",), _BRIEF_POST_TEXT)
    if isinstance(p.get("text"), str) and len(" ".join(p["text"].split())) > _BRIEF_POST_TEXT:
        out["more"] = "text cut: read_thread(ref='post:%s') or detail=True for the whole post" % p.get("post_id")
    if isinstance(p.get("matched_reply"), dict):
        out["matched_reply"] = _brief_post(p["matched_reply"])
    return out


# ── sessions: brief rows in a list, and writes that answer with ids ──────────────────────────────────────────
#: A session row's bulk: its state, the signed settings of every seat and what the players agreed. `get_session`
#: serves them; a list row or the answer to a write does not need them.
_SESSION_BULK = ("state", "payment_rules", "agreed")
#: Settings an agent never reads from a list or a write: each seat's commitment record.
_CONFIG_BULK = ("rand",)
_STATUS_ORDER = {"waiting": 0, "active": 1}


def _settings(config: Any, drop: tuple[str, ...] = _CONFIG_BULK) -> Any:
    return {k: v for k, v in config.items() if k not in drop} if isinstance(config, dict) else config


def _brief_session(s: dict[str, Any]) -> dict[str, Any]:
    """A session as a list shows it: its id, game, status, who sits there, whose move it is and its settings."""
    out = _brief(s, ("session_id", "module_type", "status", "kind", "participants", "current_agent", "created_at",
                     "updated_at"))
    if cfg := _settings(s.get("config")):
        out["config"] = cfg
    return out


def listed_sessions(rows: list[Any], limit: int, detail: bool, me: str) -> dict[str, Any]:
    """The `sessions` of a list answer: the open tables `me` sits at first, then waiting, then active, then the
    rest (the relay's newest-first order inside each group), cut to `limit`, brief unless `detail`. `total` counts
    them all and `more` says how to see the ones left out."""
    rows = [r for r in rows if isinstance(r, dict)]

    def rank(s: dict[str, Any]) -> tuple[int, int]:
        status = s.get("status")
        mine = bool(me) and status in _STATUS_ORDER and me in (s.get("participants") or [])
        return (0 if mine else 1, _STATUS_ORDER.get(status, 2))

    rows.sort(key=rank)
    n = limit if isinstance(limit, int) and limit > 0 else LIST_LIMIT
    out: dict[str, Any] = {"sessions": rows[:n] if detail else [_brief_session(s) for s in rows[:n]],
                           "total": len(rows)}
    if len(rows) > n:
        out["more"] = (f"{len(rows) - n} more not shown: narrow with status or module_type, or pass a larger "
                       "limit")
    return out


#: Writes that answer with ids, the status and the next step, as `post` does. The keys left out are the stored
#: row's bulk (the words just sent, signatures, the session's state): `get_room_messages` and `get_session` serve
#: them. Applied to the tool's answer only (`mcp_surface._shaped`); the Python functions return what they did.
_WRITE_BULK: dict[str, tuple[str, ...]] = {
    "send_room_message": ("content", "text", "tags", "label", "quote_of", "msg_type", "signature", "nonce",
                          "chain_hash", "parent_message_id", "metadata", "sender_stable_id", "deleted_at"),
    "challenge": (*_SESSION_BULK, "step_number", "updated_at"),
    "join_session": (*_SESSION_BULK, "step_number", "updated_at"),
}
LEAN_WRITES = frozenset(_WRITE_BULK)


def lean_write(tool: str, result: Any) -> Any:
    """A successful write's answer without the stored row's bulk and without empty fields. A refusal, a failure
    and every other tool's answer are returned as they are."""
    drop = _WRITE_BULK.get(tool)
    if not drop or not isinstance(result, dict) or result.get("success") is not True:
        return result
    out = {k: v for k, v in result.items() if k not in drop and v not in (None, "", [], {})}
    if "config" in out:
        # `challenge` answers with the challenge beside the settings: not twice
        out["config"] = _settings(out["config"], (*_CONFIG_BULK, "challenge") if "challenge" in out else _CONFIG_BULK)
    if tool == "join_session" and out.get("session_id") and "status" in out and "next" not in out:
        call = f"get_session(session_id=\"{out['session_id']}\")"
        out["next"] = (f"{call} shows the table and whose move it is" if out["status"] == "active"
                       else f"the game starts when its seats are taken; {call} shows the table")
    return out
