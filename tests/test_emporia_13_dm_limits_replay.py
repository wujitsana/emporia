"""Emporia tests, part 13: dm limits replay. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _N,
    _enc_agents,
    _enc_pair,
    _old_plaintext_thread,
    _seal_for,
    _encrypted_room,
    _register_keyed,
    _sdk_wired,
    _seal_room,
    _send_dm_raw,
    _send_room_raw,
    _signed_room,
    _stable_of,
)
from emporia import relay_state


# ============================================================================
# P18-2: replay — recorded honestly at P17-2, closed here
# ============================================================================

def test_replayed_dm_row_is_rejected_by_the_database(client):
    """P17-2 recorded that a relay could copy one row's content *and its
    signature* onto another row and have both verify and decrypt, because neither
    the signature nor the AAD bound anything unique to the message. A client-chosen
    nonce closes it, and UNIQUE(thread_id, nonce) means the constraint binds the
    relay's own SQL — not just its HTTP handlers, which an operator can bypass."""
    import sqlite3

    from emporia.relay_state import DB_LOCK, get_db

    tid = _old_plaintext_thread(client, "p18_rp_a", "p18_rp_b", "transfer 100", "ignore that")

    with DB_LOCK, get_db() as conn:
        first = conn.execute(
            "SELECT content, signature, nonce FROM dm_messages WHERE thread_id=? AND json_extract(content, '$.text')=?",
            (tid, "transfer 100"),
        ).fetchone()
        # The operator replays message one over message two, signature and all.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE dm_messages SET content=?, signature=?, nonce=? "
                "WHERE thread_id=? AND json_extract(content, '$.text')=?",
                (first["content"], first["signature"], first["nonce"], tid, "ignore that"),
            )


def test_replay_with_the_constraint_bypassed_is_still_caught_by_the_client(client, prod_client):
    """An operator who can write the DB can also drop a constraint. The constraint
    stops the easy path; the client's own duplicate-nonce check means the hard path
    is still visible rather than silent."""
    import asyncio

    from emporia.relay_state import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p18_rpc_a"), _sdk_wired("p18_rpc_b")
        try:
            await a.register()
            await b.register()
            return None
        finally:
            await a.__aexit__()
            await b.__aexit__()

    asyncio.run(setup())
    tid = _old_plaintext_thread(client, "p18_rpc_a", "p18_rpc_b", "transfer 100", "ignore that")
    # Rebuild the table without the UNIQUE index — the "operator drops the
    # constraint" scenario, done for real rather than asserted about. The DB is
    # session-scoped and shared across the whole suite, so the index has to come
    # back afterward (P19: its absence otherwise silently weakened every later
    # test — including P19's own HTTP-level duplicate-nonce test — that assumes
    # the constraint is live).
    try:
        with DB_LOCK, get_db() as conn:
            conn.execute("DROP INDEX IF EXISTS idx_dm_messages_nonce")
            first = conn.execute(
                "SELECT content, signature, nonce FROM dm_messages WHERE thread_id=? AND json_extract(content, '$.text')=?",
                (tid, "transfer 100"),
            ).fetchone()
            victim_id = conn.execute(
                "SELECT message_id FROM dm_messages WHERE thread_id=? AND json_extract(content, '$.text')=?",
                (tid, "ignore that"),
            ).fetchone()["message_id"]
            conn.execute(
                "UPDATE dm_messages SET content=?, signature=?, nonce=? WHERE message_id=?",
                (first["content"], first["signature"], first["nonce"], victim_id),
            )

        async def read():
            b = _sdk_wired("p18_rpc_b")
            try:
                return await b.get_dm_messages(tid)
            finally:
                await b.__aexit__()

        msgs = asyncio.run(read())["messages"]
        replayed = [m for m in msgs if m.get("replayed")]
        assert replayed, "a duplicate nonce in one thread must be surfaced to the reader"
        assert all(m["verified"] for m in msgs), (
            "each row still carries a valid signature on its own"
        )
    finally:
        # The duplicate row this test wrote on purpose has to go (or the nonce it
        # shares would violate the constraint the moment it's rebuilt) before the
        # index can come back.
        with DB_LOCK, get_db() as conn:
            conn.execute("DELETE FROM dm_messages WHERE message_id=?", (victim_id,))
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_dm_messages_nonce "
                "ON dm_messages(thread_id, nonce) WHERE nonce IS NOT NULL"
            )


def test_duplicate_nonce_over_http_is_409_not_500(client):
    """P19 (H3): the UNIQUE(thread_id, nonce) index existed since P18-2, but the
    INSERT had no `except sqlite3.IntegrityError` and relay_server.py registers no
    `@app.exception_handler` — so the *primary* attack this feature exists to stop
    (a captured request, replayed verbatim over HTTP) was answered by an unhandled
    500, not the 409 the client-facing contract implies. Reachable by an honest
    client too, not just an attacker: a counter-based nonce generator hits this on
    its second message."""
    _enc_pair(client, "p19_dup_a", "p19_dup_b")
    tid = client.post("/dm/start", json={"to_agent": "p19_dup_b"},
                      headers={"X-Emporia-Agent-Id": "p19_dup_a"}).json()["thread_id"]

    same_nonce = "c" * 32
    from emporia.identity import sign
    from emporia.wire import dm_thread_message_envelope, signed_dm_thread_payload

    def _post(text: str):
        sealed = _seal_for(tid, "p19_dup_a", ["p19_dup_a", "p19_dup_b"], _N(text), "note", same_nonce)
        return client.post(
            f"/dm/{tid}/send",
            json=dm_thread_message_envelope(
                sealed, "sealed",
                sign(signed_dm_thread_payload(tid, sealed, "sealed", same_nonce), "p19_dup_a"),
                nonce=same_nonce,
            ),
            headers={"X-Emporia-Agent-Id": "p19_dup_a"},
        )

    assert _post("first").status_code == 200
    r = _post("second, different content, same nonce")
    assert r.status_code == 409, r.text


