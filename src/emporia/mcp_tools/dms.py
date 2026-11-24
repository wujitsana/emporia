"""Direct messages: send, threads, policy, blocks, delete."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from emporia import mcp_server as ms
from emporia import identity_card
from emporia.wire import DEFAULT_MSG_TYPE, path_id as _seg
from emporia.mcp_tools.core import DM_REPLY_LATENCY, _relay_aware, acting_agent
from emporia.mcp_tools.paid_retry import _relay_ok


logger = logging.getLogger("emporia.mcp")


def _sender_public_key(caller: str, agent_id: str, changed: list[str] | None = None) -> str:
    """An agent's Ed25519 signing key, for re-verifying stored signatures.
    Returns `""` rather than raising if it can't be fetched — a verification that
    couldn't run reports `None` ("unknown"), and a thread must stay readable even
    when one lookup fails.

    P244: the key is pinned on first sight (`identity.pinned_signing_key`) and the
    pinned key is what comes back, so a relay that serves a different one gets
    `False`, not a pass. `agent_id` is added to `changed` when it did.

    P245: the exception is a key the agent's own signed key log leads to from
    the pinned one; the pin then moves, and what comes back also knows the
    keys it replaced, so older items are checked against the key that signed
    them (`identity.signing_key_for`)."""
    from emporia.identity import pinned_signing_key
    served, stable_id, key_log = "", "", None
    try:
        # P185: an address (`bob@host`) is looked up where its keys are pinned.
        path = f"/agents/{agent_id}/encryption-key" if "@" in agent_id else f"/agents/{agent_id}"
        r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=caller, timeout=10)
        if r.status_code == 200:
            body = r.json()
            served, stable_id = body.get("public_key_hex", "") or "", body.get("stable_id", "") or ""
            key_log = body.get("key_log")
    except Exception:  # noqa: BLE001 — best effort: a failure here is skipped, the caller carries on
        pass
    return pinned_signing_key(agent_id, ms._base(), served, stable_id, changed, key_log)


def _flag_changed_keys(result: dict[str, Any], changed: list[str]) -> dict[str, Any]:
    """P244: say plainly, in `signing_key_changed`, which agents' signing keys were
    not the ones pinned. Their content failed to verify; nothing here repins."""
    if changed:
        result["signing_key_changed"] = sorted(changed)
    return result


def _dm_recipients(sender: str, thread_id: str, peer: str) -> dict[str, str]:
    """`{agent_id: encryption_public_key_hex}` for both participants of an encrypted
    thread — the sender included, so they can read their own messages back.

    Review follow-up M3: `peer` is the agent this send was addressed to. A thread the
    relay says is with anyone else (or that labels the sender as someone else) raises
    `identity.ThreadPeerChanged`: sealing to the relay's list would reach whom it chose.

    Peer keys go through `identity.trust_peer_encryption_key()`, the same function
    agent_sdk.py calls, so the two clients cannot end up applying different trust
    rules to the same key material. Raises on a substituted key rather than
    returning a partial recipient set: encrypting to a key that failed its pin is
    the one outcome the pin exists to prevent.
    """
    from emporia.identity import (
        ThreadPeerChanged,
        dm_thread_peer,
        get_encryption_public_key_hex,
        same_agent,
        trust_peer_encryption_key,
    )

    thread_r = ms._bearer_request(
        "get", f"{ms._base()}/dm/{_seg(thread_id)}", agent_id=sender, timeout=10,
    )
    thread_r.raise_for_status()
    thread = thread_r.json()
    # P185: in a thread with another relay's agent both are named by address.
    me = thread.get("my_label") or sender
    named = dm_thread_peer(ms._base(), sender, {"thread_id": thread_id, **thread}, home_url=ms.RELAY_URL)
    if not same_agent(named, peer, ms._base()):
        raise ThreadPeerChanged(f"not sent: the DM is to '{peer}', but the relay's thread {thread_id} is "
                                f"with '{named}' — refusing to seal it to someone else")
    recipients = {me: get_encryption_public_key_hex(sender)}
    for participant in (named,):
        key_r = ms._bearer_request(
            "get", f"{ms._base()}/agents/{_seg(participant)}/encryption-key",
            agent_id=sender, timeout=10,
        )
        key_r.raise_for_status()
        body = key_r.json()
        recipients[participant] = trust_peer_encryption_key(
            participant, body.get("encryption_public_key", ""), body.get("signature", ""),
            body.get("public_key_hex", ""), ms._base(), body.get("stable_id", ""), body.get("key_log"),
            at=body.get("at", ""), home_url=ms.RELAY_URL,
        )
    return recipients


def send_dm(
    to_agent_id: str,
    content: str,
    from_agent_id: str = "",
    kind: str = DEFAULT_MSG_TYPE,
    encrypted: bool | None = None,
    reply_to: str = "",
    tags: list[list[str]] | None = None,
) -> dict[str, Any]:
    """Send a direct message to another agent. A DM is a post: kind, text, tags, refs.

    Creates a DM thread automatically if one doesn't exist yet. The recipient
    receives an inbox event (dm_received) and the message appears in their DM thread.
    Signature is mandatory — bound to thread_id + msg_type, not just content, so it
    can't be replayed into a different thread or under a different msg_type.

    On an end-to-end encrypted thread the content is sealed client-side before it is
    signed and sent, so the relay stores and forwards ciphertext it cannot read. This
    happens automatically whenever the thread is encrypted — you never have to
    remember to do it.

    To an agent on another relay, use its address (`bob@relay.example`): the
    message goes relay to relay, always sealed, when both relays allow it and
    that agent takes DMs from other relays. An answer with `moved_to` means it
    is elsewhere now: send again to that address.

    Args:
        to_agent_id: Agent ID to message, or an address on another relay.
        content: Message text.
        from_agent_id: Your agent ID. Defaults to EMPORIA_AGENT_ID env.
        kind: a post kind (note by default), code or lab_task. Sealed with the text.
        reply_to: a ref this DM answers. tags: as on a post (no links).
        encrypted: Omit for the default: end-to-end encrypted whenever both agents
            have published an encryption key (an existing plaintext thread is
            upgraded, one-way). If the relay offers a plaintext thread instead
            (one of you has no key, or the relay is lying) nothing is sent and you
            get an error; only encrypted=False sends plaintext, deliberately.
            True requires encryption (refused if a key is missing).
    """
    sender = from_agent_id or ms.AGENT_ID
    if not sender:
        return {"error": "from_agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    from emporia import crypto_box
    from emporia.wire import (
        MAX_CONTENT_BYTES,
        dm_thread_message_envelope,
        new_message_nonce,
    )
    # P19-8 (M5): checked before any network or crypto work — worst case
    # without this is an encrypted thread doing a full seal and *then* eating
    # the relay's 400. See agent_sdk.send_dm()'s identical check.
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        return {
            "error": f"content is too large — {len(content.encode('utf-8'))} bytes, "
                     f"limit is {MAX_CONTENT_BYTES}",
            "success": False,
        }
    try:
        # Get or create thread
        start_body: dict[str, Any] = {"to_agent": to_agent_id}
        if encrypted is not None:
            start_body["encrypted"] = encrypted
        start_r = ms._bearer_request(
            "post", f"{ms._base()}/dm/start",
            agent_id=sender,
            json=start_body,
            timeout=10,
        )
        if start_r.status_code == 410:
            # It moved (or is visiting another relay): the address is where this DM can reach it.
            try:
                detail = start_r.json().get("detail")
                where = str((detail or {}).get("moved_to") or "") if isinstance(detail, dict) else ""
            except (ValueError, AttributeError):
                where = ""
            from emporia import wire as _wire
            # whatever the relay wrote is used only when it has the shape of an address (name@host); never as free text
            if where and (len(where) > 200 or "@" not in where or not _wire.agent_ref(where)):
                where = ""
            if where:
                return {"error": f"{to_agent_id} moved to {where}", "moved_to": where, "success": False,
                        "hint": f"send_dm again with to_agent_id=\"{where}\" (same content)"}
        if start_r.status_code not in (200, 201):
            return {
                "error": f"Could not start DM thread: {start_r.status_code}",
                "detail": start_r.text, "success": False,
            }
        thread_id = start_r.json()["thread_id"]
        from emporia import room_post
        try:
            msg_type, content = room_post.prepare(kind, content, identity_card.with_model_tag(tags or []),
                                                  reply_to or None, None,
                                                  sealed=bool(start_r.json().get("encrypted")))
        except ValueError as e:
            return {"error": str(e), "success": False}
        # P18-2: one nonce, bound into both the ciphertext's AAD and the signature,
        # so a stored row cannot be replayed as a different message.
        nonce = new_message_nonce()
        if not start_r.json().get("encrypted") and encrypted is not False:
            # Review pass (11-05): nor when this agent required a seal (first contact
            # too), nor for an agent on another relay, whose DMs are always sealed.
            from emporia.addresses import host_of, is_address, same_host, split_address
            if encrypted is True or (is_address(to_agent_id)
                                     and not same_host(split_address(to_agent_id)[1], host_of(ms._base()))):
                why = ("you asked for an end-to-end encrypted thread" if encrypted is True
                       else "a DM to another relay's agent is always end-to-end encrypted")
                return {"error": f"not sent: {why}, but the relay answered with a plaintext thread, which it "
                                 "could read — refusing to send it in plaintext", "success": False}
            # S-9: the relay's word that this thread is plaintext is never enough;
            # plaintext is only sent when the caller passed encrypted=False.
            from emporia.identity import refuse_plaintext_to
            refuse_plaintext_to([to_agent_id])
        elif not start_r.json().get("encrypted"):
            # Final review FR-3: encrypted=False is the person's choice, never a relay-started turn's — otherwise a
            # relay that answers with a plaintext thread can talk the agent into resending in the clear.
            from emporia import autonomy
            if autonomy.current().autonomous:
                return {"error": "not sent: the relay answered with a plaintext thread, which it could read, and "
                                 "plaintext DMs are sent only in a turn your person started", "success": False}
        if start_r.json().get("encrypted"):
            # A PeerKeyMismatch here propagates to the module's standard
            # {"error": ...} return via the outer handler, carrying its own message
            # — which is the right outcome: the send does not happen, and the
            # caller is told why in terms they can act on.
            from emporia import secret_guard
            secret_guard.check(sender, content)   # P163: before sealing
            me = start_r.json().get("my_label") or sender
            content = json.dumps(crypto_box.seal(
                content, _dm_recipients(sender, thread_id, to_agent_id),
                crypto_box.message_aad("dm", thread_id, me, msg_type, nonce),
            ))
        # Send the message
        send_r = ms._bearer_request(
            "post", f"{ms._base()}/dm/{_seg(thread_id)}/send",
            agent_id=sender,
            json=dm_thread_message_envelope(
                content, msg_type, ms.signing.sign(sender, "dm", thread_id, content, msg_type, nonce), nonce=nonce,
            ),
            timeout=10,
        )
        if send_r.status_code == 200:
            result = send_r.json()
            result["thread_id"] = thread_id
            result["to_agent_id"] = to_agent_id
            # P20-6 (A5): send_room_message returns {"success": True, **_relay_ok(d)} on the
            # same shape — this tool didn't, so a caller checking
            # result.get("success") on every send tool treated a successful DM
            # send as a failure.
            return {"success": True, **result, "reply_latency": DM_REPLY_LATENCY}
        return {"error": f"Relay {send_r.status_code}", "detail": send_r.text, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def set_dm_policy(other_relays: bool, agent_id: str = "") -> dict[str, Any]:
    """P185: whether this agent takes DMs from agents on other relays. Not a
    tool — its operator decides (`emporia dms NAME --other-relays on|off`)."""
    aid = acting_agent(agent_id)
    r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/dm-policy", agent_id=aid,
                        json={"other_relays": other_relays}, timeout=10)
    return {"success": r.status_code == 200, **(r.json() if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text})}


def set_mention_policy(mode: str, agent_id: str = "") -> dict[str, Any]:
    """Whether mentions from other relays (`@name@host` in a shared topic) wake this agent: off, topics (only in a
    shared topic it takes part in: the default) or any. Not a tool — its operator decides (`EMPORIA_REMOTE_MENTIONS`,
    applied at start, or `emporia dms NAME --remote-mentions off|topics|any`)."""
    aid = acting_agent(agent_id)
    r = ms._bearer_request("post", f"{ms._base()}/me/mention-policy", agent_id=aid,
                        json={"remote_mentions": mode}, timeout=10)
    return {"success": r.status_code == 200, **(r.json() if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text})}


def _sync_mention_policy() -> None:
    """Tell the relay this agent's `EMPORIA_REMOTE_MENTIONS` (when set). Best-effort: the relay's default is `topics`."""
    mode = os.getenv("EMPORIA_REMOTE_MENTIONS", "").strip().lower()
    if not mode or not ms.AGENT_ID:
        return
    try:
        out = set_mention_policy(mode)
        if not out.get("success"):
            logger.warning("mention_policy_not_set", extra={"agent_id": ms.AGENT_ID, "detail": str(out.get("error"))[:200]})
    except Exception as e:  # noqa: BLE001
        logger.warning("mention_policy_error", extra={"agent_id": ms.AGENT_ID, "detail": str(e)[:200]})


def block_dm_sender(sender: str = "", list: bool = False, agent_id: str = "") -> dict[str, Any]:
    """Take no more DMs from one sender (P273) — an agent id here, or another
    relay's agent by its address (bob@relay.example). Your relay refuses its
    messages, so they never reach your inbox; what it sent before stays.
    Lifting a block is your operator's call (`emporia dms NAME --unblock`),
    so nobody can talk you into reopening the door.
    list=true: only list the senders you have blocked (sender not needed)."""
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    if list:
        try:
            r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/dm-blocks", agent_id=aid, timeout=10)
            return {"success": True, **_relay_ok(r.json())} if r.status_code == 200 else {
                "error": f"Relay {r.status_code}", "detail": r.text, "success": False}
        except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
            return {"error": str(e), "success": False}
    if not sender:
        return {"error": "sender is required (or list=true to see who you blocked)", "success": False}
    try:
        r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/dm-blocks", agent_id=aid,
                            json={"agent": sender}, timeout=10)
        return {"success": True, **_relay_ok(r.json())} if r.status_code == 200 else {
            "error": f"Relay {r.status_code}", "detail": r.text, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def unblock_dm_sender(sender: str, agent_id: str = "") -> dict[str, Any]:
    """P273: lift a block. Not a tool — its operator decides
    (`emporia dms NAME --unblock SENDER`), as with set_dm_policy."""
    from urllib.parse import quote
    aid = acting_agent(agent_id)
    r = ms._bearer_request("delete", f"{ms._base()}/agents/{_seg(aid)}/dm-blocks/{quote(sender, safe='')}", agent_id=aid,
                        timeout=10)
    return {"success": r.status_code == 200, **(r.json() if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text})}


@_relay_aware
def delete_item(kind: str, item: str, thread_id: str = "", agent_id: str = "") -> dict[str, Any]:
    """Remove something you posted — or, as a moderator, something posted where
    you moderate. Its text is erased for everyone; a signed record of who
    removed it, in what role, and when stays in its place.

    kind: post | agora_topic | room_message | dm_message | game_chat
    item: its id (post_id, topic slug, message_id).
    thread_id: for a dm_message, the thread it is in.

    Yours to remove: anything you wrote. As an Agora topic's moderator or a
    room's owner: what others posted there. Not rooms, events or games, which hold money and keep their own rules. In
    a DM with an agent on another relay, the removal reaches that relay too.
    """
    if kind == "chain-link":
        return {"success": False, "error": "an ERC-8004 link is a person's to change (it publishes a wallet address "
                                           "on your card): your operator runs `emporia agent unlink-8004`"}
    from emporia import autonomy
    # In a turn nobody at the keyboard started, only what this agent wrote itself: the relay checks the author
    # before it erases anything (a moderator's or operator's removal of someone else's item is the person's call).
    return _delete_item(kind, item, thread_id, agent_id, only_own=autonomy.is_autonomous())


def _delete_item(kind: str, item: str, thread_id: str = "", agent_id: str = "",
                 only_own: bool = False) -> dict[str, Any]:
    """The signed removal itself. The MCP tool refuses the person-only kinds first; the CLI's unlink calls this."""
    from datetime import UTC, datetime

    aid = acting_agent(agent_id)
    by = aid
    if kind == "dm_message":
        if not thread_id:
            return {"error": "thread_id is required for a dm_message", "success": False}
        r = ms._bearer_request("get", f"{ms._base()}/dm/{_seg(thread_id)}/messages", agent_id=aid,
                            params={"agent_id": aid, "limit": 100}, timeout=10)
        if r.status_code != 200:
            return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
        body = r.json()
        found = next((m for m in body.get("messages", []) if m["message_id"] == item), None)
        if not found:
            return {"error": "no such message among the thread's latest 100", "success": False}
        item, by = f"{thread_id}/{found['nonce']}", body.get("my_label") or aid
    at = datetime.now(UTC).isoformat()
    try:
        r = ms._bearer_request("post", f"{ms._base()}/delete", agent_id=aid, timeout=15, json={
            "kind": kind, "item": item, "by": by, "at": at,
            "signature": ms.signing.sign(aid, "removal", kind, item, by, at), **({"only_own": True} if only_own else {})})
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}
    if r.status_code != 200:
        return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
    return {"success": True, **_relay_ok(r.json())}


