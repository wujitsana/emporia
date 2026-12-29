"""A payment whose answer was lost is "in flight" and is never paid twice (paid_inflight.py).

The relay here settles the payment and then times out the answer. The tools must say in flight, sign nothing
on a second call, pay nothing once a check shows membership, and pay again only once a check shows it did not
settle. Both rails (x402 and Tempo), the MCP tools and the SDK.
"""
import asyncio
import base64
import json
import time
from unittest.mock import patch

import httpx
import pytest

from emporia import agent_wallet, mcp_server, paid_inflight, payee, payment_review, tempo, x402_payer
from emporia.agent_sdk import EmporiaAgent
from tests.test_agent_wallet import _Resp, wallet_env  # noqa: F401  (fixture)
from tests.test_payee_binding import _creator_relay

URL = "http://relay/rooms/r1/join"
_IN = _Resp(200, {"status": "joined", "room_id": "r1"})          # what a relay answers to a join


@pytest.fixture(autouse=True)
def _money_feature_on(monkeypatch):
    monkeypatch.setenv("EMPORIA_FEATURES", "all")


class _SettlesThenTimesOut:
    """The relay as the payer sees it: a 402 until paid; a paid request settles (the member is in, the money
    is gone) and then the answer never arrives; once in, an unpaid request is answered already_member."""

    def __init__(self, relay):
        self.relay, self.member, self.paid = relay, False, 0
        self.calls = relay.calls

    def post(self, url, headers=None, **kwargs):
        headers = headers or {}
        if self.member and not ({"PAYMENT-SIGNATURE", "PAYMENT-TEMPO"} & set(headers)):
            return _Resp(200, {"status": "already_member", "room_id": "r1"})
        if {"PAYMENT-SIGNATURE", "PAYMENT-TEMPO"} & set(headers):
            self.paid += 1
            self.member = True
            self.calls.append({"url": url, "headers": dict(headers)})
            raise httpx.ReadTimeout("the answer never came")
        return self.relay.post(url, headers=headers, **kwargs)

    def get(self, *a, **k):
        return self.relay.get(*a, **k)

    def __getattr__(self, name):          # httpx.ReadTimeout, httpx.URL, … as mcp_server uses them
        return getattr(httpx, name)

    def forget_member(self):
        self.member = False


def _join(relay, payer, **how):
    with patch.object(mcp_server, "httpx", relay), \
         patch.object(mcp_server, "_dashboard_bearer_headers", return_value={"Authorization": "Bearer t"}):
        return mcp_server.join_room(room_id="r1", agent_id=payer, **how)


def _signatures(relay):
    return [c for c in relay.calls if "PAYMENT-SIGNATURE" in c["headers"]]


def _authorizations(relay):
    """The distinct authorizations handed to the relay: a repeat hands the same one in again (money audit M3)."""
    return {c["headers"]["PAYMENT-SIGNATURE"] for c in _signatures(relay)}


def test_a_timed_out_x402_entry_says_in_flight_and_a_repeat_signs_nothing(wallet_env):  # noqa: F811
    from emporia import agent_wallet as aw
    relay = _SettlesThenTimesOut(_creator_relay("pi_owner1", 100, 1_000_000))
    aw.generate("pi_payer1")
    first = _join(relay, "pi_payer1", pay_with_x402=True)
    assert first["success"] is False and "in flight: the payment may have gone through" in first["error"]
    assert "Check before paying again" in first["error"] and "list_rooms" in first["error"]
    assert len(_signatures(relay)) == 1 and relay.paid == 1
    spent = aw.ledger_spent("pi_payer1")

    relay.forget_member()                      # the relay shows nothing yet (still settling): 402 again
    second = _join(relay, "pi_payer1", pay_with_x402=True)
    assert second["success"] is False and "in flight" in second["error"]
    assert len(_authorizations(relay)) == 1, "no second authorization was signed: the same one was handed in"
    assert aw.ledger_spent("pi_payer1") == spent, "and nothing more was counted against the day's total"


