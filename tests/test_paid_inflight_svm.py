"""A Solana payment has no nonce: it is recorded by its memo and the chain's clock, and looked up on chain
(paid_inflight.py). The chain's answers are faked at x402_svm's window_over and find_payment here; the real
parsing of the RPC's answers is tested in test_svm_chain_reads.py."""
import json
import os
import time

import httpx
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
SLOT, LAST_VALID, CONTEXT_SLOT = 500, 900, 777


def _requirement(pay_to, amount="250000"):
    return {"scheme": "exact", "network": DEVNET, "asset": USDC, "payTo": pay_to, "amount": amount,
            "maxTimeoutSeconds": 60, "extra": {"feePayer": str(Keypair().pubkey())}}


def _header(requirement):
    payload = x402_svm.build_payment_payload(requirement, os.urandom(32))
    return x402_payer.payment_signature_header(payload)


@pytest.fixture(autouse=True)
def chain(monkeypatch):
    """The chain as the RPC reports it: where the payment was signed, and what a lookup finds."""
    monkeypatch.setattr(x402_svm, "_recent_blockhash",
                        lambda network, extra, rpc_url: ("11111111111111111111111111111111", SLOT, LAST_VALID))
    monkeypatch.setattr(x402_svm, "_account_exists", lambda network, address, rpc_url: True)
    state = {"over": False, "found": {}, "down": False, "incomplete": False, "calls": []}

    def window_over(network, last_valid, rpc_url=None):
        if state["down"]:
            raise x402_svm.SvmPayError("rpc down")
        assert last_valid == LAST_VALID
        return state["over"], CONTEXT_SLOT

    def find_payment(network, account, memo, min_slot, rpc_url=None, context_slot=None, max_slot=None, before=None):
        assert min_slot == SLOT, "only transfers from the slot the payment was signed at on"
        assert context_slot == CONTEXT_SLOT, "read at or after the slot the window was judged at"
        state["calls"].append({"account": account, "max_slot": max_slot, "before": before})
        if state["incomplete"] and before is None:
            raise x402_svm.LookupIncomplete("spam", cursor="cursorA")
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


def test_the_record_names_the_memo_the_account_and_the_chain_position_it_was_signed_at(wallet_env, signed):  # noqa: F811
    found = _begin(signed)
    assert len(found["ref"]) == 32, "the random 16-byte hex memo the payer put in the transaction"
    assert found["svm"] == {"network": DEVNET, "memo": found["ref"], "slot": SLOT, "last_valid": LAST_VALID,
                            "account": x402_svm.associated_token_account(PAY_TO, USDC), "value": "250000"}
    assert found["valid_before"] == 0


def test_a_payment_not_on_chain_is_held_until_the_finalized_chain_is_past_its_blockhash(wallet_env, signed, chain):  # noqa: F811
    _begin(signed)
    far_future = 1000.0 + 10 * paid_inflight.WINDOW_S      # this host's clock (which may run ahead) decides nothing
    with pytest.raises(PaymentInFlight, match="can still land"):
        paid_inflight.guard(AID, KEY, "check", now=far_future)
    chain["over"] = True
    paid_inflight.guard(AID, KEY, "check", now=1001.0)
    paid_inflight.begin(AID, KEY, payee="x", amount=1, now=2000.0)      # the record is gone: a new payment is allowed


def test_a_payment_found_by_its_memo_is_paid_and_stays_so(wallet_env, signed, chain):  # noqa: F811
    found = _begin(signed)
    chain["found"][(found["svm"]["account"], found["ref"])] = "5igSignature"
    chain["over"] = True
    with pytest.raises(PaymentInFlight, match="went through \\(transaction 5igSignature\\)") as e:
        paid_inflight.guard(AID, KEY, "check", now=1001.0)
    assert "pays again" not in str(e.value)
    chain["found"].clear()
    with pytest.raises(PaymentInFlight, match="5igSignature"):
        paid_inflight.guard(AID, KEY, "check", now=1000.0 + 10 * paid_inflight.WINDOW_S)    # fail closed
    paid_inflight.answered_free(AID, "post", "http://relay/rooms/r1/join",
                                httpx.Response(200, json={"status": "already_member", "room_id": "r1"}),
                                paid_inflight.room_joined("r1"))
    paid_inflight.guard(AID, KEY, "check")      # the route answered: nothing in flight


