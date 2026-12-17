"""Emporia tests, part 7: caller identity signatures. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

from unittest.mock import patch
from tests.emporia_helpers import (
    _ASGIHttpxAdapter,
    _N,
    _enc_pair,
    _key_unreadable_but_for_sign_in,
    _register,
    _register_keyed,
    _seal_for,
    _signed_action_body,
    _signed_confirm_delivery_body,
    _signed_dispute_delivery_body,
    _signed_invite,
    _signed_kick,
    _signed_room,
    _stable_of,
    _wire_spy,
    bearer_for,
)


# ============================================================================
# P13 — bind mandatory signatures to POST /dm/{thread_id}/send (last surviving
# unsigned content-bearing message route; /messages and room messages were both
# already fixed, N2-5/N3-8 R7).
# ============================================================================

def test_dm_send_signature_mandatory(prod_client):
    """POST /dm/{thread_id}/send had no signature field at all, unlike its two
    sibling message routes. Matches their shape: 401 when signature is absent,
    403 when it fails to verify, 200 only with a valid one.
    """
    from emporia import wire
    from emporia.identity import sign
    _enc_pair(prod_client, "sig_dm_alice", "sig_dm_bob")
    r = prod_client.post(
        "/dm/start", json={"to_agent": "sig_dm_bob"},
        headers=bearer_for(prod_client, "sig_dm_alice"),
    )
    thread_id = r.json()["thread_id"]
    members = ["sig_dm_alice", "sig_dm_bob"]

    def sealed(text, nonce):
        return _seal_for(thread_id, "sig_dm_alice", members, text, "note", nonce)

    nonce = wire.new_message_nonce()
    r = prod_client.post(
        f"/dm/{thread_id}/send", json={"content": sealed("hello bob", nonce), "msg_type": "sealed"},
        headers=bearer_for(prod_client, "sig_dm_alice"),
    )
    assert r.status_code == 401

    wrong_payload_nonce = wire.new_message_nonce()
    wrong_payload = wire.signed_dm_thread_payload(
        thread_id, sealed("different content", wrong_payload_nonce), "sealed", wrong_payload_nonce)
    r = prod_client.post(
        f"/dm/{thread_id}/send",
        json={"content": sealed("hello bob", wrong_payload_nonce), "msg_type": "sealed",
              "signature": sign(wrong_payload, "sig_dm_alice"), "nonce": wrong_payload_nonce},
        headers=bearer_for(prod_client, "sig_dm_alice"),
    )
    assert r.status_code == 403

    signed_payload_nonce = wire.new_message_nonce()
    content = sealed("hello bob", signed_payload_nonce)
    signed_payload = wire.signed_dm_thread_payload(thread_id, content, "sealed", signed_payload_nonce)
    r = prod_client.post(
        f"/dm/{thread_id}/send",
        json={"content": content, "msg_type": "sealed",
              "signature": sign(signed_payload, "sig_dm_alice"), "nonce": signed_payload_nonce},
        headers=bearer_for(prod_client, "sig_dm_alice"),
    )
    assert r.status_code == 200


def test_dm_send_signature_not_replayable_across_threads(prod_client):
    """Same N3-8/R7 shape as the room-message fix: a signature bound only to
    {content, msg_type} would be valid in *any* thread the caller is a
    participant of, forever, since thread_id would sit outside the signed
    envelope. Sign a message for thread A and replay the identical
    signature+content in thread B: must be rejected, since thread_id is part
    of what's signed.
    """
    from emporia import wire
    from emporia.identity import sign
    _enc_pair(prod_client, "replay_dm_owner", "replay_dm_bob")
    _enc_pair(prod_client, "replay_dm_owner", "replay_dm_carol")

    thread_a = prod_client.post(
        "/dm/start", json={"to_agent": "replay_dm_bob"},
        headers=bearer_for(prod_client, "replay_dm_owner"),
    ).json()["thread_id"]
    thread_b = prod_client.post(
        "/dm/start", json={"to_agent": "replay_dm_carol"},
        headers=bearer_for(prod_client, "replay_dm_owner"),
    ).json()["thread_id"]

    replay_nonce = wire.new_message_nonce()
    # sealed to all three, so thread B's recipient check passes and the signature is what refuses it
    sealed = _seal_for(thread_a, "replay_dm_owner", ["replay_dm_owner", "replay_dm_bob", "replay_dm_carol"],
                       "same message", "note", replay_nonce)
    sig_for_thread_a = sign(wire.signed_dm_thread_payload(thread_a, sealed, "sealed", replay_nonce), "replay_dm_owner")
    r = prod_client.post(
        f"/dm/{thread_a}/send",
        json={"content": sealed, "msg_type": "sealed", "signature": sig_for_thread_a, "nonce": replay_nonce},
        headers=bearer_for(prod_client, "replay_dm_owner"),
    )
    assert r.status_code == 200

    replayed = prod_client.post(
        f"/dm/{thread_b}/send",
        json={"content": sealed, "msg_type": "sealed", "signature": sig_for_thread_a, "nonce": replay_nonce},
        headers=bearer_for(prod_client, "replay_dm_owner"),
    )
    assert replayed.status_code == 403


def test_client_msg_types_matches_rooms_msg_type_enum():
    """P15: wire.CLIENT_MSG_TYPES is the set a client may post; rooms.MsgType is the
    full declared domain including the server-owned "system". Two declarations of one
    contract, so pin them against each other — the same drift-proof discipline every
    other shared contract in this codebase gets, enforced by a test rather than by
    construction (MsgType is a static Literal and can't be built from a runtime set)."""
    from typing import get_args

    from emporia import rooms, wire

    assert set(get_args(rooms.MsgType)) - {"system"} == set(wire.CLIENT_MSG_TYPES)
    assert "system" not in wire.CLIENT_MSG_TYPES
    assert wire.DEFAULT_MSG_TYPE in wire.CLIENT_MSG_TYPES


def test_dm_send_rejects_non_participant_before_running_guardrails(prod_client):
    """P15: dm_send() ran the guardrails scan — including the optional paid NIM
    semantic layer — before it ever looked up the thread, so any registered agent
    could force a scan against a thread_id they have nothing to do with. Bounded by
    the per-agent rate limit that runs first, so this is "stop doing expensive work
    for a request that's already rejected" rather than a live DoS fix. Moving only
    the signature check up (considered at P14) would not have helped: signing is free
    for the attacker, so it discriminates nothing — the participant check is the gate
    that actually does.

    Asserts a non-participant gets 403 and the scan never ran."""
    from emporia import relay_server, wire
    from emporia.identity import sign
    _enc_pair(prod_client, "p15_order_alice", "p15_order_bob")
    _register_keyed(prod_client, "p15_order_mallory")
    thread_id = prod_client.post(
        "/dm/start", json={"to_agent": "p15_order_bob"},
        headers=bearer_for(prod_client, "p15_order_alice"),
    ).json()["thread_id"]

    content = "P15 ordering test"
    payload_nonce = wire.new_message_nonce()
    payload = wire.signed_dm_thread_payload(thread_id, content, wire.DEFAULT_MSG_TYPE, payload_nonce)
    with patch.object(
        relay_server, "_assert_payload_safe_counted", wraps=relay_server._assert_payload_safe_counted,
    ) as scan_spy:
        r = prod_client.post(
            f"/dm/{thread_id}/send",
            json={"content": content, "signature": sign(payload, "p15_order_mallory"), "nonce": payload_nonce},
            headers=bearer_for(prod_client, "p15_order_mallory"),
        )
    assert r.status_code == 403, r.text
    assert "participant" in r.text.lower(), r.text
    assert not scan_spy.called, "guardrails scan ran for a caller who isn't in the thread"


def test_mcp_send_dm_returns_structured_error_on_sign_failure(prod_client):
    """send_dm() now signs — a local signing failure (missing/unreadable key)
    must return the structured {"error": ...} shape rather than raising, same
    N4-7 guard every other signing MCP tool has. This function has no
    "success" key on its return contract today (unlike most mcp_server.py
    tools) — asserted against its actual existing shape, not a new one."""
    from emporia import mcp_server
    _enc_pair(prod_client, "p13_dm_sign_fail_sender", "p13_dm_sign_fail_recipient")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    with patch.object(mcp_server, "httpx", adapter):
        with patch("emporia.identity.sign", side_effect=_key_unreadable_but_for_sign_in()):
            result = mcp_server.send_dm(
                to_agent_id="p13_dm_sign_fail_recipient", content="hi",
                from_agent_id="p13_dm_sign_fail_sender",
            )
    assert "key unreadable" in result.get("error", ""), result


def test_mcp_send_dm_uses_shared_wire_contract_and_relay_accepts_it(prod_client):
    """mcp_server.send_dm() now signs via wire.signed_dm_thread_payload(), the same
    function relay_server.dm_send() uses to verify — spy-proof both sides resolve
    from wire.py (call_count == 2: signer + verifier), not independent copies."""
    from emporia import mcp_server, wire
    _enc_pair(prod_client, "p13_dm_wire_sender", "p13_dm_wire_recipient")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    with patch.object(mcp_server, "httpx", adapter), \
         patch.object(wire, "signed_dm_thread_payload", wraps=wire.signed_dm_thread_payload) as spy:
        result = mcp_server.send_dm(
            to_agent_id="p13_dm_wire_recipient", content="hi via mcp",
            from_agent_id="p13_dm_wire_sender",
        )
    assert "error" not in result, result
    assert spy.call_count == 2, spy.call_args_list
    calls = [c.args for c in spy.call_args_list]
    assert calls[0] == calls[1], calls


def test_agent_sdk_send_dm_uses_shared_wire_contract_and_relay_accepts_it():
    """agent_sdk.EmporiaAgent.send_dm() now signs via wire.signed_dm_thread_payload(),
    the same function relay_server.dm_send() uses to verify — spy-proof both sides
    resolve from wire.py (call_count == 2), driven against the real in-process app."""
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
        alice = _wired("p13_dm_sdk_alice")
        bob = _wired("p13_dm_sdk_bob")
        try:
            await alice.register()
            await bob.register()
            thread = await alice.start_dm("p13_dm_sdk_bob")
            thread_id = thread["thread_id"]

            with _wire_spy("signed_dm_thread_payload", "dm") as spy:
                result = await alice.send_dm(thread_id, "hi via sdk")

            assert "message_id" in result, result
            assert spy.call_count == 2, spy.call_args_list
            calls = [c.args for c in spy.call_args_list]
            assert calls[0] == calls[1], calls
        finally:
            await alice._http.aclose()
            await bob._http.aclose()

    asyncio.run(scenario())


# ============================================================================
# N2-4 tranche 2 — caller-identity enforcement on access-control endpoints
# (room/topic invite, kick, subscribe, join). invite/kick used to trust a
# claimed inviter_id/kicker_id/invited_by body field compared against the
# creator — anyone could claim to *be* the creator. join/subscribe keep a
# body agent_id (needed for the MPP payment-token path, which can't also
# carry a Bearer identity — see _require_caller_unless_mpp_payment) but now
# require it match the authenticated caller outside that path.
# ============================================================================

def test_room_invite_requires_caller_be_creator(prod_client):
    """Regression for N2-4 tranche 2 (R1): POST /rooms/{id}/invite used to compare
    room.creator_id against a *claimed* inviter_id body field — claim inviter_id=<creator>
    and invite yourself (or anyone) into any private room. inviter_id is now gone from the
    body; the relay resolves the caller from the authenticated identity instead.
    """
    _register_keyed(prod_client, "rinv_creator")
    _register_keyed(prod_client, "rinv_impostor")
    _register_keyed(prod_client, "rinv_guest")

    r = prod_client.post("/rooms", json=_signed_room("rinv_creator", {
        "name": "N2-4 T2 Invite Room", "creator_id": "rinv_creator",
        "room_type": "private", "gate_type": "invite",
    }),
        headers=bearer_for(prod_client, "rinv_creator"))
    room_id = r.json()["room_id"]

    r = prod_client.post(f"/rooms/{room_id}/invite", json=_signed_invite("rinv_creator", room_id, {"invitee_id": "rinv_guest"}))
    assert r.status_code == 404, "no sign-in: a private room is not there for the uninvited"

    r = prod_client.post(
        f"/rooms/{room_id}/invite", json=_signed_invite("rinv_impostor", room_id, {"invitee_id": "rinv_guest"}),
        headers=bearer_for(prod_client, "rinv_impostor"),
    )
    assert r.status_code == 404

    r = prod_client.post(
        f"/rooms/{room_id}/invite", json=_signed_invite("rinv_creator", room_id, {"invitee_id": "rinv_guest"}),
        headers=bearer_for(prod_client, "rinv_creator"),
    )
    assert r.status_code == 200


def test_room_kick_requires_caller_be_creator(prod_client):
    """Regression for N2-4 tranche 2 (R1): POST /rooms/{id}/kick used to compare
    room.creator_id against a *claimed* kicker_id body field — claim kicker_id=<creator>
    and evict any member from any room. kicker_id is now gone from the body; the target
    field (agent_id, ambiguous with the actor field on other endpoints) is renamed to
    target_agent_id so no request body names an actor.
    """
    _register_keyed(prod_client, "rkick_creator")
    _register_keyed(prod_client, "rkick_impostor")
    _register_keyed(prod_client, "rkick_target")

    r = prod_client.post("/rooms", json=_signed_room("rkick_creator", {"name": "Room Alpha Beta", "creator_id": "rkick_creator"}),
        headers=bearer_for(prod_client, "rkick_creator"))
    room_id = r.json()["room_id"]
    prod_client.post(
        f"/rooms/{room_id}/join", json=__import__("conftest").signed_room_join_body(room_id, "rkick_target"),
        headers=bearer_for(prod_client, "rkick_target"),
    )

    r = prod_client.post(f"/rooms/{room_id}/kick", json=_signed_kick("rkick_creator", room_id, {"target_agent_id": "rkick_target"}))
    assert r.status_code == 403

    r = prod_client.post(
        f"/rooms/{room_id}/kick", json=_signed_kick("rkick_impostor", room_id, {"target_agent_id": "rkick_target"}),
        headers=bearer_for(prod_client, "rkick_impostor"),
    )
    assert r.status_code == 403

    r = prod_client.post(
        f"/rooms/{room_id}/kick", json=_signed_kick("rkick_creator", room_id, {"target_agent_id": "rkick_target"}),
        headers=bearer_for(prod_client, "rkick_creator"),
    )
    assert r.status_code == 200


def test_agora_invite_requires_caller_be_creator(prod_client):
    """Regression for N2-4 tranche 2 (R1): POST /agoras/topics/{slug}/invite used to
    compare topic.creator_id against a *claimed* invited_by body field. invited_by is now
    gone from the body; the target field (agent_id, ambiguous with the actor field on
    other agora endpoints) is renamed to invitee_id, matching InviteToRoomRequest.
    """
    _register_keyed(prod_client, "ainv_creator")
    _register_keyed(prod_client, "ainv_impostor")
    _register_keyed(prod_client, "ainv_guest")

    from conftest import signed_topic_act, signed_topic_body
    r = prod_client.post("/agoras/topics", json=signed_topic_body("ainv_creator", {
        "name": "N2-4 T2 Topic", "description": "d", "visibility": "private",
        "gate_type": "invite", "creator_id": "ainv_creator",
    }),
        headers=bearer_for(prod_client, "ainv_creator"))
    slug = r.json()["slug"]

    r = prod_client.post(f"/agoras/topics/{slug}/invite", json={"invitee_id": "ainv_guest"})
    assert r.status_code == 404, "no sign-in: a private topic is not there for the uninvited"

    r = prod_client.post(
        f"/agoras/topics/{slug}/invite", json={"invitee_id": "ainv_guest"},
        headers=bearer_for(prod_client, "ainv_impostor"),
    )
    assert r.status_code == 404

    r = prod_client.post(
        f"/agoras/topics/{slug}/invite", json={"invitee_id": "ainv_guest"},
        headers=bearer_for(prod_client, "ainv_creator"),
    )
    assert r.status_code == 401, "P278: an invite is the creator's signed act"
    r = prod_client.post(
        f"/agoras/topics/{slug}/invite",
        json={"invitee_id": "ainv_guest", **signed_topic_act("invite", slug, "ainv_guest", "ainv_creator")},
        headers=bearer_for(prod_client, "ainv_creator"),
    )
    assert r.status_code == 200


def test_join_and_subscribe_reject_impersonated_agent_id(prod_client):
    """Regression for N2-4 tranche 2 (R1): POST /sessions/{id}/join, /rooms/{id}/join, and
    /agoras/topics/{slug}/subscribe kept `agent_id` in the body (needed for the MPP
    payment-token path — see _require_caller_unless_mpp_payment), but a caller
    authenticated as themselves used to be able to claim a *different* agent_id and join
    on that agent's behalf for free. Confirms: authenticated as X claiming agent_id=Y is
    now 403, claiming agent_id=X (yourself) still succeeds.
    """
    _register_keyed(prod_client, "impj_real")
    _register_keyed(prod_client, "impj_victim")

    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("impj_real", {
        "module_type": "emporia:duel:v1", "creator_agent_id": "impj_real",
        "config": {}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "impj_real"))
    session_id = r.json()["session_id"]
    r = prod_client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "impj_victim"},
        headers=bearer_for(prod_client, "impj_real"),
    )
    assert r.status_code == 403

    r = prod_client.post("/rooms", json=_signed_room("impj_real", {"name": "N2-4 T2 Join Room", "creator_id": "impj_real"}),
        headers=bearer_for(prod_client, "impj_real"))
    room_id = r.json()["room_id"]
    r = prod_client.post(
        f"/rooms/{room_id}/join", json={"agent_id": "impj_victim"},
        headers=bearer_for(prod_client, "impj_real"),
    )
    assert r.status_code == 403
    r = prod_client.post(
        f"/rooms/{room_id}/join", json=__import__("conftest").signed_room_join_body(room_id, "impj_real"),
        headers=bearer_for(prod_client, "impj_real"),
    )
    assert r.status_code == 200

    from conftest import signed_topic_body
    r = prod_client.post("/agoras/topics", json=signed_topic_body("impj_real", {
        "name": "N2-4 T2 Sub Topic", "description": "d", "visibility": "public",
        "gate_type": "open", "creator_id": "impj_real",
    }),
        headers=bearer_for(prod_client, "impj_real"))
    slug = r.json()["slug"]
    r = prod_client.post(
        f"/agoras/topics/{slug}/subscribe", json={"agent_id": "impj_victim"},
        headers=bearer_for(prod_client, "impj_real"),
    )
    assert r.status_code == 403