def test_after_a_check_shows_membership_nothing_is_paid(wallet_env):  # noqa: F811
    from emporia import agent_wallet as aw
    relay = _SettlesThenTimesOut(_creator_relay("pi_owner2", 100, 1_000_000))
    aw.generate("pi_payer2")
    _join(relay, "pi_payer2", pay_with_x402=True)
    assert paid_inflight._read("pi_payer2"), "the payment is remembered"
    out = _join(relay, "pi_payer2", pay_with_x402=True)          # the relay now answers already_member
    assert out["success"] is True and out["status"] == "already_member"
    assert len(_signatures(relay)) == 1 and relay.paid == 1
    assert paid_inflight.pending("pi_payer2") == [], "and nothing is in flight"


def test_after_the_authorization_ran_out_unsettled_a_payment_is_allowed_again(wallet_env, monkeypatch):  # noqa: F811
    """Money audit M3: the chain, not the clock, says it did not settle: its nonce unused, past its deadline."""
    from emporia import agent_wallet as aw
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: (False, int(time.time()) + 10_000))
    relay = _SettlesThenTimesOut(_creator_relay("pi_owner3", 100, 1_000_000))
    aw.generate("pi_payer3")
    _join(relay, "pi_payer3", pay_with_x402=True)
    relay.forget_member()                      # it did not settle after all: the route still asks
    entries = paid_inflight._read("pi_payer3")
    (key,) = entries
    entries[key]["expires"] = time.time() - 1   # the authorization's validBefore has passed
    paid_inflight._write("pi_payer3", entries)
    _join(relay, "pi_payer3", pay_with_x402=True)
    assert len(_authorizations(relay)) == 2, "a fresh payment was made"


def test_a_server_error_after_the_payment_is_in_flight_too(wallet_env):  # noqa: F811
    from emporia import agent_wallet as aw
    relay = _creator_relay("pi_owner4", 100, 1_000_000)
    aw.generate("pi_payer4")

    class Broken(type(relay)):
        def post(self, url, headers=None, **kw):
            if "PAYMENT-SIGNATURE" in (headers or {}):
                self.calls.append({"url": url, "headers": dict(headers)})
                return _Resp(502, {})
            return super().post(url, headers=headers, **kw)
    relay.__class__ = Broken
    assert "in flight" in _join(relay, "pi_payer4", pay_with_x402=True)["error"]
    assert "in flight" in _join(relay, "pi_payer4", pay_with_x402=True)["error"]
    assert len(_authorizations(relay)) == 1


def _answering(relay, status, body):
    class Answers(type(relay)):
        def post(self, url, headers=None, **kw):
            if "PAYMENT-SIGNATURE" in (headers or {}):
                self.calls.append({"url": url, "headers": dict(headers)})
                return _Resp(status, body)
            return super().post(url, headers=headers, **kw)
    relay.__class__ = Answers
    return relay


def test_a_refusal_from_the_relay_keeps_the_payment_until_the_chain_says(wallet_env):  # noqa: F811
    """Money audit M3: a relay can settle a payment and then answer 403. Its word does not end the record: a repeat
    hands it the same authorization (one nonce, paid once at most), and nothing new is signed or counted."""
    from emporia import agent_wallet as aw
    relay = _answering(_creator_relay("pi_owner5", 100, 1_000_000), 403, {"detail": "Room is full"})
    aw.generate("pi_payer5")
    first = _join(relay, "pi_payer5", pay_with_x402=True)
    assert "in flight" in first["error"] and "The relay answered 403" in first["error"]
    assert len(paid_inflight._read("pi_payer5")) == 1
    spent = aw.ledger_spent("pi_payer5")
    again = _join(relay, "pi_payer5", pay_with_x402=True)
    assert again["success"] is False and "in flight" in again["error"] and "The relay answered 403" in again["error"]
    assert len(_signatures(relay)) == 2 and len(_authorizations(relay)) == 1, "the same authorization, handed in again"
    assert aw.ledger_spent("pi_payer5") == spent


def test_a_402_to_the_paid_request_says_it_is_held_and_a_repeat_signs_nothing(wallet_env):  # noqa: F811
    """A 402 "settlement failed" can be a settle that timed out: the outcome is unknown."""
    from emporia import agent_wallet as aw
    relay = _answering(_creator_relay("pi_owner6", 100, 1_000_000), 402, {"error": "payment_required"})
    aw.generate("pi_payer6")
    first = _join(relay, "pi_payer6", pay_with_x402=True)
    assert "in flight" in first["error"] and "The relay answered 402" in first["error"]
    assert first["detail"] == {"error": "payment_required"}
    assert len(paid_inflight._read("pi_payer6")) == 1
    assert "in flight" in _join(relay, "pi_payer6", pay_with_x402=True)["error"]
    assert len(_authorizations(relay)) == 1


