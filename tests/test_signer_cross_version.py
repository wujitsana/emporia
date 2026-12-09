"""The signer of 2.1.2 against a 2.1.1 plugin: the calls that still exist work, the two it no longer has answer plainly.

A 2.1.1 plugin reaches the signer through `signer_client.Client` (unchanged in 2.1.2): `GET /v1/wallet`,
`GET /v1/identity`, `POST /v1/x402`, `POST /v1/tempo`, `POST /v1/sign`, `POST /v1/open`. 2.1.2's signer dropped
`POST /v1/escrow` and `POST /v1/reclaim` (listed in tests/fixtures/api_removals_2.1.2.json) and its MetaMask back end signs
only the typed data x402 uses. Reverse direction (a 2.1.2 plugin against a 2.1.1 signer): the plugin makes the same
calls as above and no others, so it works against the older signer.

A failed `POST /v1/tempo` answers 400 with `error` as before, plus `sent` and (when a transfer went out) `credential`.
A 2.1.1 plugin reads only `error`. Against a 2.1.1 signer, whose 400 has `error` alone, this release's plugin holds the
route for its person (tests/test_paid_inflight.py)."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from emporia import agent_wallet, signer_backends, signer_client, tempo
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


_TEMPO_OFFER = {"network": "eip155:42431", "request": {
    "amount": "1000000", "recipient": "0x" + "ab" * 20, "currency": "0x" + "cd" * 20,
    "methodDetails": {"chainId": 42431, "memo": "0x" + "11" * 32}}}


def _tempo_fails_with(error):
    def pay(aid, offer):
        raise error
    return patch.object(agent_wallet, "pay_tempo", pay)


def test_a_failed_tempo_call_names_its_transfer_and_a_2_1_1_plugin_reads_the_answer_as_before(held):  # noqa: F811
    """The signer broadcast and saw no receipt: its 400 keeps `error` (all a 2.1.1 plugin reads; any 400 of a Tempo
    call is 'may have sent' to it) and adds `sent` and `credential`, which this release's plugin keeps."""
    _, app = held
    client = signer_client.Client.from_env()
    late = tempo.TempoError("no receipt for 0xabc within 60s")
    late.credential = tempo._credential(_TEMPO_OFFER, "0x" + "ab" * 32)
    with _tempo_fails_with(late):
        r = app.post("/v1/tempo", json={"offer": _TEMPO_OFFER}, headers=client._headers())
        assert r.status_code == 400
        detail = r.json()["detail"]
        assert isinstance(detail["error"], str) and "no receipt" in detail["error"]
        assert detail["sent"] is True and detail["credential"] == late.credential
        with pytest.raises(agent_wallet.AgentWalletError, match="no receipt") as said:
            client.call("tempo", {"offer": _TEMPO_OFFER})
    assert said.value.maybe_sent is True and said.value.credential == late.credential and said.value.hold is False


def test_a_tempo_call_that_sent_nothing_says_so(held):  # noqa: F811
    _, app = held
    client = signer_client.Client.from_env()
    with _tempo_fails_with(tempo.TempoNotSent("no RPC for Tempo chain 42431")):
        r = app.post("/v1/tempo", json={"offer": _TEMPO_OFFER}, headers=client._headers())
        assert r.status_code == 400 and r.json()["detail"]["sent"] is False
        assert "credential" not in r.json()["detail"]
        with pytest.raises(agent_wallet.AgentWalletError) as said:
            client.call("tempo", {"offer": _TEMPO_OFFER})
    assert said.value.maybe_sent is False


def test_a_failed_call_that_is_not_tempo_answers_as_before(held):  # noqa: F811
    _, app = held
    r = app.post("/v1/x402", json={"body": {}, "network": ""}, headers=signer_client.Client.from_env()._headers())
    assert r.status_code != 200 and "sent" not in r.json()["detail"] and "credential" not in r.json()["detail"]


def test_the_metamask_back_end_signs_only_what_x402_uses():
    assert signer_backends.MM_PRIMARY_TYPES == ("TransferWithAuthorization",)
