"""Emporia tests, part 18: x402 payer. Split out of the former tests/test_emporia.py; tests keep their original order."""

from __future__ import annotations

import json
import os
import re
from unittest.mock import AsyncMock, patch
import pytest
from tests.emporia_helpers import (
    _DOC_ROOT,
    _P45_PAYER_KEY,
    _P45_PAY_TO,
    _P45_USDC_84532,
    _X402_ENV,
    _X402_EXTRA,
    _invite_direct,
    _p45_requirement,
    _register,
    _register_keyed,
    _signed_room,
)


def test_payer_signature_recovers_to_the_paying_account():
    """The load-bearing property: the signature is over EIP-3009's struct under
    the token's own EIP-712 domain, so recovering it yields the payer's address.

    The digest is rebuilt here from first principles — the literal EIP-3009 type
    string, keccak, and hand-packed 32-byte words — rather than by calling
    eth_account with `x402_payer`'s own type constant. That distinction is the
    test: the self-consistent version passes happily with the struct's fields in
    the wrong order (verified by reordering them), because both sides of the
    comparison would move together. This version has an independent opinion
    about what the token contract will accept.
    """
    from eth_account import Account
    from eth_utils import keccak

    from emporia.x402_payer import build_payment_payload, payer_address

    def word(value: bytes) -> bytes:
        return value.rjust(32, b"\x00")

    # EIP-3009's canonical type string, as deployed in USDC. Written out, not
    # derived from the module under test.
    type_hash = keccak(text=(
        "TransferWithAuthorization(address from,address to,uint256 value,"
        "uint256 validAfter,uint256 validBefore,bytes32 nonce)"
    ))
    domain_hash = keccak(
        keccak(text="EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
        + keccak(text="USDC")
        + keccak(text="2")
        + word((84532).to_bytes(4, "big"))
        + word(bytes.fromhex(_P45_USDC_84532[2:]))
    )

    payload = build_payment_payload(_p45_requirement(), _P45_PAYER_KEY, now=1_700_000_000)
    auth = payload["payload"]["authorization"]

    struct_hash = keccak(
        type_hash
        + word(bytes.fromhex(auth["from"][2:]))
        + word(bytes.fromhex(auth["to"][2:]))
        + word(int(auth["value"]).to_bytes(32, "big"))
        + word(int(auth["validAfter"]).to_bytes(32, "big"))
        + word(int(auth["validBefore"]).to_bytes(32, "big"))
        + bytes.fromhex(auth["nonce"][2:])
    )
    digest = keccak(b"\x19\x01" + domain_hash + struct_hash)

    recovered = Account._recover_hash(digest, signature=payload["payload"]["signature"])
    assert recovered == payer_address(_P45_PAYER_KEY) == auth["from"], (
        "the signature does not recover to the payer under EIP-3009's own type "
        "hash — the struct, its field order, or the domain is wrong"
    )


def test_payer_authorization_window_brackets_the_requirements_deadline():
    """`validAfter` is backdated against clock skew and `validBefore` comes
    from the requirement's own `maxTimeoutSeconds`, not from a constant in this
    module — a payer that invented its own deadline would sign authorizations
    the resource server considers already expired (too short) or would hold an
    open claim on the payer's funds past the window the seller asked for (too
    long)."""
    from emporia.x402_payer import _VALID_AFTER_SKEW_SECONDS, build_payment_payload

    now = 1_700_000_000
    auth = build_payment_payload(
        _p45_requirement(maxTimeoutSeconds=120), _P45_PAYER_KEY, now=now,
    )["payload"]["authorization"]

    assert int(auth["validAfter"]) == now - _VALID_AFTER_SKEW_SECONDS
    assert int(auth["validBefore"]) == now + 120


def test_payer_refuses_a_requirement_with_no_usable_window():
    """A zero/absent `maxTimeoutSeconds` would produce validBefore <= now — an
    authorization that is expired the instant it is signed. Refused at signing
    rather than sent, because the facilitator's rejection of it
    (`invalid_exact_evm_payload_authorization_valid_before`) reads like a payer
    clock problem and would be debugged as one."""
    from emporia.x402_payer import X402PayerError, build_payment_payload

    with pytest.raises(X402PayerError, match="no window"):
        build_payment_payload(_p45_requirement(maxTimeoutSeconds=0), _P45_PAYER_KEY)


def test_payer_nonce_is_fresh_per_authorization():
    """EIP-3009 nonces are single-use at the token contract, so a payer that
    reuses one makes its second payment unsettleable — and, worse, only
    discovers that at /settle, after the resource server has already committed
    to the binding assertion."""
    from emporia.x402_payer import build_payment_payload

    req = _p45_requirement()
    nonces = {
        build_payment_payload(req, _P45_PAYER_KEY, now=1_700_000_000)["payload"]["authorization"]["nonce"]
        for _ in range(8)
    }
    assert len(nonces) == 8, "nonces must not be derived from the requirement or the clock"


def test_payer_echoes_the_requirement_verbatim_into_accepted():
    """`accepted` is what the resource server's binding assertion compares
    against its own computed requirement. Rebuilding it from parts — even
    correctly — risks normalising a field the server did not, which reads as
    tampering and is indistinguishable from it. Pinned including a key this
    module has no opinion about."""
    from emporia.x402_payer import build_payment_payload

    req = _p45_requirement(
        extra={"name": "USDC", "version": "2", "someFutureKey": ["a"]},
        # A protocol-reserved key this module has no handling for, and a
        # made-up one. Both must survive: the resource server compares against
        # its own object, so a key silently dropped in transit is a mismatch
        # the payer caused and the 402 blames on the payer's claim.
        assetTransferMethod="eip3009",
        someUnknownTopLevelKey={"nested": 1},
    )
    payload = build_payment_payload(req, _P45_PAYER_KEY, now=1_700_000_000)
    assert payload["accepted"] == req


def test_payer_skips_requirements_it_cannot_sign():
    """Selection is a filter, not a "take the first entry" — a challenge may
    legitimately offer several rails at once. The domain-less entry is the
    shape every Emporia challenge had before P45 (F4): the payer must pass over
    it rather than sign against a domain it invented."""
    from emporia.x402_payer import X402PayerError, select_requirement

    domainless = _p45_requirement()
    domainless.pop("extra")
    challenge = {
        "x402Version": 2,
        "accepts": [
            _p45_requirement(scheme="upto"),
            _p45_requirement(network="solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"),
            domainless,
            _p45_requirement(network="eip155:8453"),
        ],
    }
    assert select_requirement(challenge)["network"] == "eip155:8453"

    # ... and the payer's own network allowlist beats the relay's offer.
    with pytest.raises(X402PayerError, match="not in this payer's allowed networks"):
        select_requirement(challenge, networks=["eip155:84532"])

    with pytest.raises(X402PayerError, match="no EIP-712 domain"):
        select_requirement({"accepts": [domainless]})


def test_payer_header_round_trips_through_the_relays_own_decoder():
    """`payment_signature_header()` and `payments.extract_x402_payload()` are
    inverse functions living in two modules, and only one of them re-pads. A
    disagreement there surfaces as "malformed credential", which is where
    nobody would look for a base64 padding bug."""
    from emporia.payments import extract_x402_payload
    from emporia.x402_payer import build_payment_payload, payment_signature_header

    payload = build_payment_payload(_p45_requirement(), _P45_PAYER_KEY, now=1_700_000_000)
    assert extract_x402_payload(payment_signature_header(payload)) == payload


def test_payer_reads_the_challenge_out_of_either_shape():
    """Emporia's 402 nests the PaymentRequired object under "x402" (the MPP
    body already owns a `resource` key of a different type). A client that
    decoded the PAYMENT-REQUIRED header instead holds the bare object. Both are
    accepted so no call site has to know which door it came in by."""
    from emporia.x402_payer import X402PayerError, payment_required_from

    bare = {"x402Version": 2, "accepts": [_p45_requirement()]}
    assert payment_required_from(bare) is bare
    assert payment_required_from({"resource": "emporia:room:r1", "x402": bare}) is bare

    with pytest.raises(X402PayerError, match="no x402 PaymentRequired"):
        payment_required_from({"resource": "emporia:room:r1", "amount_cents": 250})
    # Audit 12-17 (F1): an answer holding both shapes names two offers. The nested one is the one checked (payee, the
    # creator's signed price); a top-level decoy at another amount used to be the one signed. Refused outright.
    decoy = {"x402Version": 2, "accepts": [{**_p45_requirement(), "amount": "9000000"}]}
    with pytest.raises(X402PayerError, match="two payment offers"):
        payment_required_from({**decoy, "x402": bare})


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_payer_credential_satisfies_the_relays_own_402(mock_verify, mock_settle, client):
    """The whole point of the pass, in one test: take the relay's real 402,
    sign it with the real payer, retry, and get in.

    Every x402 round-trip test before this one hand-wrote the client's
    `accepted` claim to match what it knew the relay would compute — so they
    proved the assertion logic, never that a payer built from the challenge
    alone lands on the same object. Nothing here is copied from the seller
    side: the header comes from the payer's own steps on `resp.json()` and nothing
    else. The facilitator stays mocked (that half is the testnet test's job);
    what is unmocked is the binding assertion, which is what would fail if the
    payer and the challenge disagreed by so much as a key."""
    from tests.x402_helpers import sign_challenge_for_test

    owner, payer = "p45_loop_owner", "p45_loop_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    pay_to = "0x" + "bb" * 20
    wallet = client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", pay_to),
        headers={"x-emporia-agent-id": owner})
    assert wallet.status_code == 200, wallet.text

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 payer loop", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }), headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    env = {**_X402_ENV,
           "EMPORIA_X402_NETWORKS": "eip155:84532",
           "EMPORIA_X402_ASSET_EIP155_84532": _P45_USDC_84532,
           "EMPORIA_X402_EXTRA_EIP155_84532": json.dumps(_X402_EXTRA)}

    with patch.dict(os.environ, env, clear=False):
        challenged = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer})
        assert challenged.status_code == 402, challenged.text

        header = sign_challenge_for_test(challenged.json(), _P45_PAYER_KEY)

        mock_verify.return_value = {"isValid": True}
        mock_settle.return_value = {"success": True, "transaction": "0xp45_loop_tx"}
        joined = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
            headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})

    assert joined.status_code == 200, joined.text

    # The facilitator was handed the relay's requirement, and the payer signed
    # against the same one — a mismatch would have 402'd before either call.
    sent = mock_verify.call_args.args[1]
    assert sent["payTo"] == pay_to
    assert sent["extra"] == _X402_EXTRA
    assert mock_verify.call_args.args[0]["payload"]["authorization"]["to"] == pay_to

    from emporia.relay_server import get_db
    with get_db() as conn:
        row = conn.execute(
            "SELECT rail FROM payments WHERE payment_intent_id=?", ("0xp45_loop_tx",),
        ).fetchone()
    assert row is not None and row["rail"] == "x402"


