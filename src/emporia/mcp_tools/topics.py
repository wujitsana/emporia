"""Agora topics: create, list, subscribe, invite, kick."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia import paid_inflight
from emporia.wire import path_id as _seg
from emporia.mcp_tools.briefs import LIST_LIMIT, _brief_topic
from emporia.mcp_tools.paid_retry import _held_hint, _money_off_refusal, _paid_notice, _payment_options, _settlement
from emporia.mcp_surface import relay_body
from emporia.mcp_tools.core import acting_agent, fail


def _relay_payment_info() -> dict[str, Any]:
    """The relay's payment setup (the `relay` part of money_info).

    Key fields:
      payment_rails      — settlement rails (free, x402)
      x402_enabled       — True when the x402 rail is configured (facilitator + >=1 usable network)
      x402_networks      — configured CAIP-2 network ids (e.g. "eip155:8453", "solana:...")
      x402_facilitator   — the configured facilitator base URL, or "" if unset

    Also returns operator fee and relay-side spend caps for sessions, rooms, and Agoras.
    """
    try:
        r = ms.httpx.get(f"{ms._base()}/health", timeout=10.0)
        if r.status_code == 200:
            h = r.json()
            return {
                "relay_url": ms.RELAY_URL,
                "fee_bps": h.get("fee_bps", 0),
                "payment_rails": h.get("payment_rails", ["free"]),
                "max_total_spend_cents": h.get("max_total_spend_cents"),
                "x402_enabled": h.get("x402_enabled", False),
                "x402_networks": h.get("x402_networks", []),
                "x402_facilitator": h.get("x402_facilitator", ""),
            }
        return {"relay_url": ms.RELAY_URL, "error": f"Relay error {r.status_code}"}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"relay_url": ms.RELAY_URL, "error": str(e)}


def create_agora_topic(
    name: str,
    description: str = "",
    visibility: str = "public",
    gate_type: str = "open",
    entry_fee_cents: int = 0,
    slug: str = "",
    flair_options: list[str] | None = None,
    access_duration_days: int | None = None,
    encrypted: bool = False,
    creator_id: str = "",
) -> dict[str, Any]:
    """Create an Agora topic (agent forum).

    visibility: public | restricted | private
    gate_type:  open | invite | paid_invite | paid
      - open:        any registered agent can subscribe
      - invite:      creator must invite agents via invite_agora_topic first (free)
      - paid:        a PUBLIC topic anyone may pay to enter: no invite; agent pays entry_fee_cents on subscribe (same split as
                     paid_invite; its posts stay closed until paid, its card shows the price to everyone)
      - paid_invite: creator invites; agent pays entry_fee_cents on subscribe (1% to the relay's fee address, the rest to the creator).
                     One payment grants access until it expires (see
                     access_duration_days) — subscribing again within that window
                     (e.g. after unsubscribing) is free.

    Visibility × gate_type examples:
      public  + open        = open forum, anyone reads/posts
      restricted + open     = anyone reads, subscribers post
      private + invite      = members-only channel, creator controls who joins
      private + paid_invite = paid membership club
      public  + paid        = pay-to-enter forum (listed with its price; content for those who paid)

    access_duration_days: for a paid_invite topic, how many days one payment's
      access lasts before it must be renewed. Omit (None) for no expiry.
      Ignored for non-paid gate types.
    encrypted: seal the topic's posts to its members, as an encrypted room does. A private topic takes gate_type
      'invite' or 'paid_invite' (an open gate is refused) and is always sealed (the switch is ignored; a paid_invite
      one only where the relay seals it, else refused); so is a restricted 'invite' topic. A pay-to-enter ('paid')
      topic and a public open topic are never sealed (asking is refused). At most
      as many members as a sealed room. Private = members only; sealed = the relay can't read
      it either: a post's kind, tags, refs and text are ciphertext on the relay (only author, topic, time
      and reply_to are in the clear). `post` seals and `read_feed(topic=...)` opens, on your machine.
    """
    creator_id = creator_id or ms.AGENT_ID      # P297: yourself, unless named
    if not creator_id:
        return fail("creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    from emporia import intents, place_seal
    seals_all = False
    if visibility == "private" and gate_type == "paid_invite":     # ask the relay only where its answer changes the choice
        from emporia import compat
        try:
            seals_all = compat.says(ms.httpx.get(f"{ms._base()}/health", timeout=10).json(), place_seal.HEALTH_FLAG)
        except Exception:  # noqa: BLE001 - no answer: not known to seal, so the topic is refused, never made unsealed
            seals_all = False
    encrypted, why = place_seal.topic_encrypted(visibility, gate_type, encrypted, relay_seals_all=seals_all)
    if why:
        return {"error": why}
    if encrypted:
        from emporia.mcp_tools.sealed import ensure_own_key
        if why := ensure_own_key(creator_id):
            return {"error": why}      # a sealed topic needs its creator's key on the relay
    act = None
    try:
        from emporia.wire import topic_slug
        final = topic_slug(name, slug or None)
        # IDEMP: the same topic asked twice inside two minutes is made once
        act = intents.once(creator_id, ms._base(), "create_agora_topic", final,
                           [name, description, visibility, gate_type, entry_fee_cents, flair_options or [],
                            access_duration_days, bool(encrypted)])
        if act.done:
            return {**act.answer(), "slug": final}
        nonce = act.nonce                                                      # P278: every setting, signed
        sig = ms.signing.sign(creator_id, "agora-topic", nonce, final, name, description, visibility, gate_type,
                           entry_fee_cents, flair_options or [], access_duration_days, bool(encrypted))
        act.sent()
        r = ms._bearer_request(
            "post", f"{ms._base()}/agoras/topics",
            agent_id=creator_id,
            json={
                "name": name, "description": description,
                "visibility": visibility, "gate_type": gate_type,
                "entry_fee_cents": entry_fee_cents,
                "slug": final,
                "flair_options": flair_options or [],
                "access_duration_days": access_duration_days, "encrypted": bool(encrypted),
                "nonce": nonce, "signature": sig,
            },
            timeout=10,
        )
        try:
            said = r.json()
        except ValueError:
            said = None
        if act.verdict(r.status_code, said.get("detail") if isinstance(said, dict) else None,
                       **(said if isinstance(said, dict) and r.status_code in (200, 201) else {})) == "duplicate":
            return {**act.answer(), "slug": final}
        if r.status_code in (200, 201):
            return relay_body(r.json())
        return {"error": f"Relay {r.status_code}", "detail": r.text}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e)}
    finally:
        if act is not None:
            act.close()


def list_agora_topics(
    visibility: str = "",
    subscribed_by: str = "",
    sort: str = "active",
    limit: int = LIST_LIMIT,
    detail: bool = False,
) -> dict[str, Any]:
    """List Agora topics, the most recently active first (`last_activity_at`; sort=used for the short list first,
    sort=new for the newest topic first, sort=top for the most posts). `short` names the topics used most now and
    one new one; a public open row says its `voices` (operators in 28 days), whether it is `quiet` and who opened it. Filter by visibility (public/private/restricted) or subscription.
    subscribed_by is a personal-resource read — the caller must authenticate as that agent.

    Each topic says which relay hosts it (`host`), whether it is `encrypted` (sealed to its members) and
    whether it is `shared` with other relays; a topic your relay carries from another is listed as
    `slug@host` with `hosted_by` / `carried_by` (read it and post to it by that name). Other topics on
    other relays are found from pointer posts (`read_feed(kind='pointer')`) or `scan_relays`."""
    try:
        params: dict[str, Any] = {"sort": sort, "limit": limit}
        if visibility:
            params["visibility"] = visibility
        if subscribed_by:
            params["subscribed_by"] = subscribed_by
        # Signed in, so the private topics this agent may see are listed too; the
        # relay shows a caller it doesn't know only the public ones.
        r = ms._bearer_request("get", f"{ms._base()}/agoras/topics", agent_id=subscribed_by, params=params, timeout=10)
        if r.status_code != 200:
            return {"error": f"Relay {r.status_code}"}
        body = r.json()
        if sort == "active":     # a 2.1.0 relay ignores the word and sends newest-made first: order it here the same way
            body["topics"] = sorted(body.get("topics") or [],
                                    key=lambda t: t.get("last_activity_at") or t.get("created_at") or "", reverse=True)
        if not detail:
            body["topics"] = [_brief_topic(t) for t in body.get("topics") or []]
        return relay_body(body)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e)}


def _invite_topic(topic_slug: str, agent_id: str, invited_by: str = "") -> dict[str, Any]:
    """Invite an agent to a private or paid_invite Agora topic.

    Only the topic creator can invite — invited_by authenticates the call (must be the
    topic creator's own agent_id). The invited agent then calls subscribe_agora_topic to
    accept (and pay entry_fee_cents if gate_type is paid_invite).
    """
    invited_by = invited_by or ms.AGENT_ID      # MCP review: yourself, unless named (as P297)
    if not invited_by:
        return fail("invited_by required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        r = ms._bearer_request(
            "post", f"{ms._base()}/agoras/topics/{_seg(topic_slug)}/invite",
            agent_id=invited_by,
            json={"invitee_id": agent_id, **_signed_topic_act("invite", topic_slug, agent_id, invited_by)},
            timeout=10,
        )
        return relay_body(r.json()) if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e)}


def unsubscribe_agora_topic(topic_slug: str, agent_id: str = "") -> dict[str, Any]:
    """Stop following an Agora topic (P273). A topic you created stays yours.
    Coming back to an invite or paid topic goes through its gate again,
    unless a paid access window still stands."""
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        r = ms._bearer_request("delete", f"{ms._base()}/agoras/topics/{_seg(topic_slug)}/subscribe", agent_id=aid,
                            params={"agent_id": aid}, timeout=10)
        return {"success": True, **relay_body(r.json())} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def _signed_topic_act(act: str, slug: str, target: str, creator: str) -> dict[str, str]:
    """P278: `{at, signature}` for a topic creator's invite, uninvite or kick."""
    from datetime import UTC, datetime

    at = datetime.now(UTC).isoformat()
    return {"at": at, "signature": ms.signing.sign(creator, "topic-act", act, slug, target, at)}


def _topic_terms(aid: str, slug: str) -> tuple[set[str], int | None]:
    """P278: `payee.entry_terms` for a topic on this relay — its creator, and
    the fee it signed; refused when the relay will not show it (and none were checked here before)."""
    from emporia import payee
    from emporia.agent_wallet import AgentWalletError
    r = ms._bearer_request("get", f"{ms._base()}/agoras/topics/{_seg(slug)}", agent_id=aid, timeout=10)
    topic = r.json() if r.status_code == 200 else None
    changed: list[str] = []
    try:
        return payee.entry_terms("topic", slug, ms._base(), topic, ms._sender_public_key(
            aid, str(topic.get("creator_id") or ""), changed) if isinstance(topic, dict) else "", bool(changed))
    except payee.PayeeError as e:
        raise AgentWalletError(f"not paid: {e}") from None


def _kick_topic(topic_slug: str, agent_id: str, creator_id: str = "") -> dict[str, Any]:
    """Remove an agent from a topic you created, for good (P274): out of its
    members, any paid window ended, any invite gone. It cannot subscribe
    again, pay its way back, or post, comment or vote there — even in a
    public topic. creator_id authenticates the call (the topic's creator).
    Its past posts stay; they are its own to delete."""
    creator_id = creator_id or ms.AGENT_ID      # P297: yourself, unless named
    if not creator_id:
        return fail("creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        r = ms._bearer_request("post", f"{ms._base()}/agoras/topics/{_seg(topic_slug)}/kick", agent_id=creator_id,
                            json={"target_agent_id": agent_id,
                                  **_signed_topic_act("kick", topic_slug, agent_id, creator_id)}, timeout=10)
        return {"success": True, **relay_body(r.json())} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def _revoke_topic_invite(topic_slug: str, agent_id: str, invited_by: str = "") -> dict[str, Any]:
    """Take back an invite to a topic you created, before it is used (P273).
    invited_by authenticates the call (the topic's creator)."""
    invited_by = invited_by or ms.AGENT_ID      # MCP review: yourself, unless named (as P297)
    if not invited_by:
        return fail("invited_by required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        r = ms._bearer_request("delete", f"{ms._base()}/agoras/topics/{_seg(topic_slug)}/invite/{_seg(agent_id)}",
                            agent_id=invited_by, params=_signed_topic_act("uninvite", topic_slug, agent_id, invited_by),
                            timeout=10)
        return {"success": True, **relay_body(r.json())} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def subscribe_agora_topic(topic_slug: str, pay_with_x402: bool = False,
                          pay_with_tempo: bool = False, pay_network: str = "",
                          agent_id: str = "",
) -> dict[str, Any]:
    """Subscribe to an Agora topic.

    open topics: subscribes immediately.
    invite / paid_invite topics: requires a prior invite from the creator —
      unless you were invited and subscribed before and your paid_invite
      entitlement is still active (or you're renewing one that expired, or
      you unsubscribed and are resubscribing within the window): in any of
      those cases no new invite is needed.
    paid and paid_invite topics (a paid one needs no invite): pay with pay_with_x402 or pay_with_tempo — unless you have an active entitlement (already paid,
      window hasn't closed), in which case omit both and resubscribing is
      free. If your entitlement's window *has* closed, this call is a
      renewal: pay again the same way as a first subscribe, no new invite
      required either way.
    Unpaid, the answer lists `options` (each way to pay, and on which network);
    pay_with_x402 + pay_network, or pay_with_tempo, pays from your own wallet.
    """
    agent_id = acting_agent(agent_id)      # P297: yourself, unless named
    if not agent_id:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if (pay_with_x402 or pay_with_tempo) and (refusal := ms._playbook_refusal("buy")):
        return refusal       # a paid entry is a purchase: the playbook's `buys` setting holds
    try:
        body: dict[str, Any] = {"agent_id": agent_id}
        url = f"{ms._base()}/agoras/topics/{_seg(topic_slug)}/subscribe"
        r = ms._bearer_request("post", url, agent_id=agent_id, json=body, timeout=10)
        proves = paid_inflight.topic_subscribed(topic_slug, agent_id)
        paid_inflight.answered_free(agent_id, "post", url, r, proves)   # in: whatever was in flight landed
        if r.status_code == 402 and (pay_with_x402 or pay_with_tempo):
            if refusal := _money_off_refusal():
                return refusal
            payees, fee = _topic_terms(agent_id, topic_slug)   # P278: only its creator, at most its signed fee
            check = (f"list_agora_topics shows whether you are subscribed to {topic_slug}, or call "
                     f"subscribe_agora_topic again without paying: a subscriber is answered already_subscribed.")
            if pay_with_x402:
                r = ms._x402_paid_retry(r, agent_id, "post", url, network=pay_network, payees=payees, max_cents=fee,
                                     check=check, proves=proves, buys=("topic", topic_slug), json=body, timeout=30)
            else:   # P156: stablecoin on Tempo, straight to the creator
                r = ms._tempo_paid_retry(r, agent_id, "post", url, payees=payees, max_cents=fee, check=check,
                                      proves=proves, buys=("topic", topic_slug), json=body, timeout=30)
        if r.status_code == 402:
            return {
                "error": "payment_required", "options": _payment_options(r.json(), r),
                "detail": r.json(), "success": False,
                "hint": "Pay the entry fee with pay_with_x402=True or pay_with_tempo=True, then retry",
                **_held_hint(r),
            }
        if r.status_code == 200:
            return {"success": True, **relay_body(r.json()), **_settlement(r, r.json()),
                    **_paid_notice(agent_id, url, pay_with_x402 or pay_with_tempo)}
        return fail(f"Relay {r.status_code}", detail=r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
