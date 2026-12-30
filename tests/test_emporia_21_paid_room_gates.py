"""Emporia tests, part 21: paid room gates. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import json
import logging
import os
import time
from unittest.mock import AsyncMock, patch
import pytest
from fastapi.testclient import TestClient
from emporia.relay_server import app
from tests.emporia_helpers import (
    _P48_ENV,
    _X402_ENV,
    _X402_EXTRA,
    _invite_direct,
    _op_env,
    _p4_5_query_counts,
    _register,
    _register_keyed,
    _settlement_matrix_room,
    _signed_room,
    _x402_payment_signature_header,
    bearer_for,
)


# ============================================================================
# Restored after the card rail was removed: x402, entitlement and security checks that
# only failed because of a Stripe mock or an MPP header.
# ============================================================================


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_the_intent_retires_when_the_entitlement_it_bought_exists(
    mock_verify, mock_settle, client,
):
    """The intent guards an unfinished purchase, so it has to stop guarding a
    finished one. The entitlement is the retirement trigger because it is what
    the payment bought: while it is absent the purchase is incomplete and the
    intent must hold; once it exists the payment path isn't entered at all.

    Without retirement the bug is a slow one and points the other way — a
    re-purchase after the first entitlement expires would collide with the
    settled intent and be handed free access, months later.
    """
    from emporia.relay_server import DB_LOCK, get_db

    creator, payer = "p48_retire_creator", "p48_retire_payer"
    _register_keyed(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_settle.return_value = {"success": True, "transaction": "0xretire"}

    with patch.dict(os.environ, _P48_ENV, clear=False):
        r = client.post("/rooms", json=_signed_room(creator, {
            "name": "P48 Retire Room", "creator_id": creator,
            "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
        }), headers={"x-emporia-agent-id": creator})
        assert r.status_code == 200, r.text
        room_id = r.json()["room_id"]
        _invite_direct(room_id, payer)      # a private room: invite, then pay

        header = _x402_payment_signature_header(
            {"scheme": "exact", "network": "eip155:84532", "amount": "1000000",
             "asset": _P48_ENV["EMPORIA_X402_ASSET_EIP155_84532"],
             "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
             "extra": {"name": "USDC", "version": "2"}},
            {"signature": "0xsig", "authorization": {
                "from": "0x" + "19" * 20, "nonce": "0x" + "0a" * 32,
                "validBefore": str(int(time.time()) + 300)}},
        )
        join = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})
    assert join.status_code == 200, join.text

    with DB_LOCK, get_db() as conn:
        # D6 (no deletes): a finished intent is kept, retired, under a key no new purchase can collide with
        left = conn.execute(
            "SELECT COUNT(*) AS n FROM x402_settle_intents WHERE resource_id = ? AND retired_at IS NULL",
            (room_id,),
        ).fetchone()["n"]
        retired = conn.execute(
            "SELECT COUNT(*) AS n FROM x402_settle_intents WHERE resource_id = ? AND retired_at IS NOT NULL",
            (room_id,),
        ).fetchone()["n"]
    assert retired >= 1
    assert left == 0, (
        "a completed purchase must leave no intent behind — a stale settled "
        "intent hands the next legitimate re-purchase free access"
    )


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_the_crash_window_survives_a_real_join_request_not_just_a_direct_call(
    mock_verify, mock_settle, client,
):
    """The same guarantee, driven through POST /rooms/{id}/join instead of
    _verify_x402_payment() directly — because the direct call proves the
    function is correct and says nothing about whether the route reaches it
    with the arguments that make it correct. The intent is keyed on
    (payer, resource, amount), and all three are threaded down from the route;
    a wrong one there is invisible to every unit test above.

    The crash is real rather than simulated at the seam: record_payment()
    raises, which is precisely the window — settled at the facilitator,
    unrecorded here — and the payer then retries the join exactly as they
    would have to.
    """

    creator, payer = "p48_route_creator", "p48_route_payer"
    _register_keyed(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_settle.return_value = {"success": True, "transaction": "0xroutefirst"}

    def _credential(nonce: str) -> str:
        return _x402_payment_signature_header(
            {"scheme": "exact", "network": "eip155:84532", "amount": "1000000",
             "asset": _P48_ENV["EMPORIA_X402_ASSET_EIP155_84532"],
             "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
             "extra": {"name": "USDC", "version": "2"}},
            {"signature": "0xsig", "authorization": {
                "from": "0x" + "19" * 20, "nonce": nonce,
                "validBefore": str(int(time.time()) + 300)}},
        )

    with patch.dict(os.environ, _P48_ENV, clear=False):
        r = client.post("/rooms", json=_signed_room(creator, {
            "name": "P48 Route Room", "creator_id": creator,
            "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
        }), headers={"x-emporia-agent-id": creator})
        assert r.status_code == 200, r.text
        room_id = r.json()["room_id"]
        _invite_direct(room_id, payer)      # a private room: invite, then pay

        with patch("emporia.relay_server.record_payment",
                   side_effect=RuntimeError("process killed")):
            with pytest.raises(RuntimeError):
                client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
                    headers={"x-emporia-agent-id": payer,
                             "PAYMENT-SIGNATURE": _credential("0x" + "0b" * 32)})

        mock_settle.return_value = {"success": True, "transaction": "0xroutesecond"}
        retry = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer,
                     "PAYMENT-SIGNATURE": _credential("0x" + "0c" * 32)})

    assert retry.status_code == 200, retry.text
    assert mock_settle.call_count == 1, (
        "the retry after the crash must resume the settled purchase, not buy it "
        f"a second time — /settle was called {mock_settle.call_count} times"
    )

    from emporia.relay_server import DB_LOCK, get_db
    with DB_LOCK, get_db() as conn:
        paid = conn.execute(
            "SELECT payment_intent_id FROM payments WHERE agent_id = ? AND room_id = ?",
            (payer, room_id),
        ).fetchall()
    assert [r["payment_intent_id"] for r in paid] == ["0xroutefirst"], (
        "exactly one payment, recorded against the transaction that actually "
        f"moved the money; got {[dict(r) for r in paid]}"
    )


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_the_x402_intent_retires_when_the_retry_finishes_the_purchase(
    mock_verify, mock_settle, client,
):
    """The half of the window P48 named and could not close from its own side.

    P48 retires the intent when the entitlement exists, because the entitlement
    is what the payment bought. A crash at the grant therefore stranded the
    intent in `settled` forever: the entitlement never appeared, the retry
    short-circuited on membership, and nothing else retires intents. A stuck
    settled intent is not inert — it is what a *later* legitimate re-purchase
    of the same resource collides with, and being handed free access months
    later is the same defect inverted and slower.

    Driven through the route on the x402 rail so the intent is real, and the
    crash is at the grant rather than simulated at the seam.
    """
    from emporia import entitlements
    from emporia.relay_server import DATABASE_PATH, DB_LOCK, get_db

    creator, payer = "p50_x402_creator", "p50_x402_payer"
    _register_keyed(client, creator)
    _register(client, payer)
    __import__("conftest").give_wallet(creator, "evm", "0x" + "aa" * 20)
    mock_verify.return_value = {"isValid": True}
    mock_settle.return_value = {"success": True, "transaction": "0xp50first"}

    def _credential(nonce: str) -> str:
        return _x402_payment_signature_header(
            {"scheme": "exact", "network": "eip155:84532", "amount": "1000000",
             "asset": _P48_ENV["EMPORIA_X402_ASSET_EIP155_84532"],
             "payTo": "0x" + "aa" * 20, "maxTimeoutSeconds": 300,
             "extra": {"name": "USDC", "version": "2"}},
            {"signature": "0xsig", "authorization": {
                "from": "0x" + "19" * 20, "nonce": nonce,
                "validBefore": str(int(time.time()) + 300)}},
        )

    with patch.dict(os.environ, _P48_ENV, clear=False):
        r = client.post("/rooms", json=_signed_room(creator, {
            "name": "P50 x402 Room", "creator_id": creator,
            "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
            "access_duration_days": 30,
        }), headers={"x-emporia-agent-id": creator})
        assert r.status_code == 200, r.text
        room_id = r.json()["room_id"]
        _invite_direct(room_id, payer)      # a private room: invite, then pay

        with patch.object(entitlements, "grant", side_effect=RuntimeError("relay died mid-grant")):
            with pytest.raises(RuntimeError):
                client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
                    headers={"x-emporia-agent-id": payer,
                             "PAYMENT-SIGNATURE": _credential("0x" + "5a" * 32)})

        with DB_LOCK, get_db() as conn:
            stuck = conn.execute(
                "SELECT status FROM x402_settle_intents WHERE payer_id=? AND resource_id=?",
                (payer, room_id),
            ).fetchall()
        assert [i["status"] for i in stuck] == ["settled"], (
            f"precondition: the settled intent is stranded by the crash, got "
            f"{[dict(i) for i in stuck]}"
        )

        retry = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer,
                     "PAYMENT-SIGNATURE": _credential("0x" + "5b" * 32)})
        assert retry.status_code == 200, retry.text

    assert mock_settle.call_count == 1, (
        f"one purchase reaches /settle once; it was called {mock_settle.call_count}x"
    )
    assert entitlements.has_access("room", room_id, payer, db_path=DATABASE_PATH), (
        "the retry must leave the payer holding the 30-day entitlement they bought"
    )
    with DB_LOCK, get_db() as conn:
        left = conn.execute(
            "SELECT 1 FROM x402_settle_intents WHERE payer_id=? AND resource_id=? AND retired_at IS NULL",
            (payer, room_id),
        ).fetchall()
    assert left == [], (
        "the entitlement exists, so the intent guarding that purchase must be "
        "retired — a stuck settled intent hands the payer's next genuine "
        "re-purchase of this room free access"
    )


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_x402_room_join_settlement_is_non_custodial_direct_no_fee(mock_verify, mock_settle, client):
    """P1b-6: an x402-paid room join records a settlement with
    platform_fee_cents=0, winner_payout_cents == the full amount,
    platform_fee_bps=0, transfer_id=None, transfer_status="direct" — and
    the relay transfers nothing: the payer paid the payee directly."""
    owner = "p1b6_owner"
    payer = "p1b6_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    wallet = client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "dd" * 20),
        headers={"x-emporia-agent-id": owner})
    assert wallet.status_code == 200, wallet.text

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1b-6 Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 400,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    mock_verify.return_value = {"isValid": True, "payer": "0x" + "cc" * 20}
    mock_settle.return_value = {"success": True, "transaction": "0xp1b6_tx", "network": "eip155:8453"}

    header = _x402_payment_signature_header({
        "scheme": "exact", "network": "eip155:8453", "amount": "4000000",
        "asset": "0xUSDCFAKE", "payTo": "0x" + "dd" * 20, "maxTimeoutSeconds": 300,
        "extra": _X402_EXTRA,
    })

    with patch.dict(os.environ, _X402_ENV, clear=False):
        resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})
    assert resp.status_code == 200, resp.text

    from emporia.relay_server import get_db
    with get_db() as conn:
        row = conn.execute(
            "SELECT platform_fee_cents, winner_payout_cents, platform_fee_bps, "
            "transfer_id, transfer_status, rail FROM settlements WHERE session_id=?",
            (room_id,),
        ).fetchone()
    assert row is not None
    assert row["rail"] == "x402"
    assert row["platform_fee_cents"] == 0
    assert row["winner_payout_cents"] == 400
    assert row["platform_fee_bps"] == 0
    assert row["transfer_id"] is None
    assert row["transfer_status"] == "direct"


def test_room_join_402_is_plain_when_x402_unconfigured(client):
    """P1b-4: x402 disabled (the default — no env vars set) must produce the
    exact same 402 body/headers as before this pass: no "x402" body key, no
    PAYMENT-REQUIRED header, no WWW-Authenticate. This is the
    item's whole contract — a client that has never heard of x402 must see
    zero difference."""
    owner = "p1b4_off_owner"
    payer = "p1b4_off_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1b-4 Off Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    with patch.dict(os.environ, {}, clear=False):
        # explicitly ensure x402 reads as unconfigured regardless of the ambient environment
        os.environ.pop("EMPORIA_X402_ENABLED", None)
        resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer})

    assert resp.status_code == 402, resp.text
    body = resp.json()
    assert set(body.keys()) == {"error", "message", "amount_cents", "resource", "protocol"}
    assert body["resource"] == f"emporia:room:{room_id}"
    assert body["protocol"] == "emporia:v1"
    header_names = {k.lower() for k in resp.headers.keys()}
    assert "payment-required" not in header_names
    assert "www-authenticate" not in header_names


def test_room_join_402_offers_x402_when_configured(client):
    """P1b-4: with x402 enabled and the creator holding a wallet for a
    configured network, the 402 gains a nested "x402" body key and a
    PAYMENT-REQUIRED header carrying the same payload base64-encoded — every
    existing MPP field stays untouched alongside it (both rails, one 402).
    Also pins the atomic-unit conversion: entry_fee_cents=250 ($2.50) at
    USDC's 6 decimals is "2500000" atomic units, not "250" or "2.50"."""
    import base64 as _b64
    import json as _json

    owner = "p1b4_on_owner"
    payer = "p1b4_on_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    wallet = client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "cd" * 20),
        headers={"x-emporia-agent-id": owner})
    assert wallet.status_code == 200, wallet.text

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1b-4 On Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }),
        headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    with patch.dict(os.environ, {
        **_X402_ENV,
    }, clear=False):
        resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer})

    assert resp.status_code == 402, resp.text
    body = resp.json()
    # the plain 402 fields
    assert body["resource"] == f"emporia:room:{room_id}"
    assert body["protocol"] == "emporia:v1"
    assert body["amount_cents"] == 250

    x402_body = body["x402"]
    assert x402_body["x402Version"] == 2
    assert x402_body["resource"] == {"url": f"emporia:room:{room_id}"}
    assert x402_body["accepts"] == [{
        "scheme": "exact",
        "network": "eip155:8453",
        "amount": "2500000",
        "asset": "0xUSDCFAKE",
        "payTo": "0x" + "cd" * 20,
        "maxTimeoutSeconds": 300,
        # P45: without this the entry is well-formed and unsignable — an
        # `exact`-EVM payer has nowhere else to read the EIP-712 domain from.
        "extra": _X402_EXTRA,
    }]

    header_names = {k.lower(): k for k in resp.headers.keys()}
    assert "payment-required" in header_names, "PAYMENT-REQUIRED header must be present when x402 is offered"
    decoded = _json.loads(_b64.urlsafe_b64decode(
        resp.headers[header_names["payment-required"]] + "=="
    ))
    assert decoded == x402_body, "PAYMENT-REQUIRED header must carry the same payload as body['x402']"
    assert "www-authenticate" not in header_names


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_x402_credential_declined_explicitly_when_x402_disabled(mock_verify, mock_settle, client):
    """P1br-1: a real gap in P1b-5 — the x402 branch used to route on the
    header's mere presence with no _x402_enabled() check, so a disabled
    relay still tried to verify and 402'd three layers down on an unrelated
    mismatch. Now: a
    PAYMENT-SIGNATURE header submitted while x402 is disabled is declined
    explicitly (never routed into _verify_x402_payment at all — proven by
    mock.assert_not_called(), not just the eventual response), and the
    decline still carries the ordinary MPP headers so the agent can retry
    with a method this relay actually supports. Not "fall through to
    Stripe silently" — the payer explicitly chose x402; the relay doesn't
    get to override that choice."""
    owner = "p1br1_off_owner"
    payer = "p1br1_off_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1br-1 Off Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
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

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("EMPORIA_X402_ENABLED", None)
        resp = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})

    assert resp.status_code == 402, resp.text
    body = resp.json()
    assert "x402 payment declined" in body["message"]
    assert "not enabled" in body["message"]
    assert "x402" not in body, "nothing to offer — the x402 body key must be absent, not empty"
    assert body["declined"] == {"rail": "x402", "reason": "x402_disabled"}
    header_names = {k.lower() for k in resp.headers.keys()}
    assert "www-authenticate" not in header_names
    assert "payment-required" not in header_names
    mock_verify.assert_not_called()
    mock_settle.assert_not_called()


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_x402_credential_declined_explicitly_when_creator_has_no_wallet(mock_verify, mock_settle, client):
    """P1br-1: x402 enabled relay-wide, but this creator never registered a
    payout wallet. The credential must be declined explicitly (the same
    merged-402 shape, re-advertising the Stripe MPP fallback), not routed
    into _verify_x402_payment's generic requirement-mismatch path — that
    path produces a flat HTTPException detail body with no MPP headers,
    which would leave the agent with no visible way to retry."""
    owner = "p1br1_nowallet_owner"
    payer = "p1br1_nowallet_payer"
    _register_keyed(client, owner)
    _register(client, payer)
    # no wallet registered for owner

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P1br-1 No Wallet Room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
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
    assert "x402 payment declined" in body["message"]
    assert "x402" not in body
    assert body["declined"] == {"rail": "x402", "reason": "no_payout_wallet"}
    header_names = {k.lower() for k in resp.headers.keys()}
    assert "www-authenticate" not in header_names
    mock_verify.assert_not_called()
    mock_settle.assert_not_called()


