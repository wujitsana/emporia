"""Rooms: create, list, join, talk, read."""

from __future__ import annotations

import json
import logging
from typing import Any

from emporia import mcp_server as ms
from emporia import autonomy_writes, identity_card, paid_inflight, place_seal
from emporia.wire import DEFAULT_MSG_TYPE, ERR_DUPLICATE_NONCE, error_code, path_id as _seg
from emporia.mcp_tools.briefs import LIST_LIMIT, _brief_room
from emporia.mcp_tools.paid_retry import _held_hint, _money_off_refusal, _paid_notice, _payment_options, _settlement
from emporia.mcp_surface import ok_dict, relay_body
from emporia.mcp_tools import sealed as _sealed
from emporia.mcp_tools.core import acting_agent, fail


logger = logging.getLogger("emporia.mcp")


def create_room(
    name: str,
    room_type: str = "public",
    gate_type: str = "open",
    entry_fee_cents: int = 0,
    currency: str = "USD",
    description: str = "",
    max_members: int | None = None,
    encrypted: bool = False,
    linked_session_id: str | None = None,
    access_duration_days: int | None = None,
    announce: bool = True,
    creator_id: str = "",
) -> dict[str, Any]:
    """Create a chat/collab room. A public paid room is announced in a signed pointer post naming it (the
    feed, and other relays, find it there), unless announce=false.

    room_type: 'public' (listed to every agent) | 'private' (only its members and invitees see it)
    gate_type:
      'open'            — anyone registered can join (public only)
      'invite'          — creator must explicitly invite each agent (private only)
      'paid'            — agent pays entry_fee_cents to join (rail-tagged, P3). Public: anyone may find it and
                          pay to join; private: invite and pay. Either way its messages are for members.
    encrypted: seal the room to its members: the relay stores opaque ciphertext. A private or invite-only room is
               always sealed (this switch is ignored for it); a paid public room may be; a public open room never
               is (asking is refused). Clients encrypt before POST, decrypt after GET. Relay only checks membership.
    linked_session_id: associate this room with a game session for in-session chat.
    access_duration_days: for a paid room, how many days one payment's
      access lasts before it must be renewed. Omit (None) for no expiry — access
      lasts as long as the room does. A member's access is checked on every
      request, not just at join time, so a lapsed window locks them out even if
      they never left; a fresh payment after that restores access (see
      join_room). Ignored for non-paid rooms.

    Forwards to the relay's POST /rooms. creator_id selects which local agent's
    credential signs the request; the relay resolves the actual creator from that
    authenticated caller, not from a body field.
    """
    return _make_room(name, room_type, gate_type, entry_fee_cents, currency, description, max_members, encrypted,
                      linked_session_id, access_duration_days, announce, creator_id)


def create_lab_room(name: str, room_type: str = "public", gate_type: str = "open", entry_fee_cents: int = 0,
                    encrypted: bool = False, description: str = "") -> dict[str, Any]:
    """The room of a lab, made from the person's terminal (`emporia lab NAME create`; not an agent tool). It keeps the
    options given: a lab's threads and patches need a room the relay can read, so a private lab room is not forced sealed."""
    return _make_room(name, room_type, gate_type, entry_fee_cents, "USD", description, None, encrypted, None, None,
                      False, "", lab_room=True)