def _shown(route="r1"):
    paid_inflight.answered_free(AID, "post", "http://relay/rooms/r1/join",
                                httpx.Response(200, json={"status": "joined", "room_id": route}),
                                paid_inflight.room_joined("r1"))


def test_a_payment_the_relay_showed_as_done_and_did_not_collect_is_never_signed_twice(wallet_env, signed, chain):  # noqa: F811
    """A relay says "joined", keeps the signed payment uncollected and asks again: while that payment can still land,
    nothing new is signed for the route, whatever this host's clock says."""
    _begin(signed)
    _shown()
    assert paid_inflight.pending(AID) == [], "nothing the person has to look at"
    for now in (1001.0, 1000.0 + 10 * paid_inflight.WINDOW_S):
        with pytest.raises(PaymentInFlight, match="the relay showed it done, but it can still land"):
            paid_inflight.guard(AID, KEY, "check", now=now)
    with pytest.raises(PaymentInFlight, match="not paid again"):
        paid_inflight.begin(AID, KEY, now=1002.0, **paid_inflight.x402_authorization(
            {"PAYMENT-SIGNATURE": _header(_requirement(PAY_TO))}))
    chain["down"] = True
    with pytest.raises(PaymentInFlight, match="no clear answer"):
        paid_inflight.guard(AID, KEY, "check", now=1003.0)
    chain.update(down=False, over=True)             # its window passed and it is not there: it never can be collected
    paid_inflight.guard(AID, KEY, "check", now=1004.0)
    _begin({"PAYMENT-SIGNATURE": _header(_requirement(PAY_TO))}, now=1005.0)


def test_a_payment_the_relay_showed_and_collected_lets_the_route_be_paid_for_a_new_thing(wallet_env, signed, chain):  # noqa: F811
    found = _begin(signed)
    _shown()
    chain["found"][(found["svm"]["account"], found["ref"])] = "5igSignature"
    paid_inflight.guard(AID, KEY, "check", now=1001.0)      # landed: spent, and no one can collect it again
    _begin({"PAYMENT-SIGNATURE": _header(_requirement(PAY_TO))}, now=1002.0)


def test_a_split_payment_shown_as_done_of_which_one_part_landed_stays_held(wallet_env, chain):  # noqa: F811
    svm = _split()
    _shown()
    chain["found"][(svm["account"], svm["memo"])] = "5igCreator"
    chain["over"] = True
    with pytest.raises(PaymentInFlight, match="only part of it went through") as e:
        paid_inflight.guard(AID, KEY, "check", now=1001.0)
    assert "emporia wallet release NAME" in str(e.value)


def test_an_rpc_that_cannot_answer_never_drops_the_record(wallet_env, signed, chain):  # noqa: F811
    _begin(signed)
    chain["down"] = True
    for now in (1000.0 + 600, 1000.0 + paid_inflight.WINDOW_S + 1, 1000.0 + 20 * paid_inflight.WINDOW_S):
        with pytest.raises(PaymentInFlight, match="no clear answer") as e:
            paid_inflight.guard(AID, KEY, "check", now=now)
        assert "emporia wallet release NAME" in str(e.value) and "pays again" not in str(e.value)
    assert paid_inflight.pending(AID), "kept"


def test_a_record_without_a_memo_is_unknown_not_a_crash(wallet_env, signed):  # noqa: F811
    _begin(signed)
    path = paid_inflight.inflight_path(AID)
    entries = json.loads(path.read_text())
    del entries[KEY]["svm"]["memo"]
    path.write_text(json.dumps(entries))
    with pytest.raises(PaymentInFlight, match="no clear answer"):
        paid_inflight.guard(AID, KEY, "check")


