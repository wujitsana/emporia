"""A Solana payment has no nonce: it is recorded by its memo and looked up on chain (paid_inflight.py)."""
import os

import pytest
from solders.keypair import Keypair

from emporia import paid_inflight, x402_payer, x402_svm
from emporia.paid_inflight import PaymentInFlight
from tests.test_agent_wallet import wallet_env  # noqa: F401  (fixture)

DEVNET = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
USDC = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
PAY_TO = str(Keypair().pubkey())
KEY = "POST http://relay/rooms/r1/join"
AID = "pi_svm"


@pytest.fixture
def signed(monkeypatch):
    """A signed Solana payment, as the headers of the paid request carry it."""
    monkeypatch.setattr(x402_svm, "_recent_blockhash", lambda network, extra, rpc_url: "11111111111111111111111111111111")
    monkeypatch.setattr(x402_svm, "_account_exists", lambda network, address, rpc_url: True)
    requirement = {"scheme": "exact", "network": DEVNET, "asset": USDC, "payTo": PAY_TO, "amount": "250000",
                   "maxTimeoutSeconds": 60, "extra": {"feePayer": str(Keypair().pubkey())}}
    payload = x402_svm.build_payment_payload(requirement, os.urandom(32))
    return {"PAYMENT-SIGNATURE": x402_payer.payment_signature_header(payload)}


def _begin(signed, now=1000.0):
    found = paid_inflight.x402_authorization(signed)
    paid_inflight.begin(AID, KEY, now=now, **found)
    return found


def test_the_record_names_the_memo_and_the_payees_token_account(wallet_env, signed):  # noqa: F811
    found = _begin(signed)
    assert len(found["ref"]) == 32, "the random 16-byte hex memo the payer put in the transaction"
    assert found["svm"] == {"network": DEVNET, "memo": found["ref"],
                            "account": x402_svm.associated_token_account(PAY_TO, USDC)}
    assert found["valid_before"] == 0


def test_a_payment_not_on_chain_is_held_until_its_blockhash_can_no_longer_land_then_paid_again(
        wallet_env, signed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(paid_inflight, "_svm_lookup", lambda entry: None)
    _begin(signed)
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, KEY, "check", now=1000.0 + 60)
    paid_inflight.guard(AID, KEY, "check", now=1000.0 + paid_inflight.SVM_BLOCKHASH_WINDOW_S + 121)
    paid_inflight.begin(AID, KEY, payee="x", amount=1, now=2000.0)      # the record is gone: a new payment is allowed


def test_a_payment_found_by_its_memo_is_paid_and_stays_so_past_the_blockhash_window(
        wallet_env, signed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(paid_inflight, "_svm_lookup", lambda entry: "5igSignature")
    _begin(signed)
    late = 1000.0 + paid_inflight.SVM_BLOCKHASH_WINDOW_S + 1000
    with pytest.raises(PaymentInFlight, match="went through .*5igSignature"):
        paid_inflight.guard(AID, KEY, "check", now=late)
    monkeypatch.setattr(paid_inflight, "_svm_lookup", lambda entry: pytest.fail("a landed record is not looked up again"))
    with pytest.raises(PaymentInFlight, match="5igSignature"):
        paid_inflight.guard(AID, KEY, "check", now=late + 60)


def test_an_rpc_that_cannot_answer_holds_the_payment_for_the_plain_window(wallet_env, signed, monkeypatch):  # noqa: F811
    def down(entry):
        raise x402_svm.SvmPayError("rpc down")
    monkeypatch.setattr(paid_inflight, "_svm_lookup", down)
    _begin(signed)
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, KEY, "check", now=1000.0 + 600)    # past the blockhash window, still unknown
    paid_inflight.guard(AID, KEY, "check", now=1000.0 + paid_inflight.WINDOW_S + 1)


def test_find_payment_matches_the_memo_in_a_successful_recent_transfer(monkeypatch):
    rows = [
        {"signature": "old", "err": None, "memo": "[32] abc", "blockTime": 10},
        {"signature": "failed", "err": {"x": 1}, "memo": "[32] abc", "blockTime": 2000},
        {"signature": "other", "err": None, "memo": "[32] zzz", "blockTime": 2000},
        {"signature": "hit", "err": None, "memo": "[10] x; [3] abc", "blockTime": 2000},
    ]
    monkeypatch.setattr(x402_svm, "rpc_call", lambda *a, **k: rows)
    assert x402_svm.find_payment(DEVNET, "acct", "abc", 1500) == "hit"
    assert x402_svm.find_payment(DEVNET, "acct", "nope", 1500) is None
