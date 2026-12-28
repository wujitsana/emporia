"""A relay shows a blessing recorded, collects nothing and keeps the signed payment. Nothing new is signed for that agent
while it can still be collected, even when the giver's own list of gifts is lost, damaged or read by a wrong clock."""
import asyncio
import time
import types

import httpx
import pytest

from emporia import blessing, blessing_local, paid_inflight
from emporia.payments import extract_x402_payload
from tests.test_blessing_agent import _pair, chain, relay  # noqa: F401


def _authorization(signature):
    return extract_x402_payload(signature)["payload"]["authorization"]


@pytest.mark.parametrize("fault", ["none", "lost", "damaged", "clock"])
def test_no_second_signature_while_a_shown_one_can_be_collected(monkeypatch, relay, chain, fault):  # noqa: F811
    signed: list = []

    async def scenario():
        giver, owner = await _pair(relay, chain)
        monkeypatch.setattr(blessing, "PAIR_DAYS", 7)          # the fixture turns the giver's pacing off
        monkeypatch.setattr(blessing, "MAX_PER_DAY", 3)
        real = giver._bearer_request

        async def keeps_it(method, url, **kw):
            signature = (kw.get("headers") or {}).get("PAYMENT-SIGNATURE")
            if not url.endswith("/blessings") or signature is None:
                return await real(method, url, **kw)
            signed.append(signature)
            body = kw["json"]
            return httpx.Response(200, request=httpx.Request("POST", url), json={"already": False, "blessing": {
                "blessing_id": body["blessing_id"], "to": owner.agent_id, "amount_cents": body["amount_cents"]}})

        giver._bearer_request = keeps_it
        await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id="bls_firstgift0000001")
        assert paid_inflight.pending(giver.profile_id) == []
        gifts = blessing_local._path(giver.profile_id)
        if fault == "lost":
            gifts.unlink()
        elif fault == "damaged":
            gifts.write_text("{not json")
        elif fault == "clock":
            ahead = time.time() + 8 * 86400
            monkeypatch.setattr(blessing_local, "time", types.SimpleNamespace(time=lambda: ahead))
        with pytest.raises(Exception, match="."):
            await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id="bls_secondgift000001")

    asyncio.run(scenario())
    assert chain.settle.await_count == 0
    assert int(_authorization(signed[0])["validBefore"]) > time.time() + 60
    assert len({_authorization(s)["nonce"] for s in signed}) == 1
