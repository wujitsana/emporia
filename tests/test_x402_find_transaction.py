"""Which transaction spent an authorization, on a server that reads logs of a few blocks only.

sepolia.base.org refuses more than 200 blocks a request (seen 2026-12-29, five blocks a second), so one read of the whole
window always failed there and the transaction was never named."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from emporia import payments

NET, ASSET, WHO, NONCE = "eip155:84532", "0x" + "a5" * 20, "0x" + "11" * 20, "0x" + "22" * 32
HEAD, TX = 77_920_639, "0x" + "7a" * 32


@pytest.fixture
def server(monkeypatch):
    """A stand-in chain server: `spent_at` the block of the payment, `cap` the most blocks it reads logs of."""
    s = {"spent_at": HEAD - 3_426, "cap": 200, "old_state": True, "asked": [],
         "refusal": RuntimeError("eth_getLogs is limited to a 200 range")}

    async def rpc(url, method, params):
        s["asked"].append(method)
        if method == "eth_blockNumber":
            return hex(HEAD)
        if method == "eth_call":
            if not s["old_state"]:
                raise RuntimeError("missing trie node")
            return "0x" + ("1" if int(params[1], 16) >= s["spent_at"] else "0").rjust(64, "0")
        lo, hi = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
        if hi - lo > s["cap"]:
            raise s["refusal"]
        return [{"transactionHash": TX}] if lo <= s["spent_at"] <= hi else []

    monkeypatch.setenv("EMPORIA_X402_RPC_EIP155_84532", "http://127.0.0.1:9")
    monkeypatch.setattr(payments, "_eth_rpc", rpc)
    return s


def _find():
    return asyncio.run(payments.x402_authorization_transaction(NET, ASSET, WHO, NONCE))


@pytest.mark.parametrize("ago", [0, 1, 199, 201, 3_426, payments.RECONCILE_BLOCK_WINDOW - 1])
def test_it_is_found_though_the_server_reads_few_blocks(server, ago):
    server["spent_at"] = HEAD - ago
    assert _find() == TX
    assert len(server["asked"]) < 25


def test_a_server_that_reads_the_whole_window_is_asked_once(server):
    server["cap"] = 10_000
    assert _find() == TX
    assert server["asked"] == ["eth_blockNumber", "eth_getLogs"]


def test_one_from_before_the_window_is_not_named(server):
    server["spent_at"] = HEAD - payments.RECONCILE_BLOCK_WINDOW - 5
    assert _find() is None


def test_one_never_spent_is_not_named(server):
    server["spent_at"] = HEAD + 1
    assert _find() is None


def test_a_server_without_old_state_names_nothing(server):
    server["old_state"] = False
    assert _find() is None


def test_a_refusal_by_http_status_is_the_same_refusal(server):
    server["refusal"] = httpx.HTTPStatusError("413", request=httpx.Request("POST", "http://x"), response=httpx.Response(413))
    assert _find() == TX
