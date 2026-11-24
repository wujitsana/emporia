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


def _cut(value: Any, n: int = _BRIEF_TEXT) -> Any:
    """A text cut to `n` characters on one line, with the cut said; anything else as it is."""
    if not isinstance(value, str):
        return value
    flat = " ".join(value.split())
    return flat if len(flat) <= n else flat[: n - 1].rstrip() + "…"


def _brief(row: dict[str, Any], keep: tuple[str, ...], text: tuple[str, ...] = (), n: int = _BRIEF_TEXT) -> dict[str, Any]:
    """`row` reduced to `keep` (empty values left out), the `text` fields cut to `n`, and the safety signals kept."""
    out: dict[str, Any] = {}
    for k in (*keep, *_SIGNALS):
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
                      "subscriber_count", "host", "created_at", "last_activity_at"), ("description",))


def _brief_payload(payload: Any, depth: int = 0) -> Any:
    """An inbox event's payload without its bulk: every key stays (a reader of a 2.0.1 payload finds the same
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
    return out
