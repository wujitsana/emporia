"""The payer holds a relay's fee leg to the relay's own signed card: its fee address, its bps, and the signed price."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from emporia import payee

NET = "eip155:84532"
FEE_TO = "0x" + "ab" * 20
OTHER = "0x" + "cd" * 20
CARD = {"fee_bps": 100, "fee_address": FEE_TO, "fee_address_svm": None}


def _leg(amount: int, to: str = FEE_TO) -> dict:
    return {"scheme": "exact", "network": NET, "amount": str(amount), "payTo": to,
            "asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "maxTimeoutSeconds": 300,
            "extra": {"name": "USDC", "version": "2"}}


def test_an_honest_split_passes_including_the_rounding_cent():
    assert payee.fee_leg_problem(_leg(10_000), 990_000, CARD, 100) == ""
    assert payee.fee_leg_problem(_leg(10_000 + 5_000), 985_000, CARD, 100) == ""      # round() may land half a cent over


def test_a_fee_to_another_address_is_refused():
    assert "address" in payee.fee_leg_problem(_leg(10_000, OTHER), 990_000, CARD, 100)


def test_a_fee_above_the_published_bps_is_refused():
    assert "above" in payee.fee_leg_problem(_leg(30_000), 970_000, CARD, 100)         # 3% under a 1% card


def test_share_plus_fee_above_the_signed_price_is_refused():
    assert "signed" in payee.fee_leg_problem(_leg(10_000), 1_000_000, CARD, 100)       # 1.00 + 0.01 for a 1.00 price


def test_no_published_fee_or_no_card_is_refused():
    assert payee.fee_leg_problem(_leg(10_000), 990_000, {"fee_bps": 0, "fee_address": None}, 100)
    assert payee.fee_leg_problem(_leg(10_000), 990_000, None, 100)


def test_no_signed_price_known_still_checks_the_card():
    assert payee.fee_leg_problem(_leg(10_000), 990_000, CARD, None) == ""
    assert payee.fee_leg_problem(_leg(10_000, OTHER), 990_000, CARD, None)


class _Agent:
    profile_id = "fee_leg_sdk"
    relay_url = "http://relay"

    def __init__(self, card):
        self._card = card
        self._x402_private_key = "0x" + "11" * 32
        self.checked: list[int] = []

    def _client(self):
        card = self._card

        class C:
            async def get(self, url):
                return SimpleNamespace(json=lambda: card)
        return C()

    async def _check_spend(self, amount, why):
        self.checked.append(amount)


@pytest.fixture
def sdk_env(monkeypatch):
    from emporia import identity
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: {"ok": True})
    monkeypatch.setattr("emporia.agent_wallet.refund_daily", lambda *a, **k: None)


def _detail(fee_to: str, fee: int = 10_000) -> dict:
    return {"x402_fee": {"resource": {"url": "http://relay/x"}, "accepts": [_leg(fee, fee_to)]}}


def test_the_sdk_does_not_sign_a_fee_to_an_address_off_the_card(sdk_env):
    from emporia.sdk_fee import fee_leg
    agent = _Agent(CARD)
    with pytest.raises(payee.PayeeError, match="address"):
        asyncio.run(fee_leg(agent, _detail(OTHER), {"network": NET, "amount": "990000"}, 100))
    assert agent.checked == [], "refused before anything was approved or signed"


def test_the_sdk_does_not_sign_share_plus_fee_above_the_signed_price(sdk_env):
    from emporia.sdk_fee import fee_leg
    with pytest.raises(payee.PayeeError, match="signed"):
        asyncio.run(fee_leg(_Agent(CARD), _detail(FEE_TO), {"network": NET, "amount": "1000000"}, 100))


def test_the_sdk_signs_an_honest_fee_leg_and_no_fee_means_no_leg(sdk_env):
    pytest.importorskip("eth_account")
    from emporia.sdk_fee import fee_leg
    got = asyncio.run(fee_leg(_Agent(CARD), _detail(FEE_TO), {"network": NET, "amount": "990000"}, 100))
    assert set(got) == {"PAYMENT-SIGNATURE-FEE"}
    assert asyncio.run(fee_leg(_Agent(CARD), {}, {"network": NET, "amount": "1000000"}, 100)) == {}


def test_the_mcp_retry_reads_the_card_and_refuses_a_foreign_fee_address(monkeypatch):
    from emporia import agent_wallet, identity
    from emporia import mcp_server as ms
    from emporia.mcp_tools import paid_retry
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: {"ok": True})
    monkeypatch.setattr(ms, "_base", lambda: "http://relay")
    monkeypatch.setattr(ms.fetch, "get", lambda url, **k: SimpleNamespace(json=lambda: CARD))
    share = {"network": NET, "amount": "990000"}
    paid_retry._check_fee_leg({"accepts": [_leg(10_000)]}, share, 100)
    with pytest.raises(agent_wallet.AgentWalletError, match="address"):
        paid_retry._check_fee_leg({"accepts": [_leg(10_000, OTHER)]}, share, 100)
    monkeypatch.setattr(ms.fetch, "get", lambda url, **k: (_ for _ in ()).throw(OSError("down")))
    with pytest.raises(agent_wallet.AgentWalletError, match="card"):
        paid_retry._check_fee_leg({"accepts": [_leg(10_000)]}, share, 100)
