"""x402 `exact` (USDC), on EVM and on Solana: one rail class per wallet family, one 402 offer between them.

The two rails offer under one slot (`x402`): each adds the networks of its family, and `combine` puts them in
the order the relay is configured with. A credential goes to the rail of its network's family; settling it
(the facilitator, the settle intent that makes an interrupted settle safe to retry) stays in
`relay_server._verify_x402_payment` for now, which this rail calls.
"""

from __future__ import annotations

from typing import Any

from emporia import fees, payments
from emporia.rails.base import Offer, Rail, RailContext, build_offers, register

FEE_HEADER = "PAYMENT-REQUIRED-FEE"
FEE_SIGNATURE_HEADER = "PAYMENT-SIGNATURE-FEE"
SIGNATURE_HEADER = "PAYMENT-SIGNATURE"


def pay_to_by_network(registry: Any, creator_id: str | None) -> dict[str, str]:
    """Which configured x402 networks this creator can receive on, and where. A network whose family the
    creator has no wallet for is left out (the relay never invents a wallet), and so is one the creator's own
    accept list leaves out. One registry read for wallets and accept list: this runs on every 402 challenge."""
    if not creator_id:
        return {}
    wallets, accepted = registry.get_x402_receive(creator_id)
    result = {n: wallets[f] for n in payments._x402_networks()
              if (f := payments.x402_network_family(n)) and wallets.get(f)}
    if accepted is not None:     # the payee's own choice of networks (POST /agents/{id}/accept-networks)
        result = {n: a for n, a in result.items() if n in accepted}
    return result


def fee_pay_to_by_network() -> dict[str, str]:
    """The relay's fee address on each configured network that has one."""
    found = fees.addresses()
    return {n: found[f] for n in payments._x402_networks() if (f := payments.x402_network_family(n)) in found}


def _fee_offer(ctx: RailContext) -> dict[str, Any] | None:
    if not ctx.fee_cents or not payments._x402_enabled():
        return None
    return payments.build_x402_challenge(ctx.fee_cents, ctx.challenge_resource, fee_pay_to_by_network(),
                                         currency=ctx.currency)


def combined_offer(ctx: RailContext) -> Offer | None:
    """What x402 offers for this exact request as a whole (both families), or None. The credential check and
    the 402's `x402` key read from this one answer, so they cannot disagree about whether x402 applies."""
    return build_offers(ctx, only="x402").get("x402")


class _X402Exact(Rail):
    slot = "x402"
    header = SIGNATURE_HEADER
    tag = payments.RAIL_X402
    claim_order = 1
    family: str
    reads_unknown_networks = False      # takes a credential whose network names no family

    def offer(self, ctx: RailContext) -> Offer | None:
        """The networks of this family the creator can be paid on (with a fee address too, when a fee applies:
        the fee is not optional, so a network it cannot be paid on is not offered)."""
        if not ctx.creator_id or not payments._x402_enabled():
            return None
        pay_to = {n: a for n, a in pay_to_by_network(ctx.registry, ctx.creator_id).items()
                  if payments.x402_network_family(n) == self.family}
        if ctx.fee_cents:
            fee_networks = fee_pay_to_by_network()
            pay_to = {n: a for n, a in pay_to.items() if n in fee_networks}
        built = payments.build_x402_challenge(ctx.creator_cents, ctx.challenge_resource, pay_to,
                                              currency=ctx.currency)
        return Offer(built["body"], built["headers"]) if built else None

    @classmethod
    def combine(cls, offers: list[Offer], ctx: RailContext) -> Offer:
        order = payments._x402_networks()
        accepts = sorted((a for o in offers for a in o.body["accepts"]), key=lambda a: order.index(a["network"]))
        built = payments.x402_payment_required(accepts, ctx.challenge_resource)
        headers, extras = dict(built["headers"]), {}
        if ctx.x402_split:
            # the fee, shown before any payment: who gets what, and the second payment's requirement
            extras["terms"] = fees.terms(ctx.amount_cents)
            if fee := _fee_offer(ctx):
                extras["x402_fee"] = fee["body"]
                headers[FEE_HEADER] = fee["headers"]["PAYMENT-REQUIRED"]
        return Offer(built["body"], headers, extras)

    def claims(self, ctx: RailContext) -> bool:
        payload = payments.extract_x402_payload(ctx.request.headers.get(self.header))
        if payload is None:
            return False
        accepted = payload.get("accepted")
        network = accepted.get("network") if isinstance(accepted, dict) else None
        family = payments.x402_network_family(network) if network else None
        return family == self.family or (family is None and self.reads_unknown_networks)

    async def verify(self, ctx: RailContext):
        from emporia import relay_server as rs
        payload = payments.extract_x402_payload(ctx.request.headers.get(self.header))
        offer = combined_offer(ctx)
        if offer and ctx.fee_cents:
            return await rs._pay_split_x402(
                ctx.request, payload, payments.extract_x402_payload(ctx.request.headers.get(FEE_SIGNATURE_HEADER)),
                creator_id=ctx.creator_id, creator_cents=ctx.creator_cents, fee_cents=ctx.fee_cents,
                currency=ctx.currency, challenge_resource=ctx.challenge_resource, payer_id=ctx.agent_id,
                resource_type=ctx.resource_type, resource_id=ctx.resource_id, fee_pay_to=fee_pay_to_by_network(),
                refuse=lambda why: ctx.decline(f"x402 payment declined: {why}. {ctx.challenge_message}",
                                               declined=(self.tag, "fee_payment")),
            )
        if offer:
            return await rs._verify_x402_payment(
                payload, creator_id=ctx.creator_id, amount_cents=ctx.amount_cents, currency=ctx.currency,
                challenge_resource=ctx.challenge_resource, payer_id=ctx.agent_id, resource_type=ctx.resource_type,
                resource_id=ctx.resource_id, request=ctx.request)
        code, reason = self._no_offer_reason(ctx)
        return ctx.decline(f"x402 payment declined: {reason}. {ctx.challenge_message}", omit=("x402",),
                           declined=(self.tag, code))

    @staticmethod
    def _no_offer_reason(ctx: RailContext) -> tuple[str, str]:
        """Why x402 offers nothing for this request: one of four distinct reasons, named as such."""
        from emporia import relay_server as rs
        if not payments._x402_enabled():
            return "x402_disabled", "x402 is not enabled on this relay"
        if ctx.currency != "usd":
            return ("currency_unsupported",
                    f"x402 only supports currency=usd on this relay (this resource is priced in {ctx.currency})")
        if not ctx.creator_id:
            return "route_unsupported", "this route has no x402 analogue (e.g. session escrow)"
        if problem := rs._accept_list_problem(ctx.creator_id):
            return "no_shared_network", problem
        return "no_payout_wallet", "no x402 payout wallet is registered for this resource"


class X402EvmRail(_X402Exact):
    id = "x402-exact-evm"
    family = "evm"
    offer_order = 0
    reads_unknown_networks = True


class X402SvmRail(_X402Exact):
    id = "x402-exact-svm"
    family = "svm"
    offer_order = 1


register(X402EvmRail())
register(X402SvmRail())