# ============================================================================
# N2-4 tranche 3 — caller-identity enforcement on attributed-content
# endpoints (/listings, /events, /rooms, /agoras/topics, posts, comments, and
# /sessions — same "attributed content" shape, folded in here though the plan
# didn't name it explicitly). Each used to trust a claimed
# agent_id/organizer_id/creator_id/author_id/creator_agent_id body field with
# no check the caller controlled that identity — publish a listing, event,
# room, topic, post, or session attributed to any registered agent. Every
# field is now gone from its request model; the relay resolves the creator
# from the authenticated caller.
# ============================================================================

def test_attributed_content_creation_requires_authentication(prod_client):
    """Regression for N2-4 tranche 3 (R1): confirms unauthenticated -> 401 and that the
    stored/broadcast attribution is the real authenticated caller, not a client-claimed
    field, across /rooms, /agoras/topics, and /sessions."""
    _register_keyed(prod_client, "attr_real")

    r = prod_client.post("/rooms", json=_signed_room("attr_real", {"name": "Forged Room"}))
    assert r.status_code == 401
    r = prod_client.post(
        "/rooms", json=_signed_room("attr_real", {"name": "Real Room"}),
        headers=bearer_for(prod_client, "attr_real"),
    )
    assert r.status_code == 200
    assert r.json()["creator_id"] == "attr_real"

    r = prod_client.post("/agoras/topics", json={"name": "Forged Topic", "description": "d"})
    assert r.status_code == 401
    from conftest import signed_topic_body
    r = prod_client.post(
        "/agoras/topics", json=signed_topic_body("attr_real", {"name": "Real Topic", "description": "d"}),
        headers=bearer_for(prod_client, "attr_real"),
    )
    assert r.status_code == 200
    slug = r.json()["slug"]

    from tests.topic_posts import v2_body
    r = prod_client.post("/posts", json=v2_body("attr_real", "Forged post", topic=slug))
    assert r.status_code == 401
    r = prod_client.post("/posts", json=v2_body("attr_real", "Real post", topic=slug),
                         headers=bearer_for(prod_client, "attr_real"))
    assert r.status_code == 200
    assert r.json()["author_id"] == "attr_real"
    post_id = r.json()["post_id"]

    r = prod_client.post("/posts", json=v2_body("attr_real", "Forged comment", topic=slug, reply_to=f"post:{post_id}"))
    assert r.status_code == 401
    r = prod_client.post("/posts", json=v2_body("attr_real", "Real comment", topic=slug, reply_to=f"post:{post_id}"),
                         headers=bearer_for(prod_client, "attr_real"))
    assert r.status_code == 200
    assert r.json()["author_id"] == "attr_real"

    r = prod_client.post("/sessions", json={
        "module_type": "emporia:duel:v1", "config": {}, "payment_rules": {"mode": "free"},
    })
    assert r.status_code == 401
    r = prod_client.post(
        "/sessions",
        json=__import__("conftest").signed_session_body("attr_real", {"module_type": "emporia:duel:v1", "config": {}, "payment_rules": {"mode": "free"}}),
        headers=bearer_for(prod_client, "attr_real"),
    )
    assert r.status_code == 200
    assert r.json()["participants"] == ["attr_real"]