# ─── the opt-in integration tier (P45, W3) ──────────────────────────────────
# Everything above is offline. These talk to real infrastructure and are
# excluded from the default run and from CI by pyproject.toml's
# `addopts = -m 'not testnet'` — a red build here would mean "the internet is
# down", not "the code is wrong". Run them deliberately:
#
#     uv run pytest -m testnet
#
# See docs/testnet.md for the env block and the faucets. Each test skips, never
# fails, when its configuration is absent: "skip, don't fake" is the whole
# posture of this tier, and a test that quietly substituted a mock for the real
# facilitator would be worse than no test, because it would look like the
# interoperability evidence it isn't.

_TESTNET_FACILITATOR = os.getenv("EMPORIA_TESTNET_FACILITATOR_URL", "").strip()


_TESTNET_NETWORK = os.getenv("EMPORIA_TESTNET_NETWORK", "eip155:84532").strip()


_TESTNET_ASSET = os.getenv("EMPORIA_TESTNET_ASSET", "").strip()


_TESTNET_PAYER_KEY = os.getenv("EMPORIA_TESTNET_PAYER_KEY", "").strip()


_needs_testnet_facilitator = pytest.mark.skipif(
    not (_TESTNET_FACILITATOR and _TESTNET_ASSET),
    reason="set EMPORIA_TESTNET_FACILITATOR_URL and EMPORIA_TESTNET_ASSET (docs/testnet.md)",
)


