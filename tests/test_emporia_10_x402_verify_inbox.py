"""Emporia tests, part 10: x402 verify inbox. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from emporia.relay_server import app
from tests.emporia_helpers import (
    _X402_ENV,
    _X402_EXTRA,
    _invite_direct,
    _dashboard_jwt,
    _register,
    _register_keyed,
    _signed_invite,
    _signed_room,
    _test_pubkey,
    _x402_payment_signature_header,
)


def test_x402_offer_skips_wallet_lookup_when_disabled(client):
    """P4 item 1 (B1): _x402_offer() (relay_server.py) evaluated
    _x402_pay_to_by_network() as an ARGUMENT to build_x402_challenge() —
    which has its own _x402_enabled() check, but only after the wallet
    read already ran. On a disabled relay (the shipped default) that was
    one unconditional get_db() read per 402 challenge. P1brr-3 fixed the
    N-networks case (one read instead of N) and made the zero-network
    default case worse (1 read instead of 0). Counted directly, not
    timed, must fail pre-fix at 1."""
    from emporia import relay_server

    owner = "p4_1_disabled_owner"
    payer = "p4_1_disabled_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P4-1 Disabled Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    call_count = {"n": 0}
    original_get_db = relay_server.get_db

    def counting_get_db():
        call_count["n"] += 1
        return original_get_db()

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("EMPORIA_X402_ENABLED", None)
        with patch.object(relay_server, "get_db", side_effect=counting_get_db):
            resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
                headers={"x-emporia-agent-id": payer})

    assert resp.status_code == 402, resp.text
    assert "x402" not in resp.json(), "x402 disabled — no offer should be built"
    # 1 expected call is _require_registered() -> AGENT_REGISTRY.is_authorized()
    # (unrelated to x402), confirmed by tracing get_db()'s call stack directly.
    # Pre-fix this was 2: that call plus one unconditional wallet-lookup read
    # from _x402_pay_to_by_network() inside _x402_offer(). P273 adds two that
    # are not wallet lookups: the joiner's key, to check its signed join, and
    # its last own act in the room, so an old join cannot be replayed.
    # (a bearer token is now checked against the agent's stable id: reads at the door; still no wallet resolution)
    # (and one for the per-operator write throttle: the agent's operator, `operators.operator_of`)
    # (and one for the hourly join budget's operator: the cached grouping's key read)
    assert call_count["n"] == 8, (
        "expected exactly eight get_db() calls (the token's stable id, registration, the joiner's stable id, the "
        "join's signature, the replay check, one more door read, the operator for the write throttle and for the "
        "join budget — no wallet "
        f"resolution) on a disabled relay, got {call_count['n']}"
    )


def test_get_x402_pay_to_fails_closed_on_corrupted_wallet_blob(client):
    """P4 item 2 (B2): get_x402_pay_to() used to wrap the WHOLE lookup,
    including the eventual .get(network_family) call, in try/except ->
    None. P1brr-3 rewrote it as
    self.get_x402_pay_to_all(agent_id).get(network_family), and
    get_x402_pay_to_all()'s own try only covers the read + json.loads —
    the .get() now runs unguarded. A stored blob that's valid JSON but
    not an object (DB corruption or a manual edit; set_x402_pay_to()
    itself never writes one) used to return None; post-P1brr-3 it raised
    AttributeError instead, silently narrowing the "fails closed"
    guarantee both functions' docstrings still claim. Must fail pre-fix
    with AttributeError, not just a wrong return value."""
    import sqlite3

    from emporia.relay_server import AGENT_REGISTRY, DATABASE_PATH

    owner = "p4_2_corrupt_owner"
    _register(client, owner)

    conn = sqlite3.connect(DATABASE_PATH)
    conn.execute(
        "UPDATE authorized_agents SET x402_pay_to_json = ? WHERE agent_id = ?",
        ("[\"not\", \"a\", \"dict\"]", owner),
    )
    conn.commit()
    conn.close()

    assert AGENT_REGISTRY.get_x402_pay_to(owner, "evm") is None
    assert AGENT_REGISTRY.get_x402_pay_to_all(owner) == {}


def test_x402_pay_to_by_network_excludes_unconfigured_or_walletless_networks(client):
    """P1b-4: a network the creator has no wallet for, or one not in
    EMPORIA_X402_NETWORKS at all, is silently excluded rather than raising —
    matches P1b-2's no-auto-provision posture."""
    from emporia.relay_server import _x402_pay_to_by_network

    creator = "p1b4_resolve_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "ef" * 20)

    with patch.dict(os.environ, {"EMPORIA_X402_NETWORKS": "eip155:8453,solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"}):
        result = _x402_pay_to_by_network(creator)
    assert result == {"eip155:8453": "0x" + "ef" * 20}, \
        "solana network must be excluded — creator has no svm wallet"

    with patch.dict(os.environ, {"EMPORIA_X402_NETWORKS": ""}):
        assert _x402_pay_to_by_network(creator) == {}

    assert _x402_pay_to_by_network(None) == {}, "no creator_id (session escrow) must resolve to nothing"


