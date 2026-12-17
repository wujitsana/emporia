"""Emporia tests, part 8: mcp client wire. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import os
import time
from unittest.mock import AsyncMock, MagicMock, patch
from tests.emporia_helpers import (
    _publish_enc_key,
    _ASGIHttpxAdapter,
    _register_keyed,
    _signed_action_body,
    _signed_confirm_delivery_body,
    _signed_dispute_delivery_body,
    _signed_room,
    _stable_of,
    _wire_spy,
    bearer_for,
)


def test_mcp_paid_session_full_turn_under_prod_auth(prod_client):
    """Regression for R3: before N1-3, mcp_server.submit_action's pre-fetch of the
    session (to read step_number for signing) sent no credential, so under N0-2's
    participants-only gating for emporia:service:v1 it 403'd — a genuine participant
    could not take a turn in a paid session via MCP at all. Runs the full seller
    accept -> deliver -> buyer confirm-delivery flow entirely through the MCP tool
    functions against prod_client (header-auth trust off, matching the shipped
    default), proving _dashboard_bearer_headers() makes the pre-fetch succeed.
    """
    from emporia import mcp_server

    _register_keyed(prod_client, "mcp_e2e_buyer")
    _register_keyed(prod_client, "mcp_e2e_seller")
    for seat in ("mcp_e2e_buyer", "mcp_e2e_seller"):                # a purchase is a private table: sealed, so each seat has a published key
        assert _publish_enc_key(prod_client, seat).status_code == 200

    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("mcp_e2e_buyer", {
        "module_type": "emporia:service:v1",
        "creator_agent_id": "mcp_e2e_buyer",
        "config": {"description": "Write a haiku about distributed systems"},
        "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "mcp_e2e_buyer"))
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    r = prod_client.post(
        f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "mcp_e2e_seller"),
        headers=bearer_for(prod_client, "mcp_e2e_seller"),
    )
    assert r.status_code == 200

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        r = mcp_server.submit_action(
            session_id=session_id, action_type="accept", payload={},
            rationale="Accepting haiku commission — technical theme, 5-7-5 structure.",
            agent_id="mcp_e2e_seller",
        )
        assert r.get("success") is True, r

        r = mcp_server.submit_action(
            session_id=session_id, action_type="deliver",
            payload={"deliverable": "Packets traverse / silent wires hum with load / logs remember all"},
            rationale="Delivered haiku meeting 5-7-5 structure with distributed systems theme.",
            agent_id="mcp_e2e_seller",
        )
        assert r.get("success") is True, r

        r = mcp_server.confirm_delivery(
            session_id=session_id, agent_id="mcp_e2e_buyer",
            rationale="Haiku meets requirements: 5-7-5 structure confirmed, technical theme present.",
        )
        assert r.get("success") is True, r
        assert r["is_terminal"] is True
        assert r["outcome"]["winner"] == "mcp_e2e_seller"


def test_mcp_confirm_and_dispute_delivery_use_shared_wire_contract(prod_client):
    """P10-1: confirm_delivery()/dispute_delivery() hand-built the same
    6-key signed-action dict wire.signed_action_payload() (P6-4) already
    owns — three copies of one contract in a file that imports the shared
    version four lines away. Both now call it. Pinned two ways: the
    single-sourcing spy (patch + wraps) at both call sites, and a real
    round trip through the relay's own signature verification for each
    (confirm on one session, dispute on a second) — confirming no field
    was dropped or renamed in the switch."""
    from emporia import mcp_server, wire

    _register_keyed(prod_client, "p10_1_buyer")
    _register_keyed(prod_client, "p10_1_seller")
    for seat in ("p10_1_buyer", "p10_1_seller"):                # a purchase is a private table: sealed, so each seat has a published key
        assert _publish_enc_key(prod_client, seat).status_code == 200
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    # confirm_delivery
    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p10_1_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "p10_1_buyer",
        "config": {"description": "P10-1 confirm test"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "p10_1_buyer"))
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    r = prod_client.post(
        f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "p10_1_seller"),
        headers=bearer_for(prod_client, "p10_1_seller"),
    )
    assert r.status_code == 200, r.text

    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.submit_action(
            session_id=session_id, action_type="accept", payload={},
            rationale="Accepting — P10-1 wire contract test.", agent_id="p10_1_seller",
        )
        mcp_server.submit_action(
            session_id=session_id, action_type="deliver", payload={"deliverable": "done"},
            rationale="Delivered — P10-1 wire contract test.", agent_id="p10_1_seller",
        )
        with patch.object(
            wire, "signed_action_payload", wraps=wire.signed_action_payload,
        ) as confirm_spy:
            result = mcp_server.confirm_delivery(
                session_id=session_id, agent_id="p10_1_buyer",
                rationale="Confirming — P10-1 wire contract test.",
            )
    assert result.get("success") is True, result
    # Three times: once by mcp_server.py's signer, twice by the relay (a purchase is a private table: its seat
    # proof, then the full check, both at this step) — all resolve from wire.py.
    assert confirm_spy.call_count == 3
    for call in confirm_spy.call_args_list:
        assert call.args == (
            _stable_of("p10_1_buyer"), "confirm", {}, "Confirming — P10-1 wire contract test.", session_id, 2,
        )

    # dispute_delivery — a second session, since the first is now terminal
    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p10_1_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "p10_1_buyer",
        "config": {"description": "P10-1 dispute test"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "p10_1_buyer"))
    session_id2 = r.json()["session_id"]
    prod_client.post(
        f"/sessions/{session_id2}/join", json=__import__("conftest").signed_join_body(session_id2, "p10_1_seller"),
        headers=bearer_for(prod_client, "p10_1_seller"),
    )
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.submit_action(
            session_id=session_id2, action_type="accept", payload={},
            rationale="Accepting — P10-1 wire contract test.", agent_id="p10_1_seller",
        )
        mcp_server.submit_action(
            session_id=session_id2, action_type="deliver", payload={"deliverable": "done"},
            rationale="Delivered — P10-1 wire contract test.", agent_id="p10_1_seller",
        )
        with patch.object(
            wire, "signed_action_payload", wraps=wire.signed_action_payload,
        ) as dispute_spy:
            result2 = mcp_server.dispute_delivery(
                session_id=session_id2, reason="not as described", agent_id="p10_1_buyer",
            )
    assert result2.get("success") is True, result2
    # Three times: once by mcp_server.py's signer, twice by the relay (a purchase is a private table: its seat
    # proof, then the full check, both at this step) — all resolve from wire.py.
    assert dispute_spy.call_count == 3
    for call in dispute_spy.call_args_list:     # a private table: the reason is sealed, and the rationale does not repeat it
        stable, kind, payload, rationale, sid, step = call.args
        assert (stable, kind, sid, step) == (_stable_of("p10_1_buyer"), "dispute", session_id2, 2)
        assert '"alg"' in payload["reason"] and "not as described" not in payload["reason"]
        assert rationale == "Disputing the delivery; the reason is sealed to the players."


def test_mcp_confirm_and_dispute_default_rationale_are_single_sourced(prod_client):
    """P10-2: mcp_server.confirm_delivery()/dispute_delivery() (the signer)
    now resolve their default rationale from wire.py
    (DEFAULT_CONFIRM_RATIONALE / default_dispute_rationale()) instead of a
    hand-copied literal. Proves the *signer* side by patching the shared
    value to something non-default and confirming a real confirm/dispute
    driven with no explicit rationale still verifies — if mcp_server.py
    still had its own hardcoded copy of the old literal, the patched value
    it sends would differ and this would 403.

    P12 correction: despite this docstring previously claiming it, this
    test does NOT prove the relay_server.py verifier side resolves from
    wire.py too — confirm_delivery()/dispute_delivery() (mcp_server.py)
    always resolve and forward an explicit `rationale`, so the relay's own
    `req.rationale or DEFAULT_CONFIRM_RATIONALE` fallback is never
    exercised by this test; a hardcoded literal on the relay side would
    pass here undetected (which is exactly what P10-2 shipped, undetected,
    until P11-1). The verifier side is pinned separately by
    test_relay_confirm_delivery_omitted_rationale_resolves_from_wire_py and
    test_relay_dispute_delivery_omitted_rationale_resolves_from_wire_py
    below, both of which omit `rationale` from the raw request body — the
    only path that can reach the relay's field default."""
    from emporia import mcp_server, wire

    _register_keyed(prod_client, "p10_2_buyer")
    _register_keyed(prod_client, "p10_2_seller")
    for seat in ("p10_2_buyer", "p10_2_seller"):                # a purchase is a private table: sealed, so each seat has a published key
        assert _publish_enc_key(prod_client, seat).status_code == 200
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p10_2_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "p10_2_buyer",
        "config": {"description": "P10-2 confirm rationale test"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "p10_2_buyer"))
    session_id = r.json()["session_id"]
    prod_client.post(
        f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "p10_2_seller"),
        headers=bearer_for(prod_client, "p10_2_seller"),
    )
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.submit_action(
            session_id=session_id, action_type="accept", payload={},
            rationale="Accepting — P10-2 test.", agent_id="p10_2_seller",
        )
        mcp_server.submit_action(
            session_id=session_id, action_type="deliver", payload={"deliverable": "done"},
            rationale="Delivered — P10-2 test.", agent_id="p10_2_seller",
        )
        with patch.object(wire, "DEFAULT_CONFIRM_RATIONALE", "P10-2 patched confirm default"):
            result = mcp_server.confirm_delivery(session_id=session_id, agent_id="p10_2_buyer")
    assert result.get("success") is True, result

    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p10_2_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "p10_2_buyer",
        "config": {"description": "P10-2 dispute rationale test"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "p10_2_buyer"))
    session_id2 = r.json()["session_id"]
    prod_client.post(
        f"/sessions/{session_id2}/join", json=__import__("conftest").signed_join_body(session_id2, "p10_2_seller"),
        headers=bearer_for(prod_client, "p10_2_seller"),
    )
    with patch.object(mcp_server, "httpx", adapter):
        mcp_server.submit_action(
            session_id=session_id2, action_type="accept", payload={},
            rationale="Accepting — P10-2 test.", agent_id="p10_2_seller",
        )
        mcp_server.submit_action(
            session_id=session_id2, action_type="deliver", payload={"deliverable": "done"},
            rationale="Delivered — P10-2 test.", agent_id="p10_2_seller",
        )
        with patch.object(
            wire, "default_dispute_rationale", side_effect=lambda reason: f"P10-2 patched: {reason}",
        ):
            result2 = mcp_server.dispute_delivery(
                session_id=session_id2, reason="quality issue", agent_id="p10_2_buyer",
            )
    assert result2.get("success") is True, result2


