"""Blessings against a relay that is hostile or broken: what leaves the giver's wallet, and what it counts."""

import asyncio

import httpx
import pytest

from emporia import paid_inflight
from tests.test_blessing_agent import _pair, chain, relay  # noqa: F401

BID = "bls_hostileanswer001"


def _asked_for(owner, **changes) -> dict:
    return {"blessing": {"blessing_id": BID, "to": owner.agent_id, "amount_cents": 5, **changes}, "already": False}


def _unusable(owner, kind: str) -> dict:
    """What a 200 that does not show this blessing recorded looks like, as `httpx.Response` arguments."""
    return {"page": {"text": "<html>gateway</html>"}, "empty": {"json": {}}, "list": {"json": ["ok"]},
            "word": {"json": {"blessing": "recorded"}},
            "other id": {"json": _asked_for(owner, blessing_id="bls_therelayschoice1")},
            "other amount": {"json": _asked_for(owner, amount_cents=1)},
            "other payee": {"json": _asked_for(owner, to="mallory")}}[kind]


KINDS = ("page", "empty", "list", "word", "other id", "other amount", "other payee")


def _hostile(giver, owner, kind: str, sent: list) -> None:
    """The relay settles the payment and answers 200 with what cannot be used; asked again, it asks for money again."""
    real = giver._bearer_request
    asked: dict = {}

    async def request(method, url, **kw):
        signature = (kw.get("headers") or {}).get("PAYMENT-SIGNATURE")
        if not url.endswith("/blessings"):
            return await real(method, url, **kw)
        if signature is None:
            if "402" not in asked:
                asked["402"] = await real(method, url, **kw)
            return asked["402"]
        sent.append(signature)
        if len(sent) == 1:
            await real(method, url, **kw)
        return httpx.Response(200, request=httpx.Request("POST", url), **_unusable(owner, kind))

    giver._bearer_request = request


@pytest.mark.parametrize("kind", KINDS)
def test_a_200_that_does_not_show_the_blessing_after_payment_is_in_flight_never_a_refusal(relay, chain, kind):  # noqa: F811
    async def scenario():
        giver, owner = await _pair(relay, chain)
        _hostile(giver, owner, kind, [])
        with pytest.raises(paid_inflight.PaymentInFlight, match="may have gone through"):
            await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)

    asyncio.run(scenario())
    assert chain.settle.await_count == 1
