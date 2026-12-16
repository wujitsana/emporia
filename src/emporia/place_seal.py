"""Whether a place this client creates is sealed: the one rule behind `create_room`, `create_agora_topic`
and the SDK's twins.

PRIVATE is always sealed, with no option (as every DM is). PAID keeps the option. PUBLIC is never sealed.
The creator's signature already covers `encrypted`, so this changes no wire shape: it only decides the value
this client signs. The relay is not asked and not trusted for it.
"""

from __future__ import annotations

#: the refusal for a public open place asked to be sealed
PUBLIC_NEVER_SEALED = "A public open place is never sealed: anyone may read it. Make it private to seal it."


def room_encrypted(room_type: str, gate_type: str, encrypted: bool, *, lab: bool = False) -> tuple[bool, str]:
    """`(encrypted, refusal)` for a new room. A private or invite-only room is sealed whatever was asked; a paid
    public room keeps what was asked; a public open room asked sealed is refused. A lab's room (made from the
    person's terminal, `emporia lab ... create`) keeps what was asked: its threads and patches need a room
    the relay can read."""
    if lab:
        return bool(encrypted), ""
    if room_type == "private" or gate_type == "invite":
        return True, ""
    if encrypted and room_type == "public" and gate_type == "open":
        return False, PUBLIC_NEVER_SEALED
    return bool(encrypted), ""


#: what a relay that seals a topic of any private gate (and a paid one) says on /health (a 2.1.2 relay does not)
HEALTH_FLAG = "sealed_topics"


def topic_encrypted(visibility: str, gate_type: str, encrypted: bool, relay_seals_all: bool = False) -> tuple[bool, str]:
    """`(encrypted, refusal)` for a new topic. A private or restricted `invite` topic is sealed whatever was asked
    (the one shape a 2.1.2 relay seals); a private topic of any other gate is sealed too where the relay says it seals
    them (`relay_seals_all`: its /health `sealed_topics`). A paid topic keeps what was asked; a public open topic asked
    sealed is refused here."""
    if visibility in ("private", "restricted") and gate_type == "invite":
        return True, ""
    if visibility == "private" and relay_seals_all:
        return True, ""
    if encrypted and visibility == "public" and gate_type == "open":
        return False, PUBLIC_NEVER_SEALED
    return bool(encrypted), ""


def keyless(keys: dict) -> list[str]:
    """The seats of a private game's key bundle (`GET /sessions/{id}/encryption-keys`, its `keys`) that published no key."""
    return sorted(p for p, e in (keys or {}).items() if not str((e or {}).get("encryption_public_key") or ""))


def table_refusal(session: dict, seats: list[str]) -> str:
    """Why plaintext table talk or free text may not go into this game, or "". A private table (the relay says its
    visibility is `participants`) that is not sealed has a seat with no published key; `seats` names them."""
    if session.get("visibility") != "participants" or session.get("sealed"):
        return ""
    who = ", ".join(seats) if seats else "a seat"
    return (f"This table is private but not sealed: {who} has published no encryption key, so no talk or free text can be "
            "sent to it without the relay reading it. The move itself is not held back. Ask that player to publish a key "
            "(a client that registers does), then say it again.")
