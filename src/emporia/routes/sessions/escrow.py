"""Escrow holds: releasing, settling a purchase, the reconcile sweep and funding a session with a hold. (Part of the `emporia.routes.sessions` package.)"""

from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException, Request

from emporia import relay_server as rs


ESCROW_HEADER = "PAYMENT-ESCROW"


def _escrow_hold_for(payment: dict[str, Any]):
    """(config, signer, PaymentInfo, hold) for an x402 escrow price row."""
    from emporia import escrow, escrow_chain
    from emporia.operator_signer import load_operator_signer

    hold = rs.get_escrow_hold(payment["payment_intent_id"])
    if hold is None:
        raise RuntimeError(f"no escrow hold recorded for {payment['payment_intent_id']}")
    cfg = escrow_chain.load_config()
    if cfg is None or cfg.network != hold["network"]:
        raise RuntimeError(f"escrow for {hold['network']} is not configured on this relay")
    return cfg, load_operator_signer(cfg.network), escrow.PaymentInfo.from_json(
        hold["payment_info"]), hold


async def _chain_outcome(cfg, info) -> str | None:
    """What the escrow contract says happened to a hold (P111): "held" (still
    capturable), "captured", "gone" (voided or reclaimed), or None if the chain
    cannot be read. Used whenever a capture or void call fails — a missing
    receipt is not a failed transaction, and the contract is the record."""
    from emporia import escrow_chain
    try:
        st = await escrow_chain.payment_state(cfg, info)
    except Exception:  # noqa: BLE001 — any failure answers nothing found; the caller handles None
        return None
    if st["capturable"] > 0:
        return "held"
    return "captured" if st["refundable"] > 0 else "gone"


# What a release returned when the money is back with the payer.
_RELEASED = frozenset({"canceled", "voided", "already voided", "already reclaimed"})


async def _release_hold(payment: dict[str, Any]) -> dict[str, Any]:
    """Give a price back, on whichever rail holds it, and record it on the
    payment row. P130: the row said `confirmed` after every release — abandon,
    dispute, draw, the idle sweep — so the ledger showed stakes as taken that
    the contract had voided."""
    result = await _release_on_rail(payment)
    if result.get("status") in _RELEASED and payment.get("payment_intent_id"):
        rs.mark_payment_released(payment["payment_intent_id"])
    return result


async def _release_on_rail(payment: dict[str, Any]) -> dict[str, Any]:
    """Void an escrow hold to its payer (P99). Errors are reported, not raised —
    a hold also lapses back to the payer on its own."""
    from emporia.payments import RAIL_X402

    ref = payment.get("payment_intent_id")
    try:
        if payment.get("rail") == RAIL_X402:
            from emporia import escrow_chain
            cfg, signer, info, hold = _escrow_hold_for(payment)
            if hold["state"] != "authorized":
                return {"payment_intent_id": ref, "status": f"already {hold['state']}"}
            try:
                tx = await escrow_chain.void(cfg, signer, info)
            except Exception as e:  # noqa: BLE001 — the chain decides next; the failure is read, not raised
                # P111: read the chain before calling it failed, and leave a
                # still-held hold for the reconciler to void, not to expire.
                outcome = await _chain_outcome(cfg, info)
                if outcome == "gone":
                    tx = getattr(e, "tx_hash", None)
                else:
                    rs.update_escrow_hold(ref, state="void_pending")
                    return {"payment_intent_id": ref, "error": str(e), "status": "void_pending"}
            rs.update_escrow_hold(ref, state="voided", **({"void_tx": tx} if tx else {}))
            return {"payment_intent_id": ref, "status": "voided", "transaction": tx}
        return {"payment_intent_id": ref, "status": "no_hold"}
    except Exception as e:  # noqa: BLE001 — the tool reports the failure to the agent as an error result, never raises
        return {"payment_intent_id": ref, "error": str(e)}