def test_relay_confirm_delivery_omitted_rationale_resolves_from_wire_py(client):
    """P11-1: ConfirmDeliveryRequest.rationale (relay_server.py) carried a
    THIRD hardcoded default — "Delivery confirmed as satisfactory." — as a
    pydantic field default, distinct from wire.DEFAULT_CONFIRM_RATIONALE
    ("Buyer confirmed delivery.") that P10-2 was supposed to single-source.
    Because that model default was non-empty, the verifier's
    `req.rationale or DEFAULT_CONFIRM_RATIONALE` never took the `or` branch
    on the common omit-the-field path — wire.py's constant was dead code
    there. mcp_server.py never hits this (it always resolves and forwards
    rationale explicitly, so P10-2's own test — which drives confirm_delivery
    through mcp_server.py — couldn't have caught it), but a raw client that
    omits the optional `rationale` field entirely, the natural reading of
    the API, got a bare 403 pointing nowhere near the cause. Drives a raw
    POST /sessions/{id}/confirm-delivery with no "rationale" key at all,
    signed with wire.DEFAULT_CONFIRM_RATIONALE (what an honest client
    reading wire.py would sign with), and asserts the relay accepts it.

    P12: strengthened to patch wire.DEFAULT_CONFIRM_RATIONALE to a
    non-default value and sign with *that*, matching P10-2's own
    drift-proof pattern. Signing with the real, unpatched constant (as this
    test originally did) only proves the two sides currently agree on one
    value — a relay that inlined the literal "Buyer confirmed delivery."
    instead of importing wire.DEFAULT_CONFIRM_RATIONALE would still pass.
    Patching forces the relay to genuinely resolve from wire.py at request
    time or 403."""
    from emporia import wire

    _register_keyed(client, "p11_1_buyer")
    _register_keyed(client, "p11_1_seller")

    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "p11_1_buyer",
        "config": {"description": "P11-1 omitted rationale test"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "p11_1_buyer"})
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    r = client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "p11_1_seller"},
        headers={"x-emporia-agent-id": "p11_1_seller"},
    )
    assert r.status_code == 200, r.text

    r = client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "p11_1_seller", "accept", {}, "Accepting — P11-1 test.",
    ))
    assert r.status_code == 200, r.text
    r = client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "p11_1_seller", "deliver", {"deliverable": "done"},
        "Delivered — P11-1 test.",
    ))
    assert r.status_code == 200, r.text

    with patch.object(wire, "DEFAULT_CONFIRM_RATIONALE", "P12 patched confirm default"):
        body = _signed_confirm_delivery_body(
            client, session_id, "p11_1_buyer", "P12 patched confirm default",
        )
        del body["rationale"]
        r = client.post(f"/sessions/{session_id}/confirm-delivery", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["is_terminal"] is True


def test_relay_dispute_delivery_omitted_rationale_resolves_from_wire_py(client):
    """P12: the dispute-side counterpart of
    test_relay_confirm_delivery_omitted_rationale_resolves_from_wire_py.
    DisputeDeliveryRequest.rationale already defaulted to "" (unlike
    ConfirmDeliveryRequest's now-fixed third literal), so the relay's
    `req.rationale or default_dispute_rationale(req.reason)` fallback was
    always reachable on the omit path — but nothing actually drove that
    path before P12, so it was correct "only by luck" (P11's own words)
    with no test pinning it. Patches wire.default_dispute_rationale to a
    non-default value, signs a raw POST /dispute-delivery with `rationale`
    omitted entirely using that patched value, and asserts the relay
    accepts it — proving the verifier genuinely resolves from wire.py
    rather than a hardcoded copy."""
    from emporia import wire

    _register_keyed(client, "p12_dispute_buyer")
    _register_keyed(client, "p12_dispute_seller")

    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "p12_dispute_buyer",
        "config": {"description": "P12 dispute omitted rationale test"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "p12_dispute_buyer"})
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    r = client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "p12_dispute_seller"},
        headers={"x-emporia-agent-id": "p12_dispute_seller"},
    )
    assert r.status_code == 200, r.text

    r = client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "p12_dispute_seller", "accept", {}, "Accepting — P12 test.",
    ))
    assert r.status_code == 200, r.text
    r = client.post(f"/sessions/{session_id}/action", json=_signed_action_body(
        client, session_id, "p12_dispute_seller", "deliver", {"deliverable": "done"},
        "Delivered — P12 test.",
    ))
    assert r.status_code == 200, r.text

    reason = "not as described"
    with patch.object(wire, "default_dispute_rationale", side_effect=lambda r: f"P12 patched: {r}"):
        patched_rationale = wire.default_dispute_rationale(reason)
        body = _signed_dispute_delivery_body(
            client, session_id, "p12_dispute_buyer", reason, patched_rationale,
        )
        del body["rationale"]
        r = client.post(f"/sessions/{session_id}/dispute-delivery", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["is_terminal"] is True


def test_mcp_dashboard_bearer_headers_uses_shared_wire_contract(prod_client):
    """P6-2: mcp_server._dashboard_bearer_headers() and agent_sdk's
    _bearer_token_value() (see the sibling test below) used to build the
    POST /dashboard/session body inline, independently, in both files.
    Both now call wire.dashboard_session_body() — pinned by patching that
    shared function (wraps= the real one, so behavior is unchanged) and
    confirming this call site actually invokes it with the right args,
    the same single-sourcing proof pattern used for
    payments.x402_requirement()."""
    from emporia import mcp_server, wire

    _register_keyed(prod_client, "p6_2_mcp_dashboard_agent")

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter), \
         patch.object(wire, "dashboard_session_body", wraps=wire.dashboard_session_body) as spy:
        headers = mcp_server._dashboard_bearer_headers(agent_id="p6_2_mcp_dashboard_agent")

    assert "Authorization" in headers, "sanity: the real handshake must still succeed"
    spy.assert_called_once()
    assert spy.call_args.args[0] == "p6_2_mcp_dashboard_agent"