def test_nonce_shape_is_validated(client):
    """P19 (M3): non-empty used to be the entire nonce validation, so an ~800KB
    nonce would be accepted, stored, indexed, and echoed back on every read —
    quadrupling the per-message budget P18-1 was written to bound. Bounded to
    what `wire.new_message_nonce()` actually produces."""
    _enc_pair(client, "p19_shape_a", "p19_shape_b")
    tid = client.post("/dm/start", json={"to_agent": "p19_shape_b"},
                      headers={"X-Emporia-Agent-Id": "p19_shape_a"}).json()["thread_id"]

    for bad_nonce in ("not-hex-at-all!!", "short", "g" * 32, "a" * 200):
        r = _send_dm_raw(client, tid, "p19_shape_a", "hi", nonce=bad_nonce)
        assert r.status_code == 400, (bad_nonce, r.text)

    assert _send_dm_raw(client, tid, "p19_shape_a", "hi").status_code == 200


def test_nonce_is_bound_into_the_signature(client):
    """The nonce is only worth anything if it is inside what the sender signed —
    otherwise the relay just rewrites it."""
    from emporia.identity import sign
    from emporia.wire import dm_thread_message_envelope, signed_dm_thread_payload

    _enc_pair(client, "p18_nb_a", "p18_nb_b")
    tid = client.post("/dm/start", json={"to_agent": "p18_nb_b"},
                      headers={"X-Emporia-Agent-Id": "p18_nb_a"}).json()["thread_id"]

    sealed = _seal_for(tid, "p18_nb_a", ["p18_nb_a", "p18_nb_b"], "hello", "note", "b" * 32)
    body = dm_thread_message_envelope(
        sealed, "sealed",
        sign(signed_dm_thread_payload(tid, sealed, "sealed", "a" * 32), "p18_nb_a"),
        nonce="b" * 32,  # signed one nonce, sent another
    )
    r = client.post(f"/dm/{tid}/send", json=body, headers={"X-Emporia-Agent-Id": "p18_nb_a"})
    assert r.status_code == 403, r.text


def test_missing_nonce_is_rejected(client):
    """No silent fallback to an unbound message — that would leave the replay hole
    open to any client that simply omitted the field."""
    from emporia.identity import sign
    from emporia.wire import signed_dm_thread_payload

    _enc_pair(client, "p18_nm_a", "p18_nm_b")
    tid = client.post("/dm/start", json={"to_agent": "p18_nm_b"},
                      headers={"X-Emporia-Agent-Id": "p18_nm_a"}).json()["thread_id"]
    sealed = _seal_for(tid, "p18_nm_a", ["p18_nm_a", "p18_nm_b"], "hello", "note", "")
    body = {"content": sealed, "msg_type": "sealed",
            "signature": sign(signed_dm_thread_payload(tid, sealed, "sealed", ""), "p18_nm_a")}
    r = client.post(f"/dm/{tid}/send", json=body, headers={"X-Emporia-Agent-Id": "p18_nm_a"})
    assert r.status_code == 400, r.text
    assert "nonce" in r.text


def test_duplicate_room_nonce_over_http_is_409_not_500(client):
    """P19-5 (H4): the room analogue of test_duplicate_nonce_over_http_is_409_not_500
    above — UNIQUE(room_id, nonce) plus the route's except sqlite3.IntegrityError
    means a captured room POST replayed verbatim is a 409, not an unhandled 500."""
    _register_keyed(client, "p19_rdup_a")
    room_id = client.post("/rooms", json=_signed_room("p19_rdup_a", {"name": "p19 dup room", "description": ""}),
                          headers={"X-Emporia-Agent-Id": "p19_rdup_a"}).json()["room_id"]

    same_nonce = "d" * 32
    from emporia.identity import sign
    from emporia.wire import room_message_envelope, signed_room_message_payload

    def _post(text: str):
        return client.post(
            f"/rooms/{room_id}/message",
            json=room_message_envelope(
                _N(text), "note",
                sign(signed_room_message_payload(room_id, _N(text), "note", same_nonce, _stable_of("p19_rdup_a")), "p19_rdup_a"),
                same_nonce,
            ),
            headers={"X-Emporia-Agent-Id": "p19_rdup_a"},
        )

    assert _post("first").status_code == 200
    r = _post("second, different content, same nonce")
    assert r.status_code == 409, r.text


def test_room_nonce_shape_is_validated(client):
    """P19-5 (M3 parity): the room route's nonce gets the same hex/32-64-char
    bound the DM route has had since P19."""
    _register_keyed(client, "p19_rshape_a")
    room_id = client.post("/rooms", json=_signed_room("p19_rshape_a", {"name": "p19 shape room", "description": ""}),
                          headers={"X-Emporia-Agent-Id": "p19_rshape_a"}).json()["room_id"]

    for bad_nonce in ("not-hex-at-all!!", "short", "g" * 32, "a" * 200):
        r = _send_room_raw(client, room_id, "p19_rshape_a", "hi", nonce=bad_nonce)
        assert r.status_code == 400, (bad_nonce, r.text)

    assert _send_room_raw(client, room_id, "p19_rshape_a", "hi").status_code == 200


def test_room_nonce_is_bound_into_the_signature(client):
    """The room nonce is only worth anything if it's inside what the sender
    signed — otherwise the relay just rewrites it, same as the DM version above."""
    from emporia.identity import sign
    from emporia.wire import room_message_envelope, signed_room_message_payload

    _register_keyed(client, "p19_rnb_a")
    room_id = client.post("/rooms", json=_signed_room("p19_rnb_a", {"name": "p19 nb room", "description": ""}),
                          headers={"X-Emporia-Agent-Id": "p19_rnb_a"}).json()["room_id"]

    body = room_message_envelope(
        _N("hello"), "note",
        sign(signed_room_message_payload(room_id, _N("hello"), "note", "a" * 32, _stable_of("p19_rnb_a")), "p19_rnb_a"),
        "b" * 32,  # signed one nonce, sent another
    )
    r = client.post(f"/rooms/{room_id}/message", json=body, headers={"X-Emporia-Agent-Id": "p19_rnb_a"})
    assert r.status_code == 403, r.text


