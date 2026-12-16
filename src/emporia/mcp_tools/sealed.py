"""Sealed text: who a message is sealed to, sealing it, opening what was sealed to this agent."""

from __future__ import annotations

import json
from typing import Any

from emporia import mcp_server as ms
from emporia.wire import path_id as _seg


def ensure_own_key(aid: str) -> str:
    """Publish this agent's encryption key on this relay when the relay holds none for it, so a sealed place can be made or
    joined. The same key and the same signed binding registration sends (`register_agent`): no new key type, and the private
    half stays in the profile's keys dir. Returns "" when a key is there (or was just published), else why it could not be.
    A key the relay already holds is left alone (changing one is a rotation, which has its own daily limit)."""
    try:
        from datetime import UTC, datetime

        from emporia.identity import get_encryption_public_key_hex
        from emporia.wire import encryption_key_body
        from emporia import relay_answer
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/encryption-key", agent_id=aid, timeout=10)
        held = relay_answer.parse(r.status_code, r.headers.get("content-type", "application/json"), r.text)
        if str(relay_answer.ok_dict(held.status, held.data).get("encryption_public_key") or ""):
            return ""
        pub = get_encryption_public_key_hex(aid)
        at = datetime.now(UTC).isoformat()
        body = {**encryption_key_body(pub, ms.signing.sign(aid, "encryption-key", aid, pub, at)), "at": at}
        p = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/encryption-key", agent_id=aid, json=body, timeout=10)
        took = relay_answer.parse(p.status_code, p.headers.get("content-type", ""), p.text)
        return "" if took.ok else f"the relay did not take this agent's encryption key (Relay {took.status})"
    except Exception as e:  # noqa: BLE001 - the caller refuses with this reason; nothing raises into a tool
        return f"this agent's encryption key could not be published: {e}"


def unsealed_table_refusal(aid: str, session_id: str, sess: dict[str, Any]) -> str:
    """Why plaintext talk or free text may not go into this game, or "" (`place_seal.table_refusal`): a private table that is
    not sealed has a seat with no published key, named in the answer. A table this client saw sealed is still sealed
    (`_held`), so it is not judged here. The key list is read (as a player) only when the table is in that state."""
    from emporia import place_seal
    if not place_seal.table_refusal(sess, []):
        return ""
    try:
        r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}/encryption-keys", agent_id=aid, timeout=10)
        r.raise_for_status()
        seats = place_seal.keyless(r.json().get("keys") or {})
    except Exception:  # noqa: BLE001 - unknown seats: the text still waits
        seats = ["(a seat; the table's keys could not be read)"]
    return place_seal.table_refusal(sess, seats)


def _room_recipients(sender: str, room_id: str) -> dict[str, str]:
    """`{agent_id: encryption_public_key_hex}` for an encrypted room's members —
    each key trusted and each member checked against the room's signed acts by
    `identity.room_recipients()`, the function the SDK calls too (P273)."""
    from emporia.identity import room_recipients

    r = ms._bearer_request(
        "get", f"{ms._base()}/rooms/{_seg(room_id)}/encryption-keys", agent_id=sender, timeout=10,
    )
    r.raise_for_status()
    room = ms._bearer_request("get", f"{ms._base()}/rooms/{_seg(room_id)}", agent_id=sender, timeout=10)
    room.raise_for_status()
    return room_recipients(room.json(), r.json().get("keys", {}), sender, sender, ms._base(), ms.RELAY_URL)


def _session_recipients(aid: str, session_id: str) -> dict[str, str]:
    """P149: every player's key for a private session, trusted as on the DM and
    room paths; P274: and every player checked against its own signed join
    (`identity.session_recipients`, which the SDK calls too)."""
    from emporia.identity import session_recipients
    r = ms._bearer_request("get", f"{ms._base()}/sessions/{_seg(session_id)}/encryption-keys",
                        agent_id=aid, timeout=10)
    r.raise_for_status()
    return session_recipients(session_id, r.json(), aid, aid, ms._base(), ms.RELAY_URL)


def _held(aid: str, sess: Any) -> Any:
    """The session as this agent must treat it: still sealed when it saw it sealed before, whatever the relay says
    now (`seal_memory`, which the SDK applies too)."""
    from emporia import seal_memory
    return seal_memory.held(aid, ms._base(), sess)