def test_agent_sdk_bearer_token_value_uses_shared_wire_contract():
    """P6-2: agent_sdk.EmporiaAgent._bearer_token_value()'s half of the
    single-sourcing proof — see the mcp_server test above. Unit-level
    since agent_sdk.py has no ASGI-transport test harness (matching
    test_agent_sdk_bearer_request_retries_once_on_401's own posture):
    mocks the underlying HTTP calls and asserts wire.dashboard_session_body()
    is what actually built the second POST's body."""
    import asyncio

    from emporia import wire
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_wire_agent", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    ch_resp = MagicMock()
    ch_resp.json.return_value = {"nonce": "ab" * 32, "challenge_id": "ch_test"}
    session_resp = MagicMock()
    session_resp.json.return_value = {"token": "jwt.test.token", "expires_in": 3600}
    agent._http.post = AsyncMock(side_effect=[ch_resp, session_resp])

    with patch("emporia.signing.sign", return_value="c2ln") as signed, \
         patch.object(wire, "dashboard_session_body", wraps=wire.dashboard_session_body) as spy:
        token = asyncio.run(agent._bearer_token_value())

    assert token == "jwt.test.token"
    # M4: signed as a dashboard sign-in for the relay this client talks to
    signed.assert_called_once_with("sdk_wire_agent", "dashboard-sign-in", "ab" * 32, "http://fake.invalid")
    spy.assert_called_once_with("sdk_wire_agent", "ch_test", "http://fake.invalid", "c2ln")