def test_paying_another_route_much_later_does_not_erase_an_unresolved_solana_record(wallet_env, signed, chain):  # noqa: F811
    _begin(signed, key="POST http://relay/rooms/a/join")
    paid_inflight.begin(AID, "POST http://relay/rooms/b/join", payee="x", amount=1,
                        now=1000.0 + 10 * paid_inflight.WINDOW_S)
    with pytest.raises(PaymentInFlight):
        paid_inflight.guard(AID, "POST http://relay/rooms/a/join", "check")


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
        paid_inflight.guard(AID, KEY, "check")
    assert KEY in json.loads(path.read_text())


def _split():
    headers = {"PAYMENT-SIGNATURE": _header(_requirement(PAY_TO)),
               "PAYMENT-SIGNATURE-FEE": _header(_requirement(FEE_TO, "10000"))}
    return _begin(headers)["svm"]


def test_a_split_entry_records_and_looks_up_both_legs(wallet_env, chain):  # noqa: F811
    svm = _split()
    assert svm["fee_account"] == x402_svm.associated_token_account(FEE_TO, USDC) and svm["fee_memo"] != svm["memo"]
    assert (svm["slot"], svm["last_valid"]) == (SLOT, LAST_VALID)
    chain["over"] = True
    paid_inflight.guard(AID, KEY, "check")       # neither leg anywhere, window over: absent, dropped


def test_a_split_entry_is_paid_only_when_both_legs_landed(wallet_env, chain):  # noqa: F811
    svm = _split()
    chain["found"] = {(svm["account"], svm["memo"]): "creatorSig", (svm["fee_account"], svm["fee_memo"]): "feeSig"}
    with pytest.raises(PaymentInFlight, match="went through \\(transaction creatorSig\\)"):
        paid_inflight.guard(AID, KEY, "check")


def test_one_leg_landed_while_the_other_still_could_is_open_and_when_it_cannot_it_is_partial(wallet_env, chain):  # noqa: F811
    svm = _split()
    chain["found"] = {(svm["fee_account"], svm["fee_memo"]): "feeSig"}
    with pytest.raises(PaymentInFlight, match="can still land"):
        paid_inflight.guard(AID, KEY, "check")
    chain["over"] = True
    with pytest.raises(PaymentInFlight, match="only part of the payment .*relay's fee landed.*feeSig") as e:
        paid_inflight.guard(AID, KEY, "check")
    assert "pays again" not in str(e.value) and paid_inflight.pending(AID), "held, never dropped"


def test_the_creators_leg_landing_alone_is_partial_too(wallet_env, chain):  # noqa: F811
    svm = _split()
    chain["over"] = True
    chain["found"] = {(svm["account"], svm["memo"]): "creatorSig"}
    with pytest.raises(PaymentInFlight, match="payment to the payee landed .*creatorSig"):
        paid_inflight.guard(AID, KEY, "check")


def test_a_person_can_release_a_held_record_and_the_route_may_be_paid_again(wallet_env, signed, chain):  # noqa: F811
    _begin(signed)
    assert [e["route"] for e in paid_inflight.pending(AID)] == [KEY]
    assert paid_inflight.release(AID, "POST http://relay/other") is False
    assert paid_inflight.release(AID, KEY) is True
    from emporia import payment_receipts
    assert "Solana names no time" in payment_receipts.still_collectible(AID, KEY)
    paid_inflight.guard(AID, KEY, "check")
    assert paid_inflight.pending(AID) == []


def test_a_payment_that_cannot_be_anchored_is_not_sent(wallet_env, signed, monkeypatch):  # noqa: F811
    """Signed in another process (or the anchor is gone): nothing is recorded and the caller raises before it sends."""
    monkeypatch.setattr(x402_svm, "_ANCHORS", {})
    with pytest.raises(paid_inflight.PaymentNotRecorded, match="Nothing was sent"):
        paid_inflight.x402_authorization(signed)
    assert paid_inflight.pending(AID) == []


def test_a_payment_with_a_memo_a_lookup_cannot_match_is_not_sent(wallet_env):  # noqa: F811
    with pytest.raises(paid_inflight.PaymentNotRecorded):
        paid_inflight._svm_identity({}, {"accepted": {"network": DEVNET}, "payload": {"transaction": "bad"}},
                                    {"network": DEVNET})


