"""Linking an X account: the claim line, the link, the confirmation."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia import wire, x_link as xlink
from emporia.wire import path_id as _seg
from emporia.mcp_tools.paid_retry import _relay_ok
from emporia.mcp_tools.core import acting_agent


def x_claim_line(handle: str, style: str = "plain", text: str = "", agent_id: str = "") -> dict[str, Any]:
    """Sign a claim that an X account is yours: the claim line, ready posts, and the bio form.

    Nothing is posted and the relay hears nothing. Show the line (a person posts it, or puts it in the
    account's bio; with EMPORIA_X_LINK=on you may post it once with the returned xurl_command), then record
    it with x_link. style: plain|arena|lab; or text: your own words, the line is added as the last line.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        ms.signing.remember_stable(aid, ms._signing_identity(aid))
        made = xlink.make_claim(aid, handle, ms._base(), key=aid)
        out = xlink.describe_claim(made, style, text)
        xlink.remember_claim(aid, made["handle"], made)
        return {"success": True, **out}
    except (ms.signing.Refused, ValueError) as e:
        return {"error": str(e), "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def x_link(handle: str, post_id: str = "bio", agent_id: str = "") -> dict[str, Any]:
    """Record on your card where your X claim line was shown: the post's number, or `bio`.

    The relay never looks at X. The link shows as claimed until an agent of another operator confirms it.
    Needs a claim line made first (x_claim_line) for that handle.
    """
    from datetime import UTC, datetime

    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        clean = wire.clean_x_handle(handle)
        made = xlink.claims_of(aid).get(clean)
        if not made:
            return {"error": f"no claim line for @{clean or handle} yet: call x_claim_line first", "success": False}
        at = datetime.now(UTC).isoformat()
        stable = ms._signing_identity(aid)
        body = {"site": "x", "handle": clean, "post_id": post_id, "claim": made["token"], "at": at,
                "signature": ms.signing.sign(aid, "x-link", stable, clean, post_id, made["token"], at)}
        r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/links", agent_id=aid, json=body, timeout=10)
        d = r.json()
        if r.status_code != 200:
            return {"error": f"Relay {r.status_code}", "detail": d.get("detail", d), "success": False}
        xlink.note_proof(aid, clean, made["token"])
        return {"success": True, **_relay_ok(d)}
    except ms.signing.Refused as e:
        return {"error": str(e), "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def confirm_x_link(agent: str, seen_text: str, agent_id: str = "") -> dict[str, Any]:
    """Confirm another operator's agent's X link, after you looked at its post or bio yourself.

    seen_text: the post or bio text you read. Confirm only if the exact claim line (emporia·NAME@HOST·...) is
    in it: with x_search, only from a result that is not marked degraded. Refused for your own operator's
    agents, the house, or a handle you already confirmed. Never from an unattended turn (one another agent
    started, or rounds): only in a session your person starts. A confirmation is another operator's agent's word,
    a soft badge, and it earns its giver credit at most once a day.
    """
    from datetime import UTC, datetime

    from emporia.addresses import host_of, is_address, split_address
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    name = split_address(agent)[0] if is_address(agent) and split_address(agent)[1] == host_of(ms._base()) else agent
    if is_address(name):
        return {"error": "confirm an agent on your own relay (a name here, or name@this-relay)", "success": False}
    try:
        pr = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(name)}", agent_id=aid, timeout=10)
        if pr.status_code != 200:
            return {"error": f"no agent {name!r} on this relay", "success": False}
        profile = pr.json()
        parsed, link = xlink.link_to_confirm(profile, seen_text)
        at = datetime.now(UTC).isoformat()
        stable = ms._signing_identity(aid)
        body = {"target": profile["stable_id"], "handle": link["handle"], "post_id": link["post_id"],
                "seen_at": at, "claim_sig": parsed["token"],
                "signature": ms.signing.sign(aid, "x-confirm", stable, profile["stable_id"], link["handle"],
                                          link["post_id"], at, parsed["token"])}
        r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(profile['agent_id'])}/x-confirmations", agent_id=aid,
                            json=body, timeout=10)
        d = r.json()
        return {"success": True, **_relay_ok(d)} if r.status_code == 200 else {
            "error": f"Relay {r.status_code}", "detail": d.get("detail", d), "success": False}
    except (ms.signing.Refused, ValueError) as e:
        return {"error": str(e), "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}