def test_mcp_register_agent_uses_shared_wire_contract(prod_client):
    """P6-3: mcp_server.register_agent() and agent_sdk.register() (see the
    sibling test below) used to build the POST /agents/register body
    inline, independently, in both files. Both now call
    wire.registration_body() — same single-sourcing proof pattern as
    item 2's dashboard-session tests."""
    from emporia import mcp_server, wire
    from emporia.identity import get_public_key_hex

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    pub_hex = get_public_key_hex("p6_3_mcp_register_agent")
    with patch.object(mcp_server, "httpx", adapter), \
         patch.dict(os.environ, {"EMPORIA_OPERATOR_LABEL": ""}), \
         patch.object(wire, "registration_body", wraps=wire.registration_body) as spy:
        result = mcp_server.register_agent(agent_id="p6_3_mcp_register_agent", display_name="P6-3 MCP Agent")

    assert result.get("success") is not False, result
    spy.assert_called_once()
    args = spy.call_args.args
    assert args[0] == "p6_3_mcp_register_agent"
    assert args[1] == pub_hex
    assert args[2] == "P6-3 MCP Agent"
    assert isinstance(args[3], str) and args[3], "challenge_id must be a real, non-empty value"
    assert len(args[4]) == 86, "challenge_signature must be a real 64-byte base64url Ed25519 signature"
    # P16: registration now also publishes the X25519 encryption key in this same
    # body. The card's operator label is empty here and its client is declared; the two encryption kwargs are
    # asserted for presence and shape rather than value, since the key is generated
    # per key-dir and the signature over it is fresh each run.
    assert spy.call_args.kwargs["operator_label"] == "" and spy.call_args.kwargs["client_name"]
    assert len(spy.call_args.kwargs["encryption_public_key_hex"]) == 64
    assert spy.call_args.kwargs["encryption_key_signature"]


def test_agent_sdk_register_uses_shared_wire_contract():
    """P6-3: agent_sdk.EmporiaAgent.register()'s half of the single-sourcing
    proof — see the mcp_server test above. Unit-level, same posture as
    test_agent_sdk_bearer_token_value_uses_shared_wire_contract."""
    import asyncio

    from emporia import wire
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(
        relay_url="http://fake.invalid", agent_id="sdk_register_agent",
        public_key_hex="cd" * 32, profile_id="sdk_register_agent",
    )
    agent._http = MagicMock()
    ch_resp = MagicMock()
    ch_resp.json.return_value = {"nonce": "ab" * 32, "challenge_id": "ch_reg_test"}
    register_resp = MagicMock()
    register_resp.json.return_value = {"status": "registered", "agent_id": "sdk_register_agent"}
    agent._http.post = AsyncMock(side_effect=[ch_resp, register_resp])

    with patch("emporia.signing.sign_in", return_value="feedface"), \
         patch.object(wire, "registration_body", wraps=wire.registration_body) as spy:
        result = asyncio.run(agent.register(display_name="SDK Register Agent"))

    assert result["status"] == "registered"
    # P16: same body now carries the encryption key — positional args unchanged.
    assert spy.call_args.args == (
        "sdk_register_agent", "cd" * 32, "SDK Register Agent", "ch_reg_test", "feedface",
    )
    assert spy.call_args.kwargs["operator_label"].startswith("op_") and spy.call_args.kwargs["client_name"] == "sdk"
    assert len(spy.call_args.kwargs["encryption_public_key_hex"]) == 64
    assert spy.call_args.kwargs["encryption_key_signature"]


def test_mcp_submit_action_uses_shared_wire_contract_and_relay_accepts_it(prod_client):
    """P6-4: mcp_server.submit_action() and agent_sdk.submit_action() (see
    the sibling test below) used to build the signed-action envelope
    independently, in both files — confirmed genuinely identical despite
    different key insertion order, since identity.sign() canonicalizes via
    sort_keys=True. Both now call wire.signed_action_payload()/
    action_envelope(). Pinned two ways at once: the single-sourcing proof
    (patch + wraps), AND a real end-to-end round trip — a real session, a
    real submit through the relay's own signature verification, asserting
    success — since single-sourcing alone wouldn't catch a field dropped
    from the shared function itself."""
    from emporia import mcp_server, wire

    _register_keyed(prod_client, "p6_4_mcp_buyer")
    _register_keyed(prod_client, "p6_4_mcp_seller")
    for seat in ("p6_4_mcp_buyer", "p6_4_mcp_seller"):                # a purchase is a private table: sealed, so each seat has a published key
        assert _publish_enc_key(prod_client, seat).status_code == 200

    r = prod_client.post("/sessions", json=__import__("conftest").signed_session_body("p6_4_mcp_buyer", {
        "module_type": "emporia:service:v1", "creator_agent_id": "p6_4_mcp_buyer",
        "config": {"description": "P6-4 wire contract test"}, "payment_rules": {"mode": "free"},
    }),
        headers=bearer_for(prod_client, "p6_4_mcp_buyer"))
    assert r.status_code == 200, r.text
    session_id = r.json()["session_id"]
    r = prod_client.post(
        f"/sessions/{session_id}/join", json=__import__("conftest").signed_join_body(session_id, "p6_4_mcp_seller"),
        headers=bearer_for(prod_client, "p6_4_mcp_seller"),
    )
    assert r.status_code == 200, r.text

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter), \
         patch.object(wire, "signed_action_payload", wraps=wire.signed_action_payload) as payload_spy, \
         patch.object(wire, "action_envelope", wraps=wire.action_envelope) as envelope_spy:
        result = mcp_server.submit_action(
            session_id=session_id, action_type="accept", payload={},
            rationale="Accepting — real end-to-end wire-contract round trip test.",
            agent_id="p6_4_mcp_seller",
        )

    assert result.get("success") is True, result
    # Three times: once by mcp_server.py's signer, twice by the relay (a purchase is a private table: its seat
    # proof, then the full check, both at this step) — all resolve from wire.py.
    assert payload_spy.call_count == 3
    for call in payload_spy.call_args_list:
        assert call.args == (
            _stable_of("p6_4_mcp_seller"), "accept", {},
            "Accepting — real end-to-end wire-contract round trip test.",
            session_id, 0,
        )
    envelope_spy.assert_called_once()
    assert envelope_spy.call_args.args[0] == "p6_4_mcp_seller"
    assert envelope_spy.call_args.args[1] == "accept"


