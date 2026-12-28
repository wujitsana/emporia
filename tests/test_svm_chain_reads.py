"""What x402_svm makes of the Solana RPC's real answers: only the HTTP post is faked, not the functions that read it."""
import os

import pytest
from solders.keypair import Keypair

from emporia import paid_inflight, x402_payer, x402_svm
from tests.test_agent_wallet import wallet_env  # noqa: F401  (fixture)

DEVNET = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
GENESIS = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1" + "9" * 12
USDC = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
PAY_TO = str(Keypair().pubkey())


class Rpc:
    """A Solana RPC: answers by method, in order, and keeps every call it was given."""

    def __init__(self, **answers):
        self.answers, self.calls = {k: list(v) if isinstance(v, list) else [v] for k, v in answers.items()}, []
        self.answers.setdefault("getGenesisHash", [GENESIS])
        self.answers.setdefault("getFirstAvailableBlock", [0])

    def __call__(self, url, method, params, timeout):
        self.calls.append((method, params))
        queue = self.answers[method]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def count(self, method):
        return sum(1 for m, _ in self.calls if m == method)


@pytest.fixture
def rpc(monkeypatch):
    monkeypatch.setattr(x402_svm, "_GENESIS_CHECKED", set())

    def install(**answers):
        fake = Rpc(**answers)
        monkeypatch.setattr(x402_svm, "_post", fake)
        return fake
    return install


def _blockhash(slot, last_valid, blockhash="11111111111111111111111111111111"):
    return {"context": {"slot": slot}, "value": {"blockhash": blockhash, "lastValidBlockHeight": last_valid}}


def _row(i, slot, memo, err=None):
    row = {"signature": f"s{i}", "slot": slot, "err": err}
    if memo != "<missing>":
        row["memo"] = memo
    return row


def test_the_blockhash_slot_and_last_valid_height_come_from_one_answer(rpc):
    fake = rpc(getLatestBlockhash=_blockhash(1000, 1150))
    assert x402_svm._recent_blockhash(DEVNET, {}, None) == ("11111111111111111111111111111111", 1000, 1150)
    assert fake.count("getGenesisHash") == 1


@pytest.mark.parametrize("answer", [{"value": {"blockhash": "h"}}, {"context": {"slot": 5}, "value": {"blockhash": "h"}},
                                    {"context": {"slot": "x"}, "value": {"blockhash": "h", "lastValidBlockHeight": 1}}, None])
def test_an_answer_without_a_slot_or_a_height_is_refused_before_signing(rpc, answer):
    rpc(getLatestBlockhash=answer)
    with pytest.raises(x402_svm.SvmPayError):
        x402_svm._recent_blockhash(DEVNET, {}, None)


def test_sign_then_anchor_from_the_same_answer_then_begin_then_send(rpc, wallet_env, monkeypatch):  # noqa: F811
    """The order: the payment is signed with one getLatestBlockhash answer; the record is made from that answer
    (a later, lower one is never read); the record exists before anything is sent."""
    fake = rpc(getLatestBlockhash=[_blockhash(1000, 1150), _blockhash(900, 1100)],
               getAccountInfo={"value": {"lamports": 1}})
    log = []
    requirement = {"scheme": "exact", "network": DEVNET, "asset": USDC, "payTo": PAY_TO, "amount": "10000",
                   "maxTimeoutSeconds": 60, "extra": {"feePayer": str(Keypair().pubkey())}}
    headers = {"PAYMENT-SIGNATURE": x402_payer.payment_signature_header(
        x402_svm.build_payment_payload(requirement, os.urandom(32)))}
    log.append("signed")
    found = paid_inflight.x402_authorization(headers)
    log.append("anchored")
    paid_inflight.begin("order_agent", "POST http://relay/rooms/r1/join", **found)
    log.append("begun")
    assert [e["svm"]["slot"] for e in paid_inflight.pending("order_agent")] == ["1000"]    # stored before the send
    log.append("sent")
    assert log == ["signed", "anchored", "begun", "sent"]
    assert (found["svm"]["slot"], found["svm"]["last_valid"]) == (1000, 1150)
    assert fake.count("getLatestBlockhash") == 1, "no second read of the chain position after signing"


def test_the_finalized_height_must_be_well_past_the_last_valid_height(rpc):
    margin = x402_svm.LAST_VALID_MARGIN
    rpc(getEpochInfo=[{"blockHeight": 1150 + margin, "absoluteSlot": 4000},
                      {"blockHeight": 1150 + margin + 1, "absoluteSlot": 4001}])
    assert x402_svm.window_over(DEVNET, 1150) == (False, 4000)
    assert x402_svm.window_over(DEVNET, 1150) == (True, 4001)


def test_an_epoch_answer_without_a_height_is_unknown(rpc):
    rpc(getEpochInfo={"absoluteSlot": 4000})
    with pytest.raises(x402_svm.SvmPayError):
        x402_svm.window_over(DEVNET, 1150)


def test_ordinary_transfers_without_a_memo_do_not_hide_the_payment(rpc):
    """Plain USDC sends into the payee after ours come back with memo null: they are skipped, ours is found."""
    rows = [_row(1, 3000, None), _row(2, 2900, None), _row(3, 2800, "[32] mine"), _row(4, 2700, None)]
    fake = rpc(getSignaturesForAddress=[rows, []])
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 2000, context_slot=3500) == "s3"
    method, params = fake.calls[-1]
    assert params[1]["commitment"] == "finalized" and params[1]["minContextSlot"] == 3500