def test_two_calls_cannot_both_sign_for_one_route(wallet_env):  # noqa: F811
    import threading
    results = []

    def go():
        try:
            paid_inflight.begin("pi_race", "POST http://relay/rooms/r1/join", payee="0xa", amount=1)
            results.append("sent")
        except paid_inflight.PaymentInFlight:
            results.append("held")
    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["held"] * 7 + ["sent"]


def test_a_route_is_one_key_with_or_without_a_trailing_slash():
    assert paid_inflight.route_key("post", "http://relay/rooms/r1/join/") == \
        paid_inflight.route_key("POST", "http://relay/rooms/r1/join")


def test_the_relays_text_is_cut_to_plain_text_in_the_record(wallet_env):  # noqa: F811
    paid_inflight.begin("pi_plain", "POST http://relay/x", payee="0xa", amount=1, ref="\x1b[31mred" + "x" * 200)
    (entry,) = paid_inflight._read("pi_plain").values()
    assert "\x1b" not in entry["ref"] and len(entry["ref"]) <= 80


# --- Tempo: the transfer is on chain before the paid request goes out --------------------------------------

_OFFER = {"network": "eip155:42431", "payee": {}, "request": {
    "amount": "1000000", "recipient": "0x" + "ab" * 20, "currency": "0x" + "cd" * 20,
    "methodDetails": {"chainId": 42431, "memo": "0x" + "11" * 32}}}


def _tempo_retry(answer, transfers, aid="pi_tempo", check=""):
    """`_tempo_paid_retry` on a 402 with a Tempo offer, the transfer counted, the paid request answered by `answer`."""
    def pay(a, offer):
        transfers.append(offer)
        return "header"

    def request(method, url, **kw):
        return answer(kw["headers"])
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         patch.object(agent_wallet, "pay_tempo", pay), patch.object(mcp_server, "_bearer_request", request):
        return mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), aid, "post", URL, max_cents=100,
                                            check=check, proves=paid_inflight.room_joined("r1"))


def _timeout(headers):
    raise httpx.ReadTimeout("the answer never came")


def test_a_timed_out_tempo_entry_is_in_flight_and_a_repeat_sends_no_second_transfer(wallet_env):  # noqa: F811
    transfers: list = []
    with pytest.raises(paid_inflight.PaymentInFlight, match="in flight: a Tempo transfer of 1.00 in stablecoin"):
        _tempo_retry(_timeout, transfers, check="list_rooms shows it.")
    with pytest.raises(paid_inflight.PaymentInFlight, match="list_rooms shows it"):
        _tempo_retry(_timeout, transfers, check="list_rooms shows it.")
    assert len(transfers) == 1


def test_a_tempo_repeat_pays_nothing_once_a_check_shows_membership_and_a_later_purchase_is_its_own(wallet_env):  # noqa: F811
    transfers: list = []
    with pytest.raises(paid_inflight.PaymentInFlight):
        _tempo_retry(_timeout, transfers)
    paid_inflight.answered_free("pi_tempo", "post", URL, _IN, paid_inflight.room_joined("r1"))       # the check: the route answers already_member
    assert paid_inflight._read("pi_tempo") == {}
    with pytest.raises(payment_review.PaymentStopped, match="you already paid 1.00 in stablecoin"):
        _tempo_retry(lambda h: _IN, transfers)       # told once (payment_review); the same call again is a purchase
    assert _tempo_retry(lambda h: _IN, transfers).status_code == 200
    assert len(transfers) == 2, "this is a new purchase, not a repeat of the lost one"


def _run_out(aid):
    entries = paid_inflight._read(aid)
    for e in entries.values():
        e["expires"] = time.time() - 1
    paid_inflight._write(aid, entries)


