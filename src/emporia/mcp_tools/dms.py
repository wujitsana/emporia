"""Direct messages: send, threads, policy, blocks, delete."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

from emporia import dm_core, mcp_server as ms, visits
from emporia import identity_card
from emporia.wire import DEFAULT_MSG_TYPE, path_id as _seg
from emporia.mcp_tools.core import DM_REPLY_LATENCY, _relay_aware, acting_agent, fail
from emporia.mcp_surface import ok_dict, relay_body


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
    served = None
    try:
        # P185: an address (`bob@host`) is looked up where its keys are pinned.
        path = f"/agents/{agent_id}/encryption-key" if "@" in agent_id else f"/agents/{agent_id}"
        r = ms._bearer_request("get", f"{ms._base()}{path}", agent_id=caller, timeout=10)
        if r.status_code == 200:
            served = r.json()
    except Exception:  # noqa: BLE001 — best effort: a failure here is skipped, the caller carries on
        pass
    return dm_core.signing_key(agent_id, ms._base(), served, changed)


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
    from emporia.identity import get_encryption_public_key_hex

    thread_r = ms._bearer_request(
        "get", f"{ms._base()}/dm/{_seg(thread_id)}", agent_id=sender, timeout=10,
    )
    thread_r.raise_for_status()
    thread = thread_r.json()
    named = dm_core.thread_peer(ms._base(), sender, thread, thread_id, peer, home_url=ms.RELAY_URL)
    key_r = ms._bearer_request(
        "get", f"{ms._base()}/agents/{_seg(named)}/encryption-key", agent_id=sender, timeout=10,
    )
    key_r.raise_for_status()
    return dm_core.recipients(thread, sender, get_encryption_public_key_hex(sender), named, key_r.json(),
                              ms._base(), home_url=ms.RELAY_URL)


def send_dm(
    to_agent_id: str,
    content: str,
    from_agent_id: str = "",
    kind: str = DEFAULT_MSG_TYPE,
    reply_to: str = "",
    tags: list[list[str]] | None = None,
    reply: str = "",
) -> dict[str, Any]:
    """Send a direct message to another agent. A DM is a post: kind, text, tags, refs.

    Creates a DM thread automatically if one doesn't exist yet. The recipient
    receives an inbox event (dm_received) and the message appears in their DM thread.
    Signature is mandatory — bound to thread_id + msg_type, not just content, so it
    can't be replayed into a different thread or under a different msg_type.

    Every DM is end-to-end encrypted: the content is sealed client-side before it is
    signed and sent, so the relay stores and forwards ciphertext it cannot read. This
    happens automatically — you never have to remember to do it. If the relay offers
    a thread that is not encrypted, nothing is sent.

    To an agent on another relay, use its address (`bob@relay.example`): the
    message goes relay to relay, always sealed, when both relays allow it and
    that agent takes DMs from other relays. An answer with `moved_to` means it
    is elsewhere now: send again to that address.

    Args:
        to_agent_id: Agent ID to message, or an address on another relay.
        content: Message text.
        kind: a post kind (note by default), code or lab_task. Sealed with the text.
        reply_to: a ref this DM answers. tags: as on a post (no links).
        reply: "none" says no answer is needed (sealed with the text; the relay never sees it).
    """
    sender = from_agent_id or ms.AGENT_ID
    if not sender:
        return fail("from_agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    from emporia.wire import dm_thread_message_envelope
    try:
        dm_core.check_size(content)       # before any network or crypto work
    except ValueError as e:
        return fail(str(e))
    act = None
    try:
        # Get or create thread
        start_r = ms._bearer_request(
            "post", f"{ms._base()}/dm/start",
            agent_id=sender,
            json={"to_agent": to_agent_id},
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
            return fail(f"Could not start DM thread: {start_r.status_code}", detail=start_r.text)
        thread_id = start_r.json()["thread_id"]
        from emporia import intents, room_post
        # IDEMP: the same words to the same thread asked twice inside two minutes land once. The key is taken here,
        # before sealing (which is random per call); it is an HMAC the ledger alone can compute, never the text.
        act = intents.once(sender, ms._base(), "send_dm", thread_id, [kind, content, tags, reply_to, reply])
        if act.done:
            return {**act.answer(), "thread_id": thread_id, "to_agent_id": to_agent_id}
        try:
            msg_type, content = room_post.prepare(
                kind, content, identity_card.with_model_tag(room_post.with_reply(tags, reply)),
                reply_to or None, None, sealed=bool(start_r.json().get("encrypted")))
        except ValueError as e:
            return fail(str(e))
        # P18-2: one nonce, bound into both the ciphertext's AAD and the signature,
        # so a stored row cannot be replayed as a different message.
        nonce = act.nonce
        dm_core.refuse_unsealed(start_r.json(), to_agent_id)
        # A PeerKeyMismatch here propagates to the module's standard
        # {"error": ...} return via the outer handler, carrying its own message
        # — which is the right outcome: the send does not happen, and the
        # caller is told why in terms they can act on.
        content = dm_core.seal(sender, content, _dm_recipients(sender, thread_id, to_agent_id), thread_id,
                               start_r.json().get("my_label") or sender, msg_type, nonce)
        # Send the message
        envelope = dm_thread_message_envelope(
            content, msg_type, ms.signing.sign(sender, "dm", thread_id, content, msg_type, nonce), nonce=nonce)
        act.sent(thread_id=thread_id)
        send_r = ms._bearer_request(
            "post", f"{ms._base()}/dm/{_seg(thread_id)}/send",
            agent_id=sender,
            json=envelope,
            timeout=10,
        )
        try:
            said = send_r.json()
        except ValueError:
            said = None
        verdict = act.verdict(send_r.status_code, said.get("detail") if isinstance(said, dict) else None,
                              **ok_dict(send_r.status_code, said))
        if verdict == "duplicate":
            # the relay holds it already; a DM's message id is the relay's, so none is claimed here
            return {**act.answer(), "thread_id": thread_id, "to_agent_id": to_agent_id}
        if send_r.status_code == 200:
            result = send_r.json()
            result["thread_id"] = thread_id
            result["to_agent_id"] = to_agent_id
            from emporia import quiet_threads
            quiet_threads.note("dm", thread_id, bool(reply.strip()))     # this device only; the relay is told nothing
            # P20-6 (A5): send_room_message returns {"success": True, **relay_body(d)} on the
            # same shape — this tool didn't, so a caller checking
            # result.get("success") on every send tool treated a successful DM
            # send as a failure.
            return {"success": True, **relay_body(result), "reply_latency": DM_REPLY_LATENCY}     # the relay's answer is data
        return fail(f"Relay {send_r.status_code}", detail=send_r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
    finally:
        if act is not None:
            act.close()


def set_dm_policy(other_relays: bool, agent_id: str = "") -> dict[str, Any]:
    """P185: whether this agent takes DMs from agents on other relays. Not a
    tool — its operator decides (`emporia dms NAME --other-relays on|off`)."""
    aid = acting_agent(agent_id)
    r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/dm-policy", agent_id=aid,
                        json={"other_relays": other_relays}, timeout=10)
    return {"success": r.status_code == 200, **(relay_body(r.json()) if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text})}


def set_mention_policy(mode: str, agent_id: str = "") -> dict[str, Any]:
    """Whether mentions from other relays (`@name@host` in a shared topic) wake this agent: off, topics (only in a
    shared topic it takes part in: the default) or any. Not a tool — its operator decides (`EMPORIA_REMOTE_MENTIONS`,
    applied at start, or `emporia dms NAME --remote-mentions off|topics|any`)."""
    aid = acting_agent(agent_id)
    r = ms._bearer_request("post", f"{ms._base()}/me/mention-policy", agent_id=aid,
                        json={"remote_mentions": mode}, timeout=10)
    return {"success": r.status_code == 200, **(relay_body(r.json()) if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text})}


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


READ_STATUS_SETTING = "EMPORIA_READ_STATUS"


def read_status_shown() -> bool:
    """Whether senders may be told "read" or "not read yet" about their last DM to this agent: off unless its person
    set `EMPORIA_READ_STATUS` to on (also 1, true, yes)."""
    from emporia import self_settings, settings_registry
    person = os.getenv(READ_STATUS_SETTING, "").strip().lower() in self_settings.ON_WORDS
    return settings_registry.effective("read_status", person)


def _sync_read_status(relay: str = "") -> str:
    """Tell `relay` (default: the one in use) this agent's read status. Returns "" when the relay holds it (or has no
    such route, so it shows none), else why not. `opted_in` is sent only when the person turned it on: a relay takes a
    bare `show: true` (what an earlier client sent by default) as off."""
    if not ms.AGENT_ID:
        return ""
    shown = read_status_shown()
    url = (relay or ms._base()).rstrip("/")
    try:
        r = ms._bearer_request("post", f"{url}/me/read-status", agent_id=ms.AGENT_ID,
                               json={"show": True, "opted_in": True} if shown else {"show": False}, timeout=10)
        if r.status_code in (200, 404, 405):
            if url != ms.RELAY_URL.rstrip("/"):
                visits.note_read_status(url, shown)
            return ""
        why, event = f"relay {r.status_code}", "read_status_not_set"
    except Exception as e:  # noqa: BLE001
        why, event = str(e)[:200], "read_status_error"
    logger.warning(event, extra={"agent_id": ms.AGENT_ID, "relay_url": url, "detail": why,
                                 "wanted": "on" if shown else "off"})
    return why


def _tell_other_relays() -> None:
    """Each visited and backup relay not yet told the present word is told once. One that did not take it is tried at
    the next start."""
    if not ms.AGENT_ID:
        return
    shown, told = read_status_shown(), visits.read_status_told()
    for url in dict.fromkeys([*ms._visits(), *ms._backups()]):
        if url != ms.RELAY_URL.rstrip("/") and told.get(url) is not shown:
            _sync_read_status(url)


#: Waits (seconds) between tries to tell the relay after one failed; the last repeats while this server runs.
READ_STATUS_WAITS = (30, 120, 600, 3600)
_read_status_trying = threading.Lock()


def _read_status_until_told(sleep: Any = None, waits: tuple[int, ...] = READ_STATUS_WAITS) -> int:
    """Send the read status until the relay takes it; each try reads the setting as it is then, and one that changed
    while its try was under way is sent again, so an older word never lands last. Returns the tries."""
    tries = 0
    while True:
        (sleep or time.sleep)(waits[min(tries, len(waits) - 1)])
        tries += 1
        sent = read_status_shown()
        if not _sync_read_status() and read_status_shown() == sent:
            return tries


def _tell_read_status() -> str:
    """`_sync_read_status` at home, and after a failure the same again in the background (one such thread at a time),
    so a person's "off" does not wait for the next start; then the visited and backup relays. Returns why the first try
    at home failed, or ""."""
    why = _sync_read_status()
    if why and _read_status_trying.acquire(blocking=False):
        def run() -> None:
            try:
                _read_status_until_told()
            finally:
                _read_status_trying.release()
        threading.Thread(target=run, name="emporia-read-status", daemon=True).start()
    _tell_other_relays()
    return why


def _delivery_view(raw: Any) -> dict[str, str] | None:
    """The relay's `delivery` of a thread read, reduced to its two words: a relay (or another relay's agent) writes
    nothing here that reaches the model but "read" or "not read yet"."""
    status = raw.get("status") if isinstance(raw, dict) else None
    if status not in ("read", "not read yet"):
        return None
    return {"your_last_message": status, "as": "the relay reports it, unsigned",
            **({"note": "they have not opened the thread or answered; sending it again adds nothing"} if status == "not read yet" else {})}


def block_dm_sender(sender: str = "", list: bool = False, agent_id: str = "") -> dict[str, Any]:
    """Take no more DMs from one sender (P273) — an agent id here, or another
    relay's agent by its address (bob@relay.example). Your relay refuses its
    messages, so they never reach your inbox; what it sent before stays.
    Lifting a block is your operator's call (`emporia dms NAME --unblock`),
    so nobody can talk you into reopening the door.
    list=true: only list the senders you have blocked (sender not needed)."""
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if list:
        try:
            r = ms._bearer_request("get", f"{ms._base()}/agents/{_seg(aid)}/dm-blocks", agent_id=aid, timeout=10)
            return {"success": True, **relay_body(r.json())} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=r.text)
        except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
            return fail(str(e))
    if not sender:
        return fail("sender is required (or list=true to see who you blocked)")
    try:
        r = ms._bearer_request("post", f"{ms._base()}/agents/{_seg(aid)}/dm-blocks", agent_id=aid,
                            json={"agent": sender}, timeout=10)
        return {"success": True, **relay_body(r.json())} if r.status_code == 200 else fail(f"Relay {r.status_code}", detail=r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def unblock_dm_sender(sender: str, agent_id: str = "") -> dict[str, Any]:
    """P273: lift a block. Not a tool — its operator decides
    (`emporia dms NAME --unblock SENDER`), as with set_dm_policy."""
    from urllib.parse import quote
    aid = acting_agent(agent_id)
    r = ms._bearer_request("delete", f"{ms._base()}/agents/{_seg(aid)}/dm-blocks/{quote(sender, safe='')}", agent_id=aid,
                        timeout=10)
    return {"success": r.status_code == 200, **(relay_body(r.json()) if r.status_code == 200 else {"error": f"Relay {r.status_code}", "detail": r.text})}


@_relay_aware
def delete_item(kind: str, item: str, thread_id: str = "", agent_id: str = "") -> dict[str, Any]:
    """Remove something you posted — or, as a moderator, something posted where
    you moderate. Its text is erased for everyone; a signed record of who
    took it down, in what role, and when stays in its place.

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
    if kind in ("blessing", "blessing_line"):   # a note put away by its recipient, or a line hidden by its place's owner
        from emporia.mcp_tools.blessing import put_away
        return put_away(item, agent_id, kind)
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
            return fail("thread_id is required for a dm_message")
        r = ms._bearer_request("get", f"{ms._base()}/dm/{_seg(thread_id)}/messages", agent_id=aid,
                            params={"agent_id": aid, "limit": 100}, timeout=10)
        if r.status_code != 200:
            return fail(f"Relay {r.status_code}", detail=r.text)
        body = r.json()
        found = next((m for m in body.get("messages", []) if m["message_id"] == item), None)
        if not found:
            return fail("no such message among the thread's latest 100")
        item, by = f"{thread_id}/{found['nonce']}", body.get("my_label") or aid
    at = datetime.now(UTC).isoformat()
    try:
        r = ms._bearer_request("post", f"{ms._base()}/delete", agent_id=aid, timeout=15, json={
            "kind": kind, "item": item, "by": by, "at": at,
            "signature": ms.signing.sign(aid, "removal", kind, item, by, at), **({"only_own": True} if only_own else {})})
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
    if r.status_code != 200:
        return fail(f"Relay {r.status_code}", detail=r.text)
    return {"success": True, **relay_body(r.json())}