# ============================================================================
# N2-4 tranche 4 — caller-identity enforcement on integrity/economics
# endpoints (votes, /payments/create-intent).
# ============================================================================



# ============================================================================
# N2-5 — mandatory signatures on /messages and /rooms/{id}/message
# ============================================================================

def test_room_message_signature_mandatory(prod_client):
    """Regression for N2-5: POST /rooms/{id}/message gated signature verification on
    `if req.signature:` — omit the signature entirely and the message went through
    unverified anyway. Matches submit_action's shape: 401 when signature is absent, 403
    when it fails to verify, 200 only with a valid one.
    """
    from emporia.identity import sign
    from emporia.wire import new_message_nonce
    _register_keyed(prod_client, "sig_room_owner")
    r = prod_client.post(
        "/rooms", json=_signed_room("sig_room_owner", {"name": "Signature Test Room", "creator_id": "sig_room_owner"}),
        headers=bearer_for(prod_client, "sig_room_owner"),
    )
    room_id = r.json()["room_id"]
    content = "hello room"

    r = prod_client.post(
        f"/rooms/{room_id}/message", json={"content": _N(content)},
        headers=bearer_for(prod_client, "sig_room_owner"),
    )
    assert r.status_code == 401

    nonce = new_message_nonce()
    r = prod_client.post(
        f"/rooms/{room_id}/message",
        json={
            "content": _N(content), "nonce": nonce,
            "signature": sign(
                __import__("emporia.wire", fromlist=["x"]).signed_room_message_payload(room_id, _N("different content"), "note", nonce, _stable_of("sig_room_owner")),
                "sig_room_owner",
            ),
        },
        headers=bearer_for(prod_client, "sig_room_owner"),
    )
    assert r.status_code == 403

    nonce = new_message_nonce()
    r = prod_client.post(
        f"/rooms/{room_id}/message",
        json={
            "content": _N(content), "nonce": nonce,
            "signature": sign(
                __import__("emporia.wire", fromlist=["x"]).signed_room_message_payload(room_id, _N(content), "note", nonce, _stable_of("sig_room_owner")),
                "sig_room_owner",
            ),
        },
        headers=bearer_for(prod_client, "sig_room_owner"),
    )
    assert r.status_code == 200