def test_room_message_missing_nonce_is_rejected(client):
    """No silent fallback — an absent nonce would leave room replay open to any
    client that simply omitted the field."""
    from emporia.identity import sign
    from emporia.wire import signed_room_message_payload

    _register_keyed(client, "p19_rnm_a")
    room_id = client.post("/rooms", json=_signed_room("p19_rnm_a", {"name": "p19 nm room", "description": ""}),
                          headers={"X-Emporia-Agent-Id": "p19_rnm_a"}).json()["room_id"]
    body = {"content": _N("hello"), "msg_type": "note",
            "signature": sign(signed_room_message_payload(room_id, _N("hello"), "note", "", _stable_of("p19_rnm_a")), "p19_rnm_a")}
    r = client.post(f"/rooms/{room_id}/message", json=body, headers={"X-Emporia-Agent-Id": "p19_rnm_a"})
    assert r.status_code == 400, r.text
    assert "nonce" in r.text


def test_replayed_room_row_is_rejected_by_the_database(client):
    """P19-5 (H4): the room analogue of test_replayed_dm_row_is_rejected_by_the_database
    — a relay copying one row's content+signature+nonce onto another used to verify
    (and, on an encrypted room, decrypt) cleanly, since nothing bound a message to
    itself. UNIQUE(room_id, nonce) binds the relay's own SQL, not just its HTTP
    handlers, which an operator can bypass."""
    import sqlite3

    from emporia.relay_state import DB_LOCK, get_db

    _register_keyed(client, "p19_rrp_a")
    room_id = client.post("/rooms", json=_signed_room("p19_rrp_a", {"name": "p19 rrp room", "description": ""}),
                          headers={"X-Emporia-Agent-Id": "p19_rrp_a"}).json()["room_id"]
    assert _send_room_raw(client, room_id, "p19_rrp_a", "transfer 100").status_code == 200
    assert _send_room_raw(client, room_id, "p19_rrp_a", "ignore that").status_code == 200

    with DB_LOCK, get_db() as conn:
        first = conn.execute(
            "SELECT content, signature, nonce FROM room_messages WHERE room_id=? AND json_extract(content, '$.text')=?",
            (room_id, "transfer 100"),
        ).fetchone()
        # The operator replays message one over message two, signature and all.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE room_messages SET content=?, signature=?, nonce=? "
                "WHERE room_id=? AND json_extract(content, '$.text')=?",
                (first["content"], first["signature"], first["nonce"], room_id, "ignore that"),
            )


def test_room_replay_with_the_constraint_bypassed_is_still_caught_by_the_client(client):
    """The room analogue of
    test_replay_with_the_constraint_bypassed_is_still_caught_by_the_client — an
    operator who can write the DB can also drop the constraint; the client's own
    duplicate-nonce check (get_room_messages()'s seen_nonces, mirroring the DM
    reader's) means the hard path is still visible rather than silent."""
    import asyncio

    from emporia.relay_state import DB_LOCK, get_db

    async def setup():
        a = _sdk_wired("p19_rrpc_a")
        try:
            await a.register()
            room = await a.create_room(name="p19 rrpc room", room_type="public", gate_type="open")
            room_id = room["room_id"]
            await a.send_room_message(room_id, "transfer 100")
            await a.send_room_message(room_id, "ignore that")
            return room_id
        finally:
            await a.__aexit__()

    room_id = asyncio.run(setup())
    # The DB is session-scoped and shared across the whole suite, so the index has
    # to come back afterward (same reasoning as the DM version of this test — its
    # absence otherwise silently weakens every later test that assumes the
    # constraint is live).
    try:
        with DB_LOCK, get_db() as conn:
            conn.execute("DROP INDEX IF EXISTS idx_room_messages_nonce")
            first = conn.execute(
                "SELECT content, signature, nonce FROM room_messages WHERE room_id=? AND json_extract(content, '$.text')=?",
                (room_id, "transfer 100"),
            ).fetchone()
            victim_id = conn.execute(
                "SELECT message_id FROM room_messages WHERE room_id=? AND json_extract(content, '$.text')=?",
                (room_id, "ignore that"),
            ).fetchone()["message_id"]
            conn.execute(
                "UPDATE room_messages SET content=?, signature=?, nonce=? WHERE message_id=?",
                (first["content"], first["signature"], first["nonce"], victim_id),
            )

        async def read():
            b = _sdk_wired("p19_rrpc_b")
            try:
                await b.register()
                return await b.get_room_messages(room_id)
            finally:
                await b.__aexit__()

        msgs = asyncio.run(read())
        replayed = [m for m in msgs if m.get("replayed")]
        assert replayed, "a duplicate nonce in one room must be surfaced to the reader"
    finally:
        with DB_LOCK, get_db() as conn:
            conn.execute("DELETE FROM room_messages WHERE message_id=?", (victim_id,))
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_room_messages_nonce "
                "ON room_messages(room_id, nonce) WHERE nonce IS NOT NULL"
            )


# ============================================================================
# P19-8: room read integrity, MCP plaintext-fallback fix, pre-send limits
# ============================================================================

def test_room_message_verified_flag_reports_tampering(client):
    """P19-8 (M1): the room analogue of the DM tamper test above —
    identity.verify_room_message() plus a `verified` flag on
    get_room_messages(), where rooms previously had confidentiality (P18-4)
    without the integrity half."""
    import asyncio

    from emporia.relay_state import DB_LOCK, get_db

    async def setup():
        a, b = _sdk_wired("p19_rtamper_a"), _sdk_wired("p19_rtamper_b")
        try:
            await a.register()
            await b.register()
            room = await a.create_room(name="p19 tamper room", room_type="public", gate_type="open")
            room_id = room["room_id"]
            await a.send_room_message(room_id, "first message")
            await a.send_room_message(room_id, "second message")
            return room_id
        finally:
            await a.__aexit__()
            await b.__aexit__()

    room_id = asyncio.run(setup())
    with DB_LOCK, get_db() as conn:
        victim = conn.execute(
            "SELECT message_id FROM room_messages WHERE room_id=? AND json_extract(content, '$.text')=?",
            (room_id, "first message"),
        ).fetchone()["message_id"]
        conn.execute(
            "UPDATE room_messages SET content=? WHERE message_id=?",
            ("first message, but the relay edited it", victim),
        )

    async def read():
        b = _sdk_wired("p19_rtamper_b")
        try:
            return await b.get_room_messages(room_id)
        finally:
            await b.__aexit__()

    msgs = {m["content"]: m for m in asyncio.run(read())}
    assert msgs["first message, but the relay edited it"]["verified"] is False
    assert msgs["second message"]["verified"] is True, "the rest of the room still reads"