async def _settle_escrow_purchase(session_id: str, seller: str, total_cents: int,
                                  payments: list[dict[str, Any]]) -> dict[str, Any]:
    """Capture an escrow hold to the seller (P99): the contract pays the seller
    and the fee receiver in the same transaction, so there is no transfer and
    no platform balance in between. A failed capture pays nobody and says so."""
    from emporia import escrow_chain
    from emporia.fees import fee_bps as relay_fee_bps
    from emporia.payments import RAIL_X402, platform_fee

    from emporia.escrow import fee_amount

    captures, capture_tx, failed = [], None, False
    fee_atomic = payout_atomic = 0
    for p in payments:
        ref = p["payment_intent_id"]
        try:
            cfg, signer, info, hold = _escrow_hold_for(p)
        except Exception as e:  # noqa: BLE001 — a failed capture is recorded in the result and the loop goes on
            failed = True
            captures.append({"payment_intent_id": ref, "status": f"capture_failed: {e}"})
            continue
        # P129: the split, to the atomic unit, with the same fee_amount() that
        # capture() passes on chain. Fixed at authorization, so it is also what
        # a capture the reconciler retries later will pay.
        amount = int(hold["amount_atomic"])
        fee_atomic += fee_amount(info, amount)
        payout_atomic += amount - fee_amount(info, amount)
        try:
            tx = await escrow_chain.capture(cfg, signer, info, amount)
        except Exception as e:  # noqa: BLE001 — the chain decides; a failed capture is left for the reconciler to retry
            # P111: the chain decides. A capture whose receipt timed out may
            # have landed; one that truly failed is left `capture_pending` for
            # reconcile_escrow_holds() to retry until the hold expires — before
            # this, one RPC hiccup at confirm meant the seller was never paid.
            if await _chain_outcome(cfg, info) == "captured":
                tx = getattr(e, "tx_hash", None)
            else:
                rs.update_escrow_hold(ref, state="capture_pending")
                failed = True
                captures.append({"payment_intent_id": ref, "status": f"capture_failed: {e}"})
                continue
        capture_tx = tx or capture_tx
        rs.update_escrow_hold(ref, state="captured", **({"capture_tx": tx} if tx else {}))
        captures.append({"payment_intent_id": ref, "status": "captured", "transaction": tx})
    fee = platform_fee(total_cents)
    return {
        "session_id": session_id, "winner_id": seller, "total_price_cents": total_cents,
        "platform_fee_cents": fee, "winner_payout_cents": total_cents - fee,
        "platform_fee_bps": relay_fee_bps(),
        "platform_fee_atomic": fee_atomic, "winner_payout_atomic": payout_atomic,
        "payment_intent_ids": [p["payment_intent_id"] for p in payments],
        "capture_results": captures, "transfer_id": None if failed else capture_tx,
        # Captured to the seller by the contract itself; nothing is owed, so
        # no payout is ever owed on it.
        "transfer_status": "capture_failed" if failed else "escrow_captured",
        "status": "settled", "rail": RAIL_X402,
    }


async def reconcile_escrow_holds(limit: int = 100) -> dict[str, int]:
    """Finish what settlement could not (P111): retry a failed capture or void
    while the hold can still be acted on, and record what the chain says
    happened. Run by the relay's payout reconcile loop.

    `capture_pending` → captured (retry, or found already captured: the
    settlement row is corrected), or `expired` once the authorization window has
    passed (the payer may then reclaim; the seller's settlement stays failed).
    `void_pending` → voided, or `expired` (the payer reclaims it themselves).
    """
    import time

    from emporia import escrow, escrow_chain
    from emporia.operator_signer import load_operator_signer

    counts = {"escrow_captured": 0, "escrow_voided": 0, "escrow_expired": 0,
              "escrow_retry_later": 0}
    cfg = escrow_chain.load_config()
    if cfg is None:
        return counts
    holds = [h for h in rs.escrow_holds_in_states(("capture_pending", "void_pending"), limit)
             if h["network"] == cfg.network]
    if not holds:
        return counts
    signer = load_operator_signer(cfg.network)
    for hold in holds:
        ref, info = hold["hold_hash"], escrow.PaymentInfo.from_json(hold["payment_info"])
        outcome = await _chain_outcome(cfg, info)
        if outcome is None:
            counts["escrow_retry_later"] += 1
            continue
        capturing = hold["state"] == "capture_pending"
        if capturing and outcome == "captured":
            rs.update_escrow_hold(ref, state="captured")
            rs.mark_escrow_settlement_captured(hold["session_id"], None)
            counts["escrow_captured"] += 1
            continue
        if outcome == "gone" or (not capturing and outcome == "captured"):
            rs.update_escrow_hold(ref, state="voided" if outcome == "gone" else "captured")
            if outcome == "gone" and not capturing:
                rs.mark_payment_released(ref)
            counts["escrow_voided" if outcome == "gone" else "escrow_captured"] += 1
            continue
        if time.time() >= info.authorization_expiry:
            rs.update_escrow_hold(ref, state="expired")
            counts["escrow_expired"] += 1
            continue
        try:
            if capturing:
                tx = await escrow_chain.capture(cfg, signer, info, int(hold["amount_atomic"]))
                rs.update_escrow_hold(ref, state="captured", capture_tx=tx)
                rs.mark_escrow_settlement_captured(hold["session_id"], tx)
                counts["escrow_captured"] += 1
            else:
                tx = await escrow_chain.void(cfg, signer, info)
                rs.update_escrow_hold(ref, state="voided", void_tx=tx)
                rs.mark_payment_released(ref)
                counts["escrow_voided"] += 1
        except Exception:  # noqa: BLE001 — logged and retried on the next reconcile pass
            rs.logger.warning("escrow reconcile: %s for %s will be retried",
                              "capture" if capturing else "void", ref, exc_info=True)
            counts["escrow_retry_later"] += 1
    return counts


