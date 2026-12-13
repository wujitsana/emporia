"""x402 verification and the pay-to-access settlement, moved out of `relay_server`.

`_verify_x402_payment` (resource binding, facilitator verify and settle, the durable
settlement intent) and `_settle_access_payment` (entitlement and settlement row for a
paid room or Agora entry). Shared relay state resolves through `rs.` at call time, so
a test patch on `relay_server.<name>` still reaches this code; `relay_server`
re-exports every name here, and its own callers go through that re-export.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from emporia import entitlements
from emporia import agent_registry
from emporia import relay_server as rs
from emporia import relay_state

if TYPE_CHECKING:
    from emporia.payments import PaymentRef


# ---------------------------------------------------------------------------
# P48: the x402 settlement intent
#
# The gap this closes, recorded in _verify_x402_payment()'s docstring since
# P1b and made reachable by P45's payer: /settle moves real money and x402
# has no Idempotency-Key, so a relay that dies between a successful
# settlement and record_payment() leaves a payer who was charged, holds no
# entitlement and no membership, and whose retry signs a *fresh* nonce. Every
# defense in place caught the wrong thing — record_payment() dedupes on the
# transaction hash, and the chain's own nonce guard rejects a replay of the
# same authorization. Neither sees a second, genuinely valid settlement for
# one purchase.
#
# The fix is a durable record written before the money moves, which is what
# "an intent" means everywhere else in payments. It is keyed on the purchase
# (payer, resource, amount), not on the credential, precisely because the
# retry arrives with a different credential.
# ---------------------------------------------------------------------------

X402_INTENT_SETTLING = "settling"
X402_INTENT_SETTLED = "settled"
X402_INTENT_FAILED = "failed"


def _x402_intent_key(
    *, payer_id: str, resource_type: str, resource_id: str, amount_cents: int
) -> str:
    """The identity of a purchase, stable across the credential used to pay
    for it and across a rename mid-flight.

    Keyed on the payer's `stable_id` (P47) rather than the handle: a rename
    between the settlement and the retry would otherwise compute a different
    key for the same purchase and re-charge — exactly the case P47 built
    `stable_id` for. Falls back to the handle only for an agent with no
    stable_id at all, which after P47's backfill means an agent that isn't
    registered.
    """
    identity = agent_registry.AGENT_REGISTRY.get_stable_id(payer_id) or payer_id
    return hashlib.sha256(
        "|".join([
            "emporia:x402intent:v1", identity, resource_type, resource_id, str(amount_cents),
        ]).encode()
    ).hexdigest()


def _open_x402_intent(
    *,
    intent_key: str,
    payer_id: str,
    resource_type: str,
    resource_id: str,
    amount_cents: int,
    network: str,
    asset: str,
    authorizer: str,
    nonce: str,
    valid_before: int,
) -> dict[str, Any] | None:
    """Claim the right to settle this purchase, or report who already has it.

    Returns None when the claim is ours and settlement may proceed. Returns
    the existing row when someone got here first — the caller decides what
    that means, because the three cases are genuinely different:

      settled  — the money already moved for this purchase. Replay the
                 recorded transaction; never settle again.
      settling — an attempt is in flight or was abandoned mid-flight. Only
                 the chain can say which, and only after the authorization
                 it holds has expired (see `valid_before` below).
      failed   — a previous attempt was refused. Free to try again.

    `valid_before` is the abandoned-attempt safety interlock and the reason
    this is provable rather than merely likely. A stuck `settling` row could
    always be reconciled against the chain, but a reconciliation that says
    "not spent" races the in-flight settle it is asking about: the facilitator
    may land it a second later, after we have already decided to settle again.
    The EIP-3009 authorization carries its own deadline, so past
    `valid_before` that race cannot exist — the stored authorization is
    expired and the chain will reject it no matter who submits it. Waiting for
    that instant costs at most `maxTimeoutSeconds` and removes the window
    entirely, instead of narrowing it.
    """
    now = datetime.now(UTC).isoformat()
    payer_stable_id = agent_registry.AGENT_REGISTRY.get_stable_id(payer_id)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        existing = conn.execute(
            "SELECT * FROM x402_settle_intents WHERE intent_key = ?", (intent_key,)
        ).fetchone()
        if existing:
            return dict(existing)
        conn.execute(
            "INSERT INTO x402_settle_intents "
            "(intent_key, payer_id, payer_stable_id, resource_type, resource_id, "
            "amount_cents, network, asset, authorizer, nonce, valid_before, status, "
            "created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                intent_key, payer_id, payer_stable_id,
                resource_type, resource_id, amount_cents, network, asset,
                authorizer, nonce, valid_before, X402_INTENT_SETTLING, now, now,
            ),
        )
    return None


def _reopen_x402_intent(
    *, intent_key: str, network: str, asset: str, authorizer: str,
    nonce: str, valid_before: int,
) -> None:
    """Take over an intent whose previous attempt is known not to have landed,
    re-pointing it at the credential we are about to settle."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(
            "UPDATE x402_settle_intents SET status = ?, network = ?, asset = ?, "
            "authorizer = ?, nonce = ?, valid_before = ?, transaction_hash = NULL, "
            "updated_at = ? WHERE intent_key = ?",
            (
                X402_INTENT_SETTLING, network, asset, authorizer, nonce, valid_before,
                datetime.now(UTC).isoformat(), intent_key,
            ),
        )


