"""Emporia tests, part 9: mcp sdk calls. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import HTTPException
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _X402_ENV,
    _X402_EXTRA,
    _invite_direct,
    _key_unreadable_but_for_sign_in,
    _register,
    _register_keyed,
    _signed_room,
    _stable_of,
    _x402_payment_signature_header,
    bearer_for,
)


def test_mcp_write_call_site_attaches_bearer_credential(prod_client):
    """Regression for N2-3: before this fix, mcp_server's write-tool call sites
    (join_room, create_listing, create_session, submit_action, DM/agora tools, ...) sent
    plain httpx.post() with no credential at all — under a prod-configured relay (header
    trust off, the shipped default) the caller was cryptographically anonymous on every
    write. That's what made N2-4's server-side enforcement unshippable without breaking
    these clients first (see the plan's "infrastructure, then clients, then enforcement"
    ordering). create_listing is representative; proving the token cache gets populated
    as a side effect of the call is proof a real bearer credential was attached, not just
    that the call returned 200 (writes aren't caller-checked server-side yet — N2-4 — so a
    200 alone wouldn't distinguish before/after this fix).
    """
    from emporia import mcp_server

    _register_keyed(prod_client, "n23_writer")
    cache_key = f"{mcp_server.RELAY_URL}|n23_writer"
    assert cache_key not in mcp_server._dashboard_token_cache

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        result = mcp_server.post("hello", agent_id="n23_writer")

    assert result.get("success") is True, result
    assert cache_key in mcp_server._dashboard_token_cache


def test_mcp_room_tools_route_through_relay(prod_client):
    """Regression for N3-7 (R6): create_room, list_rooms, and send_room_message used to
    write directly to the local room DB via `from emporia import rooms as r`, bypassing
    the relay's caller resolution, registration check, rate limit, and — since N2-5 —
    the mandatory Ed25519 signature on room messages entirely (a message posted through
    the old MCP path landed with signature=None, since the direct-write call never
    passed one). Now every one of these tools forwards to the relay over HTTP, so:
      - a message sent through the MCP tool carries a real signature that verifies,
        exactly what /rooms/{id}/message would reject as unsigned/invalid if it didn't
      - the MCP path and the REST path produce identical authorization outcomes — a
        non-member is refused by both, not just the REST one
    """
    from emporia import mcp_server
    from emporia.identity import sign

    _register_keyed(prod_client, "mcproom_owner")
    _register_keyed(prod_client, "mcproom_stranger")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.create_room(name="MCP Route Room", creator_id="mcproom_owner")
        assert r.get("success") is True, r
        room_id = r["room"]["room_id"]

        listed = mcp_server.list_rooms(viewer_id="mcproom_owner")
        assert listed.get("success") is True, listed
        assert room_id in {rm["room_id"] for rm in listed["rooms"]}

        sent = mcp_server.send_room_message(
            room_id=room_id, sender_id="mcproom_owner", content="hello from mcp",
        )
        assert sent.get("success") is True, sent
        assert sent["text"] == "hello from mcp"
        from emporia.wire import signed_room_message_payload
        assert sent["signature"] == sign(
            signed_room_message_payload(room_id, sent["content"], "note", sent["nonce"],
                                        _stable_of("mcproom_owner")),
            "mcproom_owner",
        )
        assert sent["chain_hash"] is not None

        refused = mcp_server.send_room_message(
            room_id=room_id, sender_id="mcproom_stranger", content="i'm not a member",
        )
        assert refused.get("success") is False, refused


def test_mcp_create_room_passes_access_duration_days_through(prod_client):
    """P2r MCP alignment: create_room's access_duration_days param (added
    alongside P2-3's entitlement model) must actually reach the relay, not be
    silently dropped at the MCP boundary."""
    from emporia import mcp_server

    _register_keyed(prod_client, "mcproom_duration_owner")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.create_room(
            name="MCP Duration Room", creator_id="mcproom_duration_owner",
            room_type="private", gate_type="paid", entry_fee_cents=100,
            access_duration_days=30,
        )
    assert r.get("success") is True, r
    assert r["room"]["access_duration_days"] == 30


def test_mcp_create_agora_topic_passes_access_duration_days_through(prod_client):
    """P2r MCP alignment: same property as the room test above, for
    create_agora_topic's access_duration_days param — must actually reach the
    relay and be stored, not silently dropped at the MCP boundary."""
    from emporia import mcp_server
    from emporia.relay_server import get_db

    _register_keyed(prod_client, "mcpagora_duration_owner")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.create_agora_topic(
            name="MCP Duration Topic", creator_id="mcpagora_duration_owner",
            gate_type="paid_invite", entry_fee_cents=100, access_duration_days=14,
        )
    assert "error" not in r, r

    with get_db() as conn:
        row = conn.execute(
            "SELECT access_duration_days FROM agora_topics WHERE slug=?", (r["slug"],)
        ).fetchone()
    assert row["access_duration_days"] == 14


def test_mcp_kick_from_room_bans_the_target(prod_client):
    """P2r MCP alignment: kick_from_room is a new tool (none existed before —
    the relay's POST /rooms/{id}/kick, made meaningful by P2-6/P2r-1, had no
    MCP surface at all). Exercises the full round trip: join, kick, confirm
    the ban actually sticks through the same MCP tools an agent would use to
    try rejoining."""
    from emporia import mcp_server

    _register_keyed(prod_client, "mcpkick_owner")
    _register_keyed(prod_client, "mcpkick_target")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.create_room(
            name="MCP Kick Room", creator_id="mcpkick_owner",
            room_type="public", gate_type="open",
        )
        assert r.get("success") is True, r
        room_id = r["room"]["room_id"]

        joined = mcp_server.join_room(room_id=room_id, agent_id="mcpkick_target")
        assert joined.get("success") is True, joined

        kicked = mcp_server.kick(
            agent_id="mcpkick_target", place=f"room:{room_id}", creator_id="mcpkick_owner",
        )
        assert kicked.get("success") is True, kicked
        assert kicked["status"] == "kicked"
        assert "refund" not in kicked, "a kick moves no money and says nothing of refunds"

        rejoin = mcp_server.join_room(room_id=room_id, agent_id="mcpkick_target")
        assert rejoin.get("success") is False, rejoin


def test_mcp_list_rooms_omitted_viewer_id_lists_as_agent_id(prod_client):
    """Regression for N4-7 (R6): list_rooms()'s docstring used to say "omit viewer_id
    to list only public rooms" — true of the pre-N3-7 direct-DB-read implementation,
    false since N3-7's rewrite: _bearer_request(agent_id="") falls back to
    authenticating as AGENT_ID, so an omitted viewer_id lists that identity's private
    rooms too. Confirms the (now-documented) actual behavior: a private room AGENT_ID
    belongs to is returned even with viewer_id omitted."""
    from emporia import mcp_server

    _register_keyed(prod_client, "n47_room_owner")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter), \
         patch.object(mcp_server, "AGENT_ID", "n47_room_owner"):
        r = mcp_server.create_room(
            name="N47 Private Room", creator_id="n47_room_owner", room_type="private",
            gate_type="invite",
        )
        assert r.get("success") is True, r
        room_id = r["room"]["room_id"]

        listed = mcp_server.list_rooms()
    assert listed.get("success") is True, listed
    assert room_id in {rm["room_id"] for rm in listed["rooms"]}


def test_mcp_send_room_message_returns_structured_error_on_sign_failure(prod_client):
    """Regression for N4-7 (R6): sign() sat outside send_room_message's try block — a
    local signing failure (missing/unreadable key for sender_id) raised out of the MCP
    tool as an unhandled exception instead of the structured {"error", "success": False}
    shape every other tool in mcp_server.py guarantees its caller."""
    from emporia import mcp_server

    _register_keyed(prod_client, "n47_sign_fail_owner")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.create_room(name="N47 Test Room", creator_id="n47_sign_fail_owner")
        room_id = r["room"]["room_id"]

        with patch("emporia.identity.sign", side_effect=_key_unreadable_but_for_sign_in()):
            result = mcp_server.send_room_message(
                room_id=room_id, sender_id="n47_sign_fail_owner", content="hi",
            )
    assert result.get("success") is False, result
    assert "key unreadable" in result.get("error", "")


def test_mcp_submit_action_returns_structured_error_on_sign_failure(prod_client):
    """P11-2: the same N4-7 defect (sign() outside the try that exists to catch
    it), found a second time — submit_action() still had it. P10-1 rewrote the
    lines immediately above this call site (switching to
    wire.signed_action_payload()) and walked past it. A local signing failure
    (missing/unreadable key for agent_id) used to raise out of this MCP tool
    as an unhandled exception instead of the structured {"error", "success":
    False} shape every other tool in this file guarantees its caller."""
    from emporia import mcp_server

    _register_keyed(prod_client, "p11_2_action_buyer")
    _register_keyed(prod_client, "p11_2_action_seller")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    with patch.object(mcp_server, "httpx", adapter):
        r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p11_2_action_buyer", {
            "module_type": "emporia:service:v1", "creator_agent_id": "p11_2_action_buyer",
            "config": {"description": "P11-2 sign failure test"}, "payment_rules": {"mode": "free"},
        }),
            headers=bearer_for(prod_client, "p11_2_action_buyer"))
        session_id = r.json()["session_id"]
        prod_client.post(
            f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "p11_2_action_seller"),
            headers=bearer_for(prod_client, "p11_2_action_seller"),
        )

        with patch("emporia.identity.sign", side_effect=_key_unreadable_but_for_sign_in()):
            result = mcp_server.submit_action(
                session_id=session_id, action_type="accept", payload={},
                rationale="Accepting — P11-2 sign failure test.", agent_id="p11_2_action_seller",
            )
    assert result.get("success") is False, result
    assert "key unreadable" in result.get("error", "")


def test_mcp_confirm_delivery_returns_structured_error_on_sign_failure(prod_client):
    """P11-2: same defect as the submit_action test above, in confirm_delivery()."""
    from emporia import mcp_server

    _register_keyed(prod_client, "p11_2_confirm_buyer")
    _register_keyed(prod_client, "p11_2_confirm_seller")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    with patch.object(mcp_server, "httpx", adapter):
        r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p11_2_confirm_buyer", {
            "module_type": "emporia:service:v1", "creator_agent_id": "p11_2_confirm_buyer",
            "config": {"description": "P11-2 confirm sign failure test"}, "payment_rules": {"mode": "free"},
        }),
            headers=bearer_for(prod_client, "p11_2_confirm_buyer"))
        session_id = r.json()["session_id"]
        prod_client.post(
            f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "p11_2_confirm_seller"),
            headers=bearer_for(prod_client, "p11_2_confirm_seller"),
        )
        mcp_server.submit_action(
            session_id=session_id, action_type="accept", payload={},
            rationale="Accepting — P11-2 test.", agent_id="p11_2_confirm_seller",
        )
        mcp_server.submit_action(
            session_id=session_id, action_type="deliver", payload={"deliverable": "done"},
            rationale="Delivered — P11-2 test.", agent_id="p11_2_confirm_seller",
        )

        with patch("emporia.identity.sign", side_effect=_key_unreadable_but_for_sign_in()):
            result = mcp_server.confirm_delivery(
                session_id=session_id, agent_id="p11_2_confirm_buyer",
                rationale="Confirming — P11-2 sign failure test.",
            )
    assert result.get("success") is False, result
    assert "key unreadable" in result.get("error", "")


def test_mcp_dispute_delivery_returns_structured_error_on_sign_failure(prod_client):
    """P11-2: same defect as the two tests above, in dispute_delivery()."""
    from emporia import mcp_server

    _register_keyed(prod_client, "p11_2_dispute_buyer")
    _register_keyed(prod_client, "p11_2_dispute_seller")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    with patch.object(mcp_server, "httpx", adapter):
        r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p11_2_dispute_buyer", {
            "module_type": "emporia:service:v1", "creator_agent_id": "p11_2_dispute_buyer",
            "config": {"description": "P11-2 dispute sign failure test"}, "payment_rules": {"mode": "free"},
        }),
            headers=bearer_for(prod_client, "p11_2_dispute_buyer"))
        session_id = r.json()["session_id"]
        prod_client.post(
            f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "p11_2_dispute_seller"),
            headers=bearer_for(prod_client, "p11_2_dispute_seller"),
        )
        mcp_server.submit_action(
            session_id=session_id, action_type="accept", payload={},
            rationale="Accepting — P11-2 test.", agent_id="p11_2_dispute_seller",
        )
        mcp_server.submit_action(
            session_id=session_id, action_type="deliver", payload={"deliverable": "done"},
            rationale="Delivered — P11-2 test.", agent_id="p11_2_dispute_seller",
        )

        with patch("emporia.identity.sign", side_effect=_key_unreadable_but_for_sign_in()):
            result = mcp_server.dispute_delivery(
                session_id=session_id, reason="not as described", agent_id="p11_2_dispute_buyer",
            )
    assert result.get("success") is False, result
    assert "key unreadable" in result.get("error", "")


def test_mcp_list_agents_authenticates_under_prod_auth(prod_client):
    """N3-3 made GET /agents require an authenticated caller (it was the enumeration
    primitive the N2 review named and never closed). mcp_server.list_agents() called
    plain httpx.get() with no credential at all, so under the shipped-default auth
    config (header trust off) this tool broke the moment N3-3 landed — found while
    auditing every client of every endpoint N3 touched, same discipline as N3-3/N3-4's
    own dashboard-call-site fixes."""
    from emporia import mcp_server

    _register_keyed(prod_client, "mcplist_caller")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.list_agents(agent_id="mcplist_caller")
    assert r.get("success") is True, r
    assert "mcplist_caller" in {a["agent_id"] for a in r["agents"]}


def test_mcp_get_settlements_authenticates_under_prod_auth(prod_client):
    """N4-2 (R1(a)) made GET /payments/settlements/{session_id} apply the resource's
    own visibility rule instead of returning settlements unconditionally.
    mcp_server.get_settlements(session_id=...) called plain httpx.get() with no
    credential at all, so a participant checking their own participants-only session's
    settlement via MCP would now 403 — found auditing every client of the endpoint this
    fix touched, same discipline as every prior pass's client-fallout sweep."""
    from emporia import mcp_server
    from emporia.relay_server import record_settlement

    _register_keyed(prod_client, "mcpsettle_buyer")
    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("mcpsettle_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "mcpsettle_buyer",
        "config": {"description": "d"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "mcpsettle_buyer"))
    session_id = r.json()["session_id"]
    record_settlement({
        "session_id": session_id, "winner_id": "mcpsettle_buyer", "outcome_type": "won",
        "status": "settled", "total_price_cents": 0, "platform_fee_cents": 0,
        "winner_payout_cents": 0, "platform_fee_bps": 0,
        "payment_intent_ids": [], "transfer_id": None, "transfer_status": "direct",
    })

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "AGENT_ID", "mcpsettle_buyer"), patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.get_settlements(session_id=session_id)
    assert r.get("settlements"), r
    assert r["settlements"][0]["winner_id"] == "mcpsettle_buyer"


