"""A Solana payment has no nonce: it is recorded by its memo and the chain's clock, and looked up on chain
(paid_inflight.py, x402_svm.py). The chain is faked here; no RPC is reached."""
import json
import os

import pytest
from solders.keypair import Keypair

from emporia import paid_inflight, x402_payer, x402_svm
from emporia.paid_inflight import PaymentInFlight
from tests.test_agent_wallet import wallet_env  # noqa: F401  (fixture)

DEVNET = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
USDC = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
PAY_TO, FEE_TO = str(Keypair().pubkey()), str(Keypair().pubkey())
KEY = "POST http://relay/rooms/r1/join"
AID = "pi_svm"
SLOT, LAST_VALID = 500, 900
_REAL_FIND = x402_svm.find_payment


def _requirement(pay_to, amount="250000"):
    return {"scheme": "exact", "network": DEVNET, "asset": USDC, "payTo": pay_to, "amount": amount,
            "maxTimeoutSeconds": 60, "extra": {"feePayer": str(Keypair().pubkey())}}


def _header(requirement):
    payload = x402_svm.build_payment_payload(requirement, os.urandom(32))
    return x402_payer.payment_signature_header(payload)


@pytest.fixture(autouse=True)
def chain(monkeypatch):
    """The chain as the RPC reports it: where it is now, where the payment would have to land by."""
    monkeypatch.setattr(x402_svm, "_recent_blockhash", lambda network, extra, rpc_url: "11111111111111111111111111111111")
    monkeypatch.setattr(x402_svm, "_account_exists", lambda network, address, rpc_url: True)
    monkeypatch.setattr(x402_svm, "chain_anchor", lambda network, rpc_url=None: (SLOT, LAST_VALID))
    state = {"over": False, "found": {}, "down": False}

    def window_over(network, last_valid, rpc_url=None):
        if state["down"]:
            raise x402_svm.SvmPayError("rpc down")
        assert last_valid == LAST_VALID
        return state["over"]

    def find_payment(network, account, memo, min_slot, rpc_url=None):
        assert min_slot == SLOT, "only transfers from the slot the record was made at on"
        return state["found"].get((account, memo))

    monkeypatch.setattr(x402_svm, "window_over", window_over)
    monkeypatch.setattr(x402_svm, "find_payment", find_payment)
    return state


@pytest.fixture
def signed():
    return {"PAYMENT-SIGNATURE": _header(_requirement(PAY_TO))}


def _begin(headers, now=1000.0, key=KEY):
    found = paid_inflight.x402_authorization(headers)
    paid_inflight.begin(AID, key, now=now, **found)
    return found


def test_the_record_names_the_memo_the_account_and_the_chains_own_clock(wallet_env, signed):  # noqa: F811
    found = _begin(signed)
    assert len(found["ref"]) == 32, "the random 16-byte hex memo the payer put in the transaction"
    assert found["svm"] == {"network": DEVNET, "memo": found["ref"], "slot": SLOT, "last_valid": LAST_VALID,
                            "account": x402_svm.associated_token_account(PAY_TO, USDC)}
    assert found["valid_before"] == 0


def test_a_payment_not_on_chain_is_held_until_the_finalized_chain_is_past_its_blockhash(wallet_env, signed, chain):  # noqa: F811
    _begin(signed)
    far_future = 1000.0 + 10 * paid_inflight.WINDOW_S      # this host's clock (which may run ahead) decides nothing
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, KEY, "check", now=far_future)
    chain["over"] = True
    paid_inflight.guard(AID, KEY, "check", now=1001.0)
    paid_inflight.begin(AID, KEY, payee="x", amount=1, now=2000.0)      # the record is gone: a new payment is allowed


def test_a_payment_found_by_its_memo_is_paid_and_stays_so(wallet_env, signed, chain):  # noqa: F811
    found = _begin(signed)
    chain["found"][(found["svm"]["account"], found["ref"])] = "5igSignature"
    chain["over"] = True
    with pytest.raises(PaymentInFlight, match="went through .*5igSignature"):
        paid_inflight.guard(AID, KEY, "check", now=1001.0)
    chain["found"].clear()
    with pytest.raises(PaymentInFlight, match="5igSignature"):
        paid_inflight.guard(AID, KEY, "check", now=1000.0 + 10 * paid_inflight.WINDOW_S)    # fail closed
    paid_inflight.answered_free(AID, "post", "http://relay/rooms/r1/join", 200)
    paid_inflight.guard(AID, KEY, "check")      # the route answered: nothing in flight


def test_an_rpc_that_cannot_answer_holds_the_payment_for_the_plain_window(wallet_env, signed, chain):  # noqa: F811
    _begin(signed)
    chain["down"] = True
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, KEY, "check", now=1000.0 + 600)
    paid_inflight.guard(AID, KEY, "check", now=1000.0 + paid_inflight.WINDOW_S + 1)