@pytest.mark.testnet
@_needs_testnet_facilitator
@pytest.mark.asyncio
async def test_testnet_facilitator_accepts_a_credential_this_repo_signed():
    """The claim P1brr explicitly refused to make: that the wire shape is not
    merely self-consistent with the spec text but interoperable with a real
    implementation. A live facilitator is asked to verify a credential produced
    by `x402_payer`, through the relay's own `x402_verify_payment()` — so the
    outbound envelope under test is the relay's, not this test's.

    The signing key needs no funds. `/verify` on the `exact` mechanism checks
    the signature, the authorization window and the requirement match; it does
    not settle, which is why this test can run unattended and
    `..._settles_on_chain` below cannot.
    """
    from emporia.payments import x402_verify_payment
    from emporia.x402_payer import build_payment_payload

    key = _TESTNET_PAYER_KEY or ("0x" + "11" * 32)
    requirement = {
        "scheme": "exact", "network": _TESTNET_NETWORK, "amount": "1000",
        "asset": _TESTNET_ASSET, "payTo": _P45_PAY_TO, "maxTimeoutSeconds": 300,
        "extra": {"name": "USDC", "version": "2"},
    }
    payload = build_payment_payload(requirement, key)

    with patch.dict(os.environ, {"EMPORIA_X402_FACILITATOR_URL": _TESTNET_FACILITATOR}):
        result = await x402_verify_payment(payload, requirement)

    assert result.get("isValid") is True, (
        f"the facilitator rejected a credential this repo signed: {result}"
    )
    from emporia.x402_payer import payer_address
    assert result.get("payer", "").lower() == payer_address(key).lower(), (
        "the facilitator recovered a different signer than the key that signed — "
        "the EIP-712 domain or struct does not match what it expects"
    )