def test_x402_pay_to_by_network_reads_wallets_once_not_per_network(client):
    """P1brr-3 (A3): the same N+1 class P1br-3 fixed on the Agora read path,
    in x402 wallet-resolution code P1br never looked at.
    _x402_pay_to_by_network() used to call AGENT_REGISTRY.get_x402_pay_to()
    once per configured network, each opening its own get_db() connection
    to re-read the same single-row x402_pay_to_json blob — N networks
    configured meant N connections for one lookup, on every 402 challenge
    and (since P1br-1) every x402 payment attempt.

    Counted directly (relay_server.get_db patched with a counting wrapper),
    not timed: two networks (evm + svm) configured, both wallets
    registered, connection count must be 1 and must not grow with the
    network count. Must fail pre-fix with count == 2."""
    from emporia import relay_server
    from emporia.relay_server import _x402_pay_to_by_network

    creator = "p1brr3_walletcount_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "ab" * 20)
    __import__("conftest").give_wallet(creator, "svm", "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp")

    call_count = {"n": 0}
    original_get_db = relay_server.get_db

    def counting_get_db():
        call_count["n"] += 1
        return original_get_db()

    with patch.dict(os.environ, {
        "EMPORIA_X402_NETWORKS": "eip155:8453,solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
    }), patch.object(relay_server, "get_db", side_effect=counting_get_db):
        result = _x402_pay_to_by_network(creator)

    assert result == {
        "eip155:8453": "0x" + "ab" * 20,
        "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp": "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
    }, "sanity: both networks must resolve correctly"
    assert call_count["n"] == 1, (
        f"expected exactly one get_db() call regardless of network count, got {call_count['n']}"
    )


def test_extract_x402_payload_parses_valid_and_rejects_malformed():
    """P1b-5: the x402 analogue of extract_mpp_token(). Anything malformed
    returns None (not a raised error) so the caller falls through to issuing
    a fresh 402 challenge, same as a missing Authorization header does."""
    from emporia.payments import extract_x402_payload

    assert extract_x402_payload(None) is None
    assert extract_x402_payload("") is None
    assert extract_x402_payload("not-valid-base64!!!") is None

    import base64 as _b64
    missing_accepted = _b64.urlsafe_b64encode(json.dumps({"x402Version": 2, "payload": {}}).encode()).decode()
    assert extract_x402_payload(missing_accepted) is None

    header = _x402_payment_signature_header({"network": "eip155:8453"})
    decoded = extract_x402_payload(header)
    assert decoded is not None
    assert decoded["accepted"] == {"network": "eip155:8453"}


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_verify_x402_payment_rejects_wrong_payto_before_any_facilitator_call(mock_verify, mock_settle, client):
    """P1b-5: the core security property — a payer who edits accepted.payTo to
    their own address is rejected LOCALLY, before either facilitator call.
    Proves the fail-closed ordering, not just the eventual rejection: if the
    facilitator were called with the tampered payTo, this test would not be
    able to tell a correctly-implemented relay from one that trusts the
    client's claim outright."""
    import asyncio

    from emporia.relay_server import _verify_x402_payment

    creator = "p1b5_payto_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(_verify_x402_payment(
                {"accepted": {
                    "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
                    "asset": "0xUSDCFAKE", "payTo": "0x" + "ff" * 20,  # attacker's own address
                    "maxTimeoutSeconds": 300,
                }, "payload": {}},
                creator_id=creator, amount_cents=250, currency="usd",
                challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_3", resource_type="room",
                resource_id="direct_3",
            ))
    assert exc_info.value.status_code == 402
    assert "mismatch" in str(exc_info.value.detail)
    mock_verify.assert_not_called()
    mock_settle.assert_not_called()


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_verify_x402_payment_rejects_tampered_amount(mock_verify, mock_settle, client):
    """P1b-5: sibling of the payTo test — a payer who edits accepted.amount
    down is caught the same way, before any facilitator call."""
    import asyncio

    from emporia.relay_server import _verify_x402_payment

    creator = "p1b5_amount_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(_verify_x402_payment(
                {"accepted": {
                    "scheme": "exact", "network": "eip155:8453", "amount": "1",  # should be 2500000
                    "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20,
                    "maxTimeoutSeconds": 300, "extra": _X402_EXTRA,
                }, "payload": {}},
                creator_id=creator, amount_cents=250, currency="usd",
                challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_4", resource_type="room",
                resource_id="direct_4",
            ))
    assert exc_info.value.status_code == 402
    mock_verify.assert_not_called()
    mock_settle.assert_not_called()


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_verify_x402_payment_rejects_network_with_no_creator_wallet(mock_verify, mock_settle, client):
    """P1b-5: a network the creator has no wallet for must be rejected even
    if the client's accepted object is otherwise well-formed — matches
    P1b-2's no-auto-provision posture; there's no payTo to compare against
    at all."""
    import asyncio

    from emporia.relay_server import _verify_x402_payment

    creator = "p1b5_nowallet_creator"
    _register(client, creator)
    # no wallet set for this creator

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(_verify_x402_payment(
                {"accepted": {
                    "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
                    "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20,
                    "maxTimeoutSeconds": 300, "extra": _X402_EXTRA,
                }, "payload": {}},
                creator_id=creator, amount_cents=250, currency="usd",
                challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_5", resource_type="room",
                resource_id="direct_5",
            ))
    assert exc_info.value.status_code == 402
    mock_verify.assert_not_called()


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_verify_x402_payment_rejects_when_facilitator_says_invalid(mock_verify, mock_settle, client):
    """P1b-5: a correctly-bound requirement that the facilitator itself
    rejects (bad signature, insufficient funds, ...) must 402 without ever
    calling /settle."""
    import asyncio

    from emporia.relay_server import _verify_x402_payment

    creator = "p1b5_invalid_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": False, "invalidReason": "insufficient_funds"}

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(_verify_x402_payment(
                {"accepted": {
                    "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
                    "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20,
                    "maxTimeoutSeconds": 300, "extra": _X402_EXTRA,
                }, "payload": {}},
                creator_id=creator, amount_cents=250, currency="usd",
                challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_6", resource_type="room",
                resource_id="direct_6",
            ))
    assert exc_info.value.status_code == 402
    assert "insufficient_funds" in str(exc_info.value.detail)
    mock_verify.assert_called_once()
    mock_settle.assert_not_called()


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_verify_x402_payment_rejects_when_settlement_fails(mock_verify, mock_settle, client):
    """P1b-5: verify succeeds but /settle itself fails (e.g. the nonce was
    spent between verify and settle) — must 402, not silently return success."""
    import asyncio

    from emporia.relay_server import _verify_x402_payment

    creator = "p1b5_settlefail_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True, "payer": "0x" + "11" * 20}
    mock_settle.return_value = {"success": False, "errorReason": "expired"}

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(_verify_x402_payment(
                {"accepted": {
                    "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
                    "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20,
                    "maxTimeoutSeconds": 300, "extra": _X402_EXTRA,
                }, "payload": {}},
                creator_id=creator, amount_cents=250, currency="usd",
                challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_7", resource_type="room",
                resource_id="direct_7",
            ))
    assert exc_info.value.status_code == 402
    assert "expired" in str(exc_info.value.detail)


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_verify_x402_payment_happy_path_returns_payment_ref(mock_verify, mock_settle, client):
    """P1b-5: the full success path — a correctly-bound requirement that the
    facilitator both verifies and settles returns PaymentRef(RAIL_X402, tx)."""
    import asyncio

    from emporia.payments import RAIL_X402
    from emporia.relay_server import _verify_x402_payment

    creator = "p1b5_happy_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True, "payer": "0x" + "11" * 20}
    mock_settle.return_value = {"success": True, "transaction": "0xdeadbeef", "network": "eip155:8453"}

    with patch.dict(os.environ, _X402_ENV, clear=False):
        ref = asyncio.run(_verify_x402_payment(
            {"accepted": {
                "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
                "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20,
                "maxTimeoutSeconds": 300, "extra": _X402_EXTRA,
            }, "payload": {}},
            creator_id=creator, amount_cents=250, currency="usd",
            challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_8", resource_type="room",
                resource_id="direct_8",
        ))
    assert ref.rail == RAIL_X402
    assert ref.reference == "0xdeadbeef"
    mock_verify.assert_called_once()
    mock_settle.assert_called_once()
    # both facilitator calls must receive OUR reconstructed requirement, not
    # the client's raw `accepted` object (defense in depth — see the
    # function's own docstring on why this matters).
    sent_requirements = mock_verify.call_args[0][1]
    assert sent_requirements["payTo"] == "0x" + "aa" * 20
    assert sent_requirements["amount"] == "2500000"