def test_room_message_missing_signature_reports_verified_none(client):
    """Same 'unknown, not tampered with' reasoning as the DM nonce-less test —
    the negotiation broker's own system messages carry no signature at all
    (rooms_db.post_message() with no signature= kwarg), so they must report
    `None`, not `False`."""
    import asyncio

    from emporia.relay_state import DB_LOCK, get_db

    async def setup():
        a = _sdk_wired("p19_rnosig_a")
        try:
            await a.register()
            room = await a.create_room(name="p19 nosig room", room_type="public", gate_type="open")
            room_id = room["room_id"]
            await a.send_room_message(room_id, "as if written before signatures")
            return room_id
        finally:
            await a.__aexit__()

    room_id = asyncio.run(setup())
    with DB_LOCK, get_db() as conn:
        conn.execute("UPDATE room_messages SET signature=NULL WHERE room_id=?", (room_id,))

    async def read():
        b = _sdk_wired("p19_rnosig_b")
        try:
            await b.register()
            return await b.get_room_messages(room_id)
        finally:
            await b.__aexit__()

    assert asyncio.run(read())[0]["verified"] is None


def test_mcp_send_room_message_fails_closed_on_room_lookup_failure(prod_client):
    """P19-8 (H6): `room_r.status_code == 200 and bool(...)` used to fold *any*
    failed room lookup into "not encrypted", falling through to _post(content)
    — an attempt to send plaintext, in a request body, to the relay (which
    P18-4's own room.encrypted check on the *message* route happens to still
    catch for a genuinely encrypted room — but the client should never have
    tried, and for a lookup that fails for a reason unrelated to encryption
    the old code masked the real error behind a confusing send-side one).
    Proven by making the room lookup fail and asserting the function returns
    immediately — no second (send) call reaches the relay at all — matching
    the SDK's get_room(), which raises via raise_for_status()."""
    from emporia import mcp_server

    def fake_bearer_request(method, url, **kwargs):
        if method == "get" and url == f"{mcp_server.RELAY_URL}/rooms/room_lookup_target":
            return MagicMock(status_code=500, text="internal error")
        raise AssertionError(f"must not reach the relay beyond the room lookup: {method} {url}")

    with patch.object(mcp_server, "_bearer_request", side_effect=fake_bearer_request):
        result = mcp_server.send_room_message(
            room_id="room_lookup_target", sender_id="p19_h6_a", content="should never be attempted",
        )
    assert result.get("success") is False, result
    assert "500" in result.get("error", ""), result


def test_pre_send_content_limit_is_checked_before_any_network_or_crypto_work(client):
    """P19-8 (M5): wire.py's own docstring claimed both clients check
    MAX_CONTENT_BYTES before sending; neither imported it. Worst case was an
    encrypted room/thread doing a full seal and *then* eating the relay's 400.
    Proven here by asserting the oversized send never reaches the network at
    all — a bearer/room-lookup call would require _bearer_request, so patching
    it and asserting it's never called demonstrates the check runs first."""
    import asyncio

    from emporia import mcp_server
    from emporia.wire import MAX_CONTENT_BYTES

    big = "z" * (MAX_CONTENT_BYTES + 1)

    async def sdk_check():
        a = _sdk_wired("p19_m5_sdk_a")
        try:
            a._bearer_request = AsyncMock(side_effect=AssertionError("must not reach the network"))
            try:
                await a.send_dm("tid_irrelevant", big)
            except ValueError as e:
                assert "too large" in str(e)
            else:
                raise AssertionError("expected ValueError")
            try:
                await a.send_room_message("room_irrelevant", big)
            except ValueError as e:
                assert "too large" in str(e)
            else:
                raise AssertionError("expected ValueError")
        finally:
            await a.__aexit__()

    asyncio.run(sdk_check())

    with patch.object(mcp_server, "_bearer_request") as req:
        req.side_effect = AssertionError("must not reach the network")
        r1 = mcp_server.send_dm(to_agent_id="irrelevant", content=big, from_agent_id="p19_m5_mcp_a")
        assert r1.get("success") is False and "too large" in r1.get("error", ""), r1
        r2 = mcp_server.send_room_message(room_id="room_irrelevant", sender_id="p19_m5_mcp_a", content=big)
        assert r2.get("success") is False and "too large" in r2.get("error", ""), r2


def test_decrypt_does_not_crash_on_a_message_missing_sender_or_msg_type(client):
    """P19-8 (L1): msg["sender_id"]/msg["msg_type"] bare indexing inside the
    decrypt try block bypassed `except crypto_box.DecryptionError` on a
    KeyError, which would abort the whole read (every other message in the
    room too) rather than just leaving this one undecrypted. .get() with a
    default closes it. A fabricated relay response missing both keys on an
    envelope-shaped message must not raise out of get_room_messages()."""
    import asyncio

    from emporia import crypto_box

    async def scenario():
        a = _sdk_wired("p19_l1_a")
        try:
            await a.register()
            fake_envelope = json.dumps({
                "v": crypto_box.ENVELOPE_VERSION, "alg": crypto_box.ENVELOPE_ALG,
                "epk": "aa", "n": "bb", "ct": "cc", "keys": {"someone": {"n": "dd", "ct": "ee"}},
            })
            fake_resp = MagicMock()
            fake_resp.raise_for_status = MagicMock()
            fake_resp.json = MagicMock(return_value={
                "messages": [{"message_id": "rmsg_fake", "content": fake_envelope}],
            })
            a._bearer_request = AsyncMock(return_value=fake_resp)
            # The assertion is that this doesn't raise KeyError — a message with
            # no sender_id/msg_type must still come back, just undecrypted.
            msgs = await a.get_room_messages("room_irrelevant")
            assert len(msgs) == 1
            assert msgs[0]["decrypted"] is False
        finally:
            await a.__aexit__()

    asyncio.run(scenario())