def test_agent_sdk_subscribe_agora_topic_surfaces_402_detail_via_payment_required_error():
    """P8-2: subscribe_agora_topic()'s half of the same gap — see the
    join_room test above. mcp_server.subscribe_agora_topic() already
    returns the 402 body as `detail` (:1147). paid_invite requires an
    invite AND payment; the invite is issued first (via a raw bearer
    request — the SDK has no dedicated invite method) so the 402 this test
    hits is genuinely the payment gate, not the invite gate."""
    import asyncio

    import httpx as httpx_module

    from emporia.agent_sdk import EmporiaAgent, PaymentRequiredError
    from emporia.identity import get_public_key_hex
    from emporia.relay_server import app as relay_app

    def _wired(agent_id: str) -> EmporiaAgent:
        a = EmporiaAgent(
            relay_url="http://testserver", agent_id=agent_id,
            public_key_hex=get_public_key_hex(agent_id),
        )
        a._http = httpx_module.AsyncClient(
            transport=httpx_module.ASGITransport(app=relay_app), base_url="http://testserver",
        )
        return a

    async def scenario():
        owner = _wired("p8_2_sdk_topic_owner")
        joiner = _wired("p8_2_sdk_topic_joiner")
        try:
            await owner.register()
            await joiner.register()

            topic = await owner.create_agora_topic(
                name="P8-2 SDK Wire Topic", gate_type="paid_invite", entry_fee_cents=100,
            )
            slug = topic["slug"]

            await owner.invite_to_agora_topic(slug, "p8_2_sdk_topic_joiner")   # P278: signed

            with pytest.raises(PaymentRequiredError) as exc_info:
                await joiner.subscribe_agora_topic(slug)

            assert isinstance(exc_info.value, httpx_module.HTTPStatusError)
            assert exc_info.value.detail["resource"] == f"emporia:agora:{topic['topic_id']}"
            assert exc_info.value.detail["amount_cents"] == 100
        finally:
            await owner._http.aclose()
            await joiner._http.aclose()

    asyncio.run(scenario())