def _close_x402_intent(
    intent_key: str, status: str, transaction_hash: str | None = None
) -> None:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute(
            "UPDATE x402_settle_intents SET status = ?, transaction_hash = ?, "
            "updated_at = ? WHERE intent_key = ?",
            (status, transaction_hash, datetime.now(UTC).isoformat(), intent_key),
        )


def retire_x402_intent_row(conn: Any, intent_key: str) -> None:
    """Mark the intent under `intent_key` retired, in the caller's transaction (the relay deletes no row).

    The invariant: an intent is only ever found by the key its purchase computes (`_x402_intent_key`), and a retired
    row has no such key. Its key becomes `<key>#retired:<random hex>` (a hex digest never holds `#`, and the random
    part makes each retirement its own without leaning on rowids, which a dump or recover renumbers), so the next purchase of the same resource finds nothing under its key and opens a fresh
    intent, and a retired intent can neither guard, block nor satisfy it. Every other read of an intent (by payer and
    resource, by status) adds `retired_at IS NULL`. A key that is already retired, or absent, changes nothing.
    """
    conn.execute(
        "UPDATE x402_settle_intents SET retired_at = ?, intent_key = intent_key || '#retired:' || ? "
        "WHERE intent_key = ? AND retired_at IS NULL",
        (datetime.now(UTC).isoformat(), secrets.token_hex(16), intent_key),
    )


def _retire_x402_intent(
    *, payer_id: str, resource_type: str, resource_id: str, amount_cents: int
) -> None:
    """Retire the intent for a purchase that is now durably recorded.

    Called once the entitlement exists, which is what makes a *later*
    legitimate re-purchase of the same resource — after the first
    entitlement expires — open a fresh intent instead of colliding with the
    settled one and being handed free access. The entitlement is the right
    retirement trigger because it is the thing the payment bought: while it
    is absent the purchase is unfinished and the intent must keep guarding
    it; once it exists the payment path isn't entered at all. The row stays,
    marked (`retire_x402_intent_row`).
    """
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        retire_x402_intent_row(conn, _x402_intent_key(
            payer_id=payer_id, resource_type=resource_type,
            resource_id=resource_id, amount_cents=amount_cents,
        ))