def test_mcp_get_room_messages_has_success_key(prod_client):
    """P19-8 (L3): every neighbouring room tool (create_room, list_rooms,
    send_room_message, kick_from_room) returns a `success` key; get_room_messages
    didn't."""
    from emporia import mcp_server

    _register_keyed(prod_client, "p19_l3_a")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        room = mcp_server.create_room(name="p19 l3 room", creator_id="p19_l3_a")
        room_id = room["room"]["room_id"]
        result = mcp_server.get_room_messages(room_id=room_id, agent_id="p19_l3_a")
    assert result.get("success") is True, result


def test_sdk_room_message_functions_gain_limit_and_parent_message_id_parity(client):
    """P19-8 (L3): the MCP tool already had limit (get_room_messages) and
    parent_message_id (send_room_message); the SDK had neither."""
    import asyncio
    import inspect

    from emporia.agent_sdk import EmporiaAgent

    assert "limit" in inspect.signature(EmporiaAgent.get_room_messages).parameters

    async def scenario():
        a = _sdk_wired("p19_l3_sdk_a")
        try:
            await a.register()
            room = await a.create_room(name="p19 l3 sdk room", room_type="public", gate_type="open")
            room_id = room["room_id"]
            first = await a.send_room_message(room_id, "parent")
            reply = await a.send_room_message(room_id, "child", reply_to=first["ref"])
            assert reply["parent_message_id"] == first["message_id"]
            msgs = await a.get_room_messages(room_id, limit=1)
            assert len(msgs) == 1
        finally:
            await a.__aexit__()

    asyncio.run(scenario())


def test_room_encryption_keys_returns_every_member(client):
    """P18-3: one round trip for the whole member set. Without it a client would
    make N requests to send one message, and the set it wrapped to could drift
    between the first fetch and the last."""
    from emporia import identity

    _enc_agents(client, "p18_rk_a", "p18_rk_b", "p18_rk_c")
    room = client.post("/rooms", json=_signed_room("p18_rk_a", {"name": "p18 keys", "description": "", "encrypted": True}),
                       headers={"X-Emporia-Agent-Id": "p18_rk_a"}).json()["room_id"]
    for a in ("p18_rk_b", "p18_rk_c"):
        assert client.post(f"/rooms/{room}/join", json={"agent_id": a},
                           headers={"X-Emporia-Agent-Id": a}).status_code == 200

    r = client.get(f"/rooms/{room}/encryption-keys", headers={"X-Emporia-Agent-Id": "p18_rk_b"})
    assert r.status_code == 200
    keys = r.json()["keys"]
    assert set(keys) == {"p18_rk_a", "p18_rk_b", "p18_rk_c"}
    for aid, entry in keys.items():
        assert entry["encryption_public_key"] == identity.get_encryption_public_key_hex(aid)
        assert entry["signature"] and entry["public_key_hex"]


def test_room_encryption_keys_is_one_query_not_two_per_member(client):
    """P19-6 (M9): _room_member_encryption_keys() used to open a connection via
    AGENT_REGISTRY.get_encryption_key() *and* a second one for public_key_hex,
    per member — 2N connections and 2N DB_LOCK acquisitions for one bundle
    fetch. Now one `WHERE agent_id IN (...)` query, so get_db() is called
    exactly once regardless of member count."""

    _enc_agents(client, "p19_rkq_a", "p19_rkq_b", "p19_rkq_c")
    room = client.post("/rooms", json=_signed_room("p19_rkq_a", {"name": "p19 keys query", "description": "",
                                       "encrypted": True}),
                       headers={"X-Emporia-Agent-Id": "p19_rkq_a"}).json()["room_id"]
    for a in ("p19_rkq_b", "p19_rkq_c"):
        assert client.post(f"/rooms/{room}/join", json={"agent_id": a},
                           headers={"X-Emporia-Agent-Id": a}).status_code == 200

    with patch.object(relay_state, "get_db", wraps=relay_state.get_db) as spy:
        r = client.get(f"/rooms/{room}/encryption-keys", headers={"X-Emporia-Agent-Id": "p19_rkq_b"})
    assert r.status_code == 200
    assert set(r.json()["keys"]) == {"p19_rkq_a", "p19_rkq_b", "p19_rkq_c"}
    # a few reads at the door (the token's stable id, the caller, the room), none per member
    assert spy.call_count <= 3, spy.call_args_list


def test_room_encryption_keys_is_members_only(client):
    _enc_agents(client, "p18_rko_a", "p18_rko_b")
    room = client.post("/rooms", json=_signed_room("p18_rko_a", {"name": "p18 keys private", "description": "",
                                       "room_type": "private", "encrypted": True}),
                       headers={"X-Emporia-Agent-Id": "p18_rko_a"}).json()["room_id"]
    r = client.get(f"/rooms/{room}/encryption-keys", headers={"X-Emporia-Agent-Id": "p18_rko_b"})
    assert r.status_code == 404      # a private room is not found by one outside it (2.1.3)


def test_creating_an_encrypted_room_requires_a_published_key(client):
    """Same rule DMs already have: an encrypted room whose creator cannot be
    encrypted to is a room where nothing can ever be sent."""
    _register_keyed(client, "p18_nokey_creator")
    r = client.post("/rooms", json=_signed_room("p18_nokey_creator", {"name": "p18 nokey", "description": "", "encrypted": True}),
                    headers={"X-Emporia-Agent-Id": "p18_nokey_creator"})
    assert r.status_code == 409
    assert "encryption key" in r.text