def test_a_tempo_transfer_whose_answer_was_lost_is_handed_in_again_however_late_and_never_made_twice(wallet_env):  # noqa: F811
    """The transfer is on chain and the paid request never reached the relay, so the route keeps asking. Half an
    hour later the record's window has run out: the repeat still makes no second transfer. It hands the relay the
    same one, and the relay's 200 closes the record."""
    transfers: list = []
    with pytest.raises(paid_inflight.PaymentInFlight):
        _tempo_retry(_timeout, transfers, aid="pi_late")
    _run_out("pi_late")
    handed: list = []
    got = _tempo_retry(lambda h: handed.append(h) or _IN, transfers, aid="pi_late")
    assert got.status_code == 200 and len(transfers) == 1, "one transfer, however often the call is repeated"
    assert handed == [{"PAYMENT-TEMPO": "header"}], "the transfer already made is what the relay is handed"
    assert paid_inflight._read("pi_late") == {}


@pytest.mark.parametrize("status", [400, 402, 409])
def test_a_relay_that_does_not_take_a_tempo_transfer_yet_is_in_flight_and_the_same_one_is_handed_in_again(
        wallet_env, status):  # noqa: F811
    """The relay's RPC has not seen the receipt, or it refuses: the money was sent all the same. The record stays
    (a refusal used to drop it, and the next call sent a second transfer)."""
    transfers: list = []
    aid = f"pi_refused_{status}"
    with pytest.raises(paid_inflight.PaymentInFlight, match=f"The relay answered {status}") as said:
        _tempo_retry(lambda h: _Resp(status, {"error": "payment_required"}), transfers, aid=aid, check="list_rooms shows it.")
    assert "pay_with_tempo=True" in str(said.value) and "list_rooms shows it." in str(said.value)
    assert "emporia wallet release" in str(said.value) and paid_inflight.held_credential(aid, f"POST {URL}") == "header"
    _run_out(aid)
    with pytest.raises(paid_inflight.PaymentInFlight):
        _tempo_retry(lambda h: _Resp(status, {}), transfers, aid=aid)
    assert _tempo_retry(lambda h: _IN, transfers, aid=aid).status_code == 200
    assert len(transfers) == 1 and paid_inflight._read(aid) == {}


def test_while_a_tempo_transfer_is_held_no_other_rail_pays_for_the_route_whatever_the_clock_says(wallet_env):  # noqa: F811
    transfers: list = []
    with pytest.raises(paid_inflight.PaymentInFlight):
        _tempo_retry(_timeout, transfers, aid="pi_rails")
    _run_out("pi_rails")
    key = paid_inflight.route_key("post", URL)
    with pytest.raises(paid_inflight.PaymentInFlight, match="pay_with_tempo=True"):
        paid_inflight.guard("pi_rails", key, "list_rooms shows it.")        # what the x402 retry and the SDK ask first
    with pytest.raises(paid_inflight.PaymentInFlight):
        paid_inflight.begin("pi_rails", key, payee="0x" + "ab" * 20, amount=1, ref="0xn", valid_before=int(time.time()) + 300)
    signed: list = []
    with patch.object(agent_wallet, "sign_entry", lambda *a, **k: signed.append(a) or {}), \
         pytest.raises(paid_inflight.PaymentInFlight):
        mcp_server._x402_paid_retry(_Resp(402, {"x402": {"accepts": []}}), "pi_rails", "post", URL)
    assert signed == [] and paid_inflight.held_credential("pi_rails", key) == "header"


def test_a_transfer_broadcast_and_not_mined_in_time_names_itself_and_is_the_one_handed_in_later(wallet_env):  # noqa: F811
    """`tempo.pay` gave up waiting for the receipt: the transaction may still be mined. Its error carries what the
    relay is handed for it, the record keeps that, and the repeat hands it in: no second transfer."""
    sent: list = []

    def rpc(url, method, params):
        sent.append(method)
        return "0x" + "ab" * 32 if method == "eth_sendRawTransaction" else None      # never a receipt
    with patch.object(tempo, "_rpc", rpc), pytest.raises(tempo.TempoError, match="no receipt") as late:
        tempo._send_and_wait(_OFFER, "http://rpc", "0x02abcd", 0)
    credential = late.value.credential
    assert json.loads(base64.b64decode(credential))["payload"] == {"type": "hash", "hash": tempo._hash_of("0x02abcd")}
    assert not isinstance(late.value, tempo.TempoNotSent)

    def gives_up(a, offer):
        raise late.value
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         patch.object(agent_wallet, "pay_tempo", gives_up), pytest.raises(tempo.TempoError):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), "pi_unmined", "post", URL, max_cents=100)
    _run_out("pi_unmined")
    transfers: list = []
    handed: list = []
    got = _tempo_retry(lambda h: handed.append(h) or _IN, transfers, aid="pi_unmined")
    assert got.status_code == 200 and transfers == [] and handed == [{"PAYMENT-TEMPO": credential}]