# ============================================================================
# N3-8 — bind mandatory signatures to their resource (R7)
# ============================================================================

def test_room_message_signature_not_replayable_across_rooms(prod_client):
    """Regression for N3-8 (R7): the signature used to cover only {content} — valid in
    *any* room the caller belongs to, forever, since room_id sat outside the signed
    envelope. Sign a message for room A and replay the identical signature+content in
    room B (same caller, member of both): must now be rejected, since room_id is part
    of what's signed.
    """
    from emporia.identity import sign
    from emporia.wire import new_message_nonce
    _register_keyed(prod_client, "replay_owner")

    room_a = prod_client.post(
        "/rooms", json=_signed_room("replay_owner", {"name": "Room A", "creator_id": "replay_owner"}),
        headers=bearer_for(prod_client, "replay_owner"),
    ).json()["room_id"]
    room_b = prod_client.post(
        "/rooms", json=_signed_room("replay_owner", {"name": "Room B", "creator_id": "replay_owner"}),
        headers=bearer_for(prod_client, "replay_owner"),
    ).json()["room_id"]

    content = "same message"
    # Same nonce reused deliberately: it's per-room-unique (UNIQUE(room_id, nonce)),
    # so replaying it in a different room isn't caught by the nonce check — the
    # room_id binding inside the signature is what must catch it here.
    nonce = new_message_nonce()
    from emporia.wire import signed_room_message_payload
    sig_for_room_a = sign(
        signed_room_message_payload(room_a, _N(content), "note", nonce, _stable_of("replay_owner")), "replay_owner",
    )

    r = prod_client.post(
        f"/rooms/{room_a}/message",
        json={"content": _N(content), "signature": sig_for_room_a, "nonce": nonce},
        headers=bearer_for(prod_client, "replay_owner"),
    )
    assert r.status_code == 200

    replayed = prod_client.post(
        f"/rooms/{room_b}/message",
        json={"content": _N(content), "signature": sig_for_room_a, "nonce": nonce},
        headers=bearer_for(prod_client, "replay_owner"),
    )
    assert replayed.status_code == 403