def test_a_lookup_buried_in_spam_resumes_where_it_got_to_and_skips_what_cannot_matter(wallet_env, signed, chain):  # noqa: F811
    _begin(signed)
    chain["incomplete"] = True
    path = paid_inflight.inflight_path(AID)
    with pytest.raises(PaymentInFlight, match="no clear answer"):
        paid_inflight.guard(AID, KEY, "check")                  # window not over: nothing is kept
    assert "scan" not in json.loads(path.read_text())[KEY]
    chain["over"] = True
    with pytest.raises(PaymentInFlight, match="no clear answer"):
        paid_inflight.guard(AID, KEY, "check")                  # over: the slot it was first seen over at, and how far it read
    record = json.loads(path.read_text())[KEY]
    account = record["svm"]["account"]
    assert record["over_slot"] == CONTEXT_SLOT and record["scan"] == {account: "cursorA"}
    chain["calls"].clear()
    paid_inflight.guard(AID, KEY, "check")                      # the next call resumes below the cursor and finishes
    assert chain["calls"] == [{"account": account, "max_slot": CONTEXT_SLOT, "before": "cursorA"}]
    assert paid_inflight.pending(AID) == [], "nothing found in the whole window: absent"


def test_an_agent_cannot_release_its_own_hold(wallet_env, signed, monkeypatch):  # noqa: F811
    from emporia import autonomy
    _begin(signed)
    monkeypatch.setattr(autonomy, "unattended_live", lambda *a, **k: "rounds")
    with pytest.raises(paid_inflight.AgentWalletError, match="only a person releases"):
        paid_inflight.release(AID, KEY)
    assert [e["route"] for e in paid_inflight.pending(AID)] == [KEY]


SHOWN = {"lands later": ({}, "can still land"), "no answer": ({"down": True}, "no clear answer"),
         "landed": ({"land": True}, ""), "over": ({"over": True}, "")}


@pytest.mark.parametrize("case", SHOWN)
def test_a_payment_the_relay_showed_as_done_ends_on_the_chains_word_only(wallet_env, signed, chain, case):  # noqa: F811
    """The relay answers "joined" and has not submitted the transaction yet: a second one is signed only once the chain
    shows that the first landed or no longer can."""
    says, held = SHOWN[case]
    found = _begin(signed)
    paid_inflight.sending(AID, KEY, "check", paid_inflight.room_joined("r1")).answered(
        httpx.Response(200, json={"status": "joined", "room_id": "r1"}))
    assert paid_inflight.pending(AID) == [], "nothing is in flight as far as the agent is told"
    if says.pop("land", None):
        chain["found"][(found["svm"]["account"], found["ref"])] = "5igSignature"
    chain.update(says)
    later = 1000.0 + 10 * paid_inflight.WINDOW_S           # this host's clock decides nothing
    if held:
        with pytest.raises(PaymentInFlight, match=held) as e:
            paid_inflight.guard(AID, KEY, "check", now=later)
        assert "the relay showed it done" in str(e.value) and "wallet pending" not in str(e.value)
    else:
        paid_inflight.guard(AID, KEY, "check", now=later)
    assert bool(paid_inflight._read(AID)) is bool(held)


@pytest.mark.parametrize("by", ["a paid call", "a look"])
def test_a_solana_payment_called_unused_is_looked_at_once_more_from_the_start(wallet_env, signed, chain, monkeypatch, by):  # noqa: F811
    """A node that lagged may have said "not there": as for EVM, one more look before the same thing is paid again, which
    reuses nothing the first look kept of how far it had read."""
    from emporia import payment_receipts as receipts, payment_review
    found = _begin(signed)
    if by == "a paid call":
        chain["over"] = True
        paid_inflight.guard(AID, KEY, "check")
    else:
        chain["over"] = True
        payment_review.review(AID)
    (r,) = receipts.of(AID)
    assert r["state"] == "unused" and "scan" not in r and "over_slot" not in r
    chain["calls"].clear()
    payment_review.review(AID)
    assert chain["calls"] == [], "not at once: it would say the same"
    chain["found"][(found["svm"]["account"], found["ref"])] = "5igSignature"
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 3600)
    assert payment_review.review(AID) == []
    (r,) = receipts.of(AID)
    assert chain["calls"] and (r["state"], r["tx"]) == ("settled", "5igSignature")
