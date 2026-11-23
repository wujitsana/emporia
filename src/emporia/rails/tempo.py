"""Tempo (P156): a stablecoin transfer with a memo, paid straight to the payee and read from its receipt."""

from __future__ import annotations

import asyncio

from emporia import payments, tempo
from emporia.rails.base import Offer, Rail, RailContext, payee_accepts, register


class TempoRail(Rail):
    id = "tempo"
    tag = payments.RAIL_TEMPO
    slot = "tempo"
    header = tempo.HEADER
    offer_order = 2
    claim_order = 0         # a Tempo credential is read before an x402 one when a request carries both
    payee_in_offer = True

    def _terms(self, ctx: RailContext):
        """(config, payee wallet) when this request can be paid on Tempo, else None. Config and currency are
        checked before any wallet read: a relay without Tempo makes no lookup (P4-1's rule)."""
        cfg = tempo.config()
        if not cfg or not ctx.creator_id or ctx.currency != "usd":
            return None
        wallet = ctx.registry.get_x402_pay_to(ctx.creator_id, "evm")
        if not wallet or not payee_accepts(ctx.registry, ctx.creator_id, cfg["network"]):
            return None
        return cfg, wallet

    def offer(self, ctx: RailContext) -> Offer | None:
        """A Tempo charge paid straight to the creator, or None."""
        terms = self._terms(ctx)
        if terms is None:
            return None
        cfg, wallet = terms
        return Offer(tempo.build_offer(amount_cents=ctx.amount_cents, resource=ctx.challenge_resource,
                                       recipient=wallet, payer_id=ctx.agent_id, secret=ctx.relay_secret(), cfg=cfg))

    async def verify(self, ctx: RailContext):
        """The payer chose Tempo: verify on chain, or decline plainly (the 402 then leaves x402 out)."""
        terms = self._terms(ctx)
        if terms is None:
            return ctx.decline(f"Tempo payment declined: not offered here. {ctx.challenge_message}", omit=("x402",))
        cfg, wallet = terms
        try:
            tx_hash = await asyncio.to_thread(
                tempo.verify, ctx.request.headers.get(self.header), payer_id=ctx.agent_id,
                resource=ctx.challenge_resource, amount_cents=ctx.amount_cents, recipient=wallet,
                secret=ctx.relay_secret(), cfg=cfg)
        except tempo.TempoError as e:
            return ctx.decline(f"Tempo payment not accepted: {e}. {ctx.challenge_message}", omit=("x402",))
        return payments.PaymentRef(reference=tx_hash, rail=self.tag)


register(TempoRail())
