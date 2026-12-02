"""The signer of 2.1.2 against a 2.1.1 plugin: the calls that still exist work, the two it no longer has answer plainly.

A 2.1.1 plugin reaches the signer through `signer_client.Client` (unchanged in 2.1.2): `GET /v1/wallet`,
`GET /v1/identity`, `POST /v1/x402`, `POST /v1/tempo`, `POST /v1/sign`, `POST /v1/open`. 2.1.2's signer dropped
`POST /v1/escrow` and `POST /v1/reclaim` (listed in tests/fixtures/api_removals_2.1.2.json) and its MetaMask back end signs
only the typed data x402 uses. Reverse direction (a 2.1.2 plugin against a 2.1.1 signer): the plugin makes the same
calls as above and no others, so it works against the older signer."""
from __future__ import annotations

import pytest

from emporia import agent_wallet, signer_backends, signer_client
from tests.test_signer import AGENT, _challenge_for, held  # noqa: F401 (the fixture)


def test_the_calls_a_2_1_1_plugin_still_makes_work(held):  # noqa: F811
    account, app = held
    client = signer_client.Client.from_env()
    assert client.wallet(fresh=True)["address"] == account.address
    assert agent_wallet.sign_exact(AGENT, _challenge_for(250))
    # the signer's own routes, by their paths
    headers = client._headers()
    assert app.get("/v1/wallet", headers=headers).status_code == 200
    assert app.get("/health").status_code == 200


@pytest.mark.parametrize("path", ["/v1/escrow", "/v1/reclaim"])
def test_the_two_removed_signer_routes_answer_a_plain_refusal(held, path):  # noqa: F811
    _, app = held
    headers = signer_client.Client.from_env()._headers()
    r = app.post(path, json={"offer": {}, "expected_amount": 1, "hold": {}}, headers=headers)
    assert r.status_code in (404, 405)
    assert r.headers["content-type"].startswith("application/json") and "detail" in r.json()


def test_the_metamask_back_end_signs_only_what_x402_uses():
    assert signer_backends.MM_PRIMARY_TYPES == ("TransferWithAuthorization",)