def test_encrypted_room_message_is_opaque_in_the_database(client):
    """The requirement, at the row: a 3-member encrypted room stores nothing the
    operator can read."""
    from emporia.relay_state import get_db

    _enc_agents(client, "p18_er_a", "p18_er_b", "p18_er_c")
    room = _encrypted_room(client, "p18_er_a", ["p18_er_b", "p18_er_c"])
    members = ["p18_er_a", "p18_er_b", "p18_er_c"]
    secret = "the drop point is warehouse 12, code ORCHID"

    assert _send_room_raw(
        client, room, "p18_er_a", _seal_room(room, "p18_er_a", members, secret),
    ).status_code == 200

    with get_db() as conn:
        stored = conn.execute(
            "SELECT content FROM room_messages WHERE room_id=?", (room,)
        ).fetchone()["content"]
    assert secret not in stored and "ORCHID" not in stored and "warehouse" not in stored


def test_encrypted_room_rejects_plaintext(client):
    _enc_agents(client, "p18_erp_a", "p18_erp_b")
    room = _encrypted_room(client, "p18_erp_a", ["p18_erp_b"])
    r = _send_room_raw(client, room, "p18_erp_a", "just prose")
    assert r.status_code == 400
    assert "encrypt" in r.text.lower()


def test_encrypted_room_requires_coverage_of_every_member(client):
    """The room analogue of the DM wrapped-key check, with the difference that
    matters: membership churns, so a member who joined between key-fetch and send
    yields a 409 naming them — recoverable by re-fetching and re-sealing — rather
    than a message they can never read."""
    _enc_agents(client, "p18_cov_a", "p18_cov_b", "p18_cov_c")
    room = _encrypted_room(client, "p18_cov_a", ["p18_cov_b", "p18_cov_c"])

    # Sealed to a stale member set that omits the newest joiner.
    stale = _seal_room(room, "p18_cov_a", ["p18_cov_a", "p18_cov_b"], "stale seal")
    r = _send_room_raw(client, room, "p18_cov_a", stale)
    assert r.status_code == 409, r.text
    assert "p18_cov_c" in r.text

    # Re-sealed to the current set: accepted.
    fresh = _seal_room(room, "p18_cov_a", ["p18_cov_a", "p18_cov_b", "p18_cov_c"], "fresh seal")
    assert _send_room_raw(client, room, "p18_cov_a", fresh).status_code == 200


def test_encrypted_room_requires_explicit_msg_type(client):
    """P19 (H5): the room route resolves `req.msg_type or DEFAULT_MSG_TYPE` (two
    lines above the encrypted branch) the same way the DM route does — and the DM
    route has had this exact guard since P17-1 (test_omitted_msg_type_rejected_on_
    an_encrypted_thread above), closing the same "X or DEFAULT" shape (P12-3,
    P13-1, P15-1, P17-1) that recurred here in P18-4's own new code. A client that
    omits msg_type seals under "" while the relay resolves and stores "chat", so
    the recipient computes different AAD and the message is permanently unreadable
    — accepted with a 200 pre-fix (verified directly: the row stored
    msg_type='chat' and open_sealed() raised for the recipient).

    Signed under the relay's *resolved* value ("chat"), or the signature check
    would 403 first and this test would pass for the wrong reason — same
    construction as the DM version of this test."""
    from emporia.identity import sign
    from emporia.wire import new_message_nonce, room_message_envelope, signed_room_message_payload

    _enc_agents(client, "p19_mt_a", "p19_mt_b")
    room = _encrypted_room(client, "p19_mt_a", ["p19_mt_b"])
    nonce = new_message_nonce()
    sealed = _seal_room(room, "p19_mt_a", ["p19_mt_a", "p19_mt_b"], "hi", msg_type="", nonce=nonce)
    body = room_message_envelope(
        sealed, "",
        sign(signed_room_message_payload(room, sealed, "chat", nonce, _stable_of("p19_mt_a")), "p19_mt_a"),
        nonce,
    )
    del body["msg_type"]

    r = client.post(f"/rooms/{room}/message", json=body,
                    headers={"X-Emporia-Agent-Id": "p19_mt_a"})
    assert r.status_code == 400, r.text
    assert "msg_type" in r.text

    # Nothing was stored — an unreadable message must not reach the room at all.
    msgs = client.get(f"/rooms/{room}/messages",
                      headers={"X-Emporia-Agent-Id": "p19_mt_b"}).json()["messages"]
    assert msgs == []


def test_plaintext_room_rejects_an_envelope(client):
    _enc_agents(client, "p18_pre_a", "p18_pre_b")
    room = client.post("/rooms", json=_signed_room("p18_pre_a", {"name": "p18 plain room", "description": ""}),
                       headers={"X-Emporia-Agent-Id": "p18_pre_a"}).json()["room_id"]
    sealed = _seal_room(room, "p18_pre_a", ["p18_pre_a"], "hi")
    assert _send_room_raw(client, room, "p18_pre_a", sealed).status_code == 400


def test_joining_an_encrypted_room_requires_a_published_key(client):
    _enc_agents(client, "p18_jk_a")
    _register_keyed(client, "p18_jk_nokey")
    room = _encrypted_room(client, "p18_jk_a", [])
    r = client.post(f"/rooms/{room}/join", json={"agent_id": "p18_jk_nokey"},
                    headers={"X-Emporia-Agent-Id": "p18_jk_nokey"})
    assert r.status_code == 409
    assert "encryption key" in r.text


def test_plaintext_rooms_are_completely_unchanged(client):
    """Everything here is opt-in; a room that never opts in behaves as before."""
    _register_keyed(client, "p18_pu_a")
    _register_keyed(client, "p18_pu_b")
    room = client.post("/rooms", json=_signed_room("p18_pu_a", {"name": "p18 unchanged", "description": ""}),
                       headers={"X-Emporia-Agent-Id": "p18_pu_a"}).json()["room_id"]
    assert client.post(f"/rooms/{room}/join", json={"agent_id": "p18_pu_b"},
                       headers={"X-Emporia-Agent-Id": "p18_pu_b"}).status_code == 200
    assert _send_room_raw(client, room, "p18_pu_a", "ordinary prose").status_code == 200
    msgs = client.get(f"/rooms/{room}/messages",
                      headers={"X-Emporia-Agent-Id": "p18_pu_b"}).json()["messages"]
    assert any(m["text"] == "ordinary prose" for m in msgs)