async def _resolve_open_x402_intent(
    intent: dict[str, Any], challenge_resource: str
) -> str | None:
    """Decide what an already-open intent means for the request in hand.

    Returns a transaction reference when this purchase is already paid for —
    the caller returns it and never settles. Returns None when the previous
    attempt provably did not land and settling again is safe. Raises 402 when
    neither can be established, which is the only honest third answer: the
    payer may or may not have been charged, and both "charge them again" and
    "let them in free" are wrong.

    The chain is the idempotency record x402's /settle contract doesn't
    provide. EIP-3009 marks an authorization's nonce spent in a permanent
    per-authorizer map, so `authorizationState` answers "was this payer
    charged?" for as long as the token exists — no log retention window, no
    facilitator cooperation, and no trust in the facilitator's own account of
    what it did. `x402_authorization_used()` is deliberately tri-state; None
    means "couldn't ask", and this function must never round that down to
    False.
    """
    from emporia.payments import (
        x402_authorization_used, x402_authorization_transaction,
    )

    intent_key = intent["intent_key"]
    status = intent["status"]
    recorded_tx = intent["transaction_hash"]

    if status == X402_INTENT_SETTLED and recorded_tx:
        # The interrupted purchase, resumed. record_payment() is idempotent on
        # this reference, and _settle_access_payment() is exactly-once per
        # payment (P50), so replaying it finishes the join the crash cut short.
        #
        # P50 correction: this comment used to claim `entitlements.grant()` is
        # itself idempotent. It is not — it always inserts, deliberately, one
        # receipt row per payment. Nothing depended on the false half here
        # (the replay reaches grant at most once on this path), but it was the
        # premise P50 had to check before building a resume path on top of it.
        return recorded_tx
    if status == X402_INTENT_FAILED:
        return None

    used = await x402_authorization_used(
        intent["network"], intent["asset"], intent["authorizer"], intent["nonce"],
    )
    if used is True:
        # Charged. Recover the transaction hash if the log is still in range;
        # if it isn't, the authorization id is a true and unique reference for
        # the payment, which matters more than it being a tx hash — refusing
        # to record a payment we know happened would be the worse answer.
        tx = await x402_authorization_transaction(
            intent["network"], intent["asset"], intent["authorizer"], intent["nonce"],
        ) or f"x402-auth:{intent['authorizer']}:{intent['nonce']}"
        _close_x402_intent(intent_key, X402_INTENT_SETTLED, tx)
        return tx

    valid_before = int(intent["valid_before"] or 0)
    expired = valid_before > 0 and time.time() > valid_before
    if used is False and expired:
        # Not spent, and now unspendable — the previous attempt can never land,
        # so there is no in-flight settle left to race. This is the interlock
        # that makes retrying safe rather than probably safe.
        return None

    if used is False:
        raise HTTPException(402, (
            f"an x402 settlement for {challenge_resource} is still in flight "
            f"(intent {intent_key[:16]}); retry after the authorization expires"
        ))
    raise HTTPException(402, (
        f"an x402 settlement for {challenge_resource} was interrupted and cannot be "
        f"resolved (intent {intent_key[:16]}): no chain RPC is configured for "
        f"{intent['network'] or 'this network'}, so the relay cannot tell whether the "
        "payer was already charged. Set EMPORIA_X402_RPC_<NETWORK> to let this "
        "resolve itself."
    ))


def _record_x402_settlement(
    request: Request | None, settle_result: dict[str, Any], *, network: str, payer: str,
    cents: int | None = None,
) -> None:
    """Hold the facilitator's settlement result for the `PAYMENT-RESPONSE` header (P93).

    x402 v2's HTTP transport returns the outcome of a settlement to the payer
    in `PAYMENT-RESPONSE`: base64 JSON `{success, transaction, network, payer}`,
    plus `errorReason` when it failed, on the 200 and on the 402 alike. CORS
    has exposed the header since P1b; nothing ever set it, so an x402 client
    had no receipt for a payment that had moved its money. Recorded on
    `request.state` here and attached by `request_context`, so every paid
    route gets it without each one building its own response.

    Also the one place the relay logs the outcome as a named event for the operator
    (`payment_settled` / `payment_failed`: rail, network, cents when known; never the payer's
    address or the receipt).
    """
    if bool(settle_result.get("success")):
        relay_state.logger.info("payment_settled", extra={"rail": "x402", "network": str(network or ""), "cents": cents})
    else:
        relay_state.logger.warning("payment_failed", extra={
            "rail": "x402", "network": str(network or ""), "cents": cents,
            "reason": str(settle_result.get("errorReason") or "unknown")[:120]})
    if request is None:
        return
    body: dict[str, Any] = {
        "success": bool(settle_result.get("success")),
        "transaction": str(settle_result.get("transaction") or ""),
        "network": str(settle_result.get("network") or network),
        "payer": str(settle_result.get("payer") or payer),
    }
    if not body["success"]:
        body["errorReason"] = str(settle_result.get("errorReason") or "unknown")
    request.state.x402_payment_response = base64.b64encode(
        json.dumps(body, separators=(",", ":")).encode()
    ).decode()


