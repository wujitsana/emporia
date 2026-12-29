"""The federation pull side, moved out of `relay_server`.

Fetching a linked relay's signed feeds (`_fetch_federation_batch`), pulling its pointer posts, card and
log state, dropping rows of relays no longer linked, and the background sync loop. The settings and
state (`_FEDERATION_SYNC_INTERVAL_SECONDS`, `_FEDERATION_SYNC_TASK`, `_CARRIED_PULL_INTERVAL_SECONDS`,
`_FEDERATION_EARLY_SYNC_DELAYS`) stay in `relay_server`, and shared relay state resolves through `rs.`
at call time, as do calls between these functions that tests patch, so a patch on
`relay_server.<name>` still reaches this code; `relay_server` re-exports every name here.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import httpx

from emporia import relay_server as rs
from emporia import relay_state


async def _fetch_federation_batch(url: str, *, client: httpx.AsyncClient | None = None) -> dict:
    """GET a federation feed with the response body capped at
    MAX_FEDERATION_RESPONSE_BYTES, enforced while streaming rather than after a full
    buffer.

    P21-1 (B1): both federation pulls used to call `client.get(url)` then
    `resp.json()` — a non-streaming call already reads the *entire* body into memory
    before returning, so by the time the signature check below got a chance to reject
    an untrusted peer's response, an arbitrarily large body (a hijacked peer URL, or a
    misbehaving one) had already been fully buffered. Content-Length isn't trusted
    alone — chunked transfer can omit or lie about it — so the cap is enforced against
    actual bytes read as they arrive.

    `client` is injectable for tests; the two callers below always let this open (and
    close) its own short-lived client, same as they did before this helper existed.
    """
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=15)
    try:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body.extend(chunk)
                if len(body) > rs.MAX_FEDERATION_RESPONSE_BYTES:
                    raise ValueError(
                        f"peer response exceeds {rs.MAX_FEDERATION_RESPONSE_BYTES} "
                        "bytes — refusing to buffer further"
                    )
            parsed = json.loads(bytes(body))
            # P24-4 (W4): both callers immediately do `data.get(...)` on the return
            # value, outside their own try/except -- valid JSON that isn't an object
            # (a peer serving a bare list/string/number) used to raise AttributeError
            # straight out of _sync_all_federated_peers()'s asyncio.gather(), 500ing
            # the sync endpoint and leaving sibling peer tasks orphaned. Rejecting
            # here, the one chokepoint both pullers already route through, converts
            # it into an ordinary per-peer failure their existing except-and-record
            # path already handles.
            if not isinstance(parsed, dict):
                raise ValueError("peer response is not a JSON object")
            return parsed
    finally:
        if owns_client:
            await client.aclose()


async def _repin_if_rotated(peer_url: str, presented: str) -> bool:
    """P191: a peer presenting a new key keeps its pin only if its history shows
    the pinned key handing over to it, each step signed by the key before."""
    from emporia.identity import follows_rotation
    pinned = rs._FEDERATION_PEER_PUBKEYS.get(peer_url)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            h = (await client.get(f"{peer_url}/health")).json()
    except (httpx.HTTPError, ValueError):
        return False
    if not pinned or h.get("relay_public_key") != presented or not follows_rotation(
            pinned, presented, h.get("relay_key_history") or []):
        return False
    rs._FEDERATION_PEER_PUBKEYS[peer_url] = presented
    rs.save_federation_peer_pubkeys(rs._FEDERATION_PEER_PUBKEYS)
    relay_state.logger.info("federation_peer_key_rotated", extra={"peer_url": peer_url})
    return True


async def _pull_federated_posts(peer_url: str) -> int:
    """Pull the pointer posts a linked relay's agents wrote, and keep those whose agent signature checks.

    Only `pointer` posts travel. The batch must be signed by the peer's own relay key (pinned on the
    first good pull; a later key must follow from the pinned one by a signed rotation, or the batch is
    refused as a possible URL hijack), must name the relay it was fetched from, and each post must carry
    its agent's own signature, key log and the origin it names (`wire.post_verdict`): the batch
    signature says which relay sent it, a separate fact. Nothing a post points at is fetched.
    """
    peer_url = rs.normalize_peer_url(peer_url)  # N13-2 (R2): one identity for this peer
    try:
        data = await rs._fetch_federation_batch(f"{peer_url}/federation/v1/posts")
    except Exception as e:  # noqa: BLE001 — the failure is kept as the reason in the result
        why = str(e)
        try:    # an older relay has no posts feed: say which protocol it runs rather than that a path is missing
            from emporia import fetch
            old = rs._old_protocol((await fetch.request("GET", f"{peer_url}/relay/card", timeout=10)).json())
            why = f"refused: {old}" if old else why
        except Exception:  # noqa: BLE001
            pass
        rs._FEDERATION_LAST_SYNC[peer_url] = {
            "ok": False, "imported": 0, "error": why, "synced_at": datetime.now(UTC).isoformat()}
        return 0

    origin = data.get("origin_relay", peer_url)
    posts = data.get("posts", [])
    pubkey_hex = data.get("origin_public_key_hex", "")
    signature_hex = data.get("signature", "")

    def _reject(reason: str) -> int:
        rs._FEDERATION_LAST_SYNC[peer_url] = {
            "ok": False, "imported": 0, "error": reason, "synced_at": datetime.now(UTC).isoformat()}
        return 0

    if not pubkey_hex or not signature_hex or not isinstance(posts, list):
        return _reject("peer response is unsigned — refusing to import (upgrade the peer relay)")
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex)).verify(
            bytes.fromhex(signature_hex),
            rs.federation_signable_bytes(origin, "posts", posts),
        )
    except Exception:  # noqa: BLE001 — any verification failure rejects the batch
        return _reject("signature verification failed — batch may be tampered or corrupt")

    # A peer speaks only for itself: the origin it names must be the URL it was linked and fetched at.
    if rs.normalize_peer_url(origin) != peer_url:
        return _reject(f"the feed names {origin!r} as its origin, not the relay linked as {peer_url!r}")

    rs._ensure_federation_pins_loaded()
    pinned = rs._FEDERATION_PEER_PUBKEYS.get(peer_url)
    if pinned and pinned != pubkey_hex and await rs._repin_if_rotated(peer_url, pubkey_hex):
        pinned = pubkey_hex
    if pinned and pinned != pubkey_hex:
        return _reject(
            f"peer key mismatch — pinned {pinned[:12]}..., got {pubkey_hex[:12]}... "
            "(possible URL hijack; remove from FEDERATED_RELAYS and re-add to re-pin deliberately)"
        )
    if pinned is None:
        rs._FEDERATION_PEER_PUBKEYS[peer_url] = pubkey_hex
        rs.save_federation_peer_pubkeys(rs._FEDERATION_PEER_PUBKEYS)

    # Skip our own relay, by key as well as URL, to prevent loops.
    if rs.normalize_peer_url(origin) == rs.normalize_peer_url(rs.RELAY_BASE_URL) or pubkey_hex == rs.get_relay_public_key_hex():
        rs._FEDERATION_LAST_SYNC[peer_url] = {
            "ok": True, "imported": 0, "note": "skipped — peer reported our own relay as origin",
            "synced_at": datetime.now(UTC).isoformat()}
        return 0

    # N13-3 (R3): cap what we accept, after the signature (which covers the whole list) is checked.
    peer_batch_size = len(posts)
    if peer_batch_size > rs._MAX_LIMIT:
        posts = posts[:rs._MAX_LIMIT]

    from emporia.wire import post_verdict

    imported = 0
    refused: dict[str, int] = {}
    kept: set[str] = set()
    for post in posts:
        if not isinstance(post, dict) or not post.get("post_id"):
            continue
        why = post_verdict(post, rs.verify)
        if not why and post.get("origin_relay") != origin:
            why = "it was posted on another relay than the one serving it"
        if not why and (post.get("kind") != "pointer" or post.get("topic") or post.get("reply_to")):
            why = "only pointer posts travel between relays"
        if why:
            refused[why] = refused.get(why, 0) + 1
            continue
        try:
            # N12-6: untrusted external text landing in a store the dashboard renders.
            await rs._assert_payload_safe_counted({"text": post["text"], "label": post.get("label", ""),
                                                "tags": post.get("tags") or []})
        except Exception:  # noqa: BLE001 — best effort: a failure here is skipped, the caller carries on
            continue
        from emporia.addresses import address, host_of
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            # Ownership (P83/P87): a peer may refresh only the rows it served before, never a local one.
            existing = conn.execute("SELECT rowid AS n, federated_from, is_copy FROM posts WHERE post_id = ?",
                                    (post["post_id"],)).fetchone()
            if existing and (existing["federated_from"] != peer_url or existing["is_copy"]):
                refused["its id is already taken here"] = refused.get("its id is already taken here", 0) + 1
                continue
            conn.execute(
                "INSERT OR REPLACE INTO posts (rowid, post_id, author_id, author_stable_id, author_public_key_hex, "
                "origin_relay, federated_from, nonce, kind, label, text, tags_json, topic, reply_to, quote_of, "
                "at, signature, key_log_json, is_deleted, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,?,"
                "?,?,?,0,?)",
                (existing and existing["n"], post["post_id"], address(str(post.get("author_id") or ""), host_of(origin)), post["author_stable_id"],
                 str(post["author_public_key_hex"]).lower(), origin, peer_url, post["nonce"], "pointer",
                 post.get("label") or "", post["text"], json.dumps(post.get("tags") or []),
                 post.get("quote_of"), post["at"], post["signature"], json.dumps(post.get("key_log") or []),
                 datetime.now(UTC).isoformat()))
        imported += 1
        kept.add(post["post_id"])
    # The batch is the peer's whole current list: a post it no longer sends was withdrawn there.
    if peer_batch_size <= rs._MAX_LIMIT:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            # pointer posts only: a topic post carried from this relay (topic set) is the shared-topic pull's, which
            # keeps its own cursor and removal markers
            for r in conn.execute("SELECT post_id FROM posts WHERE federated_from = ? AND is_copy = 0 AND topic IS NULL",
                                  (peer_url,)).fetchall():
                if r["post_id"] not in kept:
                    conn.execute("DELETE FROM posts WHERE post_id = ? AND federated_from = ?",
                                 (r["post_id"], peer_url))
    sync_record: dict[str, Any] = {
        "ok": True, "imported": imported, "origin_relay": origin,
        "synced_at": datetime.now(UTC).isoformat(),
    }
    if peer_batch_size > rs._MAX_LIMIT:
        sync_record["truncated"] = True
        sync_record["peer_batch_size"] = peer_batch_size
    if refused:
        sync_record["refused"] = sum(refused.values())
        sync_record["refused_why"] = refused
    if note := (rs._FEDERATION_LAST_SYNC.get(peer_url) or {}).get("protocol_note"):
        sync_record["protocol_note"] = note       # kept until the card is read again, so a DM is not sent meanwhile
    rs._FEDERATION_LAST_SYNC[peer_url] = sync_record
    return imported


async def _sync_all_federated_peers() -> dict[str, int]:
    """Pull pointer posts from every configured peer, concurrently.

    P23-3: used to be a `for peer in FEDERATED_RELAYS: await ...` loop -- the pullers
    already catch and record per-peer failures into `_FEDERATION_LAST_SYNC`
    rather than raising, so a bad peer never crashed the loop, it just serialized
    everyone behind its own `_fetch_federation_batch` timeout (15s) needlessly.
    `asyncio.gather` here cuts worst-case wall time from O(peers) to
    O(slowest peer) since each peer's own error handling already isolates
    failures -- nothing about correctness changes, only how long it takes.
    Shared by the manual `POST /gaming/v1/federate/sync` endpoint and the
    periodic `_federation_sync_loop()` below.

    P24-4 (W4): that "already catch and record" claim was wrong once -- a peer
    serving valid-but-non-dict JSON raised past both pullers' own try/except
    (closed at the source in `_fetch_federation_batch()` now), and an
    uncaught exception from a bare `asyncio.gather()` propagates immediately,
    leaving every other still-running peer task orphaned: cancelled by
    nothing, still mutating `_FEDERATION_LAST_SYNC`/the DB after this
    function's caller has already received (and reported) a failure. Belt and
    braces: `return_exceptions=True` so one peer's surprise can never again
    take the whole fan-out down or abandon its siblings mid-flight, on top of
    (not instead of) fixing the currently-known escape at its source.
    """
    peers = list(rs.FEDERATED_RELAYS)
    rs.drop_unlinked_federated_rows()
    async def _pull_peer(peer: str) -> int:
        imported = await rs._pull_federated_posts(peer)
        # P291: then what it runs, from its card signed by the key the posts pinned —
        # what is kept from it below, and what is offered to it, follows that
        try:
            await rs._pull_peer_modules(rs.normalize_peer_url(peer))
        except Exception:  # noqa: BLE001 - logged through relay_state.logger
            relay_state.logger.exception("federation_modules_pull_raised_unexpectedly", extra={"peer_url": peer})
        try:   # shared topics: carry what this relay carries from it
            from emporia import shared_topics
            await shared_topics.pull_peer(peer)
        except Exception:  # noqa: BLE001 - logged through relay_state.logger
            relay_state.logger.exception("shared_topics_pull_raised_unexpectedly", extra={"peer_url": peer})
        try:   # P281: and its log's state, checked against the one kept from last time
            if rs.peer_runs(peer, "log") is False:
                rs._note_peer_log_off(rs.normalize_peer_url(peer))
            else:
                await asyncio.to_thread(rs._check_peer_log, rs.normalize_peer_url(peer))
        except Exception:  # noqa: BLE001 - logged through relay_state.logger
            relay_state.logger.exception("federation_log_check_raised_unexpectedly", extra={"peer_url": peer})
        return imported

    pull_results = await asyncio.gather(*(_pull_peer(p) for p in peers), return_exceptions=True)

    def _coerce(results: list) -> dict[str, int]:
        counts: dict[str, int] = {}
        for peer, result in zip(peers, results, strict=False):
            if isinstance(result, BaseException):
                relay_state.logger.error(
                    "federation_sync_peer_raised_unexpectedly",
                    extra={"peer_url": peer}, exc_info=result,
                )
                counts[peer] = 0
            else:
                counts[peer] = result
        return counts

    return _coerce(pull_results)


async def _pull_peer_modules(peer_url: str) -> dict[str, Any] | None:
    """P291: read a linked relay's signed card and keep what it runs. Believed only
    when signed by the key this relay pinned for it; otherwise nothing is kept
    and the peer is treated as before (`peer_runs` → None). Then:

    * whether it links back (federation, both ways) goes in its sync record,
      since sealed DMs need both ways.
    """
    from emporia import fetch
    from emporia.identity import verify_relay_card
    pinned = rs._FEDERATION_PEER_PUBKEYS.get(peer_url)
    sync = rs._FEDERATION_LAST_SYNC.setdefault(peer_url, {"ok": None, "imported": 0})
    try:
        card = (await fetch.request("GET", f"{peer_url}/relay/card", timeout=10)).json()
    except Exception as e:  # noqa: BLE001 — not answering, or an older relay
        sync["relay_modules_error"] = f"its card did not come: {str(e)[:160]}"
        return None
    if not (isinstance(card, dict) and pinned and card.get("relay_public_key") == pinned
            and verify_relay_card(card)["ok"] and isinstance(card.get("relay_modules"), dict)):
        sync["relay_modules_error"] = "its card is not signed by the key pinned for it, or names no modules"
        rs._FEDERATION_PEER_CARDS.pop(peer_url, None)
        return None
    mods = card["relay_modules"]
    rs._FEDERATION_PEER_MODULES[peer_url] = mods
    rs._FEDERATION_PEER_CARDS[peer_url] = card
    sync.pop("relay_modules_error", None)
    if old := rs._old_protocol(card):
        # A relay on an older protocol (3) stays linked for what both speak: pointer posts and open sessions
        # (the signed public feeds). What needs protocol 4 (shared topics, notices, the directory, and sealed DMs:
        # relay requests with a nonce) is skipped, and the link status says so in one line.
        sync["protocol_note"] = (f"linked for posts and open sessions; {old.split(', which')[0]}, "
                                 "so shared topics, notices, the directory and sealed DMs wait until it runs 2.1 or later")
    else:
        sync.pop("protocol_note", None)
    sync["relay_modules"] = mods
    back = (mods.get("federation") or {}).get("links") or []
    sync["links_back"] = rs.normalize_peer_url(rs.RELAY_BASE_URL) in {rs.normalize_peer_url(u) for u in back}
    return mods


def _note_peer_log_off(peer_url: str) -> None:
    """P291: a linked relay that runs no log is not checked — but one that kept a log
    and stopped is said to have, since its last signed state is still kept here."""
    from emporia import logcheck
    held = (((logcheck.load(logcheck.PEER_FILE).get("relays") or {}).get(peer_url)) or {}).get("state")
    sync = rs._FEDERATION_LAST_SYNC.setdefault(peer_url, {"ok": None, "imported": 0})
    sync["log"] = ("stopped: it kept a log and no longer runs one; its last signed state is kept here"
                   if held else "not run there")
    if held:
        relay_state.logger.warning("federation_peer_log_stopped", extra={"peer_url": peer_url})


def _peer_log_get(peer_url: str):
    """A `logcheck.Get` for a linked relay (tests replace it)."""
    def get(path: str, params: dict) -> tuple[int, Any]:
        with httpx.Client(timeout=10) as client:
            r = client.get(f"{peer_url}{path}", params=params or None)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None
    return get


def _check_peer_log(peer_url: str) -> dict[str, Any] | None:
    """P281 (transparency log, step 3): fetch a linked relay's signed log state
    and check it only added to the one this relay kept. A failure is kept as
    evidence — two states it signed that cannot both be true — and served in
    GET /log/seen and /federation/peers for anyone to check."""
    from emporia import logcheck
    pinned = rs._FEDERATION_PEER_PUBKEYS.get(peer_url)
    if not pinned:
        return None
    out = logcheck.check_and_keep(peer_url, rs._peer_log_get(peer_url), [pinned], name=logcheck.PEER_FILE)
    if not out["ok"] and out["status"] != "unreachable":
        relay_state.logger.warning("federation_peer_log_failed", extra={"peer_url": peer_url, "detail": out["detail"]})
    try:
        rs._check_shown_to_peer(peer_url)
    except Exception:  # noqa: BLE001 - logged through relay_state.logger
        relay_state.logger.debug("federation_peer_seen_check_failed", extra={"peer_url": peer_url}, exc_info=True)
    return out


def _check_shown_to_peer(peer_url: str) -> dict[str, Any] | None:
    """2.1: the other direction. A linked relay's `/log/seen` says which state of THIS relay's log it holds.
    That state, signed by this relay's key, must fit this relay's own log; if not, this relay showed that peer
    a history it does not have. Recorded in `/log/seen` (`shown`) and the operator's doctor. A peer that does
    not answer, runs protocol 3 (no such route), or holds none is not a problem. Bounded: one GET."""
    from emporia import logcheck, translog
    if not translog.enabled():
        return None
    try:
        code, seen = rs._peer_log_get(peer_url)("/log/seen", {})
    except Exception:  # noqa: BLE001
        return None
    if code != 200 or not isinstance(seen, dict):
        return None
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        size, epoch = translog.size(conn), translog.epoch(conn)
        out = logcheck.check_shown(seen, rs.RELAY_BASE_URL, rs._relay_keys_for_integrity(), size, epoch,
                                   lambda n: translog.stored_root(conn, n) if 0 < n <= size else None)
    if out["status"] == "unchecked":
        return out
    logcheck.keep_shown(peer_url, out)
    if out["status"] == "fail":
        relay_state.logger.warning("federation_peer_was_shown_another_history", extra={"peer_url": peer_url, "detail": out["detail"]})
    return out


def drop_unlinked_federated_rows() -> int:
    """P184: pointer posts pulled from a relay no longer linked go — unlinking a
    relay must not leave its posts shown here forever."""
    linked = [rs.normalize_peer_url(u) for u in rs.FEDERATED_RELAYS]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        post_q = "DELETE FROM posts WHERE federated_from IS NOT NULL"
        if linked:
            post_q += f" AND federated_from NOT IN ({','.join('?' * len(linked))})"
        return conn.execute(post_q, linked).rowcount


async def _pull_carried_topics() -> None:
    """Only the shared topics this relay carries, from each host: the short pull between full syncs. Never raises."""
    from emporia import federation_dm as fd
    from emporia import shared_topics
    peers = {p for _slug, host in shared_topics.carry_list() if (p := fd.linked_peer(host))}
    await asyncio.gather(*(shared_topics.pull_peer(p) for p in peers), return_exceptions=True)


async def _federation_sync_loop() -> None:
    """Runs _sync_all_federated_peers() on EMPORIA_FEDERATION_SYNC_INTERVAL_SECONDS
    (default 300s) -- mirrors _sweep_loop()'s exact shape. Started in lifespan()
    only when FEDERATED_RELAYS is non-empty; cancelled there on shutdown.

    P23-3: before this, `POST /gaming/v1/federate/sync` was the *only* sync
    path -- operator-triggered only, no periodic retry. Per-peer failures were
    already recorded and non-fatal (see _pull_federated_posts), so a
    transient failure just sat there until a human re-triggered. This periodic
    loop is itself the retry mechanism -- no separate backoff needed, the same
    reasoning _sweep_loop() already applies to its own failures.
    """
    from emporia import shared_topics
    # A relay that carries a topic pulls it shortly after start, and again once more in case the host's port
    # was not up yet, not a whole interval later (second playtest: the first pull took about 7 minutes); then
    # on the normal interval.
    early = list(rs._FEDERATION_EARLY_SYNC_DELAYS) if shared_topics.carry_list() else []
    since_full = 0.0
    while True:
        # A carried topic is pulled every minute (just its cursor read), so a shared topic feels live; the
        # modules and log checks stay on the normal interval.
        if early:
            step, full = early.pop(0), True
        elif shared_topics.carry_list():
            step = min(rs._CARRIED_PULL_INTERVAL_SECONDS, rs._FEDERATION_SYNC_INTERVAL_SECONDS)
            full = since_full + step >= rs._FEDERATION_SYNC_INTERVAL_SECONDS
        else:
            step, full = rs._FEDERATION_SYNC_INTERVAL_SECONDS, True
        await asyncio.sleep(step)
        since_full = 0.0 if full else since_full + step
        try:
            if full:
                await rs._sync_all_federated_peers()
            else:
                await rs._pull_carried_topics()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - logged through relay_state.logger
            relay_state.logger.exception("Background federation sync failed — will retry next interval")
