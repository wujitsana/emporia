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


def topic_encrypted(visibility: str, gate_type: str, encrypted: bool) -> tuple[bool, str]:
    """`(encrypted, refusal)` for a new topic. A private or restricted `invite` topic is sealed whatever was
    asked (the one shape a 2.1.2 relay seals). Other shapes keep what was asked, so a relay that refuses them
    still answers for itself; a public open topic asked sealed is refused here."""
    if visibility in ("private", "restricted") and gate_type == "invite":
        return True, ""
    if encrypted and visibility == "public" and gate_type == "open":
        return False, PUBLIC_NEVER_SEALED
    return bool(encrypted), ""