async def _verify_x402_payment(
    x402_payload: dict[str, Any],
    *,
    creator_id: str | None,
    amount_cents: int,
    currency: str,
    challenge_resource: str,
    payer_id: str,
    resource_type: str,
    resource_id: str,
    request: Request | None = None,
    pay_to_override: str | None = None,
    verify_only: bool = False,
) -> PaymentRef | None:
    """Verify a client-supplied x402 credential against what this
    relay actually requires for this resource, then settle it. Raises
    HTTPException(402) on any binding/verification/settlement failure.

    The resource-binding assertion runs BEFORE any facilitator call — a
    deliberate refinement of the plan's original verify-then-assert
    ordering, made during implementation: asserting first is strictly
    cheaper (no network round-trip on a doomed request) and strictly safer
    — it never sends a `paymentRequirements` object to the facilitator that
    this relay didn't itself construct, so a payer who edits
    `accepted.payTo` to their own address is rejected locally rather than
    reaching the facilitator with a claim the facilitator has no way to
    know is wrong (verifying a signature's validity against a requirement
    says nothing about whether that requirement is what *this resource*
    actually charges).

    P48 closed the double-charge gap this docstring recorded from P1b to
    P47, and the record of it is kept because the reasoning that left it open
    was wrong in an instructive way. The gap was real: there is no pre-created payment to re-verify against, so a
    crash between a successful x402_settle_payment() and record_payment()
    left a retry that re-signs a *fresh* authorization indistinguishable from
    a first attempt — record_payment() dedupes on the transaction hash and
    the chain's nonce guard rejects only a replay of the same authorization,
    so neither sees a second genuinely valid settlement for one purchase.
    What was wrong was the conclusion: "x402 has no Idempotency-Key
    equivalent in its /settle contract to close this with" is true of the
    protocol and irrelevant to the relay, which can write its own intent
    record before the money moves and ask the chain what happened afterwards.
    See _open_x402_intent() for the state machine.
    """
    from emporia.payments import (
        RAIL_X402, PaymentRef, x402_verify_payment, x402_settle_payment,
        x402_requirement, _x402_asset_for, _x402_extra_for, _x402_networks, x402_network_family,
    )

    # P1br-1: unreachable via this function's one real call site as of that
    # pass — `_verify_and_confirm_payment()` only reaches here when
    # `_x402_offer()` (== `build_x402_challenge()`) is truthy, and that
    # function already refuses non-"usd" currency before returning anything.
    # Kept as defense in depth: this function's contract shouldn't silently
    # depend on a caller having already checked this.
    if currency != "usd":
        raise HTTPException(402, "x402 only supports currency=usd on this relay")

    accepted = x402_payload.get("accepted") or {}
    network = accepted.get("network")
    family = x402_network_family(network) if network else None
    # `pay_to_override`: the relay's fee address, for the fee leg of a split entry (fees.py)
    pay_to = pay_to_override or (
        agent_registry.AGENT_REGISTRY.get_x402_pay_to(creator_id, family)
        if creator_id and family and network and rs._payee_accepts(creator_id, network) else None
    )
    # Only a network this relay is configured for has an asset or a signing domain: the client's word is never
    # turned into a setting name (a case variant of a configured id would otherwise read the same setting).
    configured = isinstance(network, str) and network in _x402_networks()
    asset = _x402_asset_for(network) if configured else None
    extra = _x402_extra_for(network) if configured else None
    # P1br-2: same x402_requirement() build_x402_challenge() uses to build
    # what this relay OFFERS — a single definition, so the two can never
    # compute two different `scheme`/`maxTimeoutSeconds` for the same
    # request. Tolerant of None network/asset/payTo/extra (a missing or
    # unresolvable field) so every mismatch is listed at once below, not
    # just the first one that would otherwise raise. P45: `extra` is read
    # from config here rather than taken from the client's `accepted`, for
    # the same reason as every other field — the requirement is this
    # relay's assertion about the resource, not an echo of the claim.
    expected = x402_requirement(network, amount_cents, asset, pay_to, extra)

    def _same(field: str, got: Any, want: Any) -> bool:
        # P88: an EVM address is one value in any letter case — mixed case is
        # only the EIP-55 checksum encoding. A payer whose client checksummed
        # `payTo` or `asset` while the registered wallet was stored lowercase
        # (or the reverse) was refused for a payment that was exactly right.
        # Solana addresses are base58 and case-sensitive, so only EVM relaxes.
        if field in ("payTo", "asset") and family == "evm" and isinstance(got, str):
            return got.lower() == str(want).lower()
        return got == want

    mismatched = [
        field for field, want in expected.items()
        if want is None or not _same(field, accepted.get(field), want)
    ]
    if mismatched:
        raise HTTPException(
            402,
            f"x402 payment requirement mismatch on {mismatched} for "
            f"resource {challenge_resource!r}",
        )

    try:
        verify_result = await x402_verify_payment(x402_payload, expected)
        if not verify_result.get("isValid"):
            raise HTTPException(
                402, f"x402 payment invalid: {verify_result.get('invalidReason', 'unknown')}"
            )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(402, f"x402 verification failed: {e}") from e

    if verify_only:
        return None     # a split entry checks both payments before it settles either

    # P48: everything from here to the intent's close is the money path. The
    # /verify above is free and non-mutating, so the intent is claimed after
    # it — a credential the facilitator already rejected should not be able to
    # occupy a purchase's intent slot and lock out the payer's real retry.
    authorization = (x402_payload.get("payload") or {}).get("authorization") or {}
    authorizer = str(authorization.get("from") or "")
    nonce = str(authorization.get("nonce") or "")
    try:
        valid_before = int(authorization.get("validBefore") or 0)
    except (TypeError, ValueError):
        valid_before = 0

    intent_key = _x402_intent_key(
        payer_id=payer_id, resource_type=resource_type,
        resource_id=resource_id, amount_cents=amount_cents,
    )
    existing = _open_x402_intent(
        intent_key=intent_key, payer_id=payer_id, resource_type=resource_type,
        resource_id=resource_id, amount_cents=amount_cents, network=network or "",
        asset=asset or "", authorizer=authorizer, nonce=nonce, valid_before=valid_before,
    )
    if existing is not None:
        settled = await _resolve_open_x402_intent(existing, challenge_resource)
        if settled is not None:
            # A retry whose earlier settlement landed gets the same receipt.
            _record_x402_settlement(request, {"success": True, "transaction": settled},
                                    network=network or "", payer=authorizer, cents=amount_cents)
            return PaymentRef(RAIL_X402, settled)
        _reopen_x402_intent(
            intent_key=intent_key, network=network or "", asset=asset or "",
            authorizer=authorizer, nonce=nonce, valid_before=valid_before,
        )

    try:
        settle_result = await x402_settle_payment(x402_payload, expected)
        _record_x402_settlement(request, settle_result, network=network or "", payer=authorizer,
                                cents=amount_cents)
        if not settle_result.get("success"):
            _close_x402_intent(intent_key, X402_INTENT_FAILED)
            raise HTTPException(
                402, f"x402 settlement failed: {settle_result.get('errorReason', 'unknown')}"
            )
    except HTTPException:
        raise
    except Exception as e:
        # The settle request itself failed — a timeout or a dropped connection
        # says nothing about whether the transaction landed, so the intent
        # stays `settling` and is resolved against the chain on the retry.
        # Marking it failed here is the one shortcut that would re-open the
        # double charge.
        raise HTTPException(402, f"x402 settlement failed: {e}") from e

    transaction = settle_result.get("transaction")
    if not transaction:
        raise HTTPException(402, "x402 settlement returned no transaction id")
    _close_x402_intent(intent_key, X402_INTENT_SETTLED, transaction)
    return PaymentRef(RAIL_X402, transaction)


