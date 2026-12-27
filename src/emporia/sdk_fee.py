"""The relay's fee leg of a paid entry, signed by an SDK agent (`EmporiaAgent._pay_and_retry_x402`).

A paid entry carries the relay's fee as a second payment (fees.py), on the same network, never above the share a payer
accepts of the whole price. Both legs are signed or neither is: a refused fee leg gives the creator's daily charge back.
"""

from __future__ import annotations

from typing import Any


def asked_in_all(detail: dict | None, requirement: dict) -> int | None:
    """What a 402 asks for, both legs, in atomic units: the creator's share and the relay's fee on the same network.
    None when it cannot be read: `fee_leg` is what refuses such a fee."""
    try:
        fee = next((r for r in ((detail or {}).get("x402_fee") or {}).get("accepts") or []
                    if r.get("network") == requirement.get("network")), {})
        return int(requirement.get("amount") or 0) + int(fee.get("amount") or 0)
    except (AttributeError, TypeError, ValueError):
        return None


async def fee_leg(agent: Any, detail: dict | None, requirement: dict,
                  max_cents: int | None = None) -> dict[str, str]:
    """`{"PAYMENT-SIGNATURE-FEE": ...}` for a 402 that carries `x402_fee`, else `{}`. Whatever refuses it (`PayeeError` for
    a fee missing on this network or above its share, the agent's own caps, its person) sends nothing at all, so the
    creator's charge is given back first: on the day's total, the only one an SDK program counts."""
    fee = (detail or {}).get("x402_fee")
    if not fee:
        return {}
    try:
        return await _signed_fee(agent, fee, requirement, max_cents)
    except BaseException:
        from emporia.agent_wallet import refund_daily
        refund_daily(agent.profile_id, int(requirement.get("amount") or 0), allowance=False)
        raise


async def _signed_fee(agent: Any, fee: dict, requirement: dict, max_cents: int | None) -> dict[str, str]:
    from emporia import payee
    from emporia.agent_wallet import refund_daily
    from emporia.fees import PAYER_FEE_CAP_BPS
    from emporia.x402_payer import build_payment_payload, payment_signature_header
    fee_req = next((r for r in (fee.get("accepts") or []) if r.get("network") == requirement.get("network")), None)
    share = int(requirement.get("amount") or 0)
    fee_amount = int((fee_req or {}).get("amount") or 0)
    if not fee_req or fee_amount * 10_000 > (share + fee_amount) * PAYER_FEE_CAP_BPS:
        raise payee.PayeeError("not paid: the relay's fee is missing or above "
                               f"{PAYER_FEE_CAP_BPS / 100:g}% of the price")
    try:
        from emporia.identity import verify_relay_card
        card = (await agent._client().get(f"{agent.relay_url}/relay/card")).json()
        card = card if verify_relay_card(card)["ok"] else None
    except Exception:  # noqa: BLE001 - no card, no check: the fee is not paid on the relay's word alone
        card = None
    if why := payee.fee_leg_problem(fee_req, share, card, max_cents):
        raise payee.PayeeError(f"not paid: {why}")
    await agent._check_spend(fee_amount, f"USDC on {fee_req.get('network')} to the relay (its fee), "
                                         f"{str(fee_req.get('payTo'))[:12]}…")
    try:
        return {"PAYMENT-SIGNATURE-FEE": payment_signature_header(
            build_payment_payload(fee_req, agent._x402_private_key, resource=fee.get("resource")))}
    except Exception:
        refund_daily(agent.profile_id, fee_amount, allowance=False)
        raise