def test_known_rails_widens_to_include_x402():
    """P1b-3: the second rail P3's seam was built for. KNOWN_RAILS must widen
    to exactly {x402, tempo} — no accidental third value (the card rail was removed)."""
    from emporia.payments import RAIL_TEMPO, RAIL_X402, KNOWN_RAILS

    assert RAIL_X402 == "x402"
    # P156 added the third deliberately: Tempo, paid straight to the payee.
    assert frozenset({RAIL_X402, RAIL_TEMPO}) == KNOWN_RAILS


def test_request_context_logs_unhandled_exception_preserving_500_shape(caplog):
    """A genuine unhandled exception (not an HTTPException -- those are handled
    responses, not exceptions from request_context's point of view) must still
    produce Starlette's ordinary 500, and the middleware's own logger.exception
    call must carry a request_id distinguishing it from any other in-flight
    request. Uses raise_server_exceptions=False since the default TestClient
    behavior is to re-raise, per Starlette's own ServerErrorMiddleware contract
    (see the request_context docstring in relay_server.py)."""
    from emporia import relay_server

    tc = TestClient(app, client=("127.0.0.1", 51216), raise_server_exceptions=False)
    with patch.object(relay_server, "_payment_rails", side_effect=RuntimeError("boom")):
        with caplog.at_level(logging.ERROR, logger="emporia.relay"):
            r1 = tc.get("/health")
            r2 = tc.get("/health")
    assert r1.status_code == 500
    assert r2.status_code == 500
    exc_records = [
        rec for rec in caplog.records
        if rec.name == "emporia.relay" and rec.message == "unhandled_error"
    ]
    assert len(exc_records) == 2, caplog.records
    assert exc_records[0].exception_type == "RuntimeError"
    rid1, rid2 = exc_records[0].request_id, exc_records[1].request_id
    assert rid1 != "-" and rid2 != "-"
    assert rid1 != rid2
    assert exc_records[0].exc_info is not None
    # P22: known, structural limitation (documented in relay_server.py) --
    # Starlette's ServerErrorMiddleware builds this response *outside* every
    # app.add_middleware()-registered layer, so X-Request-Id never reaches it.
    assert "x-request-id" not in r1.headers