def test_paying_another_route_much_later_does_not_erase_an_unresolved_solana_record(wallet_env, signed, chain):  # noqa: F811
    _begin(signed, key="POST http://relay/rooms/a/join")
    paid_inflight.begin(AID, "POST http://relay/rooms/b/join", payee="x", amount=1,
                        now=1000.0 + 10 * paid_inflight.WINDOW_S)
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, "POST http://relay/rooms/a/join", "check", now=1001.0)


def test_a_record_replaced_during_the_lookup_is_not_deleted(wallet_env, signed, chain, monkeypatch):  # noqa: F811
    _begin(signed)
    path = paid_inflight.inflight_path(AID)
    real = x402_svm.window_over

    def replaced(network, last_valid, rpc_url=None):
        entries = json.loads(path.read_text())
        entries[KEY]["at"] = 5000.0                 # a newer payment for the route took the slot meanwhile
        path.write_text(json.dumps(entries))
        return real(network, last_valid, rpc_url)

    chain["over"] = True
    monkeypatch.setattr(x402_svm, "window_over", replaced)
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, KEY, "check", now=1001.0)
    assert KEY in json.loads(path.read_text())


def test_a_split_entry_is_looked_up_by_both_legs_and_paid_if_either_landed(wallet_env, chain):  # noqa: F811
    headers = {"PAYMENT-SIGNATURE": _header(_requirement(PAY_TO)),
               "PAYMENT-SIGNATURE-FEE": _header(_requirement(FEE_TO, "10000"))}
    found = _begin(headers)
    svm = found["svm"]
    assert svm["fee_account"] == x402_svm.associated_token_account(FEE_TO, USDC) and svm["fee_memo"] != svm["memo"]
    chain["over"] = True
    with pytest.raises(PaymentInFlight, match="went through"):
        chain["found"][(svm["fee_account"], svm["fee_memo"])] = "feeSig"
        paid_inflight.guard(AID, KEY, "check", now=1001.0)


def test_a_payment_with_a_memo_a_lookup_cannot_match_is_held_by_the_plain_window(wallet_env):  # noqa: F811
    assert paid_inflight._svm_identity({}, {"accepted": {"network": DEVNET}, "payload": {"transaction": "bad"}},
                                       {"network": DEVNET}) == {}


class _Pages:
    """getSignaturesForAddress as an RPC with a long history: `rows` newest first, answered `size` at a time."""

    def __init__(self, rows, size=1000):
        self.rows, self.size, self.calls = rows, size, []

    def __call__(self, network, method, params, rpc_url=None, timeout=15):
        assert method == "getSignaturesForAddress" and params[1]["commitment"] == "finalized"
        self.calls.append(params[1].get("before"))
        start = 0
        if before := params[1].get("before"):
            start = next(i for i, r in enumerate(self.rows) if r["signature"] == before) + 1
        return self.rows[start:start + self.size]


def _row(i, slot, memo="[3] x", err=None):
    return {"signature": f"s{i}", "slot": slot, "err": err, "memo": memo}


def test_find_payment_pages_back_until_rows_are_older_than_the_record(monkeypatch):
    rows = [_row(i, 5000 - i, "[3] x") for i in range(2500)]
    rows[2300] = _row(2300, 5000 - 2300, "[5] spam; [3] abc")
    rpc = _Pages(rows)
    monkeypatch.setattr(x402_svm, "rpc_call", rpc)
    assert _REAL_FIND(DEVNET, "acct", "abc", 1000) == "s2300"
    assert len(rpc.calls) == 3, "a payment 2300 transfers deep is still found"
    assert _REAL_FIND(DEVNET, "acct", "nope", 3000) is None, "stops at the first row older than the record"


def test_find_payment_ignores_failed_transfers_and_matches_whole_memos(monkeypatch):
    rows = [_row(1, 900, "[3] abc", err={"x": 1}), _row(2, 900, "[4] abcd"), _row(3, 100, "[3] abc")]
    monkeypatch.setattr(x402_svm, "rpc_call", _Pages(rows))
    assert _REAL_FIND(DEVNET, "acct", "abc", 500) is None


@pytest.mark.parametrize("answer", [None, "nope", [{"signature": "s", "err": None, "memo": "[3] x"}],
                                    [{"signature": "s", "slot": 900, "err": None, "memo": None}]])
def test_find_payment_says_unknown_never_not_found_when_the_rpc_is_unclear(monkeypatch, answer):
    monkeypatch.setattr(x402_svm, "rpc_call", lambda *a, **k: answer)
    with pytest.raises(x402_svm.SvmPayError):
        _REAL_FIND(DEVNET, "acct", "abc", 500)


def test_find_payment_gives_up_as_unknown_when_the_history_is_too_long(monkeypatch):
    rows = [_row(i, 90_000 - i) for i in range(12_000)]
    monkeypatch.setattr(x402_svm, "rpc_call", _Pages(rows))
    with pytest.raises(x402_svm.SvmPayError, match="cannot say"):
        _REAL_FIND(DEVNET, "acct", "abc", 1)