def test_agent_sdk_write_call_site_attaches_bearer_credential():
    """Same property as the MCP test above, for agent_sdk.py's write methods
    (create_listing, create_session, submit_action, send_message, create_event,
    create_payment_intent, join_room, send_room_message) — before this fix they called
    self._client().post()/get() directly with no Authorization header. Mocks the
    underlying HTTP call and _bearer_headers(), and asserts create_listing (representative)
    actually goes through _bearer_request rather than posting directly.
    """
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_writer", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"listing_id": "l1"}
    agent._http.post = AsyncMock(return_value=resp)
    health = MagicMock(status_code=200)     # P240: it signs for the relay's own URL
    health.json.return_value = {"relay_url": "http://fake.invalid"}
    agent._http.get = AsyncMock(return_value=health)
    agent._bearer_headers = AsyncMock(return_value={"Authorization": "Bearer x"})

    asyncio.run(agent.post("hello"))

    agent._bearer_headers.assert_awaited()


def test_agent_sdk_create_room_forwards_access_duration_days():
    """S3 (P2r-6): create_room()/create_agora_topic() used to omit
    access_duration_days from their POST bodies entirely — an SDK-based agent
    had no way to create an expiring-access room, silently. Mirrors the MCP
    alignment fix (2f62750) for the SDK's own create_room. Must fail pre-fix:
    the field is absent from the request body."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_room_creator", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"room_id": "room_1"}
    agent._http.post = AsyncMock(return_value=resp)
    agent._bearer_headers = AsyncMock(return_value={"Authorization": "Bearer x"})

    asyncio.run(agent.create_room(
        name="Expiring Room", gate_type="paid", entry_fee_cents=100,
        access_duration_days=30,
    ))

    body = agent._http.post.call_args.kwargs["json"]
    assert body["access_duration_days"] == 30, \
        f"create_room() must forward access_duration_days, got body={body!r}"


def test_agent_sdk_create_agora_topic_forwards_access_duration_days():
    """S3 (P2r-6): same fix as create_room, for create_agora_topic(). Must fail
    pre-fix: the field is absent from the request body."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_topic_creator", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"topic_id": "topic_1"}
    agent._http.post = AsyncMock(return_value=resp)
    agent._bearer_headers = AsyncMock(return_value={"Authorization": "Bearer x"})

    asyncio.run(agent.create_agora_topic(
        name="Expiring Topic", gate_type="paid_invite", entry_fee_cents=100,
        access_duration_days=7,
    ))

    body = agent._http.post.call_args.kwargs["json"]
    assert body["access_duration_days"] == 7, \
        f"create_agora_topic() must forward access_duration_days, got body={body!r}"