async def _settle_access_payment(
    *,
    resource_type: str,
    resource_id: str,
    outcome_type: str,
    payer_id: str,
    creator_id: str,
    amount_cents: int,
    payment_ref: PaymentRef,
    access_duration_days: int | None,
) -> None:
    """The pay-to-access settlement seam, shared by join_room() and
    subscribe_agora_topic().

    Records the entitlement this payment just bought (P2-4), then the
    settlement. The payer paid the payee directly (x402 or Tempo); the relay
    holds nothing and moves nothing, it only records.

    P50: **exactly-once per payment.** Both membership paths re-enter this
    function to finish a purchase a crash cut short (see
    `_finish_interrupted_access_purchase()`), so "already ran" has to be a
    thing this function can answer about itself rather than a property of who
    calls it. It answers from the settlement row it writes last, whose
    `dedupe_key` is UNIQUE — the durable record, not an inference from
    membership or from holding some entitlement here.
    """
    from emporia.payments import (
        RAIL_TEMPO, RAIL_X402, settlement_dedupe_key,
    )

    # P50: this function is exactly-once per payment, because
    # _finish_interrupted_access_purchase() below re-enters it to finish a
    # purchase a crash cut short. The settlement row is written last and its
    # `dedupe_key` is UNIQUE, so the row's existence *is* the record that this
    # whole function already ran to the end — the same "ask the durable record,
    # don't reason about it" move P48 made with the chain.
    dedupe_key = settlement_dedupe_key(resource_id, payer_id, [payment_ref.reference])
    if _settlement_exists(dedupe_key):
        return

    # Skip only a grant *this same payment* already bought. has_any_grant()
    # would be wrong here: a payer re-purchasing after their window expired
    # holds an older grant and must still get the one they just paid for.
    if not entitlements.has_grant_for_payment(
        resource_type, resource_id, payer_id, payment_ref.reference,
        db_path=relay_state.DATABASE_PATH,
    ):
        entitlements.grant(
            resource_type, resource_id, payer_id, payment_ref.reference,
            access_duration_days, rail=payment_ref.rail, db_path=relay_state.DATABASE_PATH,
        )
    if payment_ref.rail == RAIL_TEMPO:
        # P156: paid straight to the creator on chain, like x402 — nothing held,
        # nothing to transfer, no cut taken.
        platform_fee, creator_payout, platform_fee_bps = 0, amount_cents, 0
        transfer_id, transfer_status = None, "direct"
    elif payment_ref.rail == RAIL_X402:
        # P48: the entitlement now exists, so the purchase this intent was
        # guarding is finished and the intent must be retired — otherwise a *later*
        # re-purchase of the same resource, after this entitlement expires,
        # would collide with the settled row and be handed free access. This
        # is the retirement point because the entitlement is what the payment
        # bought; see _retire_x402_intent().
        _retire_x402_intent(
            payer_id=payer_id, resource_type=resource_type,
            resource_id=resource_id, amount_cents=amount_cents - payment_ref.fee_cents,
        )
        if payment_ref.fee_cents:
            # a split entry (fees.py): the fee was paid straight to the relay's fee address
            _retire_x402_intent(
                payer_id=payer_id, resource_type=f"{resource_type}:fee",
                resource_id=resource_id, amount_cents=payment_ref.fee_cents,
            )
        platform_fee = payment_ref.fee_cents
        creator_payout = amount_cents - platform_fee
        from emporia import fees as _fees
        platform_fee_bps = _fees.fee_bps() if platform_fee else 0
        transfer_id = None
        # "direct": the payer paid the payee; the relay held nothing. Not a failure state.
        transfer_status = "direct"
    else:
        raise ValueError(f"no settlement for payment rail {payment_ref.rail!r}")
    rs.record_settlement({
        "session_id": resource_id,
        "winner_id": creator_id,
        "outcome_type": outcome_type,
        "status": "settled",
        "total_price_cents": amount_cents,
        "platform_fee_cents": platform_fee,
        "winner_payout_cents": creator_payout,
        "platform_fee_bps": platform_fee_bps,
        "payment_intent_ids": [payment_ref.reference] + ([payment_ref.fee_reference] if payment_ref.fee_reference else []),
        "transfer_id": transfer_id,
        "transfer_status": transfer_status,
        "payer_id": payer_id,
        "rail": payment_ref.rail,
    })


def _settlement_exists(dedupe_key: str) -> bool:
    """P50: has this exact (resource, payer, payment) settlement already been
    recorded? `settlements.dedupe_key` is UNIQUE (see
    `_migrate_settlement_dedupe_key`) and `record_settlement()` is the last
    statement of `_settle_access_payment()`, so the row's presence is a durable
    "that purchase finished" flag rather than an inference from other state.
    """
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute(
            "SELECT 1 FROM settlements WHERE dedupe_key = ? LIMIT 1", (dedupe_key,)
        ).fetchone() is not None