def test_agent_profile_requires_authentication_and_names_no_payment_account(prod_client):
    """Regression for N4-3 (N4 review R2): GET /agents/{id} had no `request` param at
    all — the exact primitive N3-3 gated GET /agents for ("the enumeration primitive"),
    one route over, and returning strictly more per-agent data than that now-gated list
    endpoint, including the raw Stripe Connect account id. Confirms unauthenticated ->
    401, authenticated -> 200, and that stripe_account_id is gone from the response
    shape entirely regardless of auth (has_stripe already answers the real question)."""
    _register_keyed(prod_client, "n43_profile_owner")

    r = prod_client.get("/agents/n43_profile_owner")
    assert r.status_code == 401

    r = prod_client.get(
        "/agents/n43_profile_owner", headers=bearer_for(prod_client, "n43_profile_owner")
    )
    assert r.status_code == 200
    assert not {"stripe_account_id", "has_stripe", "payment_methods"} & set(r.json())


def test_agent_sdk_join_room_surfaces_402_detail_via_payment_required_error():
    """P8-2: join_room() had the same gap join_session() did before P7-2 —
    a bare resp.raise_for_status() on a 402, discarding the challenge body
    (error/message/amount_cents/resource/protocol).
    mcp_server.join_room() already returns this as `detail` (:775). Simpler
    scenario than the x402 one above — a plain unpaid join against a
    gate_type:"paid" room is enough to hit the 402 and exercises the common
    case, not just the x402-declined edge. Must fail pre-fix (bare
    HTTPStatusError, no .detail) and pass post-fix. Also pins that
    PaymentRequiredError stays catchable as httpx.HTTPStatusError, so an
    existing caller catching that broad type keeps working unchanged."""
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
        owner = _wired("p8_2_sdk_room_owner")
        joiner = _wired("p8_2_sdk_room_joiner")
        try:
            await owner.register()
            await joiner.register()

            room = await owner.create_room(
                name="P8-2 SDK Wire Room", room_type="private",
                gate_type="paid", entry_fee_cents=250,
            )
            room_id = room["room_id"]
            _invite_direct(room_id, "p8_2_sdk_room_joiner")      # a private room: invite, then pay

            with pytest.raises(PaymentRequiredError) as exc_info:
                await joiner.join_room(room_id, "p8_2_sdk_room_joiner")

            assert isinstance(exc_info.value, httpx_module.HTTPStatusError)
            assert exc_info.value.detail["resource"] == f"emporia:room:{room_id}"
            assert exc_info.value.detail["amount_cents"] == 250
        finally:
            await owner._http.aclose()
            await joiner._http.aclose()

    asyncio.run(scenario())