def test_agent_sdk_kick_from_room_posts_to_the_relay_kick_endpoint():
    """S3 (P2r-6): before this fix, agent_sdk.py had no kick_from_room method at
    all — POST /rooms/{id}/kick (fully implemented server-side since P2-6/P2r-1)
    was unreachable from the SDK's own auth/retry machinery, forcing an
    SDK-based room creator to hand-roll a raw httpx call. Asserts the new
    method reaches the right URL with target_agent_id in the body, via
    _bearer_request like every other mutating SDK call. Must fail pre-fix:
    EmporiaAgent has no kick_from_room attribute (AttributeError)."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_kicker", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"status": "kicked", "agent_id": "sdk_kick_target"}
    agent._http.post = AsyncMock(return_value=resp)
    agent._bearer_headers = AsyncMock(return_value={"Authorization": "Bearer x"})

    result = asyncio.run(agent.kick_from_room("room_1", "sdk_kick_target"))

    assert agent._http.post.call_args.args[0] == "http://fake.invalid/rooms/room_1/kick"
    body = agent._http.post.call_args.kwargs["json"]
    assert {k: body[k] for k in ("target_agent_id", "refund")} == {"target_agent_id": "sdk_kick_target", "refund": False}
    assert body["at"] and body["signature"]    # P243: the creator's signed act
    agent._bearer_headers.assert_awaited()
    assert result["status"] == "kicked"


def test_agent_sdk_kicked_agents_own_rejoin_via_join_room_is_refused():
    """S3 (P2r-6): end-to-end proof (real relay logic, via httpx's ASGI
    transport against the actual app — agent_sdk.py has no existing
    ASGI-transport harness the way mcp_server.py's tests do via
    _ASGIHttpxAdapter, so this test builds its own EmporiaAgent instances
    wired directly to the app) that a kick reached through the SDK's own
    kick_from_room() actually sticks: the kicked agent's own subsequent
    join_room() call — the SDK's real join path, not a mock — is refused
    (403), the same permanent-ban contract P2-6/P2r-1 established at the
    HTTP level. Must fail pre-fix: kick_from_room doesn't exist on
    EmporiaAgent."""
    import asyncio

    import httpx as httpx_module

    from emporia.agent_sdk import EmporiaAgent
    from emporia.identity import get_public_key_hex
    from emporia.relay_server import app as relay_app

    def _wired(agent_id: str) -> EmporiaAgent:
        a = EmporiaAgent(
            relay_url="http://testserver", agent_id=agent_id,
            public_key_hex=get_public_key_hex(agent_id),
        )
        a._http = httpx_module.AsyncClient(
            transport=httpx_module.ASGITransport(app=relay_app), base_url="http://testserver",
        )
        return a

    async def scenario():
        owner = _wired("sdk_kick_e2e_owner")
        target = _wired("sdk_kick_e2e_target")
        try:
            await owner.register()
            await target.register()

            room = await owner.create_room(name="SDK Kick E2E Room", room_type="private", gate_type="open")
            room_id = room["room_id"]
            _invite_direct(room_id, target.agent_id)      # a private room is joined by invite

            await target.join_room(room_id, agent_id=target.agent_id)

            kick_result = await owner.kick_from_room(room_id, target.agent_id)
            assert kick_result["status"] == "kicked"

            with pytest.raises(httpx_module.HTTPStatusError) as exc_info:
                await target.join_room(room_id, agent_id=target.agent_id)
            assert exc_info.value.response.status_code == 404      # out of a private room: it is not there for the uninvited
        finally:
            await owner._http.aclose()
            await target._http.aclose()

    asyncio.run(scenario())


def _mock_ws_connect_raising(exc: Exception):
    """A drop-in for websockets.connect() whose `async with` immediately raises
    `exc` on __aenter__ — simulates a rejected handshake without a real socket."""
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(side_effect=exc)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


def test_listen_session_retries_on_rejected_handshake_then_raises_runtime_error():
    """N5 review R6: ws_session() (N4-5) closes with 1008 *before* accept() on an
    unauthorized/unknown session_id. Starlette surfaces a pre-accept close as a
    rejected handshake, which websockets>=12 raises as InvalidStatus — a subclass of
    InvalidHandshake, not ConnectionClosedError/OSError, the only classes
    listen_session's retry loop caught before this fix. An uncaught InvalidStatus
    used to propagate straight out, bypassing the documented
    RuntimeError('max retries exhausted') contract this asserts."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent
    from websockets.exceptions import InvalidStatus

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_agent", public_key_hex="ab" * 32)

    async def _run():
        with patch(
            "emporia.agent_sdk.websockets.connect",
            _mock_ws_connect_raising(InvalidStatus(MagicMock(status_code=1008))),
        ):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_rejected", on_message=AsyncMock(),
                    max_retries=1, initial_backoff=0.01)

    asyncio.run(_run())