@pytest.mark.testnet
@_needs_testnet_facilitator
@pytest.mark.asyncio
async def test_testnet_facilitator_rejects_a_tampered_credential():
    """The control for the test above. `isValid: true` only means something if
    `isValid: false` is reachable — a facilitator that rubber-stamped every
    payload would pass the previous test with a signature over anything. Raise
    the authorized value after signing, the way a payer editing the wire would,
    and the same facilitator must refuse it."""
    from emporia.payments import x402_verify_payment
    from emporia.x402_payer import build_payment_payload

    key = _TESTNET_PAYER_KEY or ("0x" + "11" * 32)
    requirement = {
        "scheme": "exact", "network": _TESTNET_NETWORK, "amount": "1000",
        "asset": _TESTNET_ASSET, "payTo": _P45_PAY_TO, "maxTimeoutSeconds": 300,
        "extra": {"name": "USDC", "version": "2"},
    }
    payload = build_payment_payload(requirement, key)
    payload["payload"]["authorization"]["value"] = "999999999"

    with patch.dict(os.environ, {"EMPORIA_X402_FACILITATOR_URL": _TESTNET_FACILITATOR}):
        result = await x402_verify_payment(payload, requirement)

    assert result.get("isValid") is False, (
        "a credential whose authorized value was raised after signing was accepted"
    )


@pytest.mark.testnet
@pytest.mark.skipif(
    not (_TESTNET_FACILITATOR and _TESTNET_ASSET and _TESTNET_PAYER_KEY),
    reason="settlement moves real testnet funds: set EMPORIA_TESTNET_PAYER_KEY to a "
           "funded key as well (docs/testnet.md)",
)
def test_testnet_paid_room_join_settles_on_chain(client, monkeypatch):
    """The full lane, unmocked: the relay issues a 402, `x402_payer` signs it,
    the retry is verified and settled by a live facilitator, and USDC moves on
    Base Sepolia. Asserts the entitlement, the rail-tagged `payments` row and
    the settlement — a 200 alone would also be returned by a relay that skipped
    payment entirely.

    Needs a funded key, so it is gated separately from the two above: an
    unfunded run would fail at /settle for a reason that has nothing to do with
    this repo.
    """
    from emporia.x402_payer import payer_address
    from tests.x402_helpers import sign_challenge_for_test
    owner, payer = "p45_testnet_owner", "p45_testnet_payer"
    _register_keyed(client, owner)
    _register(client, payer)

    # The creator is paid at the payer's own address — this test spends real
    # testnet USDC and immediately returns it, rather than leaking it to a
    # third-party address every run.
    pay_to = payer_address(_TESTNET_PAYER_KEY)
    wallet = client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", pay_to),
        headers={"x-emporia-agent-id": owner})
    assert wallet.status_code == 200, wallet.text

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 testnet room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 1,
    }), headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, payer)      # a private room: invite, then pay

    net_env = re.sub(r"[:-]", "_", _TESTNET_NETWORK.upper())
    monkeypatch.setenv("EMPORIA_X402_ENABLED", "1")
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", _TESTNET_FACILITATOR)
    monkeypatch.setenv("EMPORIA_X402_NETWORKS", _TESTNET_NETWORK)
    monkeypatch.setenv(f"EMPORIA_X402_ASSET_{net_env}", _TESTNET_ASSET)
    monkeypatch.setenv(f"EMPORIA_X402_EXTRA_{net_env}", '{"name": "USDC", "version": "2"}')

    challenged = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
        headers={"x-emporia-agent-id": payer})
    assert challenged.status_code == 402, challenged.text

    header = sign_challenge_for_test(challenged.json(), _TESTNET_PAYER_KEY)
    joined = client.post(f"/rooms/{room_id}/join", json={"agent_id": payer},
        headers={"x-emporia-agent-id": payer, "PAYMENT-SIGNATURE": header})
    assert joined.status_code == 200, joined.text

    from emporia.entitlements import has_access
    assert has_access("room", room_id, payer), "settlement succeeded but granted no access"

    from emporia.relay_server import get_db
    with get_db() as conn:
        row = conn.execute(
            "SELECT rail, payment_intent_id FROM payments "
            "WHERE agent_id = ? ORDER BY rowid DESC LIMIT 1", (payer,),
        ).fetchone()
    assert row is not None, "no payments row for a settled on-chain payment"
    assert row["rail"] == "x402"
    assert row["payment_intent_id"].startswith("0x"), (
        f"expected an on-chain transaction hash, got {row['payment_intent_id']!r}"
    )


