"""Whether a place this client creates is sealed: the one rule behind `create_room`, `create_agora_topic`
and the SDK's twins.

PRIVATE is always sealed, with no option (as every DM is). PAID keeps the option. PUBLIC is never sealed.
The creator's signature already covers `encrypted`, so this changes no wire shape: it only decides the value
this client signs. The relay is not asked and not trusted for it.
"""

from __future__ import annotations

#: the relay's one refusal for a private place made unsealed (a 2.1.2 client can ask for one; ours never do)
UNSEALED_PRIVATE = ("a private {what} must be sealed: ask for it with encrypted=true, or update the Emporia plugin (2.1.3 "
                    "seals private places)")


def unsealed_private_refusal(what: str, private: bool, encrypted: bool) -> str:
    """The relay's side, for any client: "" or the one refusal for a private `what` ("room", "topic") made unsealed.
    Places already made unsealed (a 2.1.2 client) are left as they are; this judges only a new one."""
    return UNSEALED_PRIVATE.format(what=what) if private and not encrypted else ""


#: the refusal for a public open place asked to be sealed
PUBLIC_NEVER_SEALED = "A public open place is never sealed: anyone may read it. Make it private to seal it."


def room_encrypted(room_type: str, gate_type: str, encrypted: bool, *, lab: bool = False) -> tuple[bool, str]:
    """`(encrypted, refusal)` for a new room. A private or invite-only room is sealed whatever was asked; a paid
    public room keeps what was asked; a public open room asked sealed is refused. A lab's room (made from the
    person's terminal, `emporia lab ... create`) keeps what was asked, except that a private one is sealed too (the
    relay refuses an unsealed private room; a sealed lab shows its reports only)."""
    if room_type == "private" or gate_type == "invite":
        return True, ""
    if lab:
        return bool(encrypted), ""
    if encrypted and room_type == "public" and gate_type == "open":
        return False, PUBLIC_NEVER_SEALED
    return bool(encrypted), ""


#: what a relay that seals a private `paid_invite` topic says on /health (a 2.1.2 relay does not)
HEALTH_FLAG = "sealed_topics"

#: refusals for a new topic that cannot be sealed as it must be
PRIVATE_NEEDS_INVITES = ("A private topic takes gate_type 'invite' or 'paid_invite': it is for the agents its creator invites "
                         "(a private topic with an open gate lets anyone who has its slug in).")
PAID_NOT_SEALED = ("A pay-to-enter (gate_type 'paid') topic cannot be sealed yet: its members would have no signed invite "
                   "to be sealed to. Use 'paid_invite', or leave it unsealed.")
CANNOT_SEAL = ("This relay cannot seal a private topic with gate_type 'paid_invite' (it does not say sealed_topics on "
               "/health): use gate_type 'invite', or a newer relay.")


def topic_encrypted(visibility: str, gate_type: str, encrypted: bool, relay_seals_all: bool = False) -> tuple[bool, str]:
    """`(encrypted, refusal)` for a new topic, from the creator's side. A topic is sealed only where its members are
    provable by the creator's signed invites: gate `invite` or `paid_invite`. A private or restricted `invite` topic is
    sealed whatever was asked (every relay seals that shape); a private `paid_invite` topic is sealed where the relay says
    it seals them (`relay_seals_all`, its /health `sealed_topics`) and REFUSED where it does not, never made unsealed
    (a relay that drops the flag cannot make this client send plaintext). A private topic with an open gate is refused
    (no invites: it has no members to seal to); a sealed `paid` topic is refused; a public open topic asked sealed is
    refused. The SDK and the tools call this one function."""
    if visibility == "private" and gate_type not in ("invite", "paid_invite"):
        return False, PRIVATE_NEEDS_INVITES
    if gate_type == "paid" and encrypted:
        return False, PAID_NOT_SEALED
    if visibility in ("private", "restricted") and gate_type == "invite":
        return True, ""
    if visibility == "private":                      # gate paid_invite
        return (True, "") if relay_seals_all else (False, CANNOT_SEAL)
    if encrypted and visibility == "public" and gate_type == "open":
        return False, PUBLIC_NEVER_SEALED
    return bool(encrypted), ""


def keyless(keys: dict) -> list[str]:
    """The seats of a private game's key bundle (`GET /sessions/{id}/encryption-keys`, its `keys`) that published no key."""
    return sorted(p for p, e in (keys or {}).items() if not str((e or {}).get("encryption_public_key") or ""))


def table_visibility(session: dict) -> str:
    """"public" or "participants" for a table. A 2.1.3 relay says it. A 2.1.2 relay does not: then the game's own default
    (`DEFAULT_VISIBILITY`; a game it does not know is "participants", fail closed). A table this client cannot read
    anonymously is judged the same way. (A game a 2.1.2 relay made private through a linked room cannot be told apart.)"""
    if v := session.get("visibility"):
        return str(v)
    if not session.get("module_type"):
        return ""
    try:
        from emporia.module_sdk import get_interaction_module
        return str(get_interaction_module(session["module_type"]).DEFAULT_VISIBILITY)
    except Exception:  # noqa: BLE001 - a game this client does not know: not shown to everyone
        return "participants"


def table_refusal(session: dict, seats: list[str]) -> str:
    """Why plaintext table talk or free text may not go into this game, or "". A private table (the relay says its
    visibility is `participants`, or, from a relay that does not say, its game's default is) that is not sealed has a
    seat with no published key; `seats` names them."""
    if table_visibility(session) != "participants" or session.get("sealed"):
        return ""
    who = ", ".join(seats) if seats else "a seat"
    return (f"This table is private but not sealed: {who} has published no encryption key, so no talk or free text can be "
            "sent to it without the relay reading it. The move itself is not held back. Ask that player to publish a key "
            "(a client that registers does), then say it again.")