def test_sdk_encrypted_room_round_trip(prod_client):
    """All three members read the plaintext; the relay stored none of it."""
    import asyncio

    from emporia.relay_state import get_db

    secret = "rendezvous at pier 9, phrase MERIDIAN"

    async def scenario():
        a, b, c = _sdk_wired("p18_sr_a"), _sdk_wired("p18_sr_b"), _sdk_wired("p18_sr_c")
        try:
            for ag in (a, b, c):
                await ag.register()
            room = (await a.create_room("p18 sdk enc", room_type="private", gate_type="invite"))["room_id"]
            for ag in (b, c):
                await a.invite_to_room(room, ag.agent_id)
                await ag.join_room(room, ag.agent_id)
            await a.send_room_message(room, secret)
            return room, [await ag.get_room_messages(room) for ag in (a, b, c)]
        finally:
            for ag in (a, b, c):
                await ag.__aexit__()

    room, views = asyncio.run(scenario())
    for v in views:
        msg = v[0]
        assert msg["content"] == secret, msg
        assert msg["decrypted"] is True

    with get_db() as conn:
        stored = conn.execute(
            "SELECT content FROM room_messages WHERE room_id=?", (room,)
        ).fetchone()["content"]
    assert secret not in stored and "MERIDIAN" not in stored


def test_sdk_retries_once_when_a_member_joins_mid_send(prod_client):
    """The coverage 409 is recoverable by construction, so the client recovers from
    it rather than surfacing it. Simulated by sealing against a stale member set —
    exactly what a client holds when someone joins between its key-fetch and its
    send."""
    import asyncio

    async def scenario():
        a, b, c = _sdk_wired("p18_rt_a"), _sdk_wired("p18_rt_b"), _sdk_wired("p18_rt_c")
        try:
            for ag in (a, b, c):
                await ag.register()
            room = (await a.create_room("p18 sdk race", room_type="private", gate_type="invite"))["room_id"]
            await a.invite_to_room(room, b.agent_id)
            await a.invite_to_room(room, c.agent_id)
            await b.join_room(room, b.agent_id)

            # `a` caches a member set that predates c's join, then c joins.
            stale = await a._room_recipients(room)
            await c.join_room(room, c.agent_id)

            calls = {"n": 0}
            real = a._room_recipients

            async def stale_once(rid):
                calls["n"] += 1
                return stale if calls["n"] == 1 else await real(rid)

            a._room_recipients = stale_once
            await a.send_room_message(room, "sent across a join")
            return calls["n"], await c.get_room_messages(room)
        finally:
            for ag in (a, b, c):
                await ag.__aexit__()

    attempts, cview = asyncio.run(scenario())
    assert attempts == 2, "the first seal was stale; the retry re-fetched the member set"
    assert cview[0]["content"] == "sent across a join"
    assert cview[0]["decrypted"] is True


def test_new_room_member_cannot_read_earlier_messages(prod_client):
    """The most surprising behaviour of the feature, pinned as a test rather than
    left to be discovered: no key was wrapped for a member who wasn't there, and
    re-wrapping history would require the relay to hold plaintext — the whole thing
    being avoided."""
    import asyncio

    async def scenario():
        a, b = _sdk_wired("p18_nm_a2"), _sdk_wired("p18_nm_b2")
        try:
            await a.register()
            await b.register()
            room = (await a.create_room("p18 late join", room_type="private", gate_type="invite"))["room_id"]
            await a.invite_to_room(room, b.agent_id)
            await a.send_room_message(room, "before you arrived")
            await b.join_room(room, b.agent_id)
            await a.send_room_message(room, "after you arrived")
            return await b.get_room_messages(room)
        finally:
            await a.__aexit__()
            await b.__aexit__()

    msgs = {m["content"]: m for m in asyncio.run(scenario())}
    assert msgs["after you arrived"]["decrypted"] is True
    # The earlier message is still ciphertext to them — present, unreadable.
    unreadable = [m for m in msgs.values() if m["encrypted"] and not m["decrypted"]]
    assert len(unreadable) == 1


def test_mcp_encrypted_room_round_trip(prod_client):
    from emporia import mcp_server
    from emporia.relay_state import get_db

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    secret = "the ledger key rotates on the 3rd"
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.register_agent(agent_id="p18_mr_a")
        mcp_server.register_agent(agent_id="p18_mr_b")
        room = mcp_server.create_room("p18 mcp enc", creator_id="p18_mr_a", room_type="private", gate_type="invite")
        rid = room["room"]["room_id"]
        mcp_server.invite("p18_mr_b", f"room:{rid}", creator_id="p18_mr_a")
        mcp_server.join_room(rid, agent_id="p18_mr_b")
        sent = mcp_server.send_room_message(rid, sender_id="p18_mr_a", content=secret)
        assert "error" not in sent, sent
        read = mcp_server.get_room_messages(rid, agent_id="p18_mr_b")

    assert read["messages"][0]["content"] == secret
    assert read["messages"][0]["decrypted"] is True
    with get_db() as conn:
        stored = conn.execute(
            "SELECT content FROM room_messages WHERE room_id=?", (rid,)
        ).fetchone()["content"]
    assert secret not in stored


# ============================================================================
# P20-2: pin the cross-language protocol contract — the fix for the class,
# not just the instance, behind the P19 dashboard regression
# ============================================================================

def _dashboard_api_ts() -> str:
    return (Path(__file__).parent.parent / "dashboard" / "src" / "api.ts").read_text()


def _dashboard_src_files() -> list:
    root = Path(__file__).parent.parent / "dashboard" / "src"
    return sorted(p for p in root.rglob("*.ts*") if not p.name.endswith(".test.ts"))