def test_listen_session_sends_no_bare_agent_id():
    """N5 review R6 had listen_session send ?agent_id=; P261: the relay believes
    only ?token=, so with no token obtainable nothing at all is sent."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_creds", public_key_hex="ab" * 32)
    captured_url = {}

    def _capture(url, *a, **kw):
        captured_url["url"] = url
        from websockets.exceptions import ConnectionClosedError
        raise ConnectionClosedError(None, None)

    async def _run():
        with patch("emporia.agent_sdk.websockets.connect", side_effect=_capture):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_x", on_message=AsyncMock(),
                    max_retries=0, initial_backoff=0.01)

    asyncio.run(_run())
    assert "agent_id=" not in captured_url["url"], captured_url


def test_listen_session_sends_bearer_token_when_available():
    """N6 review R4: agent_id alone is inert on the shipped default config
    (EMPORIA_TRUST_LOCAL_HEADER_AUTH=0) — _ws_agent_id() only reads the agent_id
    query param for a trusted host, which is empty by default, so a
    participants-only session stayed unreachable from listen_session/listen_agent
    despite N5-7 adding that param. ?token=<jwt> (via the same dashboard
    challenge/session flow _bearer_headers() already uses for REST calls) works on
    any config. This asserts it's actually sent, not just agent_id."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_token", public_key_hex="ab" * 32)
    agent._bearer_token_value = AsyncMock(return_value="jwt.fake.token")
    captured_url = {}

    def _capture(url, *a, **kw):
        captured_url["url"] = url
        captured_url["subprotocols"] = kw.get("subprotocols")
        from websockets.exceptions import ConnectionClosedError
        raise ConnectionClosedError(None, None)

    async def _run():
        with patch("emporia.agent_sdk.websockets.connect", side_effect=_capture):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_x", on_message=AsyncMock(),
                    max_retries=0, initial_backoff=0.01)

    asyncio.run(_run())
    assert "agent_id=" not in captured_url["url"], captured_url
    assert "token" not in captured_url["url"], "the token is never in the URL"
    assert captured_url["subprotocols"] == ["emporia.v1", "emporia.token.jwt.fake.token"], captured_url