# ─── the SDK's opt-in retry (P45, W2) ───────────────────────────────────────

def _p45_wired_agent(agent_id: str, **kwargs):
    """An EmporiaAgent bound to the real app over ASGI transport — the pattern
    the P7-2 SDK tests above established."""
    import httpx as httpx_module

    from emporia.agent_sdk import EmporiaAgent
    from emporia.identity import get_public_key_hex
    from emporia.relay_server import app as relay_app

    a = EmporiaAgent(
        relay_url="http://testserver", agent_id=agent_id,
        public_key_hex=get_public_key_hex(agent_id), **kwargs,
    )
    a._http = httpx_module.AsyncClient(
        transport=httpx_module.ASGITransport(app=relay_app), base_url="http://testserver",
    )
    return a


_P45_TESTNET_ENV = {
    "EMPORIA_X402_ENABLED": "1",
    "EMPORIA_X402_FACILITATOR_URL": "https://facilitator.example.test",
    "EMPORIA_X402_NETWORKS": "eip155:84532",
    "EMPORIA_X402_ASSET_EIP155_84532": _P45_USDC_84532,
    "EMPORIA_X402_EXTRA_EIP155_84532": '{"name": "USDC", "version": "2"}',
}


@patch("emporia.payments.x402_settle_payment", new_callable=AsyncMock)
@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_sdk_pays_a_room_402_with_x402_when_asked(mock_verify, mock_settle, client):
    """The SDK closes the loop the relay opened: `join_room(...,
    pay_with_x402=True)` takes the 402 it was given, signs it, retries, and
    returns the joined body — the caller never sees the challenge.

    Driven through a real EmporiaAgent over ASGI transport, so the retry goes
    out as a genuine HTTP request. Its headers are captured and asserted
    directly rather than inferred from the 200: the MPP path deliberately
    *replaces* the Authorization header with the payment credential, and an
    x402 retry that inherited that shape would arrive unauthenticated. That
    would be invisible here — this fixture's relay also accepts the trusted
    local `x-emporia-agent-id` header, so a bearer-less request can still be
    authorized and the round trip would go green with the bug in place.
    Asserting on the request is the only version of this that holds."""
    import asyncio

    from emporia.x402_payer import payer_address

    seen: list[dict[str, str]] = []

    owner = "p45_sdk_owner"
    _register_keyed(client, owner)
    pay_to = "0x" + "ee" * 20
    assert client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", pay_to),
        headers={"x-emporia-agent-id": owner}).status_code == 200

    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 SDK room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }), headers={"x-emporia-agent-id": owner})
    assert r.status_code == 200, r.text
    room_id = r.json()["room_id"]
    _invite_direct(room_id, "p45_sdk_payer")      # a private room: invite, then pay

    mock_verify.return_value = {"isValid": True}
    mock_settle.return_value = {"success": True, "transaction": "0xp45_sdk_tx"}

    async def scenario():
        payer = _p45_wired_agent("p45_sdk_payer", x402_private_key=_P45_PAYER_KEY)
        async def _record(req):
            if req.url.path.endswith("/join"):
                seen.append(dict(req.headers))

        payer._http.event_hooks["request"] = [_record]
        try:
            await payer.register()
            return await payer.join_room(room_id, "p45_sdk_payer", pay_with_x402=True)
        finally:
            await payer.__aexit__()

    with patch.dict(os.environ, _P45_TESTNET_ENV, clear=False):
        joined = asyncio.run(scenario())

    assert joined.get("ok") or joined.get("room_id") or joined.get("member"), joined

    assert len(seen) == 2, f"expected a challenged join and exactly one paid retry, got {len(seen)}"
    challenge_req, retry_req = seen
    assert "payment-signature" not in challenge_req, "the first attempt must not pre-pay"
    assert retry_req.get("payment-signature"), "the retry must carry the credential"
    assert retry_req.get("authorization", "").startswith("Bearer "), (
        "the x402 retry must stay authenticated — unlike MPP, the credential "
        "travels in its own header and must not displace the bearer token"
    )

    signed_from = mock_verify.call_args.args[0]["payload"]["authorization"]["from"]
    assert signed_from == payer_address(_P45_PAYER_KEY)
    assert mock_verify.call_args.args[1]["payTo"] == pay_to