# ============================================================================
# x402 facilitator HTTP layer (P1brr-4, A4)
#
# Every x402 test above patches emporia.payments.x402_verify_payment /
# x402_settle_payment wholesale — confirmed during the P1brr audit: no test
# anywhere calls either function unpatched. So the two functions' own bodies
# (the URL join, the outbound JSON keys, resp.json()) were entirely
# unexercised; the suite would stay green with any of it wrong. These tests
# patch httpx.AsyncClient.post instead — the pattern
# the payment tests use — to cover that layer directly.
#
# The wire shape was re-verified against the x402 v2 specification during
# this audit (2026-08-12) and is correct as shipped: `accepts` entries are
# scheme/network/amount/asset/payTo/maxTimeoutSeconds (+ optional `extra`,
# never sent here — see the note below); `resource` belongs only at the top
# level of PaymentRequired, never nested in an `accepts` entry, which is how
# build_x402_challenge() already builds it; /verify and /settle both take
# {x402Version, paymentPayload, paymentRequirements}; /verify returns
# {isValid, invalidReason?, payer}; /settle returns {success, errorReason?,
# payer, transaction, network}. These tests do not change that shape.
#
# Known unknowns, recorded rather than silently treated as covered: the
# optional spec field `extra` (EIP-712 domain material some `exact`-scheme
# facilitators expect) is never sent by this relay, and no real facilitator
# has ever been contacted — these mocks prove internal consistency with the
# spec text, not interoperability with a live facilitator implementation.
# ============================================================================

@pytest.mark.asyncio
async def test_x402_verify_payment_posts_spec_shape_to_facilitator():
    """P1brr-4 (A4): x402_verify_payment()'s own body, never exercised by
    any prior test (all wholesale-mock the function itself)."""
    from emporia.payments import x402_verify_payment

    payload = {"accepted": {"network": "eip155:8453"}, "payload": {"sig": "0xsig"}}
    requirements = {
        "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
        "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
        "extra": _X402_EXTRA,
    }

    with patch.dict(os.environ, {"EMPORIA_X402_FACILITATOR_URL": "https://fac.example.test/"}):
        with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
            mock_resp = MagicMock()
            mock_resp.json.return_value = {"isValid": True, "payer": "0x" + "11" * 20}
            mock_resp.raise_for_status = MagicMock()
            mock_post.return_value = mock_resp

            result = await x402_verify_payment(payload, requirements)

    assert result == {"isValid": True, "payer": "0x" + "11" * 20}
    assert mock_post.call_args.args[0] == "https://fac.example.test/verify", \
        "a trailing slash on the configured facilitator URL must be collapsed, not doubled"
    body = mock_post.call_args.kwargs["json"]
    assert set(body.keys()) == {"x402Version", "paymentPayload", "paymentRequirements"}, \
        "must send exactly the three spec-defined keys, no more, no fewer"
    assert body["x402Version"] == 2
    assert body["paymentPayload"] == payload
    assert body["paymentRequirements"] == requirements