_RAW = "0x02" + "c0de" * 20       # a signed transaction's bytes, as far as the hash goes


def _hash_in(credential):
    return json.loads(base64.b64decode(credential))["payload"]["hash"]


def test_a_broadcast_whose_answer_is_lost_still_names_its_transfer_and_is_never_made_twice(wallet_env):  # noqa: F811
    """The answer to eth_sendRawTransaction never came: the node may have taken the transaction. Its hash is known
    from the signed bytes, so the error carries what the relay is handed, the record keeps it past its window, and
    the repeat hands it in. (The error used to carry nothing: the record ran out and the next call paid again.)"""
    from eth_utils import keccak

    def rpc(url, method, params):
        raise tempo.TempoError("the RPC request failed (ReadTimeout)")
    with patch.object(tempo, "_rpc", rpc), pytest.raises(tempo.TempoError, match="ReadTimeout") as lost:
        tempo._send_and_wait(_OFFER, "http://rpc", _RAW, 60)
    assert not isinstance(lost.value, tempo.TempoNotSent)
    credential = lost.value.credential
    assert _hash_in(credential) == "0x" + keccak(bytes.fromhex(_RAW[2:])).hex()
    assert tempo.credential_is_for(_OFFER, credential)

    def fails(a, offer):
        raise lost.value
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         patch.object(agent_wallet, "pay_tempo", fails), pytest.raises(tempo.TempoError):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), "pi_lost_send", "post", URL, max_cents=100)
    _run_out("pi_lost_send")
    transfers: list = []
    handed: list = []
    got = _tempo_retry(lambda h: handed.append(h) or _IN, transfers, aid="pi_lost_send")
    assert got.status_code == 200 and transfers == [] and handed == [{"PAYMENT-TEMPO": credential}]


def test_an_rpc_error_while_waiting_for_the_receipt_does_not_lose_the_transfer():
    """A failed read of the receipt says nothing about the transfer. The wait goes on, and when it ends without a
    receipt the error names the transfer. (One 502 used to end the wait with an error that named nothing.)"""
    sent = tempo._hash_of(_RAW)
    reads: list = []

    def always_502(url, method, params):
        if method == "eth_sendRawTransaction":
            return sent
        raise tempo.TempoError("the RPC request failed (HTTP 502)")
    with patch.object(tempo, "_rpc", always_502), patch.object(tempo.time, "sleep", lambda s: None), \
         pytest.raises(tempo.TempoError, match="no receipt .*HTTP 502") as late:
        tempo._send_and_wait(_OFFER, "http://rpc", _RAW, 0.05)
    assert _hash_in(late.value.credential) == sent

    def one_502_then_mined(url, method, params):
        if method == "eth_sendRawTransaction":
            return sent
        reads.append(method)
        if len(reads) == 1:
            raise tempo.TempoError("the RPC request failed (HTTP 502)")
        return {"status": "0x1"}
    with patch.object(tempo, "_rpc", one_502_then_mined), patch.object(tempo.time, "sleep", lambda s: None):
        assert _hash_in(tempo._send_and_wait(_OFFER, "http://rpc", _RAW, 30)) == sent
    assert len(reads) == 2


def test_an_unreadable_rpc_answer_after_the_broadcast_still_names_the_transfer():
    def rpc(url, method, params):
        if method == "eth_sendRawTransaction":
            return {"not": "a hash"}                      # not a hash: the hash of the signed bytes stands
        raise ValueError("Expecting value: line 1 column 1")       # a body that is not JSON
    with patch.object(tempo, "_rpc", rpc), patch.object(tempo.time, "sleep", lambda s: None), \
         pytest.raises(tempo.TempoError) as odd:
        tempo._send_and_wait(_OFFER, "http://rpc", _RAW, 0.05)
    assert tempo.credential_is_for(_OFFER, odd.value.credential)