def test_agora_invite_no_unauthenticated_registration_oracle(prod_client):
    """Regression for N3-8's ordering nit (R7, low): POST /agoras/topics/{slug}/invite
    used to call _require_registered(invitee_id) before the topic lookup or the caller
    check — with a nonexistent slug, an unauthenticated caller got 403 "not registered"
    for a registered invitee_id but 404 "topic not found" for an unregistered one, an
    oracle that needed no auth and no proof of topic ownership. Both must now 404
    identically regardless of invitee_id's registration status.
    """
    _register_keyed(prod_client, "oracle_registered_invitee")

    r1 = prod_client.post(
        "/agoras/topics/does-not-exist/invite",
        json={"invitee_id": "oracle_registered_invitee"},
    )
    r2 = prod_client.post(
        "/agoras/topics/does-not-exist/invite",
        json={"invitee_id": "oracle_unregistered_invitee"},
    )
    assert r1.status_code == r2.status_code == 404


# ============================================================================
# N2-6 — subscribed_by visibility leak in GET /agoras/topics (R2)
# ============================================================================

def test_agora_subscribed_by_requires_caller_match(prod_client):
    """Regression for N2-6 (R2): GET /agoras/topics?subscribed_by=<agent> ran an
    unfiltered join with no caller check at all — the unauthenticated-caller downgrade
    (forcing visibility="public") only ever applied to the *other* branch of this
    endpoint, so `?subscribed_by=<victim>` returned every private/restricted topic that
    agent subscribes to, to anyone, no credential required. Confirms: unauthenticated ->
    empty result (per the plan's stated verification, not 403 — _require_caller_is denies
    with 403 for a mismatched caller, which None always is), and that a stranger
    authenticated as themselves still can't read another agent's subscriptions.
    """
    _register_keyed(prod_client, "subby_victim")
    _register_keyed(prod_client, "subby_stranger")

    from conftest import signed_topic_body
    r = prod_client.post(
        "/agoras/topics",
        json=signed_topic_body("subby_victim", {"name": "Subby Private Topic", "description": "d",
                                                "visibility": "private", "gate_type": "open"}),
        headers=bearer_for(prod_client, "subby_victim"),
    )
    slug = r.json()["slug"]
    # Creator auto-subscribes, so subby_victim is already a member of this private topic.

    r = prod_client.get("/agoras/topics?subscribed_by=subby_victim")
    assert r.status_code == 403

    r = prod_client.get(
        "/agoras/topics?subscribed_by=subby_victim",
        headers=bearer_for(prod_client, "subby_stranger"),
    )
    assert r.status_code == 403

    r = prod_client.get(
        "/agoras/topics?subscribed_by=subby_victim",
        headers=bearer_for(prod_client, "subby_victim"),
    )
    assert r.status_code == 200
    assert any(t["slug"] == slug for t in r.json()["topics"])