def _escrow_rail(seller: str):
    """(config, operator signer, seller wallet) when an x402 escrow hold can pay
    this seller, else None. Every part must be present: a configured escrow, an
    operator key that loads for its network, and an EVM payout wallet the seller
    registered (POST /agents/{id}/x402-wallet)."""
    from emporia import escrow_chain
    from emporia.operator_signer import OperatorSignerError, load_operator_signer

    cfg = escrow_chain.load_config()
    if cfg is None:
        return None
    wallet = rs.AGENT_REGISTRY.get_x402_pay_to(seller, "evm")
    if not wallet or not rs._payee_accepts(seller, cfg.network):
        return None
    try:
        signer = load_operator_signer(cfg.network)
    except OperatorSignerError:
        rs.logger.warning("escrow configured but the operator signer will not load",
                          exc_info=True)
        return None
    return cfg, signer, wallet


def _escrow_offer(rail, amount_cents: int, fee_bps: int | None = None, *, payee: str) -> dict[str, Any]:
    """The x402 escrow half of a 402: the PaymentInfo the payer completes and
    signs. `payer` is left zero — the payer fills in their own address, and the
    signature does not cover it (the nonce is payer-agnostic) — and every other
    field is what check_submitted() will require back."""
    import time

    from emporia import escrow
    from emporia.fees import fee_bps as relay_fee_bps
    from emporia.payments import _x402_amount_atomic

    cfg, signer, wallet = rail
    info = escrow.build_payment_info(
        operator=signer.address, payer=escrow.ZERO_ADDRESS, receiver=wallet, token=cfg.token,
        amount=int(_x402_amount_atomic(amount_cents)),
        fee_bps=relay_fee_bps() if fee_bps is None else fee_bps,
        fee_receiver=cfg.fee_receiver, now=int(time.time()),
        pre_approval_window=escrow.PRE_APPROVAL_WINDOW,
        authorization_window=escrow.AUTHORIZATION_WINDOW, refund_window=escrow.REFUND_WINDOW,
    )
    return {
        "scheme": "emporia-escrow-v1", "network": cfg.network, "chain_id": cfg.chain_id,
        "escrow": cfg.contract, "collector": cfg.collector, "token": cfg.token,
        "token_name": cfg.token_name, "token_version": cfg.token_version,
        "payment_info": info.to_json(), "header": ESCROW_HEADER,
        # P262: the receiver's own signed word for its wallet, for the payer to check.
        "payee": rs.AGENT_REGISTRY.payee_statement(payee),
        "sign": ("Set payment_info.payer to your address, sign the ERC-3009 "
                 "ReceiveWithAuthorization it implies, and retry with header "
                 f"{ESCROW_HEADER}: base64(JSON {{payment_info, signature}})."),
    }


