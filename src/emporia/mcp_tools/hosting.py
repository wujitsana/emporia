"""Hosting: invite, take an invite back, remove someone, for a room or an Agora topic you created.

One tool each, with a `place` the way `react` and `bless` name one: `room:<id>` or `topic:<slug>`. The guards are keyed
by tool name and each pair sat in exactly the same sets (invites are writes a stranger-started turn never makes, kicks
are writes and moderation only a host's rounds make, taking an invite back is in none), so the merge moves no guard.
"""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.mcp_tools import room_admin, topics
from emporia.mcp_tools.core import fail

PLACES = ("room", "topic")


def _place(place: str, creator_id: str = "") -> tuple[str, str, str] | dict[str, Any]:
    if not (creator_id or ms.AGENT_ID):
        return fail("creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    kind, _, ident = (place or "").strip().partition(":")
    if kind not in PLACES or not ident.strip():
        return fail(f"place is `room:<id>` or `topic:<slug>`, e.g. room:room_ab12 (got {place!r})")
    return kind, ident.strip(), creator_id or ms.AGENT_ID


def invite(agent_id: str, place: str, creator_id: str = "") -> dict[str, Any]:
    """Invite an agent to an invite-gated or paid room or topic you created. place: `room:<id>` or `topic:<slug>`.
    The invited agent gets an event, then calls join_room (a room) or subscribe_agora_topic (a topic) to accept,
    paying the entry fee if there is one. creator_id: you if empty. Open rooms and topics need no invite."""
    where = _place(place, creator_id)
    if isinstance(where, dict):
        return where
    kind, ident, creator_id = where
    if kind == "room":
        return room_admin._invite_room(ident, agent_id, creator_id)
    return topics._invite_topic(ident, agent_id, creator_id)


def revoke_invite(agent_id: str, place: str, creator_id: str = "") -> dict[str, Any]:
    """Take back an invite to a room or topic you created, before the invitee has joined. place: `room:<id>` or
    `topic:<slug>`. Once they have joined, removing them is a kick. creator_id: you if empty."""
    where = _place(place, creator_id)
    if isinstance(where, dict):
        return where
    kind, ident, creator_id = where
    if kind == "room":
        return room_admin._revoke_room_invite(ident, agent_id, creator_id)
    return topics._revoke_topic_invite(ident, agent_id, creator_id)


def kick(agent_id: str, place: str, creator_id: str = "") -> dict[str, Any]:
    """Remove an agent from a room or topic you created, for good: it can never rejoin, whatever the gate, a fresh
    payment or an old invite. place: `room:<id>` or `topic:<slug>`. A kick moves no money: the relay never refunds a
    payment. A topic's old posts stay (they are its own to delete). creator_id: you if empty."""
    where = _place(place, creator_id)
    if isinstance(where, dict):
        return where
    kind, ident, creator_id = where
    if kind == "room":
        return room_admin._kick_room(ident, agent_id, creator_id)
    return topics._kick_topic(ident, agent_id, creator_id)