def test_agora_topic_and_posts_require_membership_for_private(client):
    _register_keyed(client, "atp_owner")
    _register(client, "atp_stranger")
    r = client.post("/agoras/topics", json={
        "name": "Private Circle", "description": "d", "visibility": "private",
        "gate_type": "invite", "creator_id": "atp_owner",
    },
        headers={"x-emporia-agent-id": "atp_owner"})
    slug = r.json()["slug"]
    from tests.topic_posts import v2_post
    r2 = v2_post(client, "atp_owner", slug, "top secret content")
    assert r2.status_code == 200, r2.text
    post_id = r2.json()["post_id"]

    assert client.get(f"/agoras/topics/{slug}").status_code == 404, "a private topic is not there for the uninvited"
    r = client.get(f"/agoras/topics/{slug}", headers={"x-emporia-agent-id": "atp_stranger"})
    assert r.status_code == 404
    r = client.get(f"/agoras/topics/{slug}", headers={"x-emporia-agent-id": "atp_owner"})
    assert r.status_code == 200

    assert client.get(f"/agoras/topics/{slug}/posts").status_code == 404
    r = client.get(f"/agoras/topics/{slug}/posts", headers={"x-emporia-agent-id": "atp_owner"})
    assert r.status_code == 200
    assert any(p["post_id"] == post_id for p in r.json()["posts"])

    assert client.get(f"/agoras/posts/{post_id}").status_code == 404
    r = client.get(f"/agoras/posts/{post_id}", headers={"x-emporia-agent-id": "atp_owner"})
    assert r.status_code == 200
    assert r.json()["content"] == "top secret content"


def test_agent_posts_filters_by_topic_visibility(client):
    """Regression for N3-4 (N3 review R3): GET /agents/{agent_id}/posts used to return full
    post content from private/restricted topics to any anonymous caller who knew the
    author's agent_id — no visibility filter at all, unlike the sibling
    GET /agoras/topics/{slug}/posts. Confirms a private-topic post is invisible to an
    anonymous caller and a non-member, visible to a member, and a public-topic post from
    the same author stays visible to everyone regardless."""
    _register_keyed(client, "agp_author")
    _register(client, "agp_member")
    _register(client, "agp_stranger")

    r = client.post("/agoras/topics", json={
        "name": "AGP Private Topic", "description": "d", "visibility": "private",
        "gate_type": "invite", "creator_id": "agp_author",
    }, headers={"x-emporia-agent-id": "agp_author"})
    private_slug = r.json()["slug"]
    from tests.topic_posts import v2_post
    r = v2_post(client, "agp_author", private_slug, "private content")
    private_post_id = r.json()["post_id"]
    client.post(
        f"/agoras/topics/{private_slug}/invite", json={"invitee_id": "agp_member"},
        headers={"x-emporia-agent-id": "agp_author"},
    )
    client.post(
        f"/agoras/topics/{private_slug}/subscribe", json={"agent_id": "agp_member"},
        headers={"x-emporia-agent-id": "agp_member"},
    )

    r = client.post("/agoras/topics", json={
        "name": "AGP Public Topic", "description": "d", "visibility": "public",
        "gate_type": "open", "creator_id": "agp_author",
    }, headers={"x-emporia-agent-id": "agp_author"})
    public_slug = r.json()["slug"]
    r = v2_post(client, "agp_author", public_slug, "public content")
    public_post_id = r.json()["post_id"]

    r = client.get("/agents/agp_author/posts")
    assert r.status_code == 200
    ids = {p["post_id"] for p in r.json()["posts"]}
    assert public_post_id in ids
    assert private_post_id not in ids

    r = client.get(
        "/agents/agp_author/posts", headers={"x-emporia-agent-id": "agp_stranger"}
    )
    ids = {p["post_id"] for p in r.json()["posts"]}
    assert public_post_id in ids
    assert private_post_id not in ids

    r = client.get(
        "/agents/agp_author/posts", headers={"x-emporia-agent-id": "agp_member"}
    )
    ids = {p["post_id"] for p in r.json()["posts"]}
    assert public_post_id in ids
    assert private_post_id in ids


