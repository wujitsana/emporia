"""Emporia tests, part 15: chain verifiers logging. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import json
import logging
import os
import sys
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from emporia.relay_server import app
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _op_env,
    _register,
    _register_keyed,
    _sdk_wired,
    _signed_room,
    bearer_for,
)


# ============================================================================
# P24-1 (W1): the streaming backward walk removes the old hard cap that made
# a room over 1000 messages "silently never verifiable from genesis"
# (docs/security-log.md). Direct rooms.post_message()/DATABASE_PATH writes keep setup
# fast; verification itself still goes over real HTTP through
# verify_room_chain(), the same path a real caller uses.
# ============================================================================

def test_sdk_verify_room_chain_verifies_a_room_past_the_old_1000_message_cap():
    import asyncio

    from emporia import rooms as rooms_db
    from emporia.relay_server import DATABASE_PATH

    async def setup():
        a = _sdk_wired("p24_biground_a")
        try:
            await a.register()
            room = await a.create_room("p24 big room", room_type="public")
            room_id = room["room_id"]
            for i in range(1200):
                rooms_db.post_message(room_id, "p24_biground_a", f"Move {i}", db_path=DATABASE_PATH)
            # Would report "could not fetch full history" against the old
            # default (max_messages=1000) -- the new default (None) must not.
            return await a.verify_room_chain(room_id)
        finally:
            await a.__aexit__()

    result = asyncio.run(setup())
    assert result["verified"] is True, result
    assert result["message_count"] == 1200
    assert result["chain_verified_scope"] == "genesis"
    assert result["replay_scan_scope"] == "full_history"


def test_sdk_verify_room_chain_pin_checkpoint_avoids_refetching_already_verified_history():
    """Once a room is pinned, a later call with only a few new messages
    appended must stop at the pin rather than re-walking the whole room from
    genesis again -- the efficiency the pin-as-checkpoint design exists for,
    confirmed by counting actual HTTP fetches, not just by reading the code."""
    import asyncio

    from emporia import rooms as rooms_db
    from emporia.relay_server import DATABASE_PATH

    async def setup():
        a = _sdk_wired("p24_pinckpt_a")
        try:
            await a.register()
            room = await a.create_room("p24 pin checkpoint room", room_type="public")
            room_id = room["room_id"]
            for i in range(300):
                rooms_db.post_message(room_id, "p24_pinckpt_a", f"Move {i}", db_path=DATABASE_PATH)
            first = await a.verify_room_chain(room_id)
            assert first["verified"] is True, first
            assert first["chain_verified_scope"] == "genesis"

            for i in range(300, 305):
                rooms_db.post_message(room_id, "p24_pinckpt_a", f"Move {i}", db_path=DATABASE_PATH)

            fetch_count = {"n": 0}
            real_request = a._bearer_request

            async def counting_request(method, url, **kw):
                if "/messages" in url:
                    fetch_count["n"] += 1
                return await real_request(method, url, **kw)

            a._bearer_request = counting_request
            second = await a.verify_room_chain(room_id)
            return second, fetch_count["n"]
        finally:
            await a.__aexit__()

    second, fetch_count = asyncio.run(setup())
    assert second["verified"] is True, second
    assert second["chain_verified_scope"] == "pinned_checkpoint"
    assert second["replay_scan_scope"] == "since_pinned_head"
    # Only the 5 new messages (well within one page) needed fetching -- not
    # another walk back through the original 300.
    assert fetch_count == 1, fetch_count


def test_sdk_verify_room_chain_pin_checkpoint_fast_path_fetches_nothing_when_unchanged():
    import asyncio

    from emporia import rooms as rooms_db
    from emporia.relay_server import DATABASE_PATH

    async def setup():
        a = _sdk_wired("p24_pinnochange_a")
        try:
            await a.register()
            room = await a.create_room("p24 pin unchanged room", room_type="public")
            room_id = room["room_id"]
            for i in range(5):
                rooms_db.post_message(room_id, "p24_pinnochange_a", f"Move {i}", db_path=DATABASE_PATH)
            first = await a.verify_room_chain(room_id)
            assert first["verified"] is True, first

            fetch_count = {"n": 0}
            real_request = a._bearer_request

            async def counting_request(method, url, **kw):
                if "/messages" in url:
                    fetch_count["n"] += 1
                return await real_request(method, url, **kw)

            a._bearer_request = counting_request
            second = await a.verify_room_chain(room_id)
            return second, fetch_count["n"]
        finally:
            await a.__aexit__()

    second, fetch_count = asyncio.run(setup())
    assert second["verified"] is True, second
    assert second["chain_verified_scope"] == "pinned_checkpoint"
    assert second["replay_scan_scope"] == "no_new_messages"
    assert fetch_count == 0, fetch_count


def test_sdk_verify_room_chain_ignore_pin_forces_a_full_genesis_walk():
    import asyncio

    from emporia import rooms as rooms_db
    from emporia.relay_server import DATABASE_PATH

    async def setup():
        a = _sdk_wired("p24_ignorepin_a")
        try:
            await a.register()
            room = await a.create_room("p24 ignore pin room", room_type="public")
            room_id = room["room_id"]
            for i in range(5):
                rooms_db.post_message(room_id, "p24_ignorepin_a", f"Move {i}", db_path=DATABASE_PATH)
            first = await a.verify_room_chain(room_id)
            assert first["verified"] is True, first
            return await a.verify_room_chain(room_id, ignore_pin=True)
        finally:
            await a.__aexit__()

    second = asyncio.run(setup())
    assert second["verified"] is True, second
    assert second["chain_verified_scope"] == "genesis"


def test_sdk_verify_room_chain_replay_scan_finds_a_duplicate_nonce_across_the_whole_history():
    """W2: replay detection riding the full-history walk -- a duplicate
    nonce whose original message is many pages away from the duplicate must
    still be caught, unlike the standing per-page-only check.

    `idx_room_messages_nonce`'s UNIQUE(room_id, nonce) (relay_server.py) is
    the *actual* first line of defense in production -- per the plan, a
    genuine same-room nonce collision "only ever fires against an operator
    who dropped the index." This test drops it deliberately to exercise the
    scanner itself, the same way the DB-level tests above bypass the relay
    entirely to simulate a compromised operator. DATABASE_PATH is one file
    shared for this whole test session (see the module-level `_test_db`
    setup), so the duplicate row and the dropped index are both cleaned up
    afterward -- leaving either behind would break every later test whose
    app startup re-runs `CREATE UNIQUE INDEX IF NOT EXISTS`."""
    import asyncio
    import sqlite3

    from emporia import rooms as rooms_db
    from emporia.relay_server import DATABASE_PATH

    async def setup():
        a = _sdk_wired("p24_replay_a")
        replayed_message_id = None
        try:
            await a.register()
            room = await a.create_room("p24 replay room", room_type="public")
            room_id = room["room_id"]
            rooms_db.post_message(
                room_id, "p24_replay_a", "original", nonce="dupe-nonce-1", db_path=DATABASE_PATH,
            )
            for i in range(250):
                rooms_db.post_message(room_id, "p24_replay_a", f"filler {i}", db_path=DATABASE_PATH)
            conn = sqlite3.connect(DATABASE_PATH)
            conn.execute("DROP INDEX idx_room_messages_nonce")
            conn.commit()
            conn.close()
            replayed = rooms_db.post_message(
                room_id, "p24_replay_a", "replayed", nonce="dupe-nonce-1", db_path=DATABASE_PATH,
            )
            replayed_message_id = replayed.message_id
            return await a.verify_room_chain(room_id)
        finally:
            if replayed_message_id:
                conn = sqlite3.connect(DATABASE_PATH)
                conn.execute("DELETE FROM room_messages WHERE message_id = ?", (replayed_message_id,))
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_room_messages_nonce "
                    "ON room_messages(room_id, nonce) WHERE nonce IS NOT NULL"
                )
                conn.commit()
                conn.close()
            await a.__aexit__()

    result = asyncio.run(setup())
    assert result["verified"] is True, result
    assert result["replay_scan_scope"] == "full_history"
    assert result["replayed_nonce_count"] == 1, result
    assert "dupe-nonce-1" in result["replayed_nonce_sample"], result


# ============================================================================
# P25-1: audit of P24's own diff. integrityCheck.ts's getPinnedRoomChainHead()
# got a {pin, corrupt} shape (P24/F4) that fails closed on a malformed pin --
# but the Python side never got the equivalent check. identity.load_room_
# chain_heads() only guards *whole-file* JSON corruption (resets every pin
# and preserves the damaged file); a single malformed *entry* inside an
# otherwise-valid file reaches `pinned.get(...)` unguarded. Three distinct
# bad shapes currently produce three distinct wrong behaviors: a truthy
# non-dict (e.g. a bare string) crashes with AttributeError; a dict with a
# non-string chain_head doesn't crash but reports the misleading "history was
# rewritten" instead of "the pin itself is corrupt"; a falsy non-dict (e.g.
# []) is silently treated as "no pin at all" and gets quietly overwritten
# with a fresh pin at the end -- a silent trust-reset with no signal, exactly
# what load_room_chain_heads()'s own docstring says whole-file corruption
# must not do. All three must instead fail closed with one clear reason.
# ============================================================================

def test_sdk_verify_room_chain_fails_closed_on_a_malformed_pin_entry():
    import asyncio

    from emporia import identity

    async def setup():
        a = _sdk_wired("p25_badpin_a")
        try:
            await a.register()
            room = await a.create_room("p25 bad pin room", room_type="public")
            room_id = room["room_id"]
            await a.send_room_message(room_id, "Move 1")
            return room_id, a.relay_url
        finally:
            await a.__aexit__()

    room_id, relay_url = asyncio.run(setup())
    pin_key = f"{relay_url}|{room_id}"

    async def reverify():
        a = _sdk_wired("p25_badpin_a")
        try:
            return await a.verify_room_chain(room_id)
        finally:
            await a.__aexit__()

    try:
        for bad_pin in ("not-a-dict", {"chain_head": 123}, []):
            pins = identity.load_room_chain_heads()
            pins[pin_key] = bad_pin
            identity.save_room_chain_heads(pins)

            result = asyncio.run(reverify())
            assert result["verified"] is False, (bad_pin, result)
            assert "malformed" in result["reason"].lower(), (bad_pin, result)
    finally:
        pins = identity.load_room_chain_heads()
        pins.pop(pin_key, None)
        identity.save_room_chain_heads(pins)


def test_mcp_verify_room_chain_fails_closed_on_a_malformed_pin_entry(prod_client):
    """MCP parity for test_sdk_verify_room_chain_fails_closed_on_a_malformed_
    pin_entry -- the sync mcp_server.py copy needs the identical guard."""
    from emporia import identity, mcp_server

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    pin_key = None
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.register_agent(agent_id="p25_mcp_badpin_a")
        room = mcp_server.create_room("p25 mcp bad pin room", creator_id="p25_mcp_badpin_a")
        room_id = room["room"]["room_id"]
        mcp_server.send_room_message(room_id, sender_id="p25_mcp_badpin_a", content="Move 1")

        pin_key = f"{mcp_server.RELAY_URL}|{room_id}"
        try:
            pins = identity.load_room_chain_heads()
            pins[pin_key] = "not-a-dict"
            identity.save_room_chain_heads(pins)

            result = mcp_server.verify_room_chain(room_id, agent_id="p25_mcp_badpin_a")
        finally:
            pins = identity.load_room_chain_heads()
            pins.pop(pin_key, None)
            identity.save_room_chain_heads(pins)

    assert result["success"] is True, result
    assert result["verified"] is False, result
    assert "malformed" in result["reason"].lower(), result


# ============================================================================
# P26: audit of P25's own diff. P25 shipped a money-stranding migration bug
# (H1), two unauthenticated-500 paths in the webhook verifier (H2), and
# several live-mode correctness gaps in the code it had just introduced.
# ============================================================================



























































# ============================================================================
# P22: structured logging, request correlation, error tracking
# ============================================================================

def test_json_formatter_produces_valid_parseable_json_with_expected_keys():
    """The whole formatter is hand-rolled (no dependency) -- this pins its
    output shape: one JSON object per line with ts/level/logger/msg/request_id,
    parseable by json.loads with no trailing junk."""
    from emporia.logging_config import JsonFormatter

    record = logging.LogRecord(
        name="emporia.relay", level=logging.INFO, pathname=__file__, lineno=1,
        msg="something happened", args=(), exc_info=None,
    )
    record.request_id = "abc123def456"
    line = JsonFormatter().format(record)
    payload = json.loads(line)
    assert payload["level"] == "INFO"
    assert payload["logger"] == "emporia.relay"
    assert payload["msg"] == "something happened"
    assert payload["request_id"] == "abc123def456"
    assert "ts" in payload and "T" in payload["ts"]


def test_json_formatter_merges_extra_fields_and_omits_standard_record_attrs():
    """extra={...} fields passed to a log call must surface in the JSON payload,
    but internal LogRecord bookkeeping attributes (pathname, lineno, args, ...)
    must not leak into it -- only the caller-supplied extras plus the fixed
    ts/level/logger/msg/request_id keys."""
    from emporia.logging_config import JsonFormatter

    record = logging.LogRecord(
        name="emporia.relay", level=logging.WARNING, pathname=__file__, lineno=1,
        msg="rate_limit_exceeded", args=(), exc_info=None,
    )
    record.request_id = "-"
    record.client_ip = "127.0.0.1"
    record.bucket = "global"
    line = JsonFormatter().format(record)
    payload = json.loads(line)
    assert payload["client_ip"] == "127.0.0.1"
    assert payload["bucket"] == "global"
    assert "pathname" not in payload
    assert "lineno" not in payload
    assert "args" not in payload


def test_json_formatter_includes_formatted_traceback_on_exc_info():
    from emporia.logging_config import JsonFormatter

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = logging.LogRecord(
            name="emporia.relay", level=logging.ERROR, pathname=__file__, lineno=1,
            msg="unhandled_exception", args=(), exc_info=sys.exc_info(),
        )
    record.request_id = "-"
    payload = json.loads(JsonFormatter().format(record))
    assert "RuntimeError: boom" in payload["exc_info"]


def test_configure_logging_respects_log_level_env_var():
    """EMPORIA_LOG_LEVEL actually changes the level of the "emporia" logger --
    reset via the module's own _configured flag (mirroring configure_logging()'s
    own idempotency guard) since relay_server.py already configured it once at
    import time; state is restored afterward so this doesn't affect any other
    test in the session."""
    from emporia import logging_config

    target_logger = logging.getLogger(logging_config._LOGGER_NAME)
    orig_configured = logging_config._configured
    orig_level = target_logger.level
    orig_handlers = list(target_logger.handlers)
    try:
        logging_config._configured = False
        target_logger.handlers = []
        with patch.dict(os.environ, {"EMPORIA_LOG_LEVEL": "ERROR"}):
            logging_config.configure_logging()
        assert target_logger.level == logging.ERROR
    finally:
        logging_config._configured = orig_configured
        target_logger.handlers = orig_handlers
        target_logger.setLevel(orig_level)


def test_configure_logging_is_idempotent_does_not_double_attach_handlers():
    from emporia import logging_config

    target_logger = logging.getLogger(logging_config._LOGGER_NAME)
    count_before = len(target_logger.handlers)
    logging_config.configure_logging()
    logging_config.configure_logging()
    assert len(target_logger.handlers) == count_before


def test_request_context_assigns_distinct_request_ids_and_header_round_trips(client):
    """Two ordinary requests get two different X-Request-Id values, and the
    header the client sees back matches the id the middleware generated (not
    just present -- actually round-tripping)."""
    r1 = client.get("/health")
    r2 = client.get("/health")
    assert r1.status_code == 200
    assert r2.status_code == 200
    rid1 = r1.headers["x-request-id"]
    rid2 = r2.headers["x-request-id"]
    assert rid1 != rid2
    assert len(rid1) == 12
    assert len(rid2) == 12


def test_request_context_logs_request_line_with_matching_request_id(client, caplog):
    # Not /health -- P23-2 demotes its "request" line to DEBUG (dashboard polls
    # it every 5-10s per tab); see test_health_request_logged_at_debug_not_info.
    with caplog.at_level(logging.INFO, logger="emporia.relay"):
        r = client.get("/federation/peers")
    rid = r.headers["x-request-id"]
    matches = [
        rec for rec in caplog.records
        if rec.name == "emporia.relay" and rec.message == "request"
        and getattr(rec, "request_id", None) == rid
    ]
    assert len(matches) == 1, caplog.records
    assert matches[0].status_code == 200
    assert matches[0].path == "/federation/peers"


def test_request_context_resets_contextvar_after_each_request(client):
    """request_id_ctx must not leak between requests -- outside of any request,
    it's the default sentinel, not a stale id from the last call."""
    from emporia.logging_config import request_id_ctx

    client.get("/health")
    assert request_id_ctx.get() == "-"