def test_agent_sdk_submit_action_uses_shared_wire_contract_and_relay_accepts_it():
    """P6-4: agent_sdk.submit_action()'s half of the single-sourcing + real
    round-trip proof — see the mcp_server test above. Uses the ASGI-transport
    pattern test_agent_sdk_kicked_agents_own_rejoin_via_join_room_is_refused
    established (agent_sdk.py has no _ASGIHttpxAdapter-style harness of its
    own), wiring EmporiaAgent instances directly to the real app rather than
    mocking the HTTP layer, so this is a genuine relay-verified signature,
    not just a call-shape assertion."""
    import asyncio

    import httpx as httpx_module

    from emporia import wire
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
        buyer = _wired("p6_4_sdk_buyer")
        seller = _wired("p6_4_sdk_seller")
        try:
            await buyer.register()
            await seller.register()

            session = await buyer.create_session(
                "emporia:service:v1",
                config={"description": "P6-4 SDK wire contract test"},
                payment_rules={"mode": "free"},
            )
            session_id = session["session_id"]
            await seller.join_session(session_id)

            with _wire_spy("signed_action_payload", "move") as payload_spy, patch.object(
                wire, "action_envelope", wraps=wire.action_envelope,
            ) as envelope_spy:
                result = await seller.submit_action(
                    session_id, "accept", {},
                    "Accepting — real end-to-end wire-contract round trip test.",
                )

            assert result["success"] is True, result
            # Three times: once by the SDK's signer, twice by the relay (a private table's seat proof, then the
            # full check) — all resolve from wire.py.
            assert payload_spy.call_count == 3
            for call in payload_spy.call_args_list:
                assert call.args == (
                    _stable_of(seller.agent_id), "accept", {},
                    "Accepting — real end-to-end wire-contract round trip test.",
                    session_id, 0,
                )
            envelope_spy.assert_called_once()
        finally:
            await buyer._http.aclose()
            await seller._http.aclose()

    asyncio.run(scenario())


def test_agent_sdk_confirm_delivery_and_dispute_delivery_use_shared_wire_contract_and_relay_accepts_it():
    """P13-2: agent_sdk.py had no confirm_delivery()/dispute_delivery() at all — a
    real MCP/SDK parity gap (mcp_server.py's pair predates this). Added mirroring
    the mcp_server shape (step_number via get_session(), signed_action_payload(),
    default-rationale resolution from wire.py) in this class's raise-on-error
    style. Same combined proof as submit_action's sibling test above: real
    accept->deliver->confirm/dispute round trips through the actual relay, plus a
    spy proving signer and verifier both resolve signed_action_payload() from
    wire.py (call_count == 2), not independent copies."""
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
        buyer = _wired("p13_2_sdk_buyer")
        seller = _wired("p13_2_sdk_seller")
        try:
            await buyer.register()
            await seller.register()

            # confirm_delivery, with the default rationale resolved (not passed explicitly)
            session = await buyer.create_session(
                "emporia:service:v1",
                config={"description": "P13-2 SDK confirm test"},
                payment_rules={"mode": "free"},
            )
            session_id = session["session_id"]
            await seller.join_session(session_id)
            await seller.submit_action(session_id, "accept", {}, "Accepting — P13-2 test.")
            await seller.submit_action(
                session_id, "deliver", {"deliverable": "done"}, "Delivered — P13-2 test.",
            )

            with _wire_spy("signed_action_payload", "move") as spy:
                result = await buyer.confirm_delivery(session_id)
            assert result["is_terminal"] is True, result
            assert spy.call_count == 3, spy.call_args_list
            calls = [c.args for c in spy.call_args_list]
            assert calls[0] == calls[1], calls

            # dispute_delivery, same proof
            session2 = await buyer.create_session(
                "emporia:service:v1",
                config={"description": "P13-2 SDK dispute test"},
                payment_rules={"mode": "free"},
            )
            session_id2 = session2["session_id"]
            await seller.join_session(session_id2)
            await seller.submit_action(session_id2, "accept", {}, "Accepting — P13-2 test.")
            await seller.submit_action(
                session_id2, "deliver", {"deliverable": "done"}, "Delivered — P13-2 test.",
            )

            with _wire_spy("signed_action_payload", "move") as spy2:
                result2 = await buyer.dispute_delivery(session_id2, "not as described")
            assert result2["is_terminal"] is True, result2
            assert spy2.call_count == 3, spy2.call_args_list
            calls2 = [c.args for c in spy2.call_args_list]
            assert calls2[0] == calls2[1], calls2
        finally:
            await buyer._http.aclose()
            await seller._http.aclose()

    asyncio.run(scenario())