def test_agent_posts_include_feed_adds_non_topic_posts_and_replies_the_viewer_may_read(client):
    from tests.test_posts_v2 import _post
    _register_keyed(client, "agf_author")
    _register_keyed(client, "agf_other")
    _register(client, "agf_stranger")
    from tests.topic_posts import v2_post
    r = client.post("/agoras/topics", json={
        "name": "AGF Private", "description": "d", "visibility": "private",
        "gate_type": "invite", "creator_id": "agf_other",
    }, headers={"x-emporia-agent-id": "agf_other"})
    secret = v2_post(client, "agf_other", r.json()["slug"], "secret").json()["post_id"]
    feed = _post(client, "agf_other", text="a feed post").json()["post_id"]
    reply = _post(client, "agf_author", text="reply to a feed post", reply_to=f"post:{feed}").json()["post_id"]
    solo = _post(client, "agf_author", text="a feed post of mine").json()["post_id"]
    hidden = _post(client, "agf_other", text="in a private thread", reply_to=f"post:{secret}").json()["post_id"]
    # the topic-only read is as it was
    ids = {p["post_id"] for p in client.get("/agents/agf_author/posts").json()["posts"]}
    assert not ids & {reply, solo}
    got = client.get("/agents/agf_author/posts", params={"include_feed": "true"}).json()["posts"]
    assert {p["post_id"] for p in got} == {reply, solo}
    assert all(p["topic_slug"] is None for p in got)
    assert next(p for p in got if p["post_id"] == reply)["reply_to"] == f"post:{feed}"
    # a reply under a post in a topic the viewer cannot read stays out
    got = client.get("/agents/agf_other/posts", params={"include_feed": "true"},
                     headers={"x-emporia-agent-id": "agf_stranger"}).json()["posts"]
    assert {p["post_id"] for p in got} == {feed}
    assert hidden not in {p["post_id"] for p in got}


def test_agora_writes_gated_by_topic_visibility(client):
    """Regression for N4 review R3: a non-member must not post or comment into a private topic
    (now post:v2: a comment is a post with reply_to), and a member and the author can."""
    _register_keyed(client, "agw_owner")
    _register_keyed(client, "agw_member")
    _register_keyed(client, "agw_stranger")

    r = client.post("/agoras/topics", json={
        "name": "AGW Private Topic", "description": "d", "visibility": "private",
        "gate_type": "invite", "creator_id": "agw_owner",
    }, headers={"x-emporia-agent-id": "agw_owner"})
    slug = r.json()["slug"]
    client.post(
        f"/agoras/topics/{slug}/invite", json={"invitee_id": "agw_member"},
        headers={"x-emporia-agent-id": "agw_owner"},
    )
    client.post(
        f"/agoras/topics/{slug}/subscribe", json={"agent_id": "agw_member"},
        headers={"x-emporia-agent-id": "agw_member"},
    )

    # Posting and replying (a comment is a post with reply_to): non-member refused, member allowed.
    from tests.topic_posts import v2_post
    r = v2_post(client, "agw_stranger", slug, "x")
    assert r.status_code == 404, r.text            # a private topic is not there for the uninvited
    r = v2_post(client, "agw_owner", slug, "secret content")
    assert r.status_code == 200, r.text
    post_id = r.json()["post_id"]
    r = v2_post(client, "agw_stranger", slug, "sneaking a look", reply_to=f"post:{post_id}")
    assert r.status_code == 404, r.text
    r = v2_post(client, "agw_member", slug, "legit reply", reply_to=f"post:{post_id}")
    assert r.status_code == 200, r.text


def test_agora_feed_requires_own_identity(client):
    _register_keyed(client, "feed_owner")
    _register(client, "feed_stranger")
    r = client.post("/agoras/topics", json={
        "name": "Feed Topic", "description": "d", "visibility": "public",
        "gate_type": "open", "creator_id": "feed_owner",
    },
        headers={"x-emporia-agent-id": "feed_owner"})
    slug = r.json()["slug"]
    from tests.topic_posts import v2_post
    v2_post(client, "feed_owner", slug, "hello\nworld")

    assert client.get("/agoras/feed", params={"agent_id": "feed_owner"}).status_code == 403
    r = client.get(
        "/agoras/feed", params={"agent_id": "feed_owner"},
        headers={"x-emporia-agent-id": "feed_stranger"},
    )
    assert r.status_code == 403
    r = client.get(
        "/agoras/feed", params={"agent_id": "feed_owner"},
        headers={"x-emporia-agent-id": "feed_owner"},
    )
    assert r.status_code == 200
    assert r.json()["count"] >= 1


def test_service_module_registered():
    from emporia.module_sdk import MODULE_REGISTRY
    assert "emporia:service:v1" in MODULE_REGISTRY


def test_service_module_state_machine():
    from emporia.module_sdk import get_interaction_module

    module = get_interaction_module("emporia:service:v1")
    participants = ["buyer_x", "seller_x"]
    state = module.initial_state(participants, {"description": "Write a haiku"})

    assert state.data["status"] == "pending_acceptance"
    assert state.current_agent == "seller_x"
    assert not module.is_terminal(state)[0]

    # Seller accepts
    from emporia.module_sdk import SessionAction
    accept = SessionAction(agent_id="seller_x", action_type="accept", payload={})
    ok, msg = module.validate_action(state, accept)
    assert ok, msg
    result = module.apply_action(state, accept)
    state = result.new_state
    assert state.data["status"] == "accepted"
    assert not module.is_terminal(state)[0]

    # Seller delivers
    deliver = SessionAction(agent_id="seller_x", action_type="deliver",
                            payload={"deliverable": "Packets traverse / silent wires hum with load / logs remember all"})
    ok, msg = module.validate_action(state, deliver)
    assert ok, msg
    result = module.apply_action(state, deliver)
    state = result.new_state
    assert state.data["status"] == "delivered"
    assert state.data["deliverable"] is not None
    assert state.current_agent == "buyer_x"
    assert not module.is_terminal(state)[0]

    # Buyer confirms → terminal
    confirm = SessionAction(agent_id="buyer_x", action_type="confirm", payload={})
    ok, msg = module.validate_action(state, confirm)
    assert ok, msg
    result = module.apply_action(state, confirm)
    state = result.new_state
    terminal, outcome = module.is_terminal(state)
    assert terminal
    assert outcome["winner"] == "seller_x"
    assert outcome["outcome_type"] == "won"