def test_a_transfer_that_failed_on_chain_names_nothing_to_hand_in():
    def rpc(url, method, params):
        return "0x" + "ab" * 32 if method == "eth_sendRawTransaction" else {"status": "0x0"}
    with patch.object(tempo, "_rpc", rpc), pytest.raises(tempo.TempoFailed, match="failed on chain") as failed:
        tempo._send_and_wait(_OFFER, "http://rpc", _RAW, 30)
    assert not getattr(failed.value, "credential", "")
    assert tempo.outcome(failed.value) == {"sent": True, "failed": True}
    assert tempo.outcome(tempo.TempoNotSent("no RPC")) == {"sent": False}


def test_a_tempo_transfer_that_fails_after_it_was_sent_stays_in_flight_one_that_was_never_sent_does_not(wallet_env):  # noqa: F811
    def broadcast_then_no_receipt(a, offer):
        raise tempo.TempoError("no receipt for 0xabc within 60s")

    def never_sent(a, offer):
        raise tempo.TempoNotSent("no RPC")
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None):
        for fail, left in ((broadcast_then_no_receipt, 1), (never_sent, 0)):
            with patch.object(agent_wallet, "pay_tempo", fail), pytest.raises(tempo.TempoError):
                mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), f"pi_t{left}", "post", URL, max_cents=100)
            assert len(paid_inflight._read(f"pi_t{left}")) == left


#: How paying can end without naming a transfer, and whether the route stays held past every clock.
UNNAMED = {"killed": (SystemExit("killed"), True), "unknown": (RuntimeError("?"), True),
           "failed on chain": (tempo.TempoFailed("the transfer failed on chain"), False)}


@pytest.mark.parametrize("how", UNNAMED)
def test_a_process_that_dies_while_paying_leaves_the_route_held_not_on_a_clock(wallet_env, how):  # noqa: F811
    error, held = UNNAMED[how]
    aid = f"pi_dies_{how.split()[0]}"

    def pay(a, offer):
        assert paid_inflight._read(aid)[paid_inflight.route_key("post", URL)]["hold"] is True, "held before anything is sent"
        raise error
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), patch.object(agent_wallet, "pay_tempo", pay), \
            pytest.raises(type(error)):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), aid, "post", URL, max_cents=100)
    _run_out(aid)
    transfers: list = []
    if held:
        with pytest.raises(paid_inflight.PaymentInFlight, match="may have been sent"):
            _tempo_retry(lambda h: _IN, transfers, aid=aid)
    else:
        _tempo_retry(lambda h: _IN, transfers, aid=aid)
    assert len(transfers) == (0 if held else 1)


def test_the_guards_stay_the_refusals_of_an_unsigned_payment_leave_nothing_in_flight(wallet_env):  # noqa: F811
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         pytest.raises(payee.PayeeError, match="more than the 1.00"):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": {**_OFFER, "request": {**_OFFER["request"], "amount": "5000000"}}}),
                                     "pi_guard", "post", URL, max_cents=100)
    assert paid_inflight._read("pi_guard") == {}


# --- the SDK -----------------------------------------------------------------------------------------------

def _sdk_pay(agent, retry):
    req = {"network": "eip155:84532", "amount": "2000000", "payTo": "0x" + "ab" * 20, "asset": "0x" + "cd" * 20}
    resp = httpx.Response(402, json={"x402": {"accepts": [req]}},
                          request=httpx.Request("POST", "http://relay.test/rooms/r/join"))
    payload = {"accepted": req, "payload": {"authorization": {
        "from": "0x" + "ef" * 20, "nonce": "0x" + "12" * 32, "validBefore": int(time.time()) + 300}}}
    header = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    with patch.object(x402_payer, "payment_required_from", lambda d: {"accepts": [req]}), \
         patch.object(x402_payer, "select_requirement", lambda c, networks=None: req), \
         patch.object(payee, "check_pinned", lambda *a, **k: "the payee"), \
         patch.object(x402_payer, "build_payment_payload", lambda *a, **k: {}), \
         patch.object(x402_payer, "payment_signature_header", lambda p: header):
        return asyncio.run(agent._pay_and_retry_x402(resp, retry))


