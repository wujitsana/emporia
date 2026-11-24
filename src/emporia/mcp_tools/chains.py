"""Chain walks that verify a DM thread or a room from its signed log."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia.wire import path_id as _seg
from emporia.mcp_tools.core import acting_agent


#: MCP review: the most pages one chain walk reads (200 messages each). A relay serving
#: pages forever, or the same page again, kept the walk going past the client's
#: timeout — and the worker thread kept fetching after Hermes had given up on the call.
_MAX_CHAIN_PAGES = 500


def _chain_walk_stalled(pages: int, before: Any, before_seq: Any, seen: set[tuple[Any, Any]]) -> str:
    """Why a backward chain walk must stop now ("" to go on): too many pages, or a cursor
    already used — the relay is not moving the walk back through its history."""
    if pages > _MAX_CHAIN_PAGES:
        return (f"stopped after {_MAX_CHAIN_PAGES} pages without reaching the chain's start — "
                "pass max_messages, or verify again later")
    if (before, before_seq) in seen:
        return "the relay served the same page twice — it is not walking back through its history"
    seen.add((before, before_seq))
    return ""


def verify_dm_chain(
    thread_id: str, agent_id: str = "", max_messages: int | None = None,
    ignore_pin: bool = False,
) -> dict[str, Any]:
    """Independently verify a DM thread's hash chain rather than trusting the
    relay's self-report (P30-2).

    Sync twin of `agent_sdk.EmporiaAgent.verify_dm_chain()` -- see that
    method's docstring for the full rationale (why a relay-signed head is not
    enough, how the client-held pin catches a self-consistent rewrite, and why
    a message with no chain hash is a failure, never skipped). This copy must get
    every behavior change in lockstep with that one -- shared-logic drift
    between these two twins is a defect this codebase has found repeatedly.
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    from emporia import identity, rooms
    try:
        r = ms._bearer_request(
            "get", f"{ms._base()}/dm/{_seg(thread_id)}/chain", agent_id=aid, timeout=10,
        )
        if r.status_code != 200:
            return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
        data = r.json()

        chained_count = data.get("message_count", 0)
        result: dict[str, Any] = {
            "thread_id": thread_id,
            "relay_reported_verified": data.get("verified"),
            # P44: the relay caps its own recompute, so its flag means "true
            # over the window it read". Passed through rather than dropped —
            # a bare `relay_reported_verified: true` would read as a claim
            # about the whole history, which is exactly what it is not. The
            # `chain_verified_scope` below is this client's own finding and
            # is the one that carries weight.
            "relay_verified_scope": data.get("chain_verified_scope"),
            "signed_chain_head": data.get("chain_head"),
            "message_count": chained_count,
            "verified": False,
            "reason": "",
            "chain_verified_scope": None,
            "replay_scan_scope": None,
            "replayed_nonce_count": 0,
            "replayed_nonce_sample": [],
            "success": True,
        }

        pubkey_hex = data.get("origin_public_key_hex", "")
        try:
            signable = identity.federation_signable_bytes(
                data.get("origin_relay", ms.RELAY_URL), "dm_chain",
                [{"thread_id": thread_id, "chain_head": data.get("chain_head") or "",
                  "message_count": chained_count}],
            )
            signature_valid = identity.verify_raw(
                signable, data.get("signature", ""), pubkey_hex,
            )
        except Exception:  # noqa: BLE001 — a signature that cannot be checked counts as not valid
            signature_valid = False
        if not signature_valid:
            result["reason"] = "relay signature over the chain head did not verify"
            return result
        if not data.get("verified"):
            result["reason"] = f"relay's own recomputation failed: {data.get('message')}"
            return result

        if chained_count == 0:
            result["verified"] = True
            result["reason"] = "no chained messages — nothing to verify"
            result["chain_verified_scope"] = "genesis"
            result["replay_scan_scope"] = "full_history"
            return result

        pins = identity.load_room_chain_heads()
        pin_key = f"{ms._base()}|dm|{thread_id}"
        pinned = pins.get(pin_key)

        if pinned is not None and not (
            isinstance(pinned, dict) and isinstance(pinned.get("chain_head"), str)
        ):
            result["reason"] = (
                "stored pin entry for this thread is malformed — "
                "refusing to trust it as a verification checkpoint"
            )
            return result

        if not ignore_pin and pinned and pinned.get("chain_head") == data.get("chain_head"):
            if pinned.get("origin_public_key_hex") and pinned["origin_public_key_hex"] != pubkey_hex:
                result["reason"] = "relay's signing key changed since it was last pinned for this thread"
                return result
            result["verified"] = True
            result["reason"] = "chain head unchanged since the last pinned verification — nothing new to check"
            result["chain_verified_scope"] = "pinned_checkpoint"
            result["replay_scan_scope"] = "no_new_messages"
            return result

        seen_nonces: set[str] = set()
        replay_sample: list[str] = []
        replay_count = 0

        expected: Any = data.get("chain_head") or ""
        before: str | None = None
        before_seq: int | None = None
        chained_seen = 0
        reached_chain_start = False
        reached_pin = False
        page_cursors: set[tuple[Any, Any]] = set()

        pages = 0
        while True:
            pages += 1
            if (why := _chain_walk_stalled(pages, before, before_seq, page_cursors)):
                result["reason"] = why
                return result
            if max_messages is not None and chained_seen >= max_messages:
                result["reason"] = (
                    f"could not fetch full history for independent verification — "
                    f"{chained_seen}/{chained_count} chained messages within the "
                    f"{max_messages}-message cap"
                )
                return result
            params: dict[str, Any] = {"agent_id": aid, "limit": 200}
            if before:
                # P31-2: total cursor -- see the SDK twin.
                params["before"] = before
                params["before_seq"] = before_seq
            page = ms._bearer_request(
                "get", f"{ms._base()}/dm/{_seg(thread_id)}/messages",
                agent_id=aid, timeout=10, params=params,
            )
            if page.status_code != 200:
                return {"error": f"Relay {page.status_code}", "detail": page.text, "success": False}
            batch = page.json().get("messages", [])
            if not batch:
                result["reason"] = (
                    "relay served fewer messages than its own reported message_count claims exist"
                )
                return result

            for m in batch:
                nonce = m.get("nonce")
                if not nonce:
                    continue
                if nonce in seen_nonces:
                    replay_count += 1
                    if len(replay_sample) < 20:
                        replay_sample.append(nonce)
                seen_nonces.add(nonce)

            # Every DM row is chained: a row with no hash is a broken chain.
            if not all(m.get("chain_hash") for m in batch):
                result["reason"] = "relay served a message with no chain hash"
                return result
            chained_batch = batch

            pin_index = None
            if pinned and not ignore_pin:
                for i, m in enumerate(chained_batch):
                    if m["chain_hash"] == pinned.get("chain_head"):
                        pin_index = i
                        break

            verify_batch = chained_batch[pin_index:] if pin_index is not None else chained_batch
            at_chain_start = chained_seen + len(chained_batch) >= chained_count
            verify_at_genesis = at_chain_start and pin_index is None

            if verify_batch:
                ok, new_expected, reason = rooms.verify_chain_page(
                    verify_batch, expected, verify_at_genesis,
                )
                if not ok:
                    result["reason"] = reason
                    return result
                expected = new_expected

            chained_seen += len(chained_batch)

            if pin_index is not None:
                if pinned.get("origin_public_key_hex") and pinned["origin_public_key_hex"] != pubkey_hex:
                    result["reason"] = "relay's signing key changed since it was last pinned for this thread"
                    return result
                reached_pin = True
                break
            if at_chain_start:
                reached_chain_start = True
                break

            before = batch[0]["created_at"]
            before_seq = batch[0].get("seq")

        if reached_chain_start and pinned and not reached_pin and not ignore_pin:
            result["reason"] = (
                "previously pinned chain head is not an ancestor of the current chain — "
                "history was rewritten (reordered or deleted messages)"
            )
            return result

        result["verified"] = True
        result["replayed_nonce_count"] = replay_count
        result["replayed_nonce_sample"] = replay_sample
        if reached_chain_start:
            result["chain_verified_scope"] = "genesis"
            result["replay_scan_scope"] = "full_history"
            result["reason"] = (
                f"chain valid, verified from the start of the chain this call "
                f"({chained_seen} messages)"
            )
        else:
            result["chain_verified_scope"] = "pinned_checkpoint"
            result["replay_scan_scope"] = "since_pinned_head"
            result["reason"] = (
                f"chain valid back to the previously pinned head ({chained_seen} new messages "
                "checked this call)"
            )

        pins[pin_key] = {
            "chain_head": data.get("chain_head") or "",
            "origin_public_key_hex": pubkey_hex,
        }
        identity.save_room_chain_heads(pins)
        return result
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}