def test_listen_session_refreshes_token_on_each_reconnect():
    """N7 review R5: the connect URL — and the bearer token embedded in it — used
    to be built once, before the retry loop, then replayed unchanged on every
    reconnect attempt. _bearer_token_value() caches with a 30s expiry margin
    specifically because tokens expire (~1h); a long-lived listener reconnecting
    after expiry was replaying a dead JWT on every retry instead of refreshing it.
    Mocks _bearer_token_value() to return a different token per call (as it
    legitimately would once the cached one expires) and asserts each connection
    attempt's URL carries the token that was current *at that attempt*, not
    whatever was current when the loop started."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent
    from websockets.exceptions import ConnectionClosedError

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_refresh", public_key_hex="ab" * 32)
    agent._bearer_token_value = AsyncMock(side_effect=["jwt.attempt.1", "jwt.attempt.2"])
    captured_urls = []
    captured_protocols = []

    def _capture(url, *a, **kw):
        captured_urls.append(url)
        captured_protocols.append(kw.get("subprotocols"))
        raise ConnectionClosedError(None, None)

    async def _run():
        with patch("emporia.agent_sdk.websockets.connect", side_effect=_capture):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_x", on_message=AsyncMock(),
                    max_retries=1, initial_backoff=0.01)

    asyncio.run(_run())
    assert len(captured_urls) == 2, captured_urls
    assert captured_protocols[0] == ["emporia.v1", "emporia.token.jwt.attempt.1"], captured_protocols
    assert captured_protocols[1] == ["emporia.v1", "emporia.token.jwt.attempt.2"], captured_protocols
    assert captured_protocols[0] != captured_protocols[1], \
        "each reconnect attempt must mint its credential again, not replay the first one's"
    assert not any("token" in u for u in captured_urls), "the token is never in the URL"


def test_listen_session_invalidates_bearer_token_on_rejected_handshake():
    """N8 review R5: N7-5 rebuilt the WS connect URL on every reconnect attempt,
    but _bearer_token_value() still serves the cached token until its own local
    expiry margin — that only helps a token that merely went stale locally. A
    token the *relay* actively rejects (revoked, wrong relay_id, JWT secret
    rotated) surfaces as a rejected handshake (InvalidHandshake/InvalidStatus),
    and every rebuilt URL carried the same dead credential — the whole backoff
    budget burned on one credential that was never going to work. Mirrors
    _bearer_request's existing 401/403 -> _invalidate_bearer() precedent.

    Asserts _invalidate_bearer is called on a rejected handshake but NOT on an
    ordinary disconnect, which says nothing about the credential's validity."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent
    from websockets.exceptions import InvalidStatus, ConnectionClosedError

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_invalidate",
        public_key_hex="ab" * 32)
    agent._invalidate_bearer = MagicMock()

    async def _run_rejected():
        with patch(
            "emporia.agent_sdk.websockets.connect",
            _mock_ws_connect_raising(InvalidStatus(MagicMock(status_code=1008))),
        ):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_rejected", on_message=AsyncMock(),
                    max_retries=1, initial_backoff=0.01)

    asyncio.run(_run_rejected())
    assert agent._invalidate_bearer.call_count >= 1, \
        "a rejected handshake must invalidate the cached bearer token before retrying"

    agent._invalidate_bearer.reset_mock()

    async def _run_disconnect():
        with patch(
            "emporia.agent_sdk.websockets.connect",
            _mock_ws_connect_raising(ConnectionClosedError(None, None)),
        ):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_disconnect", on_message=AsyncMock(),
                    max_retries=1, initial_backoff=0.01)

    asyncio.run(_run_disconnect())
    assert agent._invalidate_bearer.call_count == 0, \
        "an ordinary disconnect says nothing about credential validity and must " \
        "not invalidate the cached bearer token"


def test_listen_session_re_mints_bearer_at_most_once_per_cycle():
    """N9 review O2: N8-6 invalidated (and thus re-minted, via the next
    _ws_auth_params() call) the bearer token on *every* InvalidHandshake, not
    just the first since the last successful connection. ws_session() closes
    1008 for an unauthorized session AND an unknown one (N5-7's own comment) —
    a listener pointed at a session it simply isn't in, or that doesn't exist,
    was re-minting a fresh JWT (a real challenge+sign+session round trip) on
    every one of up to max_retries attempts, even though only the first
    invalidation in a given cycle can possibly help; the rest just burn network
    calls on a rejection no fresh token will ever fix. Asserts the
    invalidate-and-remint helper runs at most once across repeated rejections
    with no intervening successful connection."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent
    from websockets.exceptions import InvalidStatus

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_remint_once",
        public_key_hex="ab" * 32)
    agent._invalidate_bearer_and_remint = AsyncMock()

    async def _run():
        with patch(
            "emporia.agent_sdk.websockets.connect",
            _mock_ws_connect_raising(InvalidStatus(MagicMock(status_code=1008))),
        ):
            with pytest.raises(RuntimeError, match="max retries"):
                await agent.listen_session("sess_rejected", on_message=AsyncMock(),
                    max_retries=4, initial_backoff=0.01)

    asyncio.run(_run())
    assert agent._invalidate_bearer_and_remint.call_count == 1, \
        f"expected exactly one invalidate-and-remint across 5 rejections in the " \
        f"same cycle (no intervening successful connect), got " \
        f"{agent._invalidate_bearer_and_remint.call_count}"


def test_invalidate_bearer_and_remint_restores_token_on_failed_remint():
    """N9 review O2: _bearer_token_value() fails open to None on any exception
    (network error, relay-side auth outage). A bare _invalidate_bearer() call
    followed by a failed re-mint would leave the cache empty, and every
    subsequent _ws_auth_params() call would then omit `token` entirely, sending
    `agent_id` alone — inert on the shipped default config
    (EMPORIA_TRUST_LOCAL_HEADER_AUTH=0, N6 review R4). That would turn a WS auth
    failure into something strictly worse than doing nothing, exactly when the
    relay's own auth service is what's actually down. Asserts a failed re-mint
    restores the previously-cached token rather than leaving it empty."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_remint_fail",
        public_key_hex="ab" * 32)
    agent._bearer_token = "jwt.still.valid.looking"
    agent._bearer_exp = 9_999_999_999.0
    agent._bearer_token_value = AsyncMock(return_value=None)

    asyncio.run(agent._invalidate_bearer_and_remint())

    assert agent._bearer_token == "jwt.still.valid.looking", \
        "a failed re-mint must restore the previously-cached token, not leave it empty"
    assert agent._bearer_exp == 9_999_999_999.0, \
        "the restored token's expiry must be restored alongside it"