def test_the_sdk_says_in_flight_and_signs_nothing_on_a_repeat():
    import uuid
    a = EmporiaAgent("http://relay.test", f"sdk_inflight_{uuid.uuid4().hex[:8]}", "00",
                     x402_private_key="0x" + "11" * 32, max_daily_cents=800)
    sent: list = []

    async def lost(headers):
        sent.append(headers)
        raise httpx.ReadTimeout("the answer never came")

    with pytest.raises(paid_inflight.PaymentInFlight, match="in flight: the payment may have gone through"):
        _sdk_pay(a, lost)
    spent = agent_wallet.ledger_spent(a.profile_id)
    with pytest.raises(paid_inflight.PaymentInFlight):
        _sdk_pay(a, lost)
    assert len(sent) == 2 and sent[0] == sent[1], "the same authorization is handed in again, never a new one"
    assert agent_wallet.ledger_spent(a.profile_id) == spent
    # the check shows membership: nothing in flight any more, and what was signed is all the relay is ever handed
    paid_inflight.answered_free(a.profile_id, "post", "http://relay.test/rooms/r/join",
                                _Resp(200, {"status": "already_member", "room_id": "r"}), paid_inflight.room_joined("r"))

    async def fine(headers):
        sent.append(headers)
        return httpx.Response(200, json={})
    assert _sdk_pay(a, fine).status_code == 200 and len(sent) == 3 and sent[2] == sent[0]


# --- a remote signer (EMPORIA_SIGNER_URL): the transfer is made on its side --------------------------------

def _signer_answers(monkeypatch, status=None, error=None, detail=None):
    from emporia import signer_client
    said = {"error": "no receipt for 0xabc within 60s"} if detail is None else detail

    class Conn:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, path, json=None, headers=None):
            if error:
                raise error
            return httpx.Response(status, json={"detail": said})
    monkeypatch.setattr(signer_client.Client, "_http", lambda self: Conn())
    return signer_client.Client("http://signer", "t", "a")


@pytest.mark.parametrize("status, error, kept", [
    (None, httpx.ReadTimeout("waiting for the receipt"), 1),   # a timeout: the transfer may be on chain
    (400, None, 1),                                             # "no receipt within 60s", after the broadcast
    (403, None, 0),                                             # the signer refused: nothing was broadcast
    (409, None, 0),
    (401, None, 0),                                             # not this signer's agent: it did nothing
    (None, httpx.ConnectError("no signer there"), 0),           # the request never reached it
])
def test_a_tempo_call_to_a_remote_signer_that_fails_keeps_its_record_only_when_it_may_have_sent(
        monkeypatch, wallet_env, status, error, kept):  # noqa: F811
    client = _signer_answers(monkeypatch, status, error)
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         patch.object(agent_wallet, "remote", lambda: client), \
         patch.object(agent_wallet, "_approve_before_signer", lambda *a, **k: None), \
         pytest.raises(agent_wallet.AgentWalletError):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), "pi_remote", "post", URL, max_cents=100)
    assert len(paid_inflight._read("pi_remote")) == kept


def _remote_tempo(monkeypatch, aid, **answer):
    """`_tempo_paid_retry` with the transfer made by a remote signer that answers as `answer` says."""
    client = _signer_answers(monkeypatch, **answer)
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         patch.object(agent_wallet, "remote", lambda: client), \
         patch.object(agent_wallet, "_approve_before_signer", lambda *a, **k: None), \
         pytest.raises(agent_wallet.AgentWalletError):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": _OFFER}), aid, "post", URL, max_cents=100)


def test_a_signer_that_names_the_transfer_it_sent_has_it_kept_and_handed_in_however_late(monkeypatch, wallet_env):  # noqa: F811
    """The signer broadcast and saw no receipt in its minute: its 400 names the transfer. The record keeps it, and
    half an hour later the repeat hands that transfer in and sends no other. (The record used to hold nothing, ran
    out, and the next call paid again.)"""
    credential = tempo._credential(_OFFER, "0x" + "ab" * 32)
    _remote_tempo(monkeypatch, "pi_signer_named", status=400,
                  detail={"error": "TempoError: no receipt", "sent": True, "credential": credential})
    key = paid_inflight.route_key("post", URL)
    assert paid_inflight.held_credential("pi_signer_named", key) == credential
    _run_out("pi_signer_named")
    transfers: list = []
    handed: list = []
    got = _tempo_retry(lambda h: handed.append(h) or _IN, transfers, aid="pi_signer_named")
    assert got.status_code == 200 and transfers == [] and handed == [{"PAYMENT-TEMPO": credential}]
    assert paid_inflight._read("pi_signer_named") == {}