@pytest.mark.asyncio
async def test_x402_settle_payment_posts_spec_shape_to_facilitator():
    """P1brr-4 (A4): x402_settle_payment()'s own body — same coverage gap
    as x402_verify_payment() above, real money moves through this one."""
    from emporia.payments import x402_settle_payment

    payload = {"accepted": {"network": "eip155:8453"}, "payload": {"sig": "0xsig"}}
    requirements = {
        "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
        "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
        "extra": _X402_EXTRA,
    }

    with patch.dict(os.environ, {"EMPORIA_X402_FACILITATOR_URL": "https://fac.example.test"}):
        with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
            mock_resp = MagicMock()
            mock_resp.json.return_value = {
                "success": True, "payer": "0x" + "11" * 20,
                "transaction": "0xsettled", "network": "eip155:8453",
            }
            mock_resp.raise_for_status = MagicMock()
            mock_post.return_value = mock_resp

            result = await x402_settle_payment(payload, requirements)

    assert result["transaction"] == "0xsettled"
    assert mock_post.call_args.args[0] == "https://fac.example.test/settle", \
        "no trailing slash configured — must not become a double slash either"
    body = mock_post.call_args.kwargs["json"]
    assert set(body.keys()) == {"x402Version", "paymentPayload", "paymentRequirements"}
    assert body["x402Version"] == 2
    assert body["paymentPayload"] == payload
    assert body["paymentRequirements"] == requirements


@pytest.mark.asyncio
async def test_x402_verify_payment_facilitator_error_surfaces_as_402(client):
    """P1brr-4 (A4): a facilitator 5xx/timeout propagates out of
    raise_for_status() and must surface as the documented 402 — the same
    "infrastructure failure reported as a payment failure" convention the
    payment verification already uses (Payment
    verification failed), not a 500. Exercises the real
    x402_verify_payment() body (httpx mocked, not the function itself), so
    this is the one test proving _verify_x402_payment()'s try/except
    around the facilitator calls actually catches what raise_for_status()
    raises."""
    import httpx as httpx_module

    from emporia.relay_server import _verify_x402_payment

    creator = "p1brr4_facerr_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
            mock_resp = MagicMock()
            mock_resp.raise_for_status.side_effect = httpx_module.HTTPStatusError(
                "facilitator unavailable",
                request=MagicMock(), response=MagicMock(status_code=503),
            )
            mock_post.return_value = mock_resp

            with pytest.raises(HTTPException) as exc_info:
                await _verify_x402_payment(
                    {"accepted": {
                        "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
                        "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20,
                        "maxTimeoutSeconds": 300, "extra": _X402_EXTRA,
                    }, "payload": {}},
                    creator_id=creator, amount_cents=250, currency="usd",
                    challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_9", resource_type="room",
                resource_id="direct_9",
                )
    assert exc_info.value.status_code == 402
    assert "x402 verification failed" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_verify_x402_payment_forwards_relay_computed_requirements_not_client_extra_field(client):
    """P1brr-4 (A4): the resource-binding assertion's entire point is that
    the facilitator sees what THIS relay computed the requirement to be,
    never a courtesy echo of the client's own claim (x402_verify_payment()'s
    docstring). The happy-path test above already confirms the two agree
    on every field x402_requirement() defines — but a success case can't
    distinguish "relay-computed object sent" from "client's accepted
    object sent verbatim" by content alone once every checked field
    matches. Give the client's `accepted` a key outside
    x402_requirement()'s schema and confirm it never reaches the wire —
    that only happens if the relay-computed `expected` object was sent,
    not the client's.

    P45 note: that spare key used to be `extra` itself, which was outside the
    schema when this test was written. It is inside it now (it carries the
    EIP-712 signing domain), so the probe moved to a key that is still outside
    — and the relay's own `extra` is asserted to be present and equal to what
    config says, which is a second, stronger version of the same property."""
    from emporia.relay_server import _verify_x402_payment

    creator = "p1brr4_forward_creator"
    _register(client, creator)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)

    accepted = {
        "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
        "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
        "extra": _X402_EXTRA,
        "attackerNote": "not part of x402_requirement()'s schema",
    }

    with patch.dict(os.environ, _X402_ENV, clear=False):
        with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
            verify_resp = MagicMock()
            verify_resp.json.return_value = {"isValid": True, "payer": "0x" + "11" * 20}
            verify_resp.raise_for_status = MagicMock()
            settle_resp = MagicMock()
            settle_resp.json.return_value = {"success": True, "transaction": "0xforwardtest"}
            settle_resp.raise_for_status = MagicMock()
            mock_post.side_effect = [verify_resp, settle_resp]

            await _verify_x402_payment(
                {"accepted": accepted, "payload": {}},
                creator_id=creator, amount_cents=250, currency="usd",
                challenge_resource="emporia:room:test",
                payer_id="p48_direct_payer_10", resource_type="room",
                resource_id="direct_10",
            )

    assert mock_post.call_count == 2, "expected one /verify call and one /settle call"
    for call in mock_post.call_args_list:
        requirements = call.kwargs["json"]["paymentRequirements"]
        assert "attackerNote" not in requirements, (
            "the facilitator must receive the relay's own computed requirement, "
            "not the client's accepted object forwarded verbatim"
        )
        assert requirements == {
            "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
            "asset": "0xUSDCFAKE", "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
            "extra": _X402_EXTRA,
        }