@patch("emporia.payments.x402_verify_payment", new_callable=AsyncMock)
def test_sdk_x402_retry_gives_up_after_one_attempt(mock_verify, client):
    """A rejected credential must not be re-signed. Each attempt burns a fresh
    EIP-3009 nonce, and a relay that refused the first one has already made its
    decision — a loop here would spend nonces against a wall and, on a relay
    whose refusal was transient, could settle twice. The second 402 comes back
    to the caller as PaymentInFlight (the payment is held), with the relay's answer."""
    import asyncio

    from emporia.paid_inflight import PaymentInFlight

    owner = "p45_once_owner"
    _register_keyed(client, owner)
    assert client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "ee" * 20),
        headers={"x-emporia-agent-id": owner}).status_code == 200
    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 once room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }), headers={"x-emporia-agent-id": owner})
    room_id = r.json()["room_id"]
    _invite_direct(room_id, "p45_once_payer")      # a private room: invite, then pay

    mock_verify.return_value = {"isValid": False, "invalidReason": "insufficient_funds"}
    joins: list[str] = []

    async def scenario():
        payer = _p45_wired_agent("p45_once_payer", x402_private_key=_P45_PAYER_KEY)

        async def _record(req):
            if req.url.path.endswith("/join"):
                joins.append(req.headers.get("payment-signature", ""))

        payer._http.event_hooks["request"] = [_record]
        try:
            await payer.register()
            with pytest.raises(PaymentInFlight) as exc:
                await payer.join_room(room_id, "p45_once_payer", pay_with_x402=True)
            return exc.value
        finally:
            await payer.__aexit__()

    with patch.dict(os.environ, _P45_TESTNET_ENV, clear=False):
        err = asyncio.run(scenario())

    assert len(joins) == 2, f"expected one unpaid attempt and one paid retry, got {len(joins)}"
    assert joins[0] == "" and joins[1], "the credential belongs on the second attempt only"
    assert "insufficient_funds" in err.response.text and "The relay answered 402" in str(err)


def test_sdk_does_not_spend_unless_the_call_asks(client):
    """Holding a spending key must not be the same as consenting to spend it.
    The same agent, the same paid room, `pay_with_x402` left at its default —
    the 402 has to come back as PaymentRequiredError, unpaid. This is the
    property that makes it safe to construct an agent with a funded key at
    startup."""
    import asyncio

    from emporia.agent_sdk import PaymentRequiredError

    owner = "p45_nospend_owner"
    _register_keyed(client, owner)
    assert client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "ee" * 20),
        headers={"x-emporia-agent-id": owner}).status_code == 200
    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 no-spend room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }), headers={"x-emporia-agent-id": owner})
    room_id = r.json()["room_id"]
    _invite_direct(room_id, "p45_nospend_payer")      # a private room: invite, then pay

    async def scenario():
        payer = _p45_wired_agent("p45_nospend_payer", x402_private_key=_P45_PAYER_KEY)
        try:
            await payer.register()
            with pytest.raises(PaymentRequiredError) as exc:
                await payer.join_room(room_id, "p45_nospend_payer")
            return exc.value
        finally:
            await payer.__aexit__()

    with patch.dict(os.environ, _P45_TESTNET_ENV, clear=False):
        err = asyncio.run(scenario())
    assert err.detail.get("x402", {}).get("accepts"), err.detail


