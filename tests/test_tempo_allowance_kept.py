"""A Tempo payment handed to a signer keeps its place in the unattended-turn allowance unless the signer says nothing
was sent. The signer sends the transfer itself, so a timeout or a failed answer can follow a broadcast: giving the
amount back there let an unattended turn spend past its day's allowance by failing after it paid.

No network, no real signer: the signer's answers come from an httpx mock transport."""
import json
import time

import httpx
import pytest

from emporia import agent_wallet, autonomy, autonomy_spend, signer_client
from emporia.agent_wallet import AgentWalletError

ALLOWANCE = "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"
TEMPO_NET = "eip155:42431"
AMOUNT = 100_000
#: What a signer on testnets answers for `/v1/wallet`: `mainnet: False` (one that does not say counts as unlocked).
WALLET = {"agent_id": "payer_one", "families": ["evm"], "address": "0x" + "cd" * 20, "pay_networks": [TEMPO_NET],
          "max_payment_cents": 1000, "max_daily_cents": 2500, "spent_today_atomic": 0, "mainnet": False}


def _offer():
    return {"network": TEMPO_NET,
            "request": {"amount": str(AMOUNT), "currency": "0x" + "20" * 20, "recipient": "0x" + "ab" * 20,
                        "methodDetails": {"chainId": 42431, "memo": "0x" + "00" * 32}}}


@pytest.fixture
def rounds_turn(monkeypatch, tmp_path):
    """A rounds turn (nobody at the keyboard) with a 5.00 allowance, and this agent's wallet behind a signer."""
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv("EMPORIA_X402_MAINNET", raising=False)
    monkeypatch.setenv(ALLOWANCE, "500")
    monkeypatch.setenv("EMPORIA_SIGNER_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("EMPORIA_SIGNER_TOKEN", "-".join(("test", "signer", "token")))
    monkeypatch.setenv("EMPORIA_AGENT_ID", "payer_one")
    monkeypatch.setattr(agent_wallet, "no_desktop_control", lambda what: None)
    autonomy_spend._charged.clear()
    signer_client._CACHE.clear()
    entry = {"origin": "rounds", "sender": "x", "at": time.time(), "writes": 0, "new_dms": []}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))
    return tmp_path


def _signer_answers(monkeypatch, handler):
    """The signer's paying call (`/v1/tempo`) is answered by `handler(request)` (it returns a response or raises).
    Its wallet read (`/v1/wallet`, asked before a payment: is real money unlocked?) answers as a testnet signer
    does, so the case under test is the payment's own answer and nothing before it."""
    def answer(request):
        if request.url.path == "/v1/wallet":
            return httpx.Response(200, json=WALLET)
        return handler(request)
    monkeypatch.setattr(signer_client.Client, "_http",
                        lambda self: httpx.Client(transport=httpx.MockTransport(answer), base_url="http://signer"))


def _answer(status, detail):
    return lambda request: httpx.Response(status, json={"detail": detail})


def _raises(error):
    def handler(request):
        raise error("signer", request=request)
    return handler


MAYBE_SENT = {
    "an answer that does not say what became of the transfer": _answer(500, {"error": "no receipt within 60s"}),
    "sent, then failed on chain": _answer(502, {"error": "reverted", "sent": True}),
    "an answer that is not JSON": lambda request: httpx.Response(500, text="upstream error"),
    "the signer stopped answering while it waited for the receipt": _raises(httpx.ReadTimeout),
    "the connection broke after the request went out": _raises(httpx.RemoteProtocolError),
}

NOT_SENT = {
    "refused by its limits": _answer(403, {"error": "above this agent's per-payment cap"}),
    "the token is not this agent's": _answer(401, {"error": "unknown agent"}),
    "it waits for its person": _answer(409, {"error": "pending approval"}),
    "the signer says nothing went out": _answer(500, {"error": "no RPC", "sent": False}),
    "the request never reached the signer": _raises(httpx.ConnectError),
}


@pytest.mark.parametrize("case", sorted(MAYBE_SENT))
def test_a_tempo_payment_the_signer_may_have_sent_stays_counted(rounds_turn, monkeypatch, case):
    _signer_answers(monkeypatch, MAYBE_SENT[case])
    with pytest.raises(AgentWalletError) as caught:
        agent_wallet.pay_tempo("payer_one", _offer())
    assert caught.value.maybe_sent is True
    assert autonomy.spent_today_atomic() == AMOUNT, case


@pytest.mark.parametrize("case", sorted(NOT_SENT))
def test_a_tempo_payment_the_signer_did_not_send_is_given_back(rounds_turn, monkeypatch, case):
    _signer_answers(monkeypatch, NOT_SENT[case])
    with pytest.raises(AgentWalletError) as caught:
        agent_wallet.pay_tempo("payer_one", _offer())
    assert not getattr(caught.value, "maybe_sent", False)
    assert autonomy.spent_today_atomic() == 0, case


def test_a_paid_tempo_payment_is_counted_once(rounds_turn, monkeypatch):
    _signer_answers(monkeypatch, lambda request: httpx.Response(200, json={"header": "hdr"}))
    assert agent_wallet.pay_tempo("payer_one", _offer()) == "hdr"
    assert autonomy.spent_today_atomic() == AMOUNT


def test_an_answer_that_paid_but_names_no_header_stays_counted(rounds_turn, monkeypatch):
    """The signer answered 200: it paid. An answer this client cannot use is not a reason to hand the amount back."""
    _signer_answers(monkeypatch, lambda request: httpx.Response(200, json={}))
    with pytest.raises(KeyError):
        agent_wallet.pay_tempo("payer_one", _offer())
    assert autonomy.spent_today_atomic() == AMOUNT


def test_the_allowance_is_not_spent_twice_by_failing_after_paying(rounds_turn, monkeypatch):
    """The reason for all of the above: with 5.00 a day, six payments of 1.00 that each end in a timeout are five
    handed to the signer and one refused here, not six handed over."""
    handed = []

    def handler(request):
        handed.append(request.url.path)
        raise httpx.ReadTimeout("signer", request=request)
    _signer_answers(monkeypatch, handler)
    offer = _offer()
    offer["request"]["amount"] = "1000000"
    refusals = []
    for _ in range(6):
        with pytest.raises(AgentWalletError) as caught:
            agent_wallet.pay_tempo("payer_one", offer)
        refusals.append(getattr(caught.value, "maybe_sent", False))
    assert handed == ["/v1/tempo"] * 5 and refusals == [True] * 5 + [False]
    assert autonomy.spent_today_atomic() == 5_000_000


def test_a_signature_the_signer_did_not_give_is_still_given_back(rounds_turn):
    """An x402 payment is a signature nobody holds when the call fails: every failure gives its amount back."""
    for error in (AgentWalletError("the signer refused (x402): no"), KeyError("header"), RuntimeError("boom")):
        with pytest.raises(type(error)):
            with agent_wallet._remote_gate(AMOUNT):
                raise error
        assert autonomy.spent_today_atomic() == 0


def test_a_persons_turn_is_not_counted_either_way(rounds_turn, monkeypatch):
    (rounds_turn / "autonomy.json").write_text(json.dumps({"turns": {"t": {
        "origin": "person", "sender": "x", "at": time.time(), "writes": 0, "new_dms": []}}}))
    _signer_answers(monkeypatch, MAYBE_SENT["sent, then failed on chain"])
    with pytest.raises(AgentWalletError):
        agent_wallet.pay_tempo("payer_one", _offer())
    assert autonomy.spent_today_atomic() == 0