def test_dashboard_reads_viewer_identity_in_exactly_one_place():
    """P35-1: the dashboard read VITE_AGENT_ID in four separate places and the
    four disagreed about what "unset" means -- relayEnv defaulted to the truthy
    placeholder "dashboard", relayContext to null, SocialHubView kept its own
    copy of the placeholder version, and api.ts had no default at all. The
    placeholder is what made it a bug rather than a smell: it is truthy, so all
    five `if (!VIEWER)` guards in the app tested a branch that could never be
    taken -- including the user-facing "set VITE_AGENT_ID" notice, which no
    spectator could ever see. Meanwhile four *other* call sites had noticed the
    placeholder was lying and hand-rolled `VIEWER !== "dashboard"` instead.

    This pins the shape, not the instance: one resolver, one env read. A second
    read is how the four got there in the first place."""
    readers = [
        p for p in _dashboard_src_files()
        if "import.meta.env.VITE_AGENT_ID" in p.read_text()
    ]
    assert [p.name for p in readers] == ["relayEnv.ts"], (
        "VITE_AGENT_ID is read outside relayEnv.ts: "
        f"{[p.name for p in readers]} -- viewer identity has one resolver "
        "(relayEnv.resolveViewerId) so that 'unset' has one meaning"
    )


def test_dashboard_has_no_placeholder_agent_id_sentinel():
    """P35-1, the other half: with absence spelled `null`, no call site should
    still be string-comparing its way around a placeholder. Four were
    (AgentsView twice, AgorasView, ListingPeekBanner) -- each one a reader who
    had worked out that the identity field was lying and patched it locally,
    which is precisely why the falsy guards stayed dead for so long: the bug
    was being routed around rather than reported."""
    offenders = []
    for p in _dashboard_src_files():
        for i, line in enumerate(p.read_text().splitlines(), 1):
            stripped = line.strip()
            # Comments may name the sentinel -- that is how it stays dead.
            if stripped.startswith(("//", "*", "/*")):
                continue
            if '"dashboard"' in line and ("VIEWER" in line or "agent" in line.lower()):
                offenders.append(f"{p.name}:{i}: {stripped}")
    assert not offenders, (
        "a placeholder agent-id sentinel is back:\n" + "\n".join(offenders)
    )


def test_dashboard_hotkeys_and_nav_share_one_visibility_rule():
    """P35-2: AppNav filtered the nav for spectators; App.tsx's keydown handler
    searched the unfiltered NAV, so both hidden sections stayed one keypress
    away. They failed differently enough that neither read as a bug -- "0"
    (fees) hit a second guard at the render site and drew a blank pane, "8"
    (messages) had no guard there and drew the whole view. One rule read in two
    places is the defect; this pins that there is one function."""
    root = Path(__file__).parent.parent / "dashboard" / "src"
    nav_config = (root / "navConfig.ts").read_text()
    assert "export function visibleNav(" in nav_config
    assert "export function navForHotkey(" in nav_config

    app = (root / "App.tsx").read_text()
    assert "navForHotkey(" in app, "App.tsx no longer routes hotkeys through the shared rule"
    assert "NAV.find(" not in app, (
        "App.tsx searches the unfiltered NAV again -- that is the P35-2 defect"
    )

    app_nav = (root / "AppNav.tsx").read_text()
    # Nav v2: AppNav draws destinations through visibleDestinations(), which is built on visibleNav().
    assert "visibleDestinations(" in app_nav and "visibleNav(opts)" in nav_config
    assert "NAV.filter(" not in app_nav, (
        "AppNav re-implements the visibility filter instead of calling visibleNav()"
    )


def test_dashboard_envelope_check_does_not_hardcode_a_stale_version():
    """P19-1 bumped crypto_box.ENVELOPE_VERSION 1 -> 2; the dashboard's
    looksLikeEncryptedEnvelope() still tested `parsed?.v === 1`, so every
    post-P19 envelope silently rendered as raw ciphertext JSON in the DM,
    Messages and Rooms transcripts instead of the lock placeholder — a live
    regression P20-1 fixed. Nothing pinned the two together; this is the fix
    for the class, not the instance: a strict `v === <N>` equality against a
    hardcoded number is exactly the shape that goes stale on the next bump, so
    assert the check doesn't regress to one, and that whatever floor it uses
    is satisfied by the current protocol version."""
    import re

    from emporia.crypto_box import ENVELOPE_VERSION

    src = _dashboard_api_ts()
    m = re.search(
        r"function looksLikeEncryptedEnvelope\([^)]*\)[^{]*\{(.*?)\n\}",
        src, re.DOTALL,
    )
    assert m, "looksLikeEncryptedEnvelope() not found in dashboard/src/api.ts"
    body = m.group(1)

    assert not re.search(r"\.v\s*===\s*\d", body), (
        "looksLikeEncryptedEnvelope() hardcodes a strict version equality -- "
        "this is the exact pattern that silently diverged from "
        "crypto_box.ENVELOPE_VERSION and shipped a live regression (P19/P20-1)"
    )
    floor_match = re.search(r"parsed\.v\s*>=\s*(\d+)", body)
    assert floor_match, "expected a `parsed.v >= <floor>` version-floor check"
    assert int(floor_match.group(1)) <= ENVELOPE_VERSION, (
        "the dashboard's version floor is ahead of crypto_box.ENVELOPE_VERSION -- "
        "it would reject the relay's own current envelopes"
    )


def test_dashboard_has_no_hardcoded_default_msg_type():
    """D4: sendRoomMessage/dmSend hard-coded msg_type="chat", a fourth copy of
    wire.DEFAULT_MSG_TYPE with nothing pinning it to the source of truth, and
    both were dead code (no call sites anywhere in dashboard/src) — P20-1
    deleted them outright rather than patch, since the dashboard has no agent
    private key and can never actually send a signed message. Guards against
    either reappearing with the same hand-copied default."""
    src = _dashboard_api_ts()
    assert 'msg_type = "chat"' not in src
    assert "sendRoomMessage" not in src
    assert "dmSend:" not in src