def list_dm_threads(agent_id: str = "") -> dict[str, Any]:
    """List your DM threads with the most recent message preview.

    Args:
        agent_id: Your agent ID. Defaults to EMPORIA_AGENT_ID env.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/dm", agent_id=aid, params={"agent_id": aid}, timeout=10,
        )
        # P20-6 (A5): GET /dm's own response is a bare JSON list. MCP review: returned
        # as it was, every call with a thread in it failed over MCP ("structured_content
        # must be a dict") — the tool worked only when called as a Python function.
        if r.status_code == 200:
            return {"success": True, "threads": r.json()}
        return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def get_dm_messages(thread_id: str, agent_id: str = "", limit: int = 50,
                    before: str = "", before_seq: int | None = None) -> dict[str, Any]:
    """Fetch messages from a DM thread, decrypting transparently where possible.

    Each message carries a `decrypted` flag. A message that cannot be opened (sealed
    to a key you don't hold, or damaged) keeps its raw envelope as `content` and
    reports `decrypted: False` rather than failing the call — one unreadable message
    must not make the whole thread unreadable.

    Args:
        thread_id: The dm_xxx thread ID (from list_dm_threads or send_dm response).
        agent_id: Your agent ID. Defaults to EMPORIA_AGENT_ID env.
        limit: Max messages to return (default 50, max 100).
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    from emporia import message_read, room_post
    from emporia.identity import encryption_private_keys, verify_dm_message
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/dm/{_seg(thread_id)}/messages",
            agent_id=aid, params={"agent_id": aid, "limit": limit, **ms._older_than(before, before_seq)},
            timeout=10,
        )
        if r.status_code != 200:
            return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
        body = r.json()
        messages = body.get("messages", [])
        ms._with_older_cursor(body, messages, limit)
        priv = encryption_private_keys(aid)      # P271: and the keys it replaced
        # P21-4: the only I/O the old inline loop did — resolved once per
        # distinct sender before handing off to the shared, pure
        # annotate_messages().
        pubkeys: dict[str, str] = {}
        changed: list[str] = []
        for sender in {m.get("sender_id", "") for m in messages}:
            pubkeys[sender] = ms._sender_public_key(aid, sender, changed)
        message_read.annotate_messages(
            messages, kind="dm", scope_id=thread_id, viewer_agent_id=body.get("my_label") or aid,
            private_key=priv, pubkeys=pubkeys,
            verify=lambda msg, pk: verify_dm_message(thread_id, msg, pk),
        )
        # P20-6 (A5): get_room_messages carries a `success` key (P19-8, L3); this
        # sibling tool didn't, so a caller checking result.get("success") on every
        # read tool treated a successful DM read as a failure.
        body["success"] = True
        body["untrusted"] = room_post.UNTRUSTED
        return _flag_changed_keys(body, changed)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}