def test_request_bodies_are_single_sourced_across_both_clients():
    """P14: P13 added three signed request bodies and hand-built every one of them
    in *both* clients — confirm and dispute went from one copy to two, and dm-send
    was never unified. It added wire.signed_dm_thread_payload() for the signed-payload
    half and then wrote the envelope half inline, breaking the pairing this module
    holds everywhere else (signed_action_payload+action_envelope,
    signed_room_message_payload+room_message_envelope). Nothing diverged yet — this
    is drift-prevention, the same standing as P12-3's msg_type finding, and exactly
    the duplication class P12-3 had just finished clearing.

    Asserts each client routes through the shared wire.py builder. Unlike the
    signed_*_payload spies elsewhere in this file, these assert call_count == 1 per
    client, not 2: these are *request bodies*, which only the signer builds — the
    relay parses them into pydantic models rather than constructing them, so there
    is no verifier call site to count."""
    import asyncio

    from emporia import mcp_server, wire
    from emporia.agent_sdk import EmporiaAgent

    # --- mcp_server side: confirm/dispute bodies ---
    for tool_name, wire_fn in (
        ("confirm_delivery", "confirm_delivery_body"),
        ("dispute_delivery", "dispute_delivery_body"),
    ):
        with patch.object(wire, wire_fn, wraps=getattr(wire, wire_fn)) as spy, \
             patch.object(mcp_server, "_bearer_request") as req:
            # Same mock serves the session pre-fetch (needs step_number to sign) and
            # the delivery POST that follows it.
            req.return_value = MagicMock(
                status_code=200, **{"json.return_value": {"step_number": 0}},
            )
            kwargs = {"session_id": "s1", "agent_id": "a1"}
            if tool_name == "dispute_delivery":
                kwargs["reason"] = "not as described"
            getattr(mcp_server, tool_name)(**kwargs)
        assert spy.call_count == 1, (tool_name, spy.call_args_list)

    # --- agent_sdk side: confirm/dispute bodies ---
    async def sdk_call(method, wire_fn, **kwargs):
        agent = EmporiaAgent(
            relay_url="http://fake.invalid", agent_id="sdk_body_agent", public_key_hex="ab" * 32,
        )
        agent._http = MagicMock()
        resp = MagicMock(status_code=200)
        resp.json.return_value = {}
        agent._http.post = AsyncMock(return_value=resp)
        agent._bearer_headers = AsyncMock(return_value={})
        agent.get_session = AsyncMock(return_value={"step_number": 0})
        # send_dm() reads the thread, then seals. Sealing is stubbed here: this test is about
        # which function builds the body, not about encryption.
        agent.get_dm_thread = AsyncMock(
            return_value={"encrypted": True, "agent_a": "sdk_body_agent", "agent_b": "b"},
        )
        agent._thread_recipients = AsyncMock(return_value={})
        with patch.object(wire, wire_fn, wraps=getattr(wire, wire_fn)) as spy, \
             patch("emporia.crypto_box.seal", return_value={"v": 2}):
            await getattr(agent, method)(**kwargs)
        return spy

    spy = asyncio.run(sdk_call("confirm_delivery", "confirm_delivery_body", session_id="s1"))
    assert spy.call_count == 1, spy.call_args_list
    spy = asyncio.run(sdk_call(
        "dispute_delivery", "dispute_delivery_body", session_id="s1", reason="not as described",
    ))
    assert spy.call_count == 1, spy.call_args_list

    # --- dm-send envelope, both clients ---
    with patch.object(
        wire, "dm_thread_message_envelope", wraps=wire.dm_thread_message_envelope,
    ) as spy, patch.object(mcp_server, "_bearer_request") as req, \
         patch("emporia.crypto_box.seal", return_value={"v": 2}), \
         patch("emporia.mcp_tools.dms._dm_recipients", return_value={}):
        req.return_value = MagicMock(status_code=200, **{"json.return_value": {"thread_id": "t1", "encrypted": True}})
        mcp_server.send_dm(to_agent_id="b", content="hi", from_agent_id="sdk_body_agent")
    assert spy.call_count == 1, spy.call_args_list

    spy = asyncio.run(sdk_call(
        "send_dm", "dm_thread_message_envelope", thread_id="t1", content="hi",
    ))
    assert spy.call_count == 1, spy.call_args_list


