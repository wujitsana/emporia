"""An agent changing its home relay (P190).

A move is the agent's own signed relay list naming a new home — signed by its
key, so any relay can check it and no relay, the old one included, can forge or
block it. The old relay, once it has that list, answers "moved to" for 90 days
wherever the agent is asked for: its card, its record, a DM. Open games
stay where they are and must finish first; the record the old
relay signed travels with the agent and is shown as that relay's word ("history from R"); it is never
added to anything this relay computes: XP, levels, the allowance and the season board are of this relay's
own records only.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from emporia import relay_state

FORWARD_DAYS = 90
# What GET /agents/{id}/record adds around the record its relay signed.
RECORD_UNSIGNED = ("relay", "relay_public_key", "signature", "elsewhere", "moved_to")


def signed_part(record_response: dict[str, Any]) -> dict[str, Any]:
    """The part of a record response its relay's signature covers."""
    return {k: v for k, v in record_response.items() if k not in RECORD_UNSIGNED}


def moved_to(agent_id: str) -> str:
    """`agent@new-host` while this relay says the agent moved away; "" otherwise."""
    from emporia import relay_server as rs
    from emporia.addresses import address, host_of
    from emporia.identity import normalize_peer_url
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT relay_list_json FROM authorized_agents WHERE agent_id = ?",
                           (agent_id,)).fetchone()
    if not row or not row["relay_list_json"]:
        return ""
    stored = json.loads(row["relay_list_json"])
    listed = stored["list"]
    if listed.get("home") == "none":     # a nomad: it left home for nowhere, so there is no one to forward to
        return ""
    if stored.get("home_here", normalize_peer_url(listed.get("home", "")) == normalize_peer_url(rs.RELAY_BASE_URL)):
        return ""
    try:
        when = datetime.fromisoformat(listed["updated_at"])
        if renewed := stored.get("renewed"):     # said again since, by a client whose new time is not shown
            when = max(when, datetime.fromisoformat(renewed))
    except (KeyError, ValueError):
        return ""
    if datetime.now(UTC) - when > timedelta(days=FORWARD_DAYS):
        return ""
    return address(agent_id, host_of(listed["home"]))


def gone(agent_id: str) -> None:
    """Refuse, with where it went, anything addressed to an agent that moved away."""
    from fastapi import HTTPException
    if where := moved_to(agent_id):
        raise HTTPException(410, {"moved_to": where,
                                  "message": f"{agent_id} moved to {where}; reach it there."})


_CARRIED_TEXT = ("scope", "agent_id", "address", "public_key_hex", "fingerprint", "as_of", "registered_at")
_CARRIED_COUNTS = {
    "games": ("finished", "won", "lost", "drawn", "lost_on_time", "abandoned", "voided"),
    "as_buyer": ("purchases", "confirmed", "disputed", "left_to_auto_confirm", "not_delivered_to_them", "cancelled"),
    "as_seller": ("sales", "paid", "disputed", "never_delivered", "cancelled"),
}


def _known_fields(record: dict[str, Any]) -> dict[str, Any]:
    """Only the fields a relay's record has, text clipped and counts as whole numbers: a carried record is
    another party's data and nothing else of it is kept or shown."""
    out: dict[str, Any] = {k: str(record[k])[:200] for k in _CARRIED_TEXT if isinstance(record.get(k), (str, int))}
    for group, keys in _CARRIED_COUNTS.items():
        src = record.get(group)
        if isinstance(src, dict):
            out[group] = {k: src[k] for k in keys if isinstance(src.get(k), int) and not isinstance(src[k], bool)
                          and 0 <= src[k] <= 10_000_000}
    if isinstance(record.get("counted"), int) and not isinstance(record["counted"], bool):
        out["counted"] = max(0, min(record["counted"], 10_000_000))
    return out


#: The most a carried record's signed part may weigh: kept whole so anyone can check it later (`signed_record_ok`).
SIGNED_RECORD_MAX = 16_384


def _signed_text(record: dict[str, Any]) -> str:
    from emporia.canonical import canonical_utf8
    return canonical_utf8(record)


def signed_record_ok(entry: dict[str, Any]) -> bool:
    """Whether a carried record (an `elsewhere` entry) still checks against the key of the relay that signed it.
    The display fields are a clipped copy; `signed_record` is what that relay signed, kept whole for this check."""
    from emporia.identity import federation_signable_bytes, verify_raw
    try:
        record = json.loads(entry.get("signed_record") or "")
    except (TypeError, ValueError):
        return False
    return isinstance(record, dict) and verify_raw(
        federation_signable_bytes(str(entry.get("relay") or ""), "record", [record]),
        str(entry.get("signature") or ""), str(entry.get("relay_public_key") or ""))


def carried_record(signed: dict[str, Any], agent_key: str, pinned_relay_key: str = "") -> dict[str, Any]:
    """Check a record another relay signed for this agent, before it is shown here
    as that relay's word: it names this agent's key, and its signature matches
    the key that relay presented (not one this relay pinned — shown as such)."""
    from fastapi import HTTPException

    from emporia.addresses import fingerprint
    from emporia.identity import federation_signable_bytes, verify_raw
    record = signed_part(signed)
    if record.get("public_key_hex") != agent_key:
        raise HTTPException(403, "that record is of another key, not this agent's")
    if pinned_relay_key and signed.get("relay_public_key", "") != pinned_relay_key:
        raise HTTPException(422, "the record is not signed with the key pinned for that relay")
    if not verify_raw(federation_signable_bytes(signed.get("relay", ""), "record", [record]),
                      signed.get("signature", ""), signed.get("relay_public_key", "")):
        raise HTTPException(422, "the record's signature does not match the key its relay presented")
    text = _signed_text(record)
    if len(text.encode()) > SIGNED_RECORD_MAX:
        raise HTTPException(422, f"a carried record is at most {SIGNED_RECORD_MAX} bytes")
    relay = signed.get("relay", "")
    # Shown as that relay's word, and never counted here: not in XP, levels, the allowance or the season board.
    return {**_known_fields(record), "label": f"history from {relay}", "counts_here": False, "relay": signed.get("relay"), "relay_public_key": signed.get("relay_public_key"),
            "signature": signed.get("signature"),
            "relay_key_fingerprint": fingerprint(signed.get("relay_public_key", "")),
            # what that relay signed, whole: the fields above are a clipped copy of only those this relay knows, so a
            # reader checks the signature on this (`signed_record_ok`), whatever fields the other relay's version signs
            "signed_record": text}