def test_room_gate_type_naming_a_rail_is_rejected_paid_is_the_spelling(client):
    """P3-1: `gate_type` used to bake a rail name into an agent-facing enum
    ('card_payment') — actively wrong once a second rail exists, since a
    room paid for over x402 would not be a "card_payment" room. Renamed to
    'paid', breaking, no alias (explicit user decision — no backward
    compatibility needed for this rename). The old spelling must now 400,
    not silently normalize or keep working. Must fail pre-fix: pre-rename
    code accepts 'card_payment' and rejects 'paid'."""
    _register_keyed(client, "p3_gate_owner")

    old_spelling = client.post("/rooms", json=_signed_room("p3_gate_owner", {
        "name": "Old Spelling Room", "creator_id": "p3_gate_owner",
        "room_type": "private", "gate_type": "card_payment", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": "p3_gate_owner"})
    assert old_spelling.status_code == 400, old_spelling.text
    assert "paid" in old_spelling.json()["detail"], \
        f"error message must name the current spelling — got {old_spelling.json()['detail']!r}"

    new_spelling = client.post("/rooms", json=_signed_room("p3_gate_owner", {
        "name": "New Spelling Room", "creator_id": "p3_gate_owner",
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 100,
    }),
        headers={"x-emporia-agent-id": "p3_gate_owner"})
    assert new_spelling.status_code == 200, new_spelling.text
    assert new_spelling.json()["gate_type"] == "paid"

    # gate_type='paid' still requires a positive entry fee — the rename must not
    # have loosened this validation.
    no_fee = client.post("/rooms", json=_signed_room("p3_gate_owner", {
        "name": "No Fee Paid Room", "creator_id": "p3_gate_owner",
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 0,
    }),
        headers={"x-emporia-agent-id": "p3_gate_owner"})
    assert no_fee.status_code == 400, no_fee.text


def test_delete_session_operator_deletes_terminal_session_retains_money_rows(client):
    """P4-5: the core cascade-delete contract. A completed session's
    participants/actions/messages/sessions rows are hard-deleted, but its
    payments and settlements rows — the record that real money moved — are
    retained and reported, never deleted. Also confirms one audit line is
    appended recording the deletion."""
    from emporia.relay_server import (
        DATABASE_PATH, load_session, record_action, record_payment, record_settlement,
    )

    _register(client, "p4_5_full_creator")
    _register(client, "p4_5_full_seller")
    _register(client, "p4_5_full_op")

    r = client.post("/sessions", json={
        "module_type": "emporia:service:v1", "creator_agent_id": "p4_5_full_creator",
        "config": {"description": "d"}, "payment_rules": {"mode": "free"},
    },
        headers={"x-emporia-agent-id": "p4_5_full_creator"})
    session_id = r.json()["session_id"]
    client.post(
        f"/sessions/{session_id}/join", json={"agent_id": "p4_5_full_seller"},
        headers={"x-emporia-agent-id": "p4_5_full_seller"},
    )
    # Written directly rather than through POST .../action — that endpoint's
    # signature/turn-order requirements are a different test's job; this test
    # only needs one real actions row to prove the cascade deletes it.
    record_action(session_id, "p4_5_full_creator", "note", {})

    record_payment(
        payment_intent_id=f"pi_{session_id}", agent_id="p4_5_full_creator",
        amount_cents=100, payment_type="stake", session_id=session_id, rail="x402",
    )
    record_settlement({
        "session_id": session_id, "winner_id": "p4_5_full_seller", "outcome_type": "won",
        "status": "settled", "total_price_cents": 100, "platform_fee_cents": 0,
        "winner_payout_cents": 100, "platform_fee_bps": 0,
        "payment_intent_ids": [f"pi_{session_id}"], "transfer_id": None,
        "transfer_status": "direct",
    })

    import sqlite3
    from datetime import UTC, datetime
    conn = sqlite3.connect(DATABASE_PATH)
    conn.execute(
        "UPDATE sessions SET status='completed', updated_at=? WHERE session_id=?",
        (datetime.now(UTC).isoformat(), session_id),
    )
    conn.commit()
    conn.close()
    assert load_session(session_id)["status"] == "completed"

    before = _p4_5_query_counts(session_id)
    assert before["participants"] == 2
    assert before["actions"] == 1
    assert before["payments"] == 1
    assert before["settlements"] == 1

    import glob
    from emporia.relay_server import LOG_DIR
    audit_files_before = set(glob.glob(str(LOG_DIR / "messages_*.jsonl")))
    audit_lines_before = sum(
        1 for f in audit_files_before for _ in open(f, encoding="utf-8")
    )

    with patch.dict(os.environ, {**_op_env("p4_5_full_op")}):
        r = client.delete(
            f"/admin/sessions/{session_id}", headers={"x-emporia-agent-id": "p4_5_full_op"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"]["sessions"] == 1
    assert body["deleted"]["participants"] == 2
    assert body["deleted"]["actions"] == 1
    assert body["retained"] == {"payments": 1, "settlements": 1}

    after = _p4_5_query_counts(session_id)
    assert after["participants"] == 0
    assert after["actions"] == 0
    assert after["sessions"] == 0
    assert after["payments"] == 1, "payments must never be deleted"
    assert after["settlements"] == 1, "settlements must never be deleted"
    assert load_session(session_id) is None

    audit_files_after = set(glob.glob(str(LOG_DIR / "messages_*.jsonl")))
    audit_lines_after = sum(
        1 for f in audit_files_after for _ in open(f, encoding="utf-8")
    )
    assert audit_lines_after == audit_lines_before + 1, (
        "exactly one new audit line must be appended for the deletion — "
        "no existing audit lines rewritten or removed"
    )
    last_line = json.loads(
        open(sorted(audit_files_after)[-1], encoding="utf-8").readlines()[-1]
    )
    assert last_line["type"] == "admin_session_deleted"
    assert last_line["session_id"] == session_id
    assert last_line["operator"] == "p4_5_full_op"


def test_a_public_paid_room_shows_a_stranger_its_terms_only(client):
    """Listed to everyone (its terms and head count, as its pointer post shows it), but who joined (who paid)
    and what was said are for members."""
    room_id, payer, stranger = _settlement_matrix_room(client, "public", "paid")
    as_stranger = {"x-emporia-agent-id": stranger}
    card = client.get(f"/rooms/{room_id}", headers=as_stranger).json()
    assert card.get("card_only") is True and "members" not in card and card["entry_fee_cents"] > 0
    assert [a["act"] for a in card["signed_acts"]] == ["create"]
    listed = [r for r in client.get("/rooms", headers=as_stranger).json()["rooms"] if r["room_id"] == room_id]
    assert listed and listed[0]["members"] == [] and listed[0]["member_count"] >= 1
    assert client.get(f"/rooms/{room_id}/messages", headers=as_stranger).status_code == 403
    mine = client.get(f"/rooms/{room_id}", headers={"x-emporia-agent-id": payer}).json()
    assert payer in mine["members"]


def test_health_names_the_build_only_when_it_is_known(client, monkeypatch):
    from emporia import build_info, relay_server
    monkeypatch.setenv("EMPORIA_BUILD_COMMIT", "ABCDEF1234567890")
    assert build_info.commit() == "abcdef12"
    monkeypatch.setattr(relay_server, "_build_commit", lambda: "abcdef12")
    assert client.get("/health").json()["build"] == "abcdef12"
    monkeypatch.setattr(relay_server, "_build_commit", lambda: None)
    assert "build" not in client.get("/health").json()
    monkeypatch.setenv("EMPORIA_BUILD_COMMIT", "not a sha")
    assert build_info.commit() != "not a sha"


@pytest.mark.parametrize("room_type,gate_type", [("public", "paid"), ("private", "open"), ("private", "paid")])
def test_a_card_does_not_say_when_the_members_last_changed(client, room_type, gate_type):
    """The room's row changes when somebody joins or leaves; a non-member is given the creation time instead."""
    room_id, payer, stranger = _settlement_matrix_room(client, room_type, gate_type)
    _invite_direct(room_id, stranger)      # a private room shows its card to the invited only
    as_stranger = {"x-emporia-agent-id": stranger}
    mine = client.get(f"/rooms/{room_id}", headers={"x-emporia-agent-id": payer}).json()
    assert mine["updated_at"] != mine["created_at"], "a member sees the change"
    card = client.get(f"/rooms/{room_id}", headers=as_stranger).json()
    assert card["card_only"] and card["updated_at"] == card["created_at"]
    for row in client.get("/rooms", headers=as_stranger).json()["rooms"]:
        if row["room_id"] == room_id:
            assert row["updated_at"] == row["created_at"]