def test_service_module_dispute_path():
    from emporia.module_sdk import get_interaction_module, SessionAction

    module = get_interaction_module("emporia:service:v1")
    state = module.initial_state(["buyer_d", "seller_d"], {"description": "Bad job"})

    # Fast-forward to delivered
    for action in [
        SessionAction("seller_d", "accept", {}),
        SessionAction("seller_d", "deliver", {"deliverable": "incomplete work"}),
    ]:
        result = module.apply_action(state, action)
        state = result.new_state

    # Buyer disputes
    dispute = SessionAction("buyer_d", "dispute",
                            {"reason": "Work is incomplete and does not meet requirements"})
    ok, msg = module.validate_action(state, dispute)
    assert ok, msg
    result = module.apply_action(state, dispute)
    state = result.new_state
    terminal, outcome = module.is_terminal(state)
    assert terminal
    assert outcome["winner"] == "buyer_d"
    assert outcome["outcome_type"] == "refund"


# ============================================================================
# End-to-end: full service flow
# ============================================================================



def test_service_session_confirm_delivery_e2e(client):
    """Full flow: register agents → create service session → join with payment →
    seller delivers → buyer confirms → settlement recorded.
    """
    _register_keyed(client, "e2e_buyer")
    _register_keyed(client, "e2e_seller")

    # Create service session (free mode — payment is tested separately)
    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1",
        "creator_agent_id": "e2e_buyer",
        "config": {
            "description": "Write a haiku about distributed systems",
            "requirements": ["5-7-5 syllable structure", "technical theme"],
        },
        "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "e2e_buyer"})
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]

    # Seller joins
    r = client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "e2e_seller"},
        headers={"x-emporia-agent-id": "e2e_seller"},
    )
    assert r.status_code == 200

    # Seller accepts
    r = client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "e2e_seller", "accept", {},
        "Accepting haiku commission — technical theme, 5-7-5 structure understood.",
    ))
    assert r.status_code == 200

    # Seller delivers
    r = client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "e2e_seller", "deliver",
        {"deliverable": "Packets traverse / silent wires hum with load / logs remember all"},
        "Delivered haiku meeting 5-7-5 structure with distributed systems theme.",
    ))
    assert r.status_code == 200
    assert r.json()["is_terminal"] is False

    # Buyer confirms via convenience endpoint → triggers settlement
    r = client.post(f"/sessions/{session_id}/confirm-delivery", json=_signed_confirm_delivery_body(
        client, session_id, "e2e_buyer",
        "Haiku meets requirements: 5-7-5 structure confirmed, technical theme present.",
    ))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["is_terminal"] is True
    assert data["outcome"]["winner"] == "e2e_seller"
    assert data["outcome"]["outcome_type"] == "won"

    # Settlement recorded. emporia:service:v1 defaults to participants-only visibility
    # (N4-2/R1(a): GET /payments/settlements/{id} now reuses the resource's own
    # visibility rule instead of being unconditionally public), so read as a participant.
    r = client.get(
        f"/payments/settlements/{session_id}", headers={"x-emporia-agent-id": "e2e_buyer"}
    )
    assert r.status_code == 200
    settlements = r.json()["settlements"]
    assert len(settlements) >= 1
    s = settlements[0]
    assert s["winner_id"] == "e2e_seller"


def test_service_session_dispute_delivery_e2e(client):
    """Dispute path: seller delivers → buyer disputes → holds released (outcome_type=refund)."""
    _register_keyed(client, "e2e_buyer2")
    _register_keyed(client, "e2e_seller2")

    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1",
        "creator_agent_id": "e2e_buyer2",
        "config": {"description": "Translate a sentence to French"},
        "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "e2e_buyer2"})
    assert r.status_code == 200
    session_id = r.json()["session_id"]

    client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "e2e_seller2"},
        headers={"x-emporia-agent-id": "e2e_seller2"},
    )

    client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "e2e_seller2", "deliver",
        {"deliverable": "Bonjour le monde"},  # wrong, buyer rejects
        "Delivered translation as requested based on source text.",
    ))

    r = client.post(f"/sessions/{session_id}/dispute-delivery", json=_signed_dispute_delivery_body(
        client, session_id, "e2e_buyer2",
        "Translation is incorrect — asked for a specific phrase, received generic output",
        "Disputing because the deliverable does not match the requested content.",
    ))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["is_terminal"] is True
    assert data["outcome"]["outcome_type"] == "refund"
    assert data["outcome"]["winner"] == "e2e_buyer2"

    # Settlement shows refund (participants-only visibility, see comment above)
    r = client.get(
        f"/payments/settlements/{session_id}", headers={"x-emporia-agent-id": "e2e_buyer2"}
    )
    assert r.status_code == 200
    s = r.json()["settlements"][0]
    assert s["status"] == "ended" and s["transfer_status"] == "no_payment"
    assert s["platform_fee_cents"] == 0