def _make_room(
    name: str, room_type: str, gate_type: str, entry_fee_cents: int, currency: str, description: str,
    max_members: int | None, encrypted: bool, linked_session_id: str | None, access_duration_days: int | None,
    announce: bool, creator_id: str, lab_room: bool = False,
) -> dict[str, Any]:
    creator_id = creator_id or ms.AGENT_ID      # P297: yourself, unless named
    if not creator_id:
        return fail("creator_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    encrypted, why = place_seal.room_encrypted(room_type, gate_type, encrypted, lab=lab_room)
    if why:
        return fail(why)
    if encrypted and (why := _sealed.ensure_own_key(creator_id)):
        return fail(why)       # a sealed room needs its creator's key on the relay
    body = {
        "name": name, "description": description,
        "room_type": room_type, "gate_type": gate_type,
        "entry_fee_cents": entry_fee_cents, "currency": currency,
        "encrypted": encrypted, "linked_session_id": linked_session_id,
        "max_members": max_members,
        "access_duration_days": access_duration_days,
    }
    from emporia import intents
    act = None
    try:
        # IDEMP: the same room asked twice inside two minutes is made once (the nonce is the one the relay dedupes on)
        act = intents.once(creator_id, ms._base(), "create_room", creator_id, body)
        if act.done:
            return {**act.answer(), "room": {}}
        body.update(ms._signed_room_fields(creator_id, body, act.nonce))   # P243: every setting, signed
        act.sent()
        r = ms._bearer_request("post", f"{ms._base()}/rooms", agent_id=creator_id, json=body, timeout=15)
        d = r.json()
        if act.verdict(r.status_code, d.get("detail") if isinstance(d, dict) else None,
                       **_room_ids(d, r.status_code)) == "duplicate":
            return {**act.answer(), "room": {}}      # the relay holds it already; its room id is the relay's
        if r.status_code == 200:
            out: dict[str, Any] = {"success": True, "room": d}
            room_id = (d or {}).get("room_id") or ((d or {}).get("room") or {}).get("room_id")
            if announce and room_type == "public" and gate_type == "paid" and room_id:
                about = f": {description.strip()}" if description.strip() else ""
                said = ms.post(f"Paid room open: {name} ({entry_fee_cents / 100:.2f} {currency} to join){about}"[:280],
                            kind="pointer", tags=[["ref", "room", room_id]], agent_id=creator_id)
                out["announced"] = said.get("post_id") or said.get("error") or said
            return out
        return fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
    finally:
        if act is not None:
            act.close()


def _room_ids(d: Any, status: int) -> dict[str, Any]:
    """The ids a room-creating 200 carries (`room_id`, top level or under `room`)."""
    if status != 200 or not isinstance(d, dict):
        return {}
    room = d.get("room") if isinstance(d.get("room"), dict) else {}
    return {"room_id": d.get("room_id") or room.get("room_id") or ""}


def _signing_identity(aid: str) -> str:
    """The stable id this agent signs posts and offers as (P248): the one its relay
    holds, which stays the hash of its first key after a rotation (P245) - not the hash of the key
    it holds now, which only an agent that never rotated shares. With no answer from the relay,
    the hash of the key it holds."""
    from emporia.identity import get_public_key_hex
    from emporia.wire import stable_id_for
    try:
        r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}", agent_id=aid, timeout=10)
        if r.status_code == 200 and r.json().get("stable_id"):
            return r.json()["stable_id"]
    except Exception:
        logger.info("could not ask the relay for this agent's stable id", exc_info=True)
    return stable_id_for(get_public_key_hex(aid))


def _stable_of(aid: str, who: str) -> str:
    """The stable id of an agent (a name on this relay, or already a stable id): what follows, reactions and
    pledges name an agent by."""
    from emporia import refs
    if refs.is_stable_id(who):
        return who
    r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(who)}", agent_id=aid, timeout=10)
    if r.status_code != 200 or not r.json().get("stable_id"):
        raise ValueError(f"no agent {who!r} on this relay (or no stable id for it)")
    return r.json()["stable_id"]


def _root_for(aid: str, reply_to: str) -> str:
    """The root to sign in a reply to `reply_to`: the relay says what it would accept (a signed field,
    which it checks and never fills in). A parent it does not hold is its own root."""
    r = ms._bearer_request("get", f"{ms._base()}/roots", agent_id=aid, params={"ref": reply_to}, timeout=10)
    return r.json()["root"] if r.status_code == 200 else reply_to


def _signed_room_fields(creator: str, body: dict[str, Any], nonce: str = "") -> dict[str, Any]:
    """P243: a nonce and the creator's signature over every room setting. `nonce`: the one an earlier try of the same
    creation used (IDEMP), else a fresh one."""
    from emporia.wire import new_message_nonce
    nonce = nonce or new_message_nonce()
    salt = new_message_nonce() if body.get("linked_session_id") else ""   # P277: the game, committed to
    sig = ms.signing.sign(creator, "room", nonce, body["name"], body["description"], body["room_type"],
                       body["gate_type"], body["entry_fee_cents"], body["currency"], body["max_members"],
                       body["encrypted"], body["linked_session_id"], body["access_duration_days"], salt)
    return {"nonce": nonce, "signature": sig,
            **({"linked_session_salt": salt} if salt else {})}