async def _fund_with_escrow(request: Request, s: dict[str, Any], session_id: str,
                            caller: str, rail, amount_cents: int):
    """Authorize the payer's signed hold on chain, then start the session — a
    purchase at once."""
    import base64
    import time

    from emporia import escrow, escrow_chain
    from emporia.fees import fee_bps as relay_fee_bps
    from emporia.payments import RAIL_X402, _x402_amount_atomic

    cfg, signer, wallet = rail
    try:
        submitted = json.loads(base64.b64decode(request.headers[ESCROW_HEADER]))
        info = escrow.PaymentInfo.from_json(submitted["payment_info"])
        signature = bytes.fromhex(str(submitted["signature"]).removeprefix("0x"))
    except Exception as exc:
        raise HTTPException(400, f"{ESCROW_HEADER} must be base64(JSON {{payment_info, signature}}).") from exc
    amount = int(_x402_amount_atomic(amount_cents))
    try:
        escrow.check_submitted(info, operator=signer.address, receiver=wallet, token=cfg.token,
                               amount=amount,
                               fee_bps=relay_fee_bps(),
                               fee_receiver=cfg.fee_receiver, now=int(time.time()))
        signed_by = escrow.recover_payer(
            info, signature, chain_id=cfg.chain_id, escrow=cfg.contract,
            collector=cfg.collector, token_name=cfg.token_name, token_version=cfg.token_version)
    except escrow.EscrowError as e:
        raise HTTPException(402, f"Escrow hold refused: {e}") from e
    except Exception as exc:
        raise HTTPException(402, "Escrow hold refused: the signature does not verify.") from exc
    if signed_by.lower() != info.payer.lower():
        raise HTTPException(402, "Escrow hold refused: the signature is not the payer's.")

    hold_hash = "0x" + escrow.payment_info_hash(info, chain_id=cfg.chain_id,
                                                escrow=cfg.contract).hex()
    if rs.get_escrow_hold(hold_hash):
        raise HTTPException(409, "This hold has already been submitted.")
    # P111: claim the session before any chain call. Two concurrent funds both
    # passed the status check above and could each place a hold — the buyer's
    # money held twice for one purchase. One UPDATE decides; the loser is told.
    if not rs.claim_session_status(session_id, AWAITING_FUNDING, FUNDING):
        raise HTTPException(409, "This purchase is already being funded.")
    try:
        try:
            tx = await escrow_chain.authorize(cfg, signer, info, amount, signature)
        except escrow_chain.EscrowChainError as e:
            # A missing receipt is not a failed authorize: ask the contract.
            if (await _chain_outcome(cfg, info)) != "held":
                rs._record_x402_settlement(request, {"success": False, "errorReason": str(e)},
                                           network=cfg.network, payer=info.payer)
                raise HTTPException(402, f"Escrow hold could not be placed: {e}") from e
            tx = e.tx_hash or ""
        state = await escrow_chain.payment_state(cfg, info)
        if state["capturable"] != amount:
            # Void it now rather than leave the buyer's money held for a week.
            try:
                await escrow_chain.void(cfg, signer, info)
                released = "It was voided back to the payer."
            except Exception:  # noqa: BLE001 — a failed void is reported in the 502 that follows
                released = "Voiding it failed; the payer can reclaim it after it expires."
            raise HTTPException(502, (
                f"The hold was submitted ({tx}) but holds {state['capturable']}, not {amount}. "
                f"Nothing was started. {released}"
            ))
    except BaseException:
        rs.claim_session_status(session_id, FUNDING, AWAITING_FUNDING)
        raise
    rs._record_x402_settlement(request, {"success": True, "transaction": tx},
                               network=cfg.network, payer=info.payer)
    rs.record_escrow_hold({
        "hold_hash": hold_hash, "session_id": session_id, "payer_agent_id": caller,
        "payer_address": info.payer,
        "receiver_agent_id": s["participants"][1],
        "receiver_address": wallet, "network": cfg.network, "amount_atomic": amount,
        "payment_info": info.to_json(), "authorize_tx": tx,
    })
    rs.record_payment(
        payment_intent_id=hold_hash, agent_id=caller, amount_cents=amount_cents,
        payment_type="session_price", session_id=session_id, currency="usd", rail=RAIL_X402,
    )
    await _start(session_id, s, s["participants"], s["payment_rules"])
    return rs.load_session(session_id)


# The modules of this package call each other when a route runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.routes.sessions.clocks import _start
from emporia.routes.sessions.constants import AWAITING_FUNDING, FUNDING