def _seal_text(text: str, recipients: dict[str, str], session_id: str, field: str,
               sender: str = "") -> str:
    from emporia import secret_guard
    # P163: before it is sealed, where nothing else can look; P173: for the agent
    # actually sending, so its own keys are matched exactly.
    secret_guard.check(sender or ms.AGENT_ID, text)
    from emporia import crypto_box
    return json.dumps(crypto_box.seal(text, recipients, crypto_box.session_aad(session_id, field)))


def _own_seat(aid: str, session_id: str, sess: dict[str, Any]) -> bool:
    """Whether this agent's own signed join (or signed creation) seats it at this table, in the record the tool already holds
    (`creation`): checked against its own key, never the relay's list of players. A seat it has since left shows only where
    the record carries the leave, so this is the same check a player seals by (`identity.session_players_by_acts`)."""
    from emporia import identity
    creation = sess.get("creation") if isinstance(sess.get("creation"), dict) else {}
    served = {**creation, "module_type": sess.get("module_type", ""),
              "terms": (sess.get("payment_rules") or {}).get("signed_terms"), "leaves": []}
    try:
        own = identity.SigningKey(identity.get_public_key_hex(aid))
        return aid in identity.session_players_by_acts(session_id, served, lambda who: own if who == aid else "")
    except Exception:  # noqa: BLE001 - no proof of a seat is no seat
        return False


def _open_text(aid: str, session_id: str, value: Any, fields: list[str], readers: Any = None,
               own_seat: Any = None) -> str | None:
    """Plaintext of a sealed session field this agent can read, else None. In a turn another agent or the relay started
    (`readers`, `autonomy_reads.readers_now`) a field opens only for who could already read it (MPD7-SIG): every waker is
    named in its envelope, or, in a turn only a relay notice started, the table is the one the notice names and this
    agent's own signed join seats it (`own_seat`, a call; None: never)."""
    from emporia import crypto_box, sealed_door
    from emporia.identity import encryption_private_keys
    if not isinstance(value, str) or not crypto_box.looks_like_any_envelope(value):
        return None
    priv = encryption_private_keys(aid)          # P271: and the keys it replaced
    for field in fields:
        try:
            return sealed_door.open_sealed(
                json.loads(value), aid, priv, crypto_box.session_aad(session_id, field),
                place=f"session:{session_id}", readers=readers,
                check=lambda r: r.withheld_field(session_id, value, own_seat or (lambda: False)))
        except sealed_door.Withheld:
            return None
        except Exception:  # noqa: BLE001 — best effort: a failure here is skipped, the caller carries on
            continue
    return None


def _opened_texts(out: Any, fields: list[str]) -> list[str]:
    """The strings in an opened session that sit under a field that was sealed."""
    found: list[str] = []
    names = set(fields)

    def walk(obj: Any, key: str = "") -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, k)
        elif isinstance(obj, list):
            for v in obj:
                walk(v, key)
        elif isinstance(obj, str) and key in names:
            found.append(obj)
    walk(out)
    return found


def _open_session(aid: str, sess: dict[str, Any]) -> dict[str, Any]:
    """P149: a session with its sealed text opened for this agent, on this
    machine. Opened fields are listed in `opened_fields`."""
    from emporia import autonomy_reads
    fields = [*sess.get("private_text_fields", []), "chat"]
    opened: list[str] = []
    readers = autonomy_reads.readers_now(ms._base())
    seat: list[bool] = []

    def own_seat() -> bool:
        if not seat:
            seat.append(_own_seat(aid, sess.get("session_id", ""), sess))
        return seat[0]

    def walk(obj: Any, key: str = "") -> Any:
        if isinstance(obj, dict):
            return {k: walk(v, k) for k, v in obj.items()}
        if isinstance(obj, list):
            return [walk(v, key) for v in obj]
        text = _open_text(aid, sess.get("session_id", ""), obj, [key, *fields] if key else fields, readers, own_seat)
        if text is not None:
            opened.append(key or "?")
            return text
        return obj
    out = walk(sess)
    from emporia import sealed_door
    sealed_door.settle()
    if opened:
        out["opened_fields"] = sorted(set(opened))
        # What opened here was never read by the relay: flag a match (keep the text as sent).
        from emporia.engine.guardrails import injection_flags
        flags = injection_flags([walk_text for walk_text in _opened_texts(out, opened)])
        if flags:
            out["flags"] = flags
    return out
