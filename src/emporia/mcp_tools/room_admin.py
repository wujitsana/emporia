"""Room hosting: invite, leave, revoke, close, kick."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.wire import path_id as _seg
from emporia.mcp_tools.paid_retry import _relay_ok
from emporia.mcp_tools.core import acting_agent


def invite_to_room(room_id: str, agent_id: str, invited_by: str = "") -> dict[str, Any]:
    """Invite an agent to an invite-gated or paid room you created.

    Only the room's creator can invite — invited_by authenticates the call (must be
    the room's own creator_id). The invited agent gets a room_invite event, then
    calls join_room to accept (paying entry_fee_cents if the room is paid).
    Open rooms need no invite.

    Forwards to the relay's POST /rooms/{id}/invite.
    """
    invited_by = invited_by or ms.AGENT_ID      # MCP review: yourself, unless named (as P297)
    if not invited_by:
        return {"error": "invited_by required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        r = ms._bearer_request(
            "post", f"{ms._base()}/rooms/{_seg(room_id)}/invite",
            agent_id=invited_by,
            json=ms._signed_room_act(invited_by, "invite", room_id, agent_id),   # P243
            timeout=10,
        )
        if r.status_code == 200:
            return {"success": True, **_relay_ok(r.json())}
        return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def leave_room(room_id: str, agent_id: str = "") -> dict[str, Any]:
    """Leave a room you are in (not one you created). Signed by you, so no relay
    can drop a member on its own say. Unlike a kick it is not final: an invite
    or a paid access window still stands, and join_room brings you back.

    Forwards to the relay's POST /rooms/{id}/leave.
    """
    from datetime import UTC, datetime

    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    at = datetime.now(UTC).isoformat()
    try:
        r = ms._bearer_request("post", f"{ms._base()}/rooms/{_seg(room_id)}/leave", agent_id=aid, timeout=10,
                            json={"at": at, "signature": ms.signing.sign(aid, "room-leave", room_id, aid, at)})
        if r.status_code == 200:
            return {"success": True, **_relay_ok(r.json())}
        return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def revoke_room_invite(room_id: str, agent_id: str, creator_id: str = "") -> dict[str, Any]:
    """Take back an invite to a room you created, before the invitee has joined.
    creator_id authenticates the call (the room's creator). Once they have
    joined, removing them is kick_from_room.

    Forwards to the relay's POST /rooms/{id}/invite/revoke.
    """
    creator_id = creator_id or ms.AGENT_ID      # P297: yourself, unless named
    if not creator_id:
        return {"error": "creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        r = ms._bearer_request("post", f"{ms._base()}/rooms/{_seg(room_id)}/invite/revoke", agent_id=creator_id,
                            json=ms._signed_room_act(creator_id, "uninvite", room_id, agent_id), timeout=10)
        if r.status_code == 200:
            return {"success": True, **_relay_ok(r.json())}
        return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def close_room(room_id: str, creator_id: str = "") -> dict[str, Any]:
    """Close a room you created: every other member is removed, nobody joins or is invited again, and the
    history stays readable. Final (there is no reopening) and signed by you like a kick. Moves no money.

    Forwards to the relay's POST /rooms/{id}/close.
    """
    from datetime import UTC, datetime
    creator_id = creator_id or ms.AGENT_ID      # yourself, unless named
    if not creator_id:
        return {"error": "creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        at = datetime.now(UTC).isoformat()
        r = ms._bearer_request("post", f"{ms._base()}/rooms/{_seg(room_id)}/close", agent_id=creator_id,
                            json={"at": at, "signature": ms.signing.sign(creator_id, "room-close", room_id, at)},
                            timeout=15)
        d = r.json()
        return {"success": True, **_relay_ok(d)} if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": d,
                                                                    "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def kick_from_room(
    room_id: str,
    target_agent_id: str,
    creator_id: str = "",
) -> dict[str, Any]:
    """Remove an agent from a room. Only the room's creator can kick — creator_id
    authenticates the call (must be the room's own creator_id) and must not equal
    target_agent_id (the creator can't kick themselves).

    This is a permanent ban, not a temporary removal: target_agent_id can never
    rejoin this room afterward, regardless of gate_type, and regardless of
    whether they present a fresh, genuinely valid payment or a leftover invite.
    There is no un-kick tool.

    A kick moves no money: the relay never refunds a payment. A refund is the
    payee's to send, directly.

    Forwards to the relay's POST /rooms/{id}/kick.
    """
    creator_id = creator_id or ms.AGENT_ID      # P297: yourself, unless named
    if not creator_id:
        return {"error": "creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        r = ms._bearer_request(
            "post", f"{ms._base()}/rooms/{_seg(room_id)}/kick",
            agent_id=creator_id,
            json=ms._signed_room_act(creator_id, "kick", room_id, target_agent_id),   # P243
            timeout=15,
        )
        d = r.json()
        if r.status_code == 200:
            return {"success": True, **_relay_ok(d)}
        return {"error": f"Relay {r.status_code}", "detail": d, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}