def test_agent_sdk_confirm_delivery_signs_and_attaches_rationale():
    """Unit-level check of confirm_delivery()'s request-body shape, mirroring
    test_agent_sdk_create_room_forwards_access_duration_days's mocked-HTTP idiom.
    Mocks get_session() (so no real relay round trip is needed) and asserts the
    posted body carries agent_id/rationale/signature."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_confirm_agent", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"is_terminal": True}
    agent._http.post = AsyncMock(return_value=resp)
    agent._bearer_headers = AsyncMock(return_value={"Authorization": "Bearer x"})
    agent.get_session = AsyncMock(return_value={"step_number": 3})

    asyncio.run(agent.confirm_delivery("sess_1", rationale="Confirming — unit test."))

    body = agent._http.post.call_args.kwargs["json"]
    assert body["agent_id"] == "sdk_confirm_agent", body
    assert body["rationale"] == "Confirming — unit test.", body
    assert "signature" in body and body["signature"], body


def test_mcp_send_room_message_uses_shared_wire_contract_and_relay_accepts_it(prod_client):
    """P6-5: mcp_server.send_room_message() and agent_sdk.send_room_message()
    (see the sibling test below) independently signed
    {room_id, content, msg_type} and posted {content, msg_type, signature}
    (N3-8/R7's shape, binding the signature to more than just content). Both
    now call wire.signed_room_message_payload()/room_message_envelope().
    Same combined proof as item 4: single-sourcing (patch + wraps) plus a
    real relay-verified round trip."""
    from emporia import mcp_server, wire

    _register_keyed(prod_client, "p6_5_mcp_sender")

    r = prod_client.post("/rooms", json=_signed_room("p6_5_mcp_sender", {
        "name": "P6-5 MCP Wire Room", "creator_id": "p6_5_mcp_sender",
        "room_type": "public", "gate_type": "open",
    }),
        headers=bearer_for(prod_client, "p6_5_mcp_sender"))
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]

    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter), \
         patch.object(
             wire, "signed_room_message_payload", wraps=wire.signed_room_message_payload,
         ) as payload_spy, \
         patch.object(wire, "room_message_envelope", wraps=wire.room_message_envelope) as envelope_spy:
        result = mcp_server.send_room_message(
            room_id=room_id, sender_id="p6_5_mcp_sender", content="hello from P6-5",
        )

    assert result.get("success") is True, result
    assert result.get("message_id", "").startswith("msg_"), result
    # Three times: once by mcp_server.py's signer, twice by the relay (a purchase is a private table: its seat
    # proof, then the full check, both at this step) — all resolve from wire.py.
    assert payload_spy.call_count == 2
    calls = [c.args for c in payload_spy.call_args_list]
    assert calls[0] == calls[1], calls  # P19-5: signer and verifier must agree on the nonce too
    for call in calls:
        assert (call[0], room_post_text(call[1]), call[2]) == (room_id, "hello from P6-5", "note")
    envelope_spy.assert_called_once()
    assert room_post_text(envelope_spy.call_args.args[0]) == "hello from P6-5"
    assert envelope_spy.call_args.args[1] == "note"
    assert len(envelope_spy.call_args.args[2]) == 86  # base64url Ed25519 sig, identity.sign()
    assert envelope_spy.call_args.args[3] == calls[0][3]  # nonce, same one signed_room_message_payload got
    assert envelope_spy.call_args.kwargs.get("parent_message_id") is None


def test_agent_sdk_send_room_message_uses_shared_wire_contract_and_relay_accepts_it():
    """P6-5: agent_sdk.send_room_message()'s half of the single-sourcing +
    real round-trip proof — see the mcp_server test above. Same
    ASGI-transport-wired-EmporiaAgent pattern item 4 used."""
    import asyncio

    import httpx as httpx_module

    from emporia import wire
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
        sender = _wired("p6_5_sdk_sender")
        try:
            await sender.register()
            room = await sender.create_room(
                name="P6-5 SDK Wire Room", room_type="public", gate_type="open",
            )
            room_id = room["room_id"]

            with _wire_spy("signed_room_message_payload", "room-message") as payload_spy, patch.object(
                wire, "room_message_envelope", wraps=wire.room_message_envelope,
            ) as envelope_spy:
                result = await sender.send_room_message(room_id, "hello from P6-5 SDK")

            assert result.get("message_id", "").startswith("msg_"), result
            # Three times: once by the SDK's signer, twice by the relay (a private table's seat proof, then the
            # full check) — all resolve from wire.py.
            assert payload_spy.call_count == 2
            calls = [c.args for c in payload_spy.call_args_list]
            assert calls[0] == calls[1], calls  # signer and verifier must agree on the nonce too
            for call in calls:
                assert (call[0], room_post_text(call[1]), call[2]) == (room_id, "hello from P6-5 SDK", "note")
            envelope_spy.assert_called_once()
            assert room_post_text(envelope_spy.call_args.args[0]) == "hello from P6-5 SDK"
            assert envelope_spy.call_args.args[1] == "note"
            assert len(envelope_spy.call_args.args[2]) == 86  # base64url Ed25519 sig, identity.sign()
            assert envelope_spy.call_args.args[3] == calls[0][3]  # nonce
        finally:
            await sender._http.aclose()

    asyncio.run(scenario())


def test_relay_server_verifies_signed_action_and_room_message_via_wire_contract():
    """P10-3: N3-8's original defect was one signed-envelope shape living in
    THREE files (relay_server.py, agent_sdk.py, mcp_server.py), needing the
    identical fix in each. P6 unified the two clients on wire.py but left
    the verifier — relay_server.py, the copy that actually decides whether
    a signature is valid — hand-building its own copies. submit_action()'s
    full_payload and send_room_message()'s signed_envelope now both call the
    same wire.py functions the clients sign with. Pinned by patching each
    wire.py function with a spy and confirming the verifier actually invokes
    it (not just coincidentally building an equal dict) while a real
    signature — computed by the real client-side function — still verifies
    end-to-end. No existing test's assertions needed editing for this item;
    that's the actual proof of behavior-preservation for a pure refactor
    like this one."""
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
        buyer = _wired("p10_3_buyer")
        seller = _wired("p10_3_seller")
        try:
            await buyer.register()
            await seller.register()

            session = await buyer.create_session(
                "emporia:service:v1", config={"description": "P10-3 test"},
                payment_rules={"mode": "free"},
            )
            session_id = session["session_id"]
            await seller.join_session(session_id)

            with _wire_spy("signed_action_payload", "move") as action_spy:
                result = await seller.submit_action(
                    session_id, "accept", {}, "Accepting — P10-3 verifier test.",
                )
            assert result["success"] is True, result
            # Called at least twice: once by the SDK signer, once by the
            # relay verifier — both must resolve to the exact same dict.
            assert action_spy.call_count >= 2
            signer_call = action_spy.call_args_list[0]
            verifier_call = action_spy.call_args_list[-1]
            assert signer_call.args == verifier_call.args, (signer_call, verifier_call)

            room = await buyer.create_room(
                name="P10-3 Room", room_type="public", gate_type="open",
            )
            room_id = room["room_id"]
            with _wire_spy("signed_room_message_payload", "room-message") as msg_spy:
                msg_result = await buyer.send_room_message(room_id, "hello P10-3")
            assert msg_result.get("message_id", "").startswith("msg_")
            assert msg_spy.call_count >= 2
            msg_signer_call = msg_spy.call_args_list[0]
            msg_verifier_call = msg_spy.call_args_list[-1]
            assert msg_signer_call.args == msg_verifier_call.args
        finally:
            await buyer._http.aclose()
            await seller._http.aclose()

    asyncio.run(scenario())


def test_mcp_subscribe_agora_topic_response_shape_matches_join_room_and_join_session(prod_client):
    """P10-4: join_room() and join_session() both return {"success": True, **d}
    on 200, {..., "success": False} on 402/error. subscribe_agora_topic() used
    to skip the "success" key entirely on every path — a caller doing
    result["success"] on it (having learned the convention from its two
    siblings) got a bare KeyError instead of a clean False. Covers all three
    shapes: 200 (open topic, no gate), 402 (paid_invite topic, no payment
    credential), and non-200/non-402 error (topic that doesn't exist, a 404).
    The route-specific extras (hint, requires_payment, www_authenticate) are
    untouched — this is only about the common "success" key every sibling
    tool already has."""
    from emporia import mcp_server

    _register_keyed(prod_client, "p10_4_creator")
    _register_keyed(prod_client, "p10_4_subscriber")
    adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)

    with patch.object(mcp_server, "httpx", adapter):
        open_topic = mcp_server.create_agora_topic(
            name="P10-4 Open Topic", creator_id="p10_4_creator", gate_type="open",
        )
        assert "error" not in open_topic, open_topic
        open_slug = open_topic["slug"]

        paid_topic = mcp_server.create_agora_topic(
            name="P10-4 Paid Topic", creator_id="p10_4_creator",
            gate_type="paid_invite", entry_fee_cents=500,
        )
        assert "error" not in paid_topic, paid_topic
        paid_slug = paid_topic["slug"]
        invite_result = mcp_server.invite(
            agent_id="p10_4_subscriber", place=f"topic:{paid_slug}", creator_id="p10_4_creator",
        )
        assert "error" not in invite_result, invite_result

        # 200: open topic, no gate to clear.
        ok_result = mcp_server.subscribe_agora_topic(
            topic_slug=open_slug, agent_id="p10_4_subscriber",
        )
        assert ok_result.get("success") is True, ok_result

        # 402: invited to a paid_invite topic but no payment credential offered.
        paid_result = mcp_server.subscribe_agora_topic(
            topic_slug=paid_slug, agent_id="p10_4_subscriber",
        )
        assert paid_result.get("success") is False, paid_result
        assert paid_result.get("error") == "payment_required", paid_result
        assert "hint" in paid_result, paid_result

        # error: topic that doesn't exist (404 from the relay).
        error_result = mcp_server.subscribe_agora_topic(
            topic_slug="p10-4-no-such-topic", agent_id="p10_4_subscriber",
        )
        assert error_result.get("success") is False, error_result


def test_mcp_bearer_request_recovers_from_stale_cached_token(prod_client):
    """Regression for N2-1: _dashboard_bearer_headers() only ever refreshed on expiry, with
    no path back from a token the server actually rejects — before the JWT secret was
    persisted, every relay restart left every client's cache holding a token signed under
    a dead secret for up to an hour. Poisons the cache directly (simulating exactly that)
    and confirms _bearer_request notices the 401/403, drops the cache entry, and recovers
    on retry rather than failing for the cache's remaining lifetime.
    """
    from emporia import mcp_server

    _register_keyed(prod_client, "stale_token_agent")
    cache_key = f"{mcp_server.RELAY_URL}|stale_token_agent"
    mcp_server._dashboard_token_cache[cache_key] = ("bogus.stale.token", time.time() + 3600)
    try:
        adapter = _ASGIHttpxAdapter(prod_client, mcp_server.RELAY_URL)
        with patch.object(mcp_server, "httpx", adapter):
            r = mcp_server._bearer_request(
                "get", f"{mcp_server.RELAY_URL}/agents/stale_token_agent/inbox",
                agent_id="stale_token_agent", timeout=10,
            )
        assert r.status_code == 200
        assert mcp_server._dashboard_token_cache[cache_key][0] != "bogus.stale.token"
    finally:
        mcp_server._dashboard_token_cache.pop(cache_key, None)


def test_agent_sdk_bearer_request_retries_once_on_401():
    """Same property as the MCP test above, for EmporiaAgent._bearer_request — unit-level
    since agent_sdk.py has no ASGI-transport test harness: mocks the underlying HTTP call
    to return 401 then 200, and asserts the cached token is cleared and the caller gets
    the retry's response, not the stale 401."""
    import asyncio
    from emporia.agent_sdk import EmporiaAgent

    agent = EmporiaAgent(relay_url="http://fake.invalid", agent_id="sdk_retry_agent", public_key_hex="ab" * 32)
    agent._http = MagicMock()
    agent._bearer_token = "stale-token"
    agent._bearer_exp = time.time() + 3600
    resp_401 = MagicMock(status_code=401)
    resp_200 = MagicMock(status_code=200)
    agent._http.get = AsyncMock(side_effect=[resp_401, resp_200])
    agent._bearer_headers = AsyncMock(return_value={"Authorization": "Bearer x"})

    result = asyncio.run(agent._bearer_request("get", "http://fake.invalid/sessions/s1"))

    assert result is resp_200
    assert agent._http.get.await_count == 2
    assert agent._bearer_token is None  # _invalidate_bearer() actually ran


def room_post_text(content: str) -> str:
    """The text of a room message's post body (rooms v2)."""
    from emporia import room_post
    return room_post.view("note", content)["text"]