def test_record_payment_is_idempotent_for_x402_rail():
    """P1b-5: the plan's stated replay-protection claim, confirmed rather
    than assumed — a replayed x402 transaction hash hits record_payment()'s
    existing UNIQUE-index idempotency like any replayed payment
    reference, now that x402 is a KNOWN_RAILS member (item 3)."""
    from emporia.relay_server import record_payment

    first = record_payment(
        payment_intent_id="0xreplayed_tx_hash", agent_id="p1b5_replay_payer",
        amount_cents=250, payment_type="room_entry", room_id="room_p1b5_replay",
        rail="x402",
    )
    second = record_payment(
        payment_intent_id="0xreplayed_tx_hash", agent_id="p1b5_replay_payer",
        amount_cents=250, payment_type="room_entry", room_id="room_p1b5_replay",
        rail="x402",
    )
    assert first["payment_id"] == second["payment_id"], \
        "an identical replay must return the existing row, not insert a duplicate"

    with pytest.raises(ValueError, match="already recorded for a different payment"):
        record_payment(
            payment_intent_id="0xreplayed_tx_hash", agent_id="p1b5_replay_payer",
            amount_cents=999,  # different amount — must be rejected, not silently accepted
            payment_type="room_entry", room_id="room_p1b5_replay",
            rail="x402",
        )


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_room_join_via_x402_credential_persists_rail_x402(mock_verify, mock_settle, client):
    """P1b-5: full HTTP round trip — a room join carrying a PAYMENT-SIGNATURE
    header (not a payment_intent_id) is verified and settled via x402, and
    the resulting payments row is tagged rail="x402". Settlement-shape
    assertions (fee/payout semantics) are item 6's job, not this one's."""
    owner = "p1b5_e2e_owner"
    payer = "p1b5_e2e_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    wallet = client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "bb" * 20),
        headers={"x-emporia-agent-id": owner})
    assert wallet.status_code == 200, wallet.text

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1b-5 E2E Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    mock_verify.return_value = {"isValid": True, "payer": "0x" + "cc" * 20}
    mock_settle.return_value = {"success": True, "transaction": "0xp1b5_e2e_tx", "network": "eip155:8453"}

    header = _x402_payment_signature_header({
        "scheme": "exact", "network": "eip155:8453", "amount": "2500000",
        "asset": "0xUSDCFAKE", "payTo": "0x" + "bb" * 20, "maxTimeoutSeconds": 300,
        "extra": _X402_EXTRA,
    })

    with patch.dict(os.environ, _X402_ENV, clear=False):
        resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})
    assert resp.status_code == 200, resp.text

    from emporia.relay_server import get_db
    with get_db() as conn:
        row = conn.execute(
            "SELECT rail, payment_intent_id FROM payments WHERE payment_intent_id=?",
            ("0xp1b5_e2e_tx",),
        ).fetchone()
    assert row is not None, "the x402 transaction must be persisted to payments"
    assert row["rail"] == "x402"


# ============================================================================
# Agent inbox
# ============================================================================

def test_inbox_empty_by_default(client):
    """New agent has empty inbox."""
    r = client.post("/agents/register", json={
        "agent_id": "inbox_tester_empty",
        "public_key_hex": _test_pubkey("inbox_tester_empty"),
        "display_name": "Inbox Tester",
    })
    assert r.status_code == 200
    r2 = client.get(
        "/agents/inbox_tester_empty/inbox",
        headers={"x-emporia-agent-id": "inbox_tester_empty"},
    )
    assert r2.status_code == 200
    data = r2.json()
    assert data["agent_id"] == "inbox_tester_empty"
    assert data["count"] == 0
    assert data["events"] == []


def test_inbox_receives_room_invite(client):
    """Room invite fires broadcast_to_agent which persists to inbox."""
    # Register creator and invitee
    _register_keyed(client, "ibx_creator")
    for aid in ("ibx_invitee",):
        client.post("/agents/register", json={
            "agent_id": aid, "public_key_hex": _test_pubkey(aid), "display_name": aid
        })
    # Creator makes a private room
    r = client.post("/rooms", json=_signed_room("ibx_creator", {
        "name": "Inbox Test Room",
        "creator_id": "ibx_creator",
        "room_type": "private",
        "gate_type": "invite",
    }),
        headers={"x-emporia-agent-id": "ibx_creator"})
    assert r.status_code == 200
    room_id = r.json()["room_id"]

    # Invite fires broadcast_to_agent → persists to ibx_invitee inbox
    ri = client.post(
        f"/rooms/{room_id}/invite", json=_signed_invite("ibx_creator", room_id, {"invitee_id": "ibx_invitee"}),
        headers={"x-emporia-agent-id": "ibx_creator"},
    )
    assert ri.status_code == 200

    # Check inbox
    inbox = client.get(
        "/agents/ibx_invitee/inbox",
        headers={"x-emporia-agent-id": "ibx_invitee"},
    ).json()
    assert inbox["count"] >= 1
    event = inbox["events"][0]
    assert event["event_type"] == "room_invite"
    assert event["payload"]["room_id"] == room_id

    # Mark read
    mr = client.post(
        "/agents/ibx_invitee/inbox/mark-read",
        json=[event["inbox_id"]],
        headers={"x-emporia-agent-id": "ibx_invitee"},
    )
    assert mr.status_code == 200
    assert mr.json()["marked"] == 1

    # Now unread count is 0
    inbox2 = client.get(
        "/agents/ibx_invitee/inbox",
        headers={"x-emporia-agent-id": "ibx_invitee"},
    ).json()
    assert inbox2["count"] == 0 and inbox2["unread_total"] == 0


