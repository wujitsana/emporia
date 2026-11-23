"""The rail seam: what a payment rail is, and the one place the relay looks them up.

A rail is one way to be paid straight to the payee: x402 `exact` on EVM, x402 `exact` on Solana, Tempo. Each
one is a class that holds four things, and nothing else in the relay names the rail:

  * `id`: its name (`x402-exact-evm`);
  * `offer()`: what it adds to a 402 (its part of the challenge, or nothing);
  * `verify()`: what it does with the credential a payer sends back (check it, settle it, answer with the
    `PaymentRef` or a refusal);
  * `tag`: the word the payment is recorded under (`payments.RAIL_X402`, `RAIL_TEMPO`), so
    `payments.KNOWN_RAILS` is just the tags of what is registered.

Adding a rail is one new class, registered once, in a new module of this package (and one line in `_load`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Offer:
    """One rail's part of a 402: the object under its `slot` in the body, the headers it sets, and any
    other keys it puts in the body next to it (x402's `terms`)."""

    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)


@dataclass
class RailContext:
    """What the paid route knows when it asks for money: who pays whom, how much, for what. The funnel
    (`relay_server._verify_and_confirm_payment`) builds one and hands it to every rail.

    `registry` is the relay's agent registry (the payee's wallets, accept list and signed statement);
    `relay_secret` reads the relay's own signing secret."""

    request: Any
    agent_id: str
    creator_id: str | None
    amount_cents: int
    currency: str
    resource_type: str
    resource_id: str
    challenge_resource: str
    challenge_message: str
    x402_split: bool
    registry: Any
    relay_secret: Callable[[], bytes]

    @property
    def fee_cents(self) -> int:
        """The relay's fee on this entry (0 unless it is a split one with a fee address)."""
        from emporia import fees
        return fees.fee_cents(self.amount_cents) if self.x402_split else 0

    @property
    def creator_cents(self) -> int:
        return self.amount_cents - self.fee_cents

    def decline(self, message: str, *, omit: tuple[str, ...] = (), declined: tuple[str, str] | None = None,
                offers: dict[str, Offer] | None = None):
        """The 402 that answers a credential this relay will not take (see `challenge_response`)."""
        return challenge_response(self, message, omit=omit, declined=declined, offers=offers)


class Rail:
    """One payment rail. Subclass it, set the class attributes, override `offer` and `verify`, register it."""

    id: str                 #: the rail's name, unique in the registry
    tag: str                #: how a payment made on it is recorded (becomes a member of `KNOWN_RAILS`)
    slot: str               #: the key of its offer in the 402 body; rails sharing a slot share one offer
    header: str             #: the request header that carries its credential
    offer_order = 0         #: where its offer comes in the 402 (low first)
    claim_order = 0         #: which rail reads a credential first when a request carries several (low first)
    payee_in_offer = False  #: whether its offer repeats the payee's signed statement

    def offer(self, ctx: RailContext) -> Offer | None:
        """This rail's part of the 402 for this request, or None when it has nothing to offer here."""
        raise NotImplementedError

    @classmethod
    def combine(cls, offers: list[Offer], ctx: RailContext) -> Offer:
        """The slot's single offer, when more than one rail of the slot made one. One rail: itself."""
        return offers[0]

    def claims(self, ctx: RailContext) -> bool:
        """Whether the request carries a credential for this rail."""
        return bool(ctx.request.headers.get(self.header))

    async def verify(self, ctx: RailContext) -> Any:
        """Check (and settle) the credential. Returns a `PaymentRef`, or the 402 `ctx.decline(...)` builds."""
        raise NotImplementedError


_RAILS: dict[str, Rail] = {}


def register(rail: Rail) -> Rail:
    if rail.id in _RAILS:
        raise ValueError(f"payment rail {rail.id!r} is already registered")
    _RAILS[rail.id] = rail
    return rail


def _load() -> None:
    """Import the rails that ship here (each registers itself on import)."""
    from emporia.rails import tempo, x402  # noqa: F401


def all_rails() -> list[Rail]:
    """Every registered rail, in the order their offers appear."""
    _load()
    return sorted(_RAILS.values(), key=lambda r: r.offer_order)


def tags() -> frozenset[str]:
    """The record tags of the registered rails: `payments.KNOWN_RAILS`."""
    return frozenset(r.tag for r in all_rails())


def slots() -> list[str]:
    """The body keys rails offer under, in the 402's order."""
    return list(dict.fromkeys(r.slot for r in all_rails()))


def rail_of_slot(slot: str) -> Rail:
    return next(r for r in all_rails() if r.slot == slot)


def claiming(ctx: RailContext) -> Rail | None:
    """The rail whose credential the request carries (the first by `claim_order`), or None."""
    return next((r for r in sorted(all_rails(), key=lambda r: r.claim_order) if r.claims(ctx)), None)


def build_offers(ctx: RailContext, only: str | None = None, omit: tuple[str, ...] = ()) -> dict[str, Offer]:
    """{slot: offer} of everything the rails offer for this request, in the 402's order (`only`: one slot;
    `omit`: slots not built)."""
    made: dict[str, list[tuple[Rail, Offer]]] = {}
    for rail in all_rails():
        if rail.slot in omit or (only is not None and rail.slot != only):
            continue
        if (offer := rail.offer(ctx)) is not None:
            made.setdefault(rail.slot, []).append((rail, offer))
    return {slot: pairs[0][0].combine([o for _, o in pairs], ctx) for slot, pairs in made.items()}


def payee_accepts(registry: Any, creator_id: str | None, network: str) -> bool:
    """Whether the payee takes payment on `network`: always when it never chose, else only when it listed it."""
    accepted = registry.get_accepts_networks(creator_id) if creator_id else None
    return accepted is None or network in accepted


def challenge_response(ctx: RailContext, message: str, *, omit: tuple[str, ...] = (),
                       declined: tuple[str, str] | None = None, offers: dict[str, Offer] | None = None):
    """The 402: what the rails offer for this request (less the slots in `omit`), who is paid in the payee's own
    signed words, and, when a credential was turned away, `declined` = (rail tag, reason) at the place the
    refused rail's offer would have been, machine-readable so a payer can tell "do not retry this rail" from
    "retry with a signed payload". `offers`: already built, when the caller has them."""
    from fastapi.responses import JSONResponse
    offers = (build_offers(ctx, omit=omit) if offers is None
              else {s: o for s, o in offers.items() if s not in omit})
    content: dict[str, Any] = {
        "error": "payment_required", "message": message, "amount_cents": ctx.amount_cents,
        "resource": ctx.challenge_resource, "protocol": "emporia:v1",
    }
    headers: dict[str, str] = {}
    for slot in slots():
        if offer := offers.get(slot):
            content[slot] = offer.body
            content.update(offer.extras)
            headers.update(offer.headers)
        if declined and rail_of_slot(slot).tag == declined[0] and "declined" not in content:
            content["declined"] = {"rail": declined[0], "reason": declined[1]}
    if offers and ctx.creator_id:
        payee = ctx.registry.payee_statement(ctx.creator_id)     # P262: who is paid, the payer checks it
        content["payee"] = payee
        for slot in offers:
            if rail_of_slot(slot).payee_in_offer:
                offers[slot].body["payee"] = payee
    return JSONResponse(status_code=402, content=content, headers=headers)