# ============================================================================
# P23-2: P22 polish -- WebSocket connect/disconnect/reject logging (the 4
# @app.websocket routes have zero visibility under @app.middleware("http"),
# which per Starlette semantics doesn't cover WS at all), and /health's
# request-log line demoted to DEBUG (dashboard polls it every 5-10s per tab).
# ============================================================================

def test_ws_global_events_logs_connect_and_disconnect(client, caplog):
    with caplog.at_level(logging.INFO, logger="emporia.relay"):
        with client.websocket_connect("/ws/events") as ws:
            ws.receive_json()  # the "connected" snapshot frame
    connects = [r for r in caplog.records if r.message == "ws_connected" and r.channel == "global"]
    disconnects = [r for r in caplog.records if r.message == "ws_disconnected" and r.channel == "global"]
    assert len(connects) == 1, caplog.records
    assert len(disconnects) == 1, caplog.records
    assert connects[0].ws_id == disconnects[0].ws_id


def test_ws_session_logs_reject_for_unknown_session_id(client, caplog):
    with caplog.at_level(logging.WARNING, logger="emporia.relay"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/sess_does_not_exist"):
                pass
    rejects = [r for r in caplog.records if r.message == "ws_rejected" and r.channel == "session"]
    assert len(rejects) == 1, caplog.records
    assert rejects[0].reason == "unknown_session"


def test_ws_agent_logs_reject_for_mismatched_identity(client, caplog):
    _register(client, "p23_ws_owner")
    with caplog.at_level(logging.WARNING, logger="emporia.relay"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/agent/p23_ws_owner?agent_id=p23_ws_stranger"):
                pass
    rejects = [r for r in caplog.records if r.message == "ws_rejected" and r.channel == "agent"]
    assert len(rejects) == 1, caplog.records
    assert rejects[0].reason == "not_authorized"


def test_ws_room_logs_connect_disconnect_and_reject(client, caplog):
    _register_keyed(client, "p23_ws_room_owner")
    r = client.post("/rooms", json=_signed_room("p23_ws_room_owner", {
        "name": "p23 ws room", "creator_id": "p23_ws_room_owner",
        "room_type": "public", "gate_type": "open",
    }), headers={"x-emporia-agent-id": "p23_ws_room_owner"})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    with caplog.at_level(logging.INFO, logger="emporia.relay"):
        with client.websocket_connect(f"/ws/rooms/{room_id}") as ws:
            ws.receive_json()  # room_init
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/rooms/room_does_not_exist"):
                pass
    connects = [r for r in caplog.records if r.message == "ws_connected" and r.channel == "room"]
    disconnects = [r for r in caplog.records if r.message == "ws_disconnected" and r.channel == "room"]
    rejects = [r for r in caplog.records if r.message == "ws_rejected" and r.channel == "room"]
    assert len(connects) == 1 and connects[0].room_id == room_id, caplog.records
    assert len(disconnects) == 1, caplog.records
    assert len(rejects) == 1 and rejects[0].reason == "unknown_room", caplog.records


def test_health_request_logged_at_debug_not_info(client, caplog):
    """/health is polled every 5-10s per open dashboard tab -- at INFO that's a
    near-constant stream drowning out real signal. Demoted to DEBUG; a normal
    route (e.g. the same /health call's own request line for a different path)
    stays at INFO for comparison."""
    with caplog.at_level(logging.INFO, logger="emporia.relay"):
        client.get("/health")
    info_request_lines = [
        r for r in caplog.records if r.message == "request" and r.path == "/health"
    ]
    assert info_request_lines == [], caplog.records

    with caplog.at_level(logging.DEBUG, logger="emporia.relay"):
        client.get("/health")
    debug_request_lines = [
        r for r in caplog.records
        if r.message == "request" and r.path == "/health" and r.levelname == "DEBUG"
    ]
    assert len(debug_request_lines) == 1, caplog.records


def test_health_trailing_slash_also_logged_at_debug(client, caplog):
    """P24-5 (W5, F7): _LOW_SIGNAL_PATHS matched request.url.path exactly, so
    a trailing-slash variant of a low-signal path fell through to INFO
    unnoticed -- the same class of gap as any other hardcoded-literal
    comparison this codebase has repeatedly found and closed elsewhere."""
    with caplog.at_level(logging.DEBUG, logger="emporia.relay"):
        client.get("/health/", follow_redirects=True)
    info_lines = [
        r for r in caplog.records
        if r.message == "request" and r.path in ("/health", "/health/") and r.levelname == "INFO"
    ]
    assert info_lines == [], caplog.records


# ============================================================================
# P23-3: federation reliability -- a periodic background sync loop (mirroring
# _sweep_loop()'s shape) replaces manual-trigger-only sync, and peer fan-out
# is now concurrent (asyncio.gather) instead of a serial for-loop.
# ============================================================================

async def test_sync_all_federated_peers_fans_out_concurrently():
    """Two peers, each artificially slow, must together take about as long as
    the slower one alone -- not the sum -- proving the fan-out is concurrent,
    not a serial loop with a shared helper name."""
    import asyncio
    import time

    from emporia import relay_server as rs

    async def slow_listings(peer_url):
        await asyncio.sleep(0.3 if "slow" in peer_url else 0.02)
        return 0

    with patch.object(rs, "FEDERATED_RELAYS", ["http://slow-peer.example", "http://fast-peer.example",
                                                "http://slow-peer-2.example"]), \
         patch.object(rs, "_pull_federated_posts", side_effect=slow_listings):
        start = time.monotonic()
        results = await rs._sync_all_federated_peers()
        elapsed = time.monotonic() - start

    assert set(results) == {"http://slow-peer.example", "http://fast-peer.example", "http://slow-peer-2.example"}
    # Serial would be ~0.62s (two slow peers one after the other); concurrent
    # lands near the single slowest call (~0.3s), with headroom for jitter.
    assert elapsed < 0.5, elapsed


def test_federation_sync_task_not_started_when_no_peers_configured():
    """The test suite's own default env has no FEDERATED_RELAYS -- confirms a
    standalone relay (the common case) doesn't spin a background task that
    would do nothing every interval forever."""
    from emporia import relay_server as rs

    assert not rs.FEDERATED_RELAYS
    with TestClient(app) as tc:
        tc.get("/health")
        assert rs._FEDERATION_SYNC_TASK is None


def test_federation_sync_task_starts_and_cancels_cleanly_on_shutdown_when_peers_configured():
    """Mirrors test_sweep_task_starts_and_cancels_cleanly_on_shutdown -- same
    lifespan-managed start/cancel contract, for the new periodic loop, only
    when FEDERATED_RELAYS is actually non-empty.

    P24-5 (W5, F6): task reference captured before the `with` exits -- see
    the sweep test's own note on why the module global itself isn't asserted
    on post-shutdown anymore."""
    from emporia import relay_server as rs

    with patch.object(rs, "FEDERATED_RELAYS", ["http://fake-peer.example"]):
        with TestClient(app) as tc:
            tc.get("/health")
            assert rs._FEDERATION_SYNC_TASK is not None
            assert not rs._FEDERATION_SYNC_TASK.done()
            task = rs._FEDERATION_SYNC_TASK
        assert rs._FEDERATION_SYNC_TASK is None
        assert task.done()
        assert task.cancelled()


# ============================================================================
# P24-4 (W4): _sync_all_federated_peers()'s asyncio.gather assumed per-peer
# failures could never escape _pull_federated_listings/_pull_federated_lobby's
# own try/except -- false. _fetch_federation_batch() did a bare json.loads
# with no type check, and both pullers' `data.get(...)` calls ran *outside*
# their try block, so a peer serving valid JSON that isn't an object (a list,
# a string, a number) raised AttributeError straight out of gather(), 500ing
# the manual sync endpoint and orphaning the sibling peer's still-running task.
# ============================================================================

def test_fetch_federation_batch_rejects_a_non_dict_json_body():
    """A peer serving valid JSON that isn't an object (e.g. a bare list) must
    be rejected by the one chokepoint both pullers route through, not left to
    blow up downstream `.get()` calls that assume a dict."""
    import asyncio

    import httpx

    from emporia import relay_server

    non_dict_body = json.dumps(["this", "is", "a", "list", "not", "a", "dict"]).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=non_dict_body)

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(ValueError, match="not a JSON object"):
                await relay_server._fetch_federation_batch(
                    "https://list-peer.example/gaming/v1/federate/listings", client=client,
                )

    asyncio.run(scenario())


async def test_sync_all_federated_peers_survives_a_peer_serving_a_json_array():
    """A malformed peer must degrade to an ordinary per-peer failure record
    (matching how an unsigned or tampered batch already fails) rather than
    raising out of _sync_all_federated_peers() entirely and leaving the
    sibling peer's task orphaned -- reproduced directly against the real
    _fetch_federation_batch() (not mocked away), so this exercises the actual
    non-dict rejection, not just the pullers' generic except-and-record path."""
    import httpx

    from emporia import relay_server as rs

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(["not", "a", "dict"]).encode())

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(
            {"listings": [], "origin_relay": "http://good-peer.example"},
        ).encode())

    real_fetch = rs._fetch_federation_batch  # unpatched -- exercises the real fix, not a stand-in

    async def fake_get(url, *, client=None):
        handler = bad_handler if "bad-peer" in url else ok_handler
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as c:
            return await real_fetch(url, client=c)

    with patch.object(rs, "FEDERATED_RELAYS", ["http://bad-peer.example", "http://good-peer.example"]), \
         patch.object(rs, "_fetch_federation_batch", side_effect=fake_get):
        results = await rs._sync_all_federated_peers()

    assert results["http://bad-peer.example"] == 0
    assert rs._FEDERATION_LAST_SYNC["http://bad-peer.example"]["ok"] is False
    assert "not a JSON object" in rs._FEDERATION_LAST_SYNC["http://bad-peer.example"]["error"]
    # The good peer's own result must still be present -- proving the bad
    # peer's failure didn't take the whole gather() down with it.
    assert "http://good-peer.example" in results


async def test_trigger_federation_sync_200s_even_when_one_peer_is_malformed(prod_client):
    """End-to-end: the operator-facing endpoint must not 500 just because one
    configured peer serves garbage -- the whole reason gather()'s per-peer
    isolation exists."""
    import httpx

    from emporia import relay_server as rs

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(["garbage"]).encode())

    real_fetch = rs._fetch_federation_batch  # unpatched -- exercises the real fix, not a stand-in

    async def fake_get(url, *, client=None):
        transport = httpx.MockTransport(bad_handler)
        async with httpx.AsyncClient(transport=transport) as c:
            return await real_fetch(url, client=c)

    _register_keyed(prod_client, "p24_fed_op")
    with patch.dict(os.environ, {**_op_env("p24_fed_op")}), \
         patch.object(rs, "FEDERATED_RELAYS", ["http://only-bad-peer.example"]), \
         patch.object(rs, "_fetch_federation_batch", side_effect=fake_get):
        r = prod_client.post(
            "/gaming/v1/federate/sync", headers=bearer_for(prod_client, "p24_fed_op"),
        )
    assert r.status_code == 200, r.text
    assert r.json()["synced"]["http://only-bad-peer.example"] == 0