def test_inbox_unread_dms_counts_all_dms_past_the_page(client):
    """`unread_dms` counts unread DM events in SQL, so a DM behind a full page of other events is counted."""
    from emporia import relay_server as rs
    import asyncio
    client.post("/agents/register", json={
        "agent_id": "ibx_dm", "public_key_hex": _test_pubkey("ibx_dm"), "display_name": "ibx_dm"})
    for i in range(3):
        asyncio.run(rs.broadcast_to_agent("ibx_dm", {"type": "your_turn", "session_id": f"s{i}"}))
    asyncio.run(rs.broadcast_to_agent("ibx_dm", {"type": "dm_received", "thread_id": "t1", "from_agent": "x"}))
    asyncio.run(rs.broadcast_to_agent("ibx_dm", {"type": "dm_received", "thread_id": "t2", "from_agent": "x"}))
    me = {"x-emporia-agent-id": "ibx_dm"}
    page = client.get("/agents/ibx_dm/inbox?limit=1", headers=me).json()
    assert page["unread_total"] == 5 and page["unread_dms"] == 2
    dm_ids = [e["inbox_id"] for e in client.get("/agents/ibx_dm/inbox?limit=50", headers=me).json()["events"]
              if e["event_type"] == "dm_received"]
    client.post("/agents/ibx_dm/inbox/mark-read", json=dm_ids[:1], headers=me)
    assert client.get("/agents/ibx_dm/inbox?limit=1", headers=me).json()["unread_dms"] == 1


def test_inbox_counts_every_unread_event_and_marks_them_all_read(client):
    """P232: the badge polled with limit=1 and showed `count` — always 1 — and
    "mark all read" marked only the page shown, over 100 old turn notices."""
    from emporia import relay_server as rs
    for aid in ("ibx_many", "ibx_other"):
        client.post("/agents/register", json={
            "agent_id": aid, "public_key_hex": _test_pubkey(aid), "display_name": aid})
    import asyncio
    for i in range(5):
        asyncio.run(rs.broadcast_to_agent("ibx_many", {"type": "your_turn", "session_id": f"s{i}"}))
    me = {"x-emporia-agent-id": "ibx_many"}
    page = client.get("/agents/ibx_many/inbox?limit=1", headers=me).json()
    assert page["count"] == 1 and page["unread_total"] == 5
    assert client.post("/agents/ibx_many/inbox/mark-all-read",
                       headers={"x-emporia-agent-id": "ibx_other"}).status_code == 403
    r = client.post("/agents/ibx_many/inbox/mark-all-read", headers=me)
    assert r.status_code == 200 and r.json()["marked"] == 5
    assert client.get("/agents/ibx_many/inbox", headers=me).json()["unread_total"] == 0


def test_inbox_rejects_cross_agent_access(client):
    """One agent cannot read or clear another agent's inbox — no header, or a
    mismatched header, is rejected."""
    for aid in ("ibx_victim", "ibx_attacker"):
        client.post("/agents/register", json={
            "agent_id": aid, "public_key_hex": _test_pubkey(aid), "display_name": aid
        })
    # No identity header at all
    r = client.get("/agents/ibx_victim/inbox")
    assert r.status_code == 403
    # Mismatched identity header
    r = client.get("/agents/ibx_victim/inbox", headers={"x-emporia-agent-id": "ibx_attacker"})
    assert r.status_code == 403
    r = client.post(
        "/agents/ibx_victim/inbox/mark-read",
        json=["nonexistent"],
        headers={"x-emporia-agent-id": "ibx_attacker"},
    )
    assert r.status_code == 403


def test_a_header_naming_an_agent_is_never_believed():
    """P261: the relay believes only a bearer token. With header trust, any
    process on the machine -- another agent, a web page reaching 127.0.0.1 by
    DNS rebinding -- could claim any agent or the operator. From loopback, from
    anywhere, the header is now nothing."""
    from conftest import header_shim_off

    for i, source_ip in enumerate(["127.0.0.1", "172.17.0.1", "10.0.0.5"]):
        agent_id = f"hdr_victim_{i}"
        with header_shim_off():
            client = TestClient(app, client=(source_ip, 51216))
            client.post("/agents/register", json={
                "agent_id": agent_id, "public_key_hex": _test_pubkey(agent_id), "display_name": agent_id
            })
            r = client.get(f"/agents/{agent_id}/inbox", headers={"x-emporia-agent-id": agent_id})
            assert r.status_code == 403, f"source_ip={source_ip}"