@pytest.mark.parametrize("first", [2001, None, "0", True])
def test_a_node_that_dropped_the_payments_slots_cannot_say_it_is_not_there(rpc, first):
    """A node that keeps only recent slots answers with the same empty page as one that keeps them all."""
    rpc(getSignaturesForAddress=[[]], getFirstAvailableBlock=first)
    with pytest.raises(x402_svm.SvmPayError):
        x402_svm.find_payment(DEVNET, "acct", "mine", 2000)
    rpc(getSignaturesForAddress=[[]], getFirstAvailableBlock=2000)
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 2000) is None


def test_a_payment_that_is_not_there_is_not_found_only_after_the_whole_history(rpc):
    fake = rpc(getSignaturesForAddress=[[_row(0, 3100, "[3] zzz"), _row(1, 3000, None)], []])
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 2000) is None
    assert fake.count("getSignaturesForAddress") == 2, "a short page is not the end: only an empty one is"


def test_a_row_with_no_memo_field_at_all_is_unknown(rpc):
    rpc(getSignaturesForAddress=[[_row(1, 3000, "<missing>")]])
    with pytest.raises(x402_svm.SvmPayError, match="memo field"):
        x402_svm.find_payment(DEVNET, "acct", "mine", 2000)


def test_a_genesis_mismatch_says_which_setting_points_at_the_other_cluster(rpc, monkeypatch):
    rpc(getGenesisHash="5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" + "9" * 12)
    monkeypatch.setenv("EMPORIA_X402_SOLANA_RPC_URL", "https://rpc.example")
    with pytest.raises(x402_svm.SvmPayError, match=r"EMPORIA_X402_SOLANA_RPC_URL points at another Solana cluster "
                                                   r"than solana:EtWTRABZ.*Nothing was signed or sent"):
        x402_svm.rpc_call(DEVNET, "getBlockHeight", [])


def _tx(*memos):
    return {"transaction": {"message": {"instructions": [{"program": "spl-token"}] + [
        {"program": "spl-memo", "parsed": m} for m in memos]}}}


def test_an_rpc_with_no_memo_index_is_read_transaction_by_transaction(rpc):
    """Every row comes back with memo null: the payment is found by reading the transfers' own memo instructions."""
    rows = [_row(1, 3000, None), _row(2, 2900, None), _row(3, 2800, None)]
    fake = rpc(getSignaturesForAddress=[rows, []], getTransaction=[_tx("spam"), _tx("other", "mine"), _tx("x")])
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 2000) == "s2"
    assert fake.count("getTransaction") == 2
    assert fake.calls[-1][1][1]["commitment"] == "finalized"


def test_an_rpc_with_no_memo_index_and_no_such_payment_says_not_found_only_after_reading_them_all(rpc):
    fake = rpc(getSignaturesForAddress=[[_row(1, 3000, None), _row(2, 100, None)]], getTransaction=_tx("spam"))
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 2000) is None
    assert fake.count("getTransaction") == 1, "only the row inside the window is read"


def test_more_memoless_transfers_than_can_be_read_is_unknown(rpc):
    rpc(getSignaturesForAddress=[[_row(i, 3000 - i, None) for i in range(x402_svm.MAX_TRANSACTION_READS + 1)], []])
    with pytest.raises(x402_svm.SvmPayError, match="cannot say"):
        x402_svm.find_payment(DEVNET, "acct", "mine", 1)


def test_an_rpc_that_has_memos_does_not_make_every_plain_transfer_a_transaction_read(rpc):
    fake = rpc(getSignaturesForAddress=[[_row(1, 3000, None), _row(2, 2900, "[3] zzz")], []])
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 1) is None
    assert fake.count("getTransaction") == 0


def test_a_transaction_the_rpc_cannot_return_is_unknown(rpc):
    rpc(getSignaturesForAddress=[[_row(1, 3000, None)], []], getTransaction=None)
    with pytest.raises(x402_svm.SvmPayError):
        x402_svm.find_payment(DEVNET, "acct", "mine", 1)


def test_rows_above_the_slot_the_window_was_over_at_are_skipped_and_a_cursor_resumes(rpc):
    rows = [_row(1, 9000, "[3] mine"), _row(2, 2500, None)]      # a "match" above max_slot cannot be ours
    fake = rpc(getSignaturesForAddress=[rows, []], getTransaction=_tx("spam"))
    assert x402_svm.find_payment(DEVNET, "acct", "mine", 2000, max_slot=3000, before="cursorX") is None
    assert [c for c in fake.calls if c[0] == "getSignaturesForAddress"][0][1][1]["before"] == "cursorX"


def test_a_lookup_that_runs_out_of_pages_says_where_it_got_to(rpc, monkeypatch):
    page = [_row(i, 90_000 - i, "[3] zzz") for i in range(5)]
    rpc(getSignaturesForAddress=[page])
    monkeypatch.setattr(x402_svm, "MAX_LOOKUP_PAGES", 2)
    with pytest.raises(x402_svm.LookupIncomplete) as e:
        x402_svm.find_payment(DEVNET, "acct", "mine", 1)
    assert e.value.cursor == "s4"
