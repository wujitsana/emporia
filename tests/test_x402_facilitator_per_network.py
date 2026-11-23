"""One facilitator URL per network: EMPORIA_X402_FACILITATOR_<NETWORK> over the shared EMPORIA_X402_FACILITATOR_URL."""
import asyncio
import json

import pytest

from emporia import payments

EVM, SVM = "eip155:84532", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
SVM_VAR = "EMPORIA_X402_FACILITATOR_SOLANA_ETWTRABZAYQ6IMFEYKOURU166VU2XQA1"


@pytest.fixture
def x402_env(monkeypatch):
    monkeypatch.setenv("EMPORIA_X402_ENABLED", "1")
    monkeypatch.setenv("EMPORIA_X402_NETWORKS", f"{EVM},{SVM}")
    monkeypatch.setenv("EMPORIA_X402_ASSET_EIP155_84532", "0xUSDC")
    monkeypatch.setenv("EMPORIA_X402_EXTRA_EIP155_84532", json.dumps({"name": "USDC", "version": "2"}))
    monkeypatch.setenv("EMPORIA_X402_ASSET_SOLANA_ETWTRABZAYQ6IMFEYKOURU166VU2XQA1", "mint")
    monkeypatch.delenv("EMPORIA_X402_FACILITATOR_URL", raising=False)
    monkeypatch.delenv(SVM_VAR, raising=False)


def test_the_shared_url_is_the_default_for_every_network(x402_env, monkeypatch):
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", "https://shared.test")
    assert payments._x402_facilitator_url() == "https://shared.test"
    assert payments._x402_facilitator_url(EVM) == payments._x402_facilitator_url(SVM) == "https://shared.test"


def test_a_network_with_its_own_url_uses_it(x402_env, monkeypatch):
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", "https://shared.test")
    monkeypatch.setenv(SVM_VAR, "https://svm.test ")
    assert payments._x402_facilitator_url(SVM) == "https://svm.test"
    assert payments._x402_facilitator_url(EVM) == "https://shared.test"
    assert payments._x402_facilitator_url() == "https://shared.test"


def test_per_network_urls_alone_enable_the_rail_and_offer_only_those_networks(x402_env, monkeypatch):
    assert not payments._x402_enabled()
    monkeypatch.setenv(SVM_VAR, "https://svm.test")
    assert payments._x402_enabled()
    built = payments.build_x402_challenge(100, "emporia:room:r", {EVM: "0xabc", SVM: "payee"})
    assert [a["network"] for a in built["body"]["accepts"]] == [SVM]


class _Posts:
    """Stands in for httpx.AsyncClient: records the URL it was asked to post to."""
    urls: list[str] = []

    def __init__(self, **kw): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, json):
        self.urls.append(url)

        class R:
            def raise_for_status(self): pass
            def json(self): return {"isValid": True, "success": True}
        return R()


def test_verify_and_settle_go_to_the_requirements_network(x402_env, monkeypatch):
    monkeypatch.setenv("EMPORIA_X402_FACILITATOR_URL", "https://shared.test/")
    monkeypatch.setenv(SVM_VAR, "https://svm.test")
    monkeypatch.setattr(payments.httpx, "AsyncClient", _Posts)
    _Posts.urls = []
    for network in (EVM, SVM):
        asyncio.run(payments.x402_verify_payment({}, {"network": network}))
        asyncio.run(payments.x402_settle_payment({}, {"network": network}))
    assert _Posts.urls == ["https://shared.test/verify", "https://shared.test/settle",
                           "https://svm.test/verify", "https://svm.test/settle"]