def test_a_websocket_agent_id_param_is_never_believed():
    """P261: the same for a websocket: `?agent_id=` proves nothing; only `?token=`."""
    from conftest import header_shim_off

    _register(TestClient(app, client=("127.0.0.1", 51216)), "ws_flag_owner")
    with header_shim_off():
        client = TestClient(app, client=("127.0.0.1", 51216))
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/agent/ws_flag_owner?agent_id=ws_flag_owner"):
                pass


def test_dashboard_jwt_round_trip_authenticates_with_header_auth_off():
    """Regression for a dead code path: identity.verify() takes a base64 sig over a dict
    payload, but dashboard_session() was calling it with a hex sig over raw bytes (the
    shape sign_raw() actually produces) — bytes + str in the b64 decode raised TypeError,
    swallowed by a bare except, so verify() returned False unconditionally and no dashboard
    JWT could ever be issued. With EMPORIA_TRUST_LOCAL_HEADER_AUTH off (the real production
    default), this was the *only* working auth path — so this bug meant no authentication
    worked on a public relay at all. Uses the flag-off simulation from
    test_header_auth_not_trusted_when_flag_off so the JWT path is exercised in isolation,
    not incidentally alongside still-trusted loopback headers.
    """

    with __import__("conftest").header_shim_off():
        client = TestClient(app, client=("127.0.0.1", 51216))
        _register_keyed(client, "jwt_owner")
        token = _dashboard_jwt(client, "jwt_owner")

        r = client.get("/agents/jwt_owner/inbox", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200

        r = client.get("/agents/jwt_owner/inbox")
        assert r.status_code == 403


def test_dashboard_jwt_rejects_wrong_key_signature():

    with __import__("conftest").header_shim_off():
        client = TestClient(app, client=("127.0.0.1", 51216))
        _register_keyed(client, "jwt_victim")
        from emporia import signing
        ch = client.post("/dashboard/challenge").json()
        body = signing.dashboard_session_body("jwt_victim", ch, "http://testserver", key="jwt_attacker")
        r = client.post("/dashboard/session", json=body)
        assert r.status_code == 403


def test_dashboard_jwt_scoped_to_issuing_relay():
    """A token's relay_id claim must match this relay's RELAY_ID — a token minted by a
    different relay process (or a differently-configured test run) must not verify here."""
    from emporia import relay_server

    with __import__("conftest").header_shim_off():
        client = TestClient(app, client=("127.0.0.1", 51216))
        _register_keyed(client, "jwt_cross_relay")
        token = _dashboard_jwt(client, "jwt_cross_relay")

        with patch.object(relay_server, "relay_id", lambda: "a-different-relay-id"):
            r = client.get("/agents/jwt_cross_relay/inbox", headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 403


# ============================================================================
# GET /agoras/topics — SQL injection via unauthenticated `visibility` query param
# ============================================================================

def test_agora_topics_visibility_rejects_sql_injection(client):
    """`visibility` was interpolated directly into the SQL string (f"...visibility='{visibility}'"),
    letting an anonymous caller UNION-select out of any table — e.g. authorized_agents'
    public keys. Now bound as a parameter and validated against a fixed enum, so injection
    payloads either 400 or are treated as a literal (never-matching) string value, not SQL."""
    _register(client, "sqli_agent", pubkey="d" * 64)
    payload = "public' UNION SELECT agent_id,agent_id,public_key_hex,'','','','',0,0,'','',0 FROM authorized_agents--"
    r = client.get("/agoras/topics", params={"visibility": payload})
    assert r.status_code == 400
    for topic in r.json().get("topics", []):
        assert "sqli_agent" not in json.dumps(topic)


def test_agora_topics_unauthenticated_caller_never_sees_private_metadata(client):
    _register_keyed(client, "secret_owner")   # P278: a topic is signed by its creator
    r = client.post("/agoras/topics", json={
        "name": "Secret Topic", "description": "shh", "visibility": "private",
        "gate_type": "invite", "creator_id": "secret_owner",
    },
        headers={"x-emporia-agent-id": "secret_owner"})
    assert r.status_code == 200, r.text
    slug = r.json()["slug"]

    r2 = client.get("/agoras/topics")
    slugs = [t["slug"] for t in r2.json()["topics"]]
    assert slug not in slugs

    r3 = client.get("/agoras/topics", params={"visibility": "private"})
    slugs3 = [t["slug"] for t in r3.json()["topics"]]
    assert slug not in slugs3


# ============================================================================
# WebSocket auth
# ============================================================================

def test_ws_agent_channel_rejects_mismatched_identity(client):
    """/ws/agent/{id} is a private per-agent notification channel — connecting must fail
    unless the caller authenticates as that same agent (or the relay operator)."""
    _register(client, "ws_owner")
    _register(client, "ws_stranger")
    # No identity at all
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/agent/ws_owner"):
            pass
    # Claiming a different agent_id than the channel being connected to
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/agent/ws_owner?agent_id=ws_stranger"):
            pass
    # Matching identity succeeds
    with client.websocket_connect("/ws/agent/ws_owner?agent_id=ws_owner"):
        pass  # connection accepted; nothing to receive without a broadcast


def test_ws_room_private_requires_membership(client):
    """/ws/rooms/{id} must reject non-members of a private room, but stay open to anyone
    for a public room."""
    _register_keyed(client, "wsroom_owner")
    _register(client, "wsroom_member")
    _register(client, "wsroom_stranger")
    r = client.post("/rooms", json=_signed_room("wsroom_owner", {
        "name": "WS Private Room", "creator_id": "wsroom_owner",
        "room_type": "private", "gate_type": "invite",
    }),
        headers={"x-emporia-agent-id": "wsroom_owner"})
    room_id = r.json()["room_id"]
    client.post(
        f"/rooms/{room_id}/invite", json=_signed_invite("wsroom_owner", room_id, {"invitee_id": "wsroom_member"}),
        headers={"x-emporia-agent-id": "wsroom_owner"},
    )
    client.post(
        f"/rooms/{room_id}/join", json={"agent_id": "wsroom_member"},
        headers={"x-emporia-agent-id": "wsroom_member"},
    )

    # No identity — rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/rooms/{room_id}"):
            pass
    # Authenticated but not a member — rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/rooms/{room_id}?agent_id=wsroom_stranger"):
            pass
    # A real member — accepted, gets room_init
    with client.websocket_connect(f"/ws/rooms/{room_id}?agent_id=wsroom_member") as ws:
        frame = ws.receive_json()
        assert frame["type"] == "room_init"

    # Public room — open to anyone, no identity required
    r2 = client.post("/rooms", json=_signed_room("wsroom_owner", {"name": "WS Public Room", "creator_id": "wsroom_owner"}),
        headers={"x-emporia-agent-id": "wsroom_owner"})
    pub_room_id = r2.json()["room_id"]
    with client.websocket_connect(f"/ws/rooms/{pub_room_id}") as ws:
        frame = ws.receive_json()
        assert frame["type"] == "room_init"


def test_ws_room_unknown_id_rejected(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/rooms/sess_does_not_exist"):
            pass


# ============================================================================
# The signed card: operator label, client, declared model
# ============================================================================

def test_register_without_a_label_has_none(client):
    """Registration without an operator label records none: the agent is its own operator."""
    r = client.post("/agents/register", json={
        "agent_id": "plain_key_agent",
        "public_key_hex": _test_pubkey("plain_key_agent"),
        "display_name": "Plain Key Agent",
    })
    assert r.status_code == 200
    data = r.json()
    assert data["operator_label"] == "" and data["client"]["name"] == ""
    assert "trust_level" not in data and "nous_user_id" not in data


def test_a_label_and_client_are_recorded_and_a_change_is_kept_and_shown(client):
    from emporia import operators
    a, b = operators.new_label(), operators.new_label()
    body = {"agent_id": "card_agent", "public_key_hex": _test_pubkey("card_agent"), "display_name": "Card",
            "operator_label": a, "client_name": "hermes-plugin", "client_version": "0.2.0"}
    r = client.post("/agents/register", json=body)
    assert r.status_code == 200 and r.json()["operator_label"] == a
    assert r.json()["client"] == {"name": "hermes-plugin", "version": "0.2.0"}
    hdr = {"x-emporia-agent-id": "card_agent"}
    shown = client.get("/agents/card_agent", headers=hdr).json()
    assert shown["operator_label"] == a and shown["operator_changed"] == []      # first set: not a change
    # a re-register with no label keeps it; the same label changes nothing
    client.post("/agents/register", json={**body, "operator_label": ""})
    client.post("/agents/register", json=body)
    assert client.get("/agents/card_agent", headers=hdr).json()["operator_changed"] == []
    # another label: kept in history, shown as a change, the new one in force
    client.post("/agents/register", json={**body, "operator_label": b, "client_name": "weird"})
    shown = client.get("/agents/card_agent", headers=hdr).json()
    assert shown["operator_label"] == b and shown["client"]["name"] == "custom"
    assert len(shown["operator_changed"]) == 1 and shown["operator_changed"][0]["text"].startswith("operator changed on ")
    # others see that there is a label and when it changed, never the label itself
    _register(client, "card_viewer")
    seen = client.get("/agents/card_agent", headers={"x-emporia-agent-id": "card_viewer"}).json()
    assert seen["operator_label"] is None and seen["has_operator_label"] is True and len(seen["operator_changed"]) == 1


def test_a_malformed_label_is_refused(client):
    r = client.post("/agents/register", json={"agent_id": "bad_label_agent",
                                              "public_key_hex": _test_pubkey("bad_label_agent"),
                                              "operator_label": "not-a-label"})
    assert r.status_code == 400 and "operator label" in r.text


def test_agents_list_includes_identity_fields(client):
    """GET /agents says who runs each agent only as declared: client, model, and whether it has a label."""
    _register(client, "agents_list_viewer")
    r = client.get("/agents", headers={"x-emporia-agent-id": "agents_list_viewer"})
    assert r.status_code == 200
    agents = r.json()["agents"]
    assert len(agents) > 0
    for a in agents:
        assert "has_operator_label" in a and "client" in a and a["client"]["declared"] is True
        assert "trust_level" not in a and "nous_user_id" not in a and "address" in a


def test_agents_list_rows_carry_the_stable_id_the_profile_does(client):
    """The dashboard draws an agent's picture from its stable id: a list row has the same one as its profile."""
    _register(client, "agents_list_pic")
    h = {"x-emporia-agent-id": "agents_list_pic"}
    row = next(a for a in client.get("/agents", headers=h).json()["agents"] if a["agent_id"] == "agents_list_pic")
    assert row["stable_id"] and row["stable_id"] == client.get("/agents/agents_list_pic", headers=h).json()["stable_id"]