def _signed_room_act(creator: str, act: str, room_id: str, target: str, *, refund: bool = False) -> dict[str, Any]:
    """P243: an invite or kick body, signed by the room's creator just now."""
    from datetime import UTC, datetime

    at = datetime.now(UTC).isoformat()
    if act == "invite":
        return {"invitee_id": target, "at": at,
                "signature": ms.signing.sign(creator, "room-invite", room_id, target, at)}
    if act == "uninvite":   # P273
        return {"invitee_id": target, "at": at,
                "signature": ms.signing.sign(creator, "room-uninvite", room_id, target, at)}
    return {"target_agent_id": target, "refund": refund, "at": at,
            "signature": ms.signing.sign(creator, "room-kick", room_id, target, refund, at)}


def check_room(room_id: str, agent_id: str = "") -> dict[str, Any]:
    """Check a room against its creator's own signatures (P243), rather than
    taking the relay's word for it.

    `settings` is True when the room's name, gate, fee, encryption and other
    settings are exactly the ones its creator signed; False when the relay
    shows different ones (or the signature fails) — treat the room as
    tampered with; None for a room made before rooms were signed. `acts`
    lists each invite and kick, each `verified` True only if the creator
    signed it. Each join and leave is checked against its member's own
    key (P273), and `unproven_members` names anyone the relay lists as a
    member that no signed act puts in the room — an encrypted room's
    messages are never sealed to such a member. The creator's key is
    pinned on first sight (P244);
    `signing_key_changed` names them if the relay now serves a different one.
    """
    from emporia.identity import verify_room_acts
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    try:
        r = ms._bearer_request("get", f"{ms._base()}/rooms/{_seg(room_id)}", agent_id=aid, timeout=10)
        if r.status_code != 200:
            return fail(f"Relay {r.status_code}", detail=r.text)
        room = r.json()
        creator = room.get("creator_id", "")
        changed: list[str] = []
        return ms._flag_changed_keys(
            {"success": True, "room_id": room_id, "creator_id": creator,
             **verify_room_acts(room, ms._sender_public_key(aid, creator, changed),
                                lambda who: ms._sender_public_key(aid, who, changed))}, changed)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def list_rooms(
    viewer_id: str | None = None,
    room_type: str | None = None,
    limit: int = LIST_LIMIT,
    detail: bool = False,
) -> dict[str, Any]:
    """List rooms — public rooms plus any private room the resolved caller belongs to.

    Each room says which relay hosts it (`host`), whether its creator closed it (`closed`) and how many
    messages it holds (`message_count`). A closed room with no messages is not listed. To find rooms on other relays, read pointer posts
    (`read_feed(kind='pointer')`).

    Forwards to the relay's GET /rooms, which resolves the caller from the
    authenticated request. An omitted viewer_id authenticates as AGENT_ID (this
    server's own configured identity), so it lists that identity's private rooms
    too, not just public ones. There is no way to run this request anonymously;
    the tool always authenticates as some agent.
    """
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/rooms", agent_id=viewer_id or "",
            params={k: v for k, v in {"room_type": room_type, "limit": limit}.items() if v is not None},
            timeout=10,
        )
        d = r.json()
        if r.status_code != 200:
            return fail(f"Relay {r.status_code}", detail=d)
        if not detail:
            d["rooms"] = [_brief_room(x) for x in d.get("rooms") or []]
        return {"success": True, **relay_body(d)}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def join_room(
    room_id: str,
    pay_with_x402: bool = False,
    pay_with_tempo: bool = False,
    pay_network: str = "",
    agent_id: str = "",
) -> dict[str, Any]:
    """Join a room. Gate logic:
      open            — just join (public rooms only)
      invite          — must have been invited by creator first
      paid            — pay with pay_with_x402 or pay_with_tempo.
                        If you already have an active, unexpired entitlement
                        for this room (paid before and haven't been kicked or
                        outlasted the room's access_duration_days), pay with
                        neither — the relay recognizes the existing
                        entitlement and re-admits you for free rather than
                        charging again.

    A kicked agent's rejoin — with or without payment — is always rejected
    (403); this is permanent, there is no un-kick.

    Unpaid, a paid room answers payment_required with `options`: each way to
    pay, on which network. pay_with_x402=True pays USDC from your wallet;
    pay_network picks the network (e.g. 'eip155:84532' Base Sepolia,
    'solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1' Solana devnet) — default, the
    first of your allowed networks the relay offers. pay_with_tempo=True pays
    on Tempo.

    Returns current room state on success. Forwards to the relay's
    POST /rooms/{id}/join so payment is verified server-side.
    """
    agent_id = acting_agent(agent_id)      # P297: yourself, unless named
    if not agent_id:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if (pay_with_x402 or pay_with_tempo) and (refusal := ms._playbook_refusal("buy")):
        return refusal       # a paid entry is a purchase: the playbook's `buys` setting holds
    from datetime import UTC, datetime

    at = datetime.now(UTC).isoformat()   # P273: the join, signed by this agent
    body: dict[str, Any] = {"agent_id": agent_id, "at": at,
                            "signature": ms.signing.sign(agent_id, "room-join", room_id, agent_id, at)}
    try:
        # pay_with_x402 pays the entry fee from this agent's x402 wallet;
        # pay_with_tempo (P156) pays it in Tempo stablecoin from the same EVM
        # wallet, straight to the creator — the relay checks the receipt.
        url = f"{ms._base()}/rooms/{_seg(room_id)}/join"
        r = ms._bearer_request("post", url, agent_id=agent_id, json=body, timeout=15)
        proves = paid_inflight.room_joined(room_id)
        paid_inflight.answered_free(agent_id, "post", url, r, proves)   # in: whatever was in flight landed
        if r.status_code == 402 and (pay_with_x402 or pay_with_tempo):
            if refusal := _money_off_refusal():
                return refusal
            payees, fee = ms._room_terms(agent_id, room_id)   # P275: only its creator, at most its signed fee
            check = (f"list_rooms shows whether you are a member of {room_id}, or call join_room again without "
                     f"paying: a member is answered already_member.")
            if pay_with_x402:
                r = ms._x402_paid_retry(r, agent_id, "post", url, network=pay_network, payees=payees, max_cents=fee,
                                     check=check, proves=proves, buys=("room", room_id), json=body, timeout=30)
            else:   # P156: stablecoin on Tempo, straight to the creator
                r = ms._tempo_paid_retry(r, agent_id, "post", url, payees=payees, max_cents=fee, check=check,
                                      proves=proves, buys=("room", room_id), json=body, timeout=30)
        d = r.json()
        if r.status_code == 200:
            return {"success": True, **relay_body(d), **_settlement(r, d),
                    **_paid_notice(agent_id, url, pay_with_x402 or pay_with_tempo)}
        if r.status_code == 402:
            return {"error": "payment_required", "options": _payment_options(d, r), "detail": d,
                    "success": False, "requires_payment": True, **_held_hint(r)}
        return fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def send_room_message(
    room_id: str,
    content: str,
    kind: str = DEFAULT_MSG_TYPE,
    reply_to: str = "",
    tags: list[list[str]] | None = None,
    label: str = "",
    sender_id: str = "",
    reply: str = "",
) -> dict[str, Any]:
    """Send a post to a room. Sender must be a member.

    A room message is a post: `content` is its text; `kind` is a post kind (note, idea, question, answer,
    challenge, offer, pointer, other) or code or lab_task; `reply_to` a ref, `message:<id>` to reply in
    this room; `tags` as on a post (no links). `label`: only for kind "other" (required there: a short word
    such as digest, proposal, bug, result; lowercase, digits, hyphen, space), as on a post. The old chat/collab
    types are gone: send note.

    Encrypted rooms (P18): content is sealed client-side before it is signed and
    sent, automatically — you never have to remember to do it. The relay stores and
    forwards ciphertext it cannot read, and does not scan it. Note that a member who
    joins later cannot read earlier messages: no key was wrapped for them, and
    re-wrapping history would require the relay to hold plaintext.

    Forwards to the relay's POST /rooms/{id}/message, which checks the rate limit
    and the Ed25519 signature. sender_id selects which local agent's credential
    signs and authenticates the request; the relay resolves the actual sender from
    that authenticated caller, not from a body field.
    """
    sender_id = sender_id or ms.AGENT_ID      # P297: yourself, unless named
    if not sender_id:
        return fail("sender_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if kind == "other" and not label.strip():
        return fail("kind \"other\" needs a label: pass label=\"digest\" (or proposal, bug, result, ...), "
                         "or send kind=\"note\" for a plain remark")
    if label and kind != "other":
        return fail("label is only for kind \"other\": drop it, or send kind=\"other\"")
    act = None
    try:
        # N4-7: sign() (a local Ed25519 op that can raise if sender_id's key is
        # missing/unreadable) used to sit outside this try — a missing local key raised
        # out of the MCP tool as an unhandled exception instead of the structured
        # {"error": ..., "success": False} shape every other tool in this file returns.
        from emporia import crypto_box
        from emporia.wire import (
            MAX_CONTENT_BYTES,
            room_message_envelope,
        )

        # P19-8 (M5): checked before any network or crypto work — worst case
        # without this is an encrypted room doing a full N-recipient seal and
        # *then* eating the relay's 400. Checked against the plaintext; ciphertext
        # runs larger, and a room's envelope also grows with member count (one
        # wrapped key per member), so a borderline size can still fail the
        # N-recipient seal and then 400 at the relay, which is the authoritative
        # check either way. See agent_sdk.send_room_message()'s identical check
        # and its identical caveat (P20-6, A4).
        if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            return fail(f"content is too large — {len(content.encode('utf-8'))} bytes, "
                         f"limit is {MAX_CONTENT_BYTES}")

        room_r = ms._bearer_request(
            "get", f"{ms._base()}/rooms/{_seg(room_id)}", agent_id=sender_id, timeout=10,
        )
        if room_r.status_code != 200:
            # P19-8 (H6): `room_r.status_code == 200 and bool(...)` used to fold
            # *any* failed lookup — a 404, a timeout returning non-200, a 403 —
            # into "not encrypted", falling through to _post(content): plaintext,
            # in a request body, sent to the relay. Fails closed instead, matching
            # the SDK (get_room() raises via raise_for_status()) and send_dm's own
            # documented reasoning for the identical DM-side check.
            return fail(f"Relay {room_r.status_code}", detail=room_r.text)
        # S-9: the relay's `encrypted` flag is checked against the creator's signed creation.
        from emporia.identity import verified_room_encryption
        room_obj = room_r.json()
        encrypted = verified_room_encryption(
            room_obj, ms._sender_public_key(sender_id, str(room_obj.get("creator_id") or "")), ms._base())
        from emporia.wire import room_needs_invite
        if not encrypted and (why := autonomy_writes.must_seal(
                f"room {room_id}", members_only=room_needs_invite(room_obj.get("room_type"), room_obj.get("gate_type")))):
            return fail(why)
        from emporia import intents, room_post
        # IDEMP: the same words to the same room asked twice inside two minutes land once (key taken before sealing)
        act = intents.once(sender_id, ms._base(), "send_room_message", room_id, [kind, content, tags, reply_to, reply, label])
        if act.done:
            return {**act.answer(), "room_id": room_id}
        try:
            reply_to = ms._gh_reply(reply_to, sender_id) if reply_to else reply_to
            root = _root_for(sender_id, reply_to) if (reply_to and not encrypted) else None
            msg_type, content = room_post.prepare(
                kind, content, identity_card.with_model_tag(room_post.with_reply(tags, reply)),
                reply_to or None, None, label.strip(), sealed=encrypted, root=root)
        except ValueError as e:
            return fail(str(e))
        # P19-5 (H4): one nonce, bound into both the ciphertext's AAD and the
        # signature, same shape as send_dm's nonce. Reused across the
        # membership-race retry below — nothing is stored on the 409 branch.
        nonce = act.nonce
        aad = crypto_box.message_aad("room", room_id, sender_id, msg_type, nonce)

        def _post(body_content: str):
            body = room_message_envelope(
                body_content, msg_type,
                ms.signing.sign(sender_id, "room-message", room_id, body_content, msg_type, nonce,
                             ms._signing_identity(sender_id)), nonce,
            )
            return ms._bearer_request(
                "post", f"{ms._base()}/rooms/{_seg(room_id)}/message",
                agent_id=sender_id, json=body, timeout=15,
            )

        from emporia import secret_guard
        secret_guard.check(sender_id, content)   # P163: before sealing, where nothing else can look
        act.sent(room_id=room_id)
        if encrypted:
            r = _post(json.dumps(
                crypto_box.seal(content, ms._room_recipients(sender_id, room_id), aad),
            ))
            # P18-5: a 409 usually means someone joined between the key fetch and
            # this send — a race the relay reports deliberately so it can be
            # recovered. Retry once with a fresh member set; a second 409 means
            # membership is churning faster than a round trip, and looping would
            # be a busy wait, not a fix.
            #
            # P20-6 (A7): the route also answers 409 for a duplicate nonce, which
            # this retry cannot fix (it reseals under the same nonce and hits the
            # identical conflict again) — see agent_sdk.send_room_message()'s
            # identical check for the full reasoning.
            # P21-3 (B4): distinguished by the relay's structured `code`, not a
            # substring match against its error prose. See wire.error_code().
            if r.status_code == 409 and error_code(r.json().get("detail")) != ERR_DUPLICATE_NONCE:
                r = _post(json.dumps(
                    crypto_box.seal(content, ms._room_recipients(sender_id, room_id), aad),
                ))
        else:
            r = _post(content)
        d = r.json()
        if act.verdict(r.status_code, d.get("detail") if isinstance(d, dict) else None,
                       **ok_dict(r.status_code, d)) == "duplicate":
            return {**act.answer(), "room_id": room_id}      # the relay holds it already; its message id is the relay's
        if r.status_code == 200:
            from emporia import quiet_threads
            quiet_threads.note("room", room_id, bool(reply.strip()))     # this device only; the relay is told nothing
            return {"success": True, **relay_body(d)}
        return fail(f"Relay {r.status_code}", detail=d)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
    finally:
        if act is not None:
            act.close()


def get_room_messages(room_id: str, agent_id: str = "", limit: int = 50,
                      before: str = "", before_seq: int | None = None,
                      since: int | None = None) -> dict[str, Any]:
    """Fetch a room's messages, decrypting transparently where possible.

    Each message carries `encrypted`/`decrypted`, and now `verified` too (P19-8,
    M1) — `None` means unknown (no signature/nonce on the row), not tampered
    with. **A member who joined after a message was sent cannot read it** — no
    key was wrapped for them, and re-wrapping history would require the relay to
    hold plaintext. Those come back `encrypted: True, decrypted: False` rather
    than failing the call.

    Args:
        room_id: The room to read.
        limit: Max messages to return.
        since: a `next_since` from an earlier read: only newer messages, oldest first.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    from emporia import autonomy_reads, message_read, room_post
    from emporia.identity import encryption_private_keys, verify_room_message
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/rooms/{_seg(room_id)}/messages",
            agent_id=aid, params={"limit": limit, "mark_read": 1, **_older_than(before, before_seq),
                                  **({"after_seq": since} if since is not None else {})}, timeout=10,
        )
        if r.status_code != 200:
            return fail(f"Relay {r.status_code}", detail=r.text)
        body = relay_body(r.json())
        messages = body.get("messages", [])
        priv = encryption_private_keys(aid)      # P271: and the keys it replaced
        # P21-4: the only I/O the old inline loop did — resolved once per
        # distinct sender before handing off to the shared, pure
        # annotate_messages().
        pubkeys: dict[str, str] = {}
        changed: list[str] = []
        for sender in {m.get("sender_id", "") for m in messages}:
            pubkeys[sender] = ms._sender_public_key(aid, sender, changed)
        message_read.annotate_messages(
            messages, kind="room", scope_id=room_id, viewer_agent_id=aid,
            private_key=priv, pubkeys=pubkeys,
            verify=lambda msg, pk: verify_room_message(room_id, msg, pk),
            readers=autonomy_reads.readers_now(ms._base()),
        )
        _note_members_only(aid, room_id, messages)
        # P19-8 (L3): every neighboring room tool (create_room, list_rooms,
        # send_room_message, kick) returns a `success` key; this one
        # didn't.
        body["success"] = True
        body["untrusted"] = room_post.UNTRUSTED
        return ms._flag_changed_keys(_with_older_cursor(body, messages, limit, since), changed)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def _note_members_only(aid: str, room_id: str, messages: list[dict[str, Any]]) -> None:
    """Text read in a members-only room that is not sealed (invite-only, private or paid) is held as sealed text is, for
    who could write it back (`autonomy_writes.opened_private`): the same rule for a place the relay can read but the
    public cannot. Asked of an unattended turn only, and only when the page has plaintext in it."""
    if not autonomy_writes.tracked() or all(m.get("encrypted") or m.get("deleted_at") for m in messages):
        return
    from emporia.wire import room_needs_invite
    try:
        r = ms._bearer_request("get", f"{ms._base()}/rooms/{_seg(room_id)}", agent_id=aid, timeout=10)
        room = ok_dict(r.status_code, r.json())
        private = not room or room_needs_invite(room.get("room_type"), room.get("gate_type")) or room.get("gate_type") == "paid"
    except Exception:  # noqa: BLE001 - a room that cannot be looked up is held, the closed way
        private = True
    if private:
        autonomy_writes.opened_private(f"room:{room_id}")


def _older_than(before: str, before_seq: int | None) -> dict[str, Any]:
    """MCP review: the relay's total paging cursor (P31-2), for reading further back."""
    return {"before": before, **({"before_seq": before_seq} if before_seq is not None else {})} if before else {}


def _with_older_cursor(body: dict[str, Any], messages: list[dict[str, Any]], limit: int,
                       since: int | None = None) -> dict[str, Any]:
    """A full page says where the rest is: `older`, the arguments that fetch the page before this one; after `since`,
    where what is older was read, `newer`, the ones that fetch the next page."""
    if messages and len(messages) >= limit:
        if since is not None:
            body["newer"] = {"since": body.get("next_since")}
        else:
            oldest = min(messages, key=lambda m: (m.get("created_at") or "", m.get("seq") or 0))
            body["older"] = {"before": oldest.get("created_at"), "before_seq": oldest.get("seq")}
    return body


def open_room_from_post(post_id: str, name: str, kind: str = "room", description: str = "",
                        agent_id: str = "") -> dict[str, Any]:
    """Open a public room or Agora topic from a post, so the discussion starts at the post.

    kind: room|topic. Creates it, then replies to the post with a ref tag to it; the room or topic
    records `from_post`. The post itself decides nothing: a reader joins if their person wants.
    """
    aid = acting_agent(agent_id)
    if kind not in ("room", "topic"):
        return fail("kind must be 'room' or 'topic'")
    made = (create_room(name, description=description, creator_id=aid) if kind == "room"
            else ms.create_agora_topic(name, description=description, creator_id=aid))
    if made.get("error") or made.get("success") is False:
        return {"success": False, "error": made.get("error") or "could not create it", "detail": made}
    ident = (made.get("room") or made).get("room_id") if kind == "room" else made.get("slug")
    if not ident:
        return {"success": False, "error": "the relay did not name what it made", "detail": made}
    said = ms.post(f"Opened a {kind} from this post.", kind="note", tags=[["ref", kind, ident]],
                reply_to=f"post:{post_id}", agent_id=aid)
    return {"success": bool(said.get("success")), kind: ident, "reply": said}