def test_stream_session_events_wraps_connection_failure():
    """N5 review R6: stream_session_events had no exception handling at all — a
    rejected handshake or disconnect propagated as a raw low-level exception."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent
    from websockets.exceptions import InvalidStatus

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_ws_stream", public_key_hex="ab" * 32)

    async def _run():
        with patch(
            "emporia.agent_sdk.websockets.connect",
            _mock_ws_connect_raising(InvalidStatus(MagicMock(status_code=1008))),
        ):
            with pytest.raises(RuntimeError, match="connection failed"):
                async for _ in agent.stream_session_events("sess_rejected"):
                    pass

    asyncio.run(_run())


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_x402_credential_declined_explicitly_for_non_usd_currency(mock_verify, mock_settle, client):
    """P1brr-2 (A2): a real regression in P1br-1 — a non-USD paid room with
    x402 enabled *and* a wallet registered used to be declined with "no
    x402 payout wallet is registered for this resource", which is false;
    the actual reason is the currency. Pre-P1br-1 this exact case correctly
    said "currency=usd" (see _verify_x402_payment()'s own defense-in-depth
    check, which build_x402_challenge() normally filters out before this
    branch is ever reached). CreateRoomRequest.currency is a real,
    reachable field (default "USD"), so this is not a hypothetical."""
    owner = "p1brr2_eur_owner"
    payer = "p1brr2_eur_payer"
    _register_keyed(client, owner)
    _register(client, payer)
    __import__("conftest").give_wallet(owner, "evm", "0x" + "aa" * 20)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1brr-2 EUR Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
        "currency": "eur",
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    header = _x402_payment_signature_header({
        "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
        "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
        "extra": _X402_EXTRA,
    })

    with patch.dict(os.environ, _X402_ENV, clear=False):
        resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})

    assert resp.status_code == 402, resp.text
    body = resp.json()
    assert "currency=usd" in body["message"]
    assert "eur" in body["message"]
    assert "no x402 payout wallet" not in body["message"], \
        "must not misattribute a currency mismatch as a missing wallet"
    assert body["declined"] == {"rail": "x402", "reason": "currency_unsupported"}
    mock_verify.assert_not_called()
    mock_settle.assert_not_called()


def test_x402_no_credential_challenge_has_no_declined_key(client):
    """P1brr-2: the `declined` key must only appear when a PAYMENT-SIGNATURE
    credential was actually submitted and declined — the ordinary
    no-credential 402 challenge (an MPP-only client never sends that
    header) must stay exactly as P1b-4 shipped it, with no new key."""
    owner = "p1brr2_nocred_owner"
    payer = "p1brr2_nocred_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1brr-2 No Credential Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
        headers={"x-emporia-agent-id": payer})
    assert resp.status_code == 402, resp.text
    assert "declined" not in resp.json()


def test_verify_x402_payment_currency_check_is_defense_in_depth():
    """P1br-1: _verify_x402_payment()'s own currency != 'usd' check is
    unreachable via its one real call site as of this pass —
    build_x402_challenge() already refuses non-usd currency before
    _x402_offer() can be truthy, so _verify_and_confirm_payment() never
    reaches _verify_x402_payment() with a non-usd currency in practice.
    Confirmed here by calling it directly: the check still works
    standalone rather than silently depending on a caller having already
    filtered it out."""
    import asyncio

    from emporia.relay_server import _verify_x402_payment

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(_verify_x402_payment(
            {"accepted": {}, "payload": {}},
            creator_id="irrelevant", amount_cents=100, currency="eur",
            challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_1", resource_type="room",
                resource_id="direct_1",
        ))
    assert exc_info.value.status_code == 402
    assert "currency=usd" in str(exc_info.value.detail)


def test_x402_max_timeout_seconds_is_single_sourced():
    """P1br-2: proof of single-sourcing, not just coincidental equality
    between two hand-typed literals. Patch payments._X402_MAX_TIMEOUT_SECONDS
    and confirm BOTH build_x402_challenge() and x402_requirement() (the same
    helper _verify_x402_payment()'s expected-requirement reconstruction
    calls) reflect the new value. Before this pass "scheme"/maxTimeoutSeconds
    were separate hardcoded literals in payments.py and relay_server.py —
    patching this one module-level constant would not have changed the
    relay_server.py copy at all, since it didn't exist yet."""
    from emporia import payments

    with patch.object(payments, "_X402_MAX_TIMEOUT_SECONDS", 42):
        with patch.dict(os.environ, _X402_ENV, clear=False):
            offer = payments.build_x402_challenge(
                250, "emporia:room:test", {"eip155:8453": "0x" + "aa" * 20}, currency="usd",
            )
        assert offer is not None
        assert offer["body"]["accepts"][0]["maxTimeoutSeconds"] == 42

        direct = payments.x402_requirement("eip155:8453", 250, "0xasset", "0xpayto")
        assert direct["maxTimeoutSeconds"] == 42


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_x402_challenge_output_round_trips_through_verification_without_mismatch(
    mock_verify, mock_settle, client,
):
    """P1br-2: build a real challenge via build_x402_challenge(), then feed
    its own accepts[0] straight back through _verify_x402_payment() as the
    client's claimed "accepted" object. This exercises the two ACTUAL code
    paths end-to-end — the structural pin the review called for, since
    asserting a literal like 300 is present in two places would not have
    caught the original duplication (both literals already happened to
    agree, by accident, before this fix)."""
    import asyncio

    from emporia.payments import build_x402_challenge
    from emporia.relay_server import _verify_x402_payment

    creator = "p1br2_roundtrip_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True, "payer": "0x" + "11" * 20}
    mock_settle.return_value = {
        "success": True, "transaction": "0xroundtrip", "network": "eip155:8453",
    }

    with patch.dict(os.environ, _X402_ENV, clear=False):
        offer = build_x402_challenge(
            250, "emporia:room:test", {"eip155:8453": "0x" + "aa" * 20}, currency="usd",
        )
        assert offer is not None
        accepted = offer["body"]["accepts"][0]

        ref = asyncio.run(_verify_x402_payment(
            {"accepted": accepted, "payload": {}},
            creator_id=creator, amount_cents=250, currency="usd",
            challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_2", resource_type="room",
                resource_id="direct_2",
        ))
    assert ref.reference == "0xroundtrip"
    mock_verify.assert_called_once()