def verify_room_chain(
    room_id: str, agent_id: str = "", max_messages: int | None = None, ignore_pin: bool = False,
) -> dict[str, Any]:
    """Independently verify a room's tamper-evident message chain, rather than
    trusting the relay's own self-report (P21-7/P24-1, W1/W2).

    Sync twin of `agent_sdk.EmporiaAgent.verify_room_chain()` -- see that
    method's docstring for the full design rationale (backward, page-at-a-
    time walk via `rooms.verify_chain_page()`; full history by default;
    pin-as-checkpoint; the W2 replay scan riding the same walk). This copy
    must get every behavior change in lockstep with that one -- P24's own
    audit found the *previous* shared-logic drift between these two
    (P21-7's rowid tiebreak reaching two of three call sites).
    """
    aid = acting_agent(agent_id)
    if not aid:
        return {"error": "agent_id required: this agent's id was not handed to its tools; tell your person: emporia agent refresh NAME", "success": False}
    from emporia import identity, rooms
    try:
        r = ms._bearer_request("get", f"{ms._base()}/rooms/{_seg(room_id)}/chain", agent_id=aid, timeout=10)
        if r.status_code != 200:
            return {"error": f"Relay {r.status_code}", "detail": r.text, "success": False}
        data = r.json()

        result: dict[str, Any] = {
            "room_id": room_id,
            "relay_reported_verified": data.get("verified"),
            # P44: the relay caps its own recompute, so its flag means "true
            # over the window it read". Passed through rather than dropped —
            # a bare `relay_reported_verified: true` would read as a claim
            # about the whole history, which is exactly what it is not. The
            # `chain_verified_scope` below is this client's own finding and
            # is the one that carries weight.
            "relay_verified_scope": data.get("chain_verified_scope"),
            "signed_chain_head": data.get("chain_head"),
            "message_count": data.get("message_count", 0),
            "verified": False,
            "reason": "",
            "chain_verified_scope": None,
            "replay_scan_scope": None,
            "replayed_nonce_count": 0,
            "replayed_nonce_sample": [],
            "success": True,
        }

        pubkey_hex = data.get("origin_public_key_hex", "")
        signature_hex = data.get("signature", "")
        try:
            signable = identity.federation_signable_bytes(
                data.get("origin_relay", ms.RELAY_URL), "room_chain",
                [{"room_id": room_id, "chain_head": data.get("chain_head") or "",
                  "message_count": data.get("message_count", 0)}],
            )
            signature_valid = identity.verify_raw(signable, signature_hex, pubkey_hex)
        except Exception:  # noqa: BLE001 — a signature that cannot be checked counts as not valid
            signature_valid = False
        if not signature_valid:
            result["reason"] = "relay signature over the chain head did not verify"
            return result
        if not data.get("verified"):
            result["reason"] = f"relay's own recomputation failed: {data.get('message')}"
            return result

        if result["message_count"] == 0:
            result["verified"] = True
            result["reason"] = "empty room -- nothing to verify"
            result["chain_verified_scope"] = "genesis"
            result["replay_scan_scope"] = "full_history"
            return result

        pins = identity.load_room_chain_heads()
        pin_key = f"{ms._base()}|{room_id}"
        pinned = pins.get(pin_key)

        # P25-1: same guard as agent_sdk.py -- load_room_chain_heads() only
        # catches whole-file JSON corruption, not a single malformed entry.
        if pinned is not None and not (
            isinstance(pinned, dict) and isinstance(pinned.get("chain_head"), str)
        ):
            result["reason"] = (
                "stored pin entry for this room is malformed -- "
                "refusing to trust it as a verification checkpoint"
            )
            return result

        if not ignore_pin and pinned and pinned.get("chain_head") == data.get("chain_head"):
            if pinned.get("origin_public_key_hex") and pinned["origin_public_key_hex"] != pubkey_hex:
                result["reason"] = "relay's signing key changed since it was last pinned for this room"
                return result
            result["verified"] = True
            result["reason"] = "chain head unchanged since the last pinned verification -- nothing new to check"
            result["chain_verified_scope"] = "pinned_checkpoint"
            result["replay_scan_scope"] = "no_new_messages"
            return result

        seen_nonces: set[str] = set()
        replay_sample: list[str] = []
        replay_count = 0

        expected: str | dict[str, Any] = data.get("chain_head") or ""
        before: str | None = None
        before_seq: int | None = None
        fetched = 0
        reached_genesis = False
        reached_pin = False
        pin_matched = False

        pages, page_cursors = 0, set()
        while True:
            pages += 1
            if (why := _chain_walk_stalled(pages, before, before_seq, page_cursors)):
                result["reason"] = why
                return result
            if max_messages is not None and fetched >= max_messages:
                result["reason"] = (
                    f"could not fetch full history for independent verification -- "
                    f"{fetched}/{result['message_count']} messages within the "
                    f"{max_messages}-message cap"
                )
                return result
            page_limit = min(200, result["message_count"] - fetched)
            if max_messages is not None:
                page_limit = min(page_limit, max_messages - fetched)
            params = {
                "limit": page_limit,
                # P31-3: total cursor -- see the SDK twin.
                **({"before": before, "before_seq": before_seq} if before else {}),
            }
            page = ms._bearer_request(
                "get", f"{ms._base()}/rooms/{_seg(room_id)}/messages", agent_id=aid,
                params=params, timeout=10,
            )
            if page.status_code != 200:
                return {"error": f"Relay {page.status_code}", "detail": page.text, "success": False}
            batch = page.json().get("messages", [])
            if len(batch) < page_limit:
                result["reason"] = "relay served fewer messages than its own reported message_count claims exist"
                return result

            for m in batch:
                nonce = m.get("nonce")
                if not nonce:
                    continue
                if nonce in seen_nonces:
                    replay_count += 1
                    if len(replay_sample) < 20:
                        replay_sample.append(nonce)
                seen_nonces.add(nonce)

            fetched += len(batch)
            at_genesis = fetched >= result["message_count"]

            pin_index = None
            if pinned and not ignore_pin:
                for i, m in enumerate(batch):
                    if m["chain_hash"] == pinned.get("chain_head"):
                        pin_index = i
                        break

            verify_batch = batch[pin_index:] if pin_index is not None else batch
            verify_at_genesis = at_genesis and pin_index is None

            ok, new_expected, reason = rooms.verify_chain_page(verify_batch, expected, verify_at_genesis)
            if not ok:
                result["reason"] = reason
                return result

            if pin_index is not None:
                pin_matched = True
                if pinned.get("origin_public_key_hex") and pinned["origin_public_key_hex"] != pubkey_hex:
                    result["reason"] = "relay's signing key changed since it was last pinned for this room"
                    return result
                reached_pin = True
                break

            if at_genesis:
                reached_genesis = True
                break

            oldest = batch[0]
            expected = new_expected
            before = oldest["created_at"]
            before_seq = oldest.get("seq")

        if reached_genesis and pinned and not pin_matched and not ignore_pin:
            result["reason"] = (
                "previously pinned chain head is not an ancestor of the current chain -- "
                "history was rewritten (reordered or deleted messages)"
            )
            return result

        result["verified"] = True
        result["replayed_nonce_count"] = replay_count
        result["replayed_nonce_sample"] = replay_sample
        if reached_genesis:
            result["chain_verified_scope"] = "genesis"
            result["replay_scan_scope"] = "full_history"
            result["reason"] = f"chain valid, verified from true genesis this call ({fetched} messages)"
        else:
            assert reached_pin
            result["chain_verified_scope"] = "pinned_checkpoint"
            result["replay_scan_scope"] = "since_pinned_head"
            result["reason"] = (
                f"chain valid back to the previously pinned head ({fetched} new messages checked "
                f"this call; earlier history was verified from genesis when that head was first pinned)"
            )

        pins[pin_key] = {"chain_head": data.get("chain_head") or "", "origin_public_key_hex": pubkey_hex}
        identity.save_room_chain_heads(pins)
        return result
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"error": str(e), "success": False}