def test_sdk_x402_retry_respects_the_payers_own_network_allowlist(client):
    """The relay decides what it will accept; the payer decides what it will
    sign. An agent funded only on Base Sepolia must refuse a mainnet offer
    rather than sign an authorization against funds it doesn't have — or, worse,
    ones it does. The refusal surfaces as X402PayerError, not as a silent
    fall-through to an unpaid retry."""
    import asyncio

    from emporia.x402_payer import X402PayerError

    owner = "p45_allowlist_owner"
    _register_keyed(client, owner)
    assert client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "ee" * 20),
        headers={"x-emporia-agent-id": owner}).status_code == 200
    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 allowlist room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }), headers={"x-emporia-agent-id": owner})
    room_id = r.json()["room_id"]
    _invite_direct(room_id, "p45_allowlist_payer")      # a private room: invite, then pay

    async def scenario():
        payer = _p45_wired_agent(
            "p45_allowlist_payer",
            x402_private_key=_P45_PAYER_KEY,
            x402_networks=["eip155:84532"],   # testnet only
        )
        try:
            await payer.register()
            with pytest.raises(X402PayerError, match="allowed networks"):
                await payer.join_room(room_id, "p45_allowlist_payer", pay_with_x402=True)
        finally:
            await payer.__aexit__()

    # The relay offers mainnet; the payer is funded on testnet.
    mainnet = {**_X402_ENV, "EMPORIA_X402_NETWORKS": "eip155:8453"}
    with patch.dict(os.environ, mainnet, clear=False):
        asyncio.run(scenario())


def test_sdk_x402_retry_without_a_key_still_reports_the_challenge(client):
    """`pay_with_x402=True` on an agent with no spending key is a caller
    mistake, but the 402 it was answering is still real — so the error carries
    the challenge (PaymentRequiredError, `.detail` intact) with the missing-key
    cause chained onto it, rather than replacing a payment problem with a
    configuration one."""
    import asyncio

    from emporia.agent_sdk import PaymentRequiredError

    owner = "p45_nokey_owner"
    _register_keyed(client, owner)
    assert client.post(f"/agents/{owner}/x402-wallet",
        json=__import__("conftest").signed_wallet_body(owner, "evm", "0x" + "ee" * 20),
        headers={"x-emporia-agent-id": owner}).status_code == 200
    r = client.post("/rooms", json=_signed_room(owner, {
        "name": "P45 no-key room", "creator_id": owner,
        "room_type": "private", "gate_type": "paid", "entry_fee_cents": 250,
    }), headers={"x-emporia-agent-id": owner})
    room_id = r.json()["room_id"]
    _invite_direct(room_id, "p45_nokey_payer")      # a private room: invite, then pay

    async def scenario():
        payer = _p45_wired_agent("p45_nokey_payer")
        try:
            await payer.register()
            with pytest.raises(PaymentRequiredError) as exc:
                await payer.join_room(room_id, "p45_nokey_payer", pay_with_x402=True)
            return exc.value
        finally:
            await payer.__aexit__()

    with patch.dict(os.environ, _P45_TESTNET_ENV, clear=False):
        err = asyncio.run(scenario())
    assert err.detail.get("x402", {}).get("accepts"), "the challenge must survive the error"
    assert "no x402_private_key" in str(err.__cause__)


def test_sdk_x402_retry_is_shared_by_the_exact_scheme_paid_methods():
    """P45: `_pay_and_retry_x402()` exists so the decision to spend money is
    written once. A source-shape check because the failure mode is one of three
    call sites being changed alone — the same reason P44 pinned the four
    verifier result dicts this way."""
    text = (_DOC_ROOT / "src/emporia/agent_sdk.py").read_text()
    assert text.count("pay_with_x402: bool = False") == 2, \
        "join_room and subscribe_agora_topic must each take the flag"
    assert text.count("await self._pay_and_retry_x402(") == 2, \
        "each exact-scheme paid method must route through the one shared retry, not its own copy"
    assert "sign_offer(" not in text, "escrow holds are gone: the SDK signs none"