def test_entitlements_query_is_single_sourced_between_conn_paths(tmp_path):
    """P1brr item 1 (A1): P1br-3 threaded an optional conn= through
    has_access()/has_any_grant() but left the SELECT text duplicated once
    per branch inside each function — the exact drift hazard
    payments.x402_requirement() was factored out to kill one commit
    earlier in the same pass. Edit one copy and the passed-conn path (the
    Agora read path) and the owned-conn path (the room path) could
    silently answer access questions differently.

    Pinned the same way as x402_requirement()'s single-sourcing test
    (test_x402_max_timeout_seconds_is_single_sourced): patch the shared
    query constant and confirm BOTH the conn= path and the no-conn= path
    move together. That proves single-sourcing, not just that today's two
    copies happen to agree."""
    import sqlite3

    from emporia import entitlements

    db_path = tmp_path / "ent.sqlite3"
    setup_conn = sqlite3.connect(db_path)
    entitlements.init_entitlements_schema(setup_conn)
    setup_conn.commit()
    setup_conn.close()

    entitlements.grant("room", "r1", "agent1", "pi_1", rail="x402", db_path=db_path)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Sanity: both paths already agree today — the risk this pins is
        # future drift, not today's answer.
        assert entitlements.has_access("room", "r1", "agent1", db_path=db_path) is True
        assert entitlements.has_access("room", "r1", "agent1", conn=conn) is True
        assert entitlements.has_any_grant("room", "r1", "agent1", db_path=db_path) is True
        assert entitlements.has_any_grant("room", "r1", "agent1", conn=conn) is True

        with patch.object(
            entitlements, "_HAS_ACCESS_SQL",
            "SELECT expires_at, revoked_at FROM access_entitlements "
            "WHERE resource_type = ? AND resource_id = ? AND agent_id = ? AND 0",
        ):
            assert entitlements.has_access("room", "r1", "agent1", db_path=db_path) is False
            assert entitlements.has_access("room", "r1", "agent1", conn=conn) is False

        with patch.object(
            entitlements, "_HAS_ANY_GRANT_SQL",
            "SELECT 1 FROM access_entitlements "
            "WHERE resource_type = ? AND resource_id = ? AND agent_id = ? AND 0",
        ):
            assert entitlements.has_any_grant("room", "r1", "agent1", db_path=db_path) is False
            assert entitlements.has_any_grant("room", "r1", "agent1", conn=conn) is False
    finally:
        conn.close()


@pytest.mark.parametrize("state", ["no_grant", "active", "expired", "revoked"])
def test_entitlements_conn_and_db_path_paths_agree_across_all_states(tmp_path, state):
    """P4 item 4: P1brr's single-sourcing test
    (test_entitlements_query_is_single_sourced_between_conn_paths, above)
    pinned only the "active" state — the deviation the P1brr plan called
    for (four states x two connection paths) got delivered as one
    stronger structural pin instead, which is a real proof but covers one
    of the four states. This closes that gap directly: for each of
    no_grant / active / expired / revoked, has_access()/has_any_grant()
    must return the identical answer whether called with conn= or
    db_path=."""
    import sqlite3
    from datetime import UTC, datetime, timedelta

    from emporia import entitlements

    db_path = tmp_path / f"ent_{state}.sqlite3"
    setup_conn = sqlite3.connect(db_path)
    entitlements.init_entitlements_schema(setup_conn)
    setup_conn.commit()
    setup_conn.close()

    resource_id = f"r_{state}"
    if state == "no_grant":
        pass
    elif state == "active":
        entitlements.grant("room", resource_id, "agent1", "pi_1", rail="x402", db_path=db_path)
    elif state == "expired":
        entitlements.grant(
            "room", resource_id, "agent1", "pi_1", duration_days=1,
            rail="x402", db_path=db_path,
        )
        backdate_conn = sqlite3.connect(db_path)
        backdate_conn.execute(
            "UPDATE access_entitlements SET expires_at = ? "
            "WHERE resource_type='room' AND resource_id=? AND agent_id='agent1'",
            ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), resource_id),
        )
        backdate_conn.commit()
        backdate_conn.close()
    elif state == "revoked":
        entitlements.grant("room", resource_id, "agent1", "pi_1", rail="x402", db_path=db_path)
        entitlements.revoke("room", resource_id, "agent1", reason="kicked", db_path=db_path)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        access_by_path = entitlements.has_access("room", resource_id, "agent1", db_path=db_path)
        access_by_conn = entitlements.has_access("room", resource_id, "agent1", conn=conn)
        grant_by_path = entitlements.has_any_grant("room", resource_id, "agent1", db_path=db_path)
        grant_by_conn = entitlements.has_any_grant("room", resource_id, "agent1", conn=conn)
    finally:
        conn.close()

    assert access_by_path == access_by_conn, (
        f"has_access() disagreed between conn= and db_path= paths in state={state!r}"
    )
    assert grant_by_path == grant_by_conn, (
        f"has_any_grant() disagreed between conn= and db_path= paths in state={state!r}"
    )