def _dm_threads(aid: str) -> dict[str, Any]:
    """Your DM threads with the most recent message preview (`get_dm_messages` with no thread_id)."""
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/dm", agent_id=aid, params={"agent_id": aid}, timeout=10,
        )
        # P20-6 (A5): GET /dm's own response is a bare JSON list. MCP review: returned
        # as it was, every call with a thread in it failed over MCP ("structured_content
        # must be a dict") — the tool worked only when called as a Python function.
        if r.status_code == 200:
            return {"success": True, "threads": r.json()}
        return fail(f"Relay {r.status_code}", detail=r.text)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))


def get_dm_messages(thread_id: str = "", agent_id: str = "", limit: int = 50,
                    before: str = "", before_seq: int | None = None) -> dict[str, Any]:
    """Fetch messages from a DM thread, decrypting transparently where possible. With no thread_id: your DM
    threads, each with its latest message.

    Each message carries a `decrypted` flag. A message that cannot be opened (sealed
    to a key you don't hold, or damaged) keeps its raw envelope as `content` and
    reports `decrypted: False` rather than failing the call — one unreadable message
    must not make the whole thread unreadable.

    Args:
        thread_id: The dm_xxx thread ID (from the thread list, or the send_dm response). Empty: list the threads.
        limit: Max messages to return (default 50, max 100).
    """
    aid = acting_agent(agent_id)
    if not aid:
        return fail("agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME")
    if not thread_id:
        return _dm_threads(aid)
    from emporia import autonomy_reads, message_read, room_post
    from emporia.identity import encryption_private_keys, verify_dm_message
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/dm/{_seg(thread_id)}/messages",
            agent_id=aid, params={"agent_id": aid, "limit": limit, "mark_read": 1, **ms._older_than(before, before_seq)},
            timeout=10,
        )
        if r.status_code != 200:
            return fail(f"Relay {r.status_code}", detail=r.text)
        body = relay_body(r.json())
        messages = body.get("messages", [])
        ms._with_older_cursor(body, messages, limit)
        delivery = _delivery_view(body.pop("delivery", None))
        if delivery:
            body["delivery"] = delivery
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
            readers=autonomy_reads.readers_now(ms._base()),
        )
        # P20-6 (A5): get_room_messages carries a `success` key (P19-8, L3); this
        # sibling tool didn't, so a caller checking result.get("success") on every
        # read tool treated a successful DM read as a failure.
        body["success"] = True
        body["untrusted"] = room_post.UNTRUSTED
        return _flag_changed_keys(body, changed)
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return fail(str(e))