def test_a_signer_that_says_nothing_was_sent_leaves_nothing_in_flight(monkeypatch, wallet_env):  # noqa: F811
    _remote_tempo(monkeypatch, "pi_signer_unsent", status=400, detail={"error": "TempoNotSent: no RPC", "sent": False})
    assert paid_inflight._read("pi_signer_unsent") == {}


@pytest.mark.parametrize("said", [{"sent": True}, {"sent": True, "failed": True}], ids=["2.1.3 signer", "2.1.4 signer"])
def test_a_signer_whose_transfer_failed_on_chain_leaves_nothing_in_flight(monkeypatch, wallet_env, said):  # noqa: F811
    _remote_tempo(monkeypatch, "pi_signer_failed", status=400, detail={"error": "failed on chain", **said})
    assert paid_inflight._read("pi_signer_failed") == {}


@pytest.mark.parametrize("answer", [
    {"status": 400},                                                       # a signer that names no transfer
    {"status": 500},
    {"error": httpx.ReadTimeout("waiting for the receipt")},              # no answer at all
    {"status": 400, "detail": {"error": "x", "credential": "bm90IGEgY3JlZGVudGlhbA=="}},     # not a credential
])
def test_a_signer_that_may_have_sent_and_names_no_transfer_is_held_until_its_person_releases_it(
        monkeypatch, wallet_env, answer):  # noqa: F811
    """Nothing says which transfer, or whether one went out: there is nothing to hand in and nothing that shows it
    did not go. So the clock never ends this record (it used to, after 30 minutes, and the next call paid again):
    only the route answering 200, or its person."""
    aid, key = "pi_signer_silent", paid_inflight.route_key("post", URL)
    _remote_tempo(monkeypatch, aid, **answer)
    assert paid_inflight._read(aid)[key].get("hold") is True and not paid_inflight.held_credential(aid, key)
    _run_out(aid)
    with pytest.raises(paid_inflight.PaymentInFlight, match="waiting does not end this hold") as said:
        paid_inflight.guard(aid, key, "list_rooms shows it.")
    assert "emporia wallet release NAME --route" in str(said.value) and "list_rooms shows it." in str(said.value)
    assert "pay_with_tempo=True" not in str(said.value), "there is nothing to hand in: calling again cannot help"
    transfers: list = []
    with pytest.raises(paid_inflight.PaymentInFlight):
        _tempo_retry(lambda h: _IN, transfers, aid=aid)
    with pytest.raises(paid_inflight.PaymentInFlight):
        paid_inflight.begin(aid, key, payee="0x" + "ab" * 20, amount=1, ref="0xn", valid_before=int(time.time()) + 300)
    assert transfers == [] and paid_inflight._read(aid)[key].get("hold") is True
    paid_inflight.answered_free(aid, "post", URL, _IN, paid_inflight.room_joined("r1"))                    # the route shows the agent in
    assert paid_inflight._read(aid) == {}


def test_a_held_record_is_released_by_its_person(monkeypatch, wallet_env):  # noqa: F811
    aid, key = "pi_signer_release", paid_inflight.route_key("post", URL)
    _remote_tempo(monkeypatch, aid, status=400)
    _run_out(aid)
    assert paid_inflight.release(aid, key) is True
    transfers: list = []
    assert _tempo_retry(lambda h: _IN, transfers, aid=aid).status_code == 200 and len(transfers) == 1


def test_a_credential_a_signer_names_is_kept_only_when_it_is_for_this_offer():
    good = tempo._credential(_OFFER, "0x" + "ab" * 32)
    other = tempo._credential({**_OFFER, "network": "eip155:4217"}, "0x" + "ab" * 32)
    assert tempo.credential_is_for(_OFFER, good)
    for bad in (other, tempo._credential(_OFFER, "0xabc"), "", None, 7, "not base64"):
        assert not tempo.credential_is_for(_OFFER, bad)


def test_a_signer_call_that_is_not_tempo_never_may_have_sent(monkeypatch):
    client = _signer_answers(monkeypatch, 400)
    with pytest.raises(agent_wallet.AgentWalletError) as e:
        client.call("x402", {})
    assert e.value.maybe_sent is False


def test_a_malformed_chain_id_is_not_sent_so_nothing_is_in_flight():
    bad = {"network": "", "request": {"amount": "1", "methodDetails": {"chainId": "not a number"}}}
    with pytest.raises(tempo.TempoNotSent):
        tempo.pay(bad, "0x" + "11" * 32)
