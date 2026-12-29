"""A new payment is signed only when nothing of an earlier one can still be collected, on the chain's word or the
payment's own receipt, never on this host's clock and never from something missing. Unknown is held.

The last read of 2.1.4's payment code (S1 to S7). The chain is a stand-in; nothing here reaches a network."""
import asyncio
import json
import os
import random
import time
import types
from unittest.mock import patch

import httpx
import pytest
from eth_account import Account

from emporia import (
    agent_wallet, identity, mcp_server, paid_inflight, payment_receipts as receipts, payment_review, payments,
    signer_client, tempo,
)
from emporia.mcp_tools import paid_retry
from tests.test_agent_wallet import _Resp, wallet_env  # noqa: F401  (fixture)

pytestmark = pytest.mark.usefixtures("wallet_env")

URL = "http://relay/rooms/r1/join"
KEY = "POST " + URL
IN = _Resp(200, {"status": "joined", "room_id": "r1"})
PAYEE, TOKEN, MEMO = "0x" + "ab" * 20, "0x" + "20" * 20, "0x" + "11" * 32
NET = "eip155:42431"
OFFER = {"network": NET, "request": {"amount": "1000000", "recipient": PAYEE, "currency": TOKEN,
                                     "methodDetails": {"chainId": 42431, "memo": MEMO}}}
WHO = "0x" + "77" * 20
PROVES = paid_inflight.room_joined("r1")


def _begin(aid, until="unknown", hold=True, key=KEY):
    facts = {"kind": "room", "ident": "r1", "rail": "tempo", "network": NET, "token": TOKEN, "asked": "1000000"}
    if until != "unknown":
        facts["until"] = until
    paid_inflight.begin(aid, key, payee=PAYEE, amount=1_000_000, ref=MEMO, hold=hold, receipt=facts)


def _sent(aid, tx="0x" + "5a" * 32, until="unknown", mined=False):
    _begin(aid, until)
    assert paid_inflight.keep_credential(aid, KEY, tempo._credential(OFFER, tx), mined=mined)
    return tx


def _held(aid):
    try:
        paid_inflight.guard(aid, KEY, "c")
    except paid_inflight.PaymentInFlight:
        return True
    return False


class Tempo:
    """What one Tempo RPC says. `mined`: hash -> status; `at`: the chain's time."""

    def __init__(self):
        self.mined, self.at, self.down = {}, int(time.time()), False

    def __call__(self, url, method, params, until):
        if self.down:
            raise ValueError("no answer")
        if method == "eth_chainId":
            return hex(42431)
        if method == "eth_getBlockByNumber":
            return {"number": "0x10", "timestamp": hex(self.at)}
        assert method == "eth_getTransactionReceipt", "no count of the payer's transactions says anything"
        status = self.mined.get(params[0])
        if status is None:
            raise paid_inflight._NoResult("none")
        log = {"address": TOKEN, "data": hex(1_000_000), "topics": [
            tempo.TRANSFER_WITH_MEMO_TOPIC, "0x" + "0" * 64, "0x" + PAYEE[2:].rjust(64, "0"), MEMO]}
        return {"status": hex(status), "logs": [log] if status else []}


@pytest.fixture
def chain(monkeypatch):
    c = Tempo()
    monkeypatch.setattr(paid_inflight, "_evm_rpc", c)
    return c


# ── S1: "failed on chain" is the signer's own word ───────────────────────────────────────────────────────────────

def _signer_says(detail, status=400):
    client = signer_client.Client("http://127.0.0.1:1", "t", "a")

    def pay():
        client._tempo_fail(httpx.Response(status, json={"detail": detail}), OFFER)
    return pay


GOOD = tempo._credential(OFFER, "0x" + "ab" * 32)
ANSWERS = {
    "2.1.3 failed": ({"error": "x", "sent": True}, False),
    "2.1.4 failed": ({"error": "x", "sent": True, "failed": True}, False),
    "nothing sent": ({"error": "x", "sent": False}, False),
    "2.1.4 does not know": ({"error": "x", "sent": True, "failed": False}, True),
    "a credential that is not accepted": ({"sent": True, "failed": False, "credential": "A" * 40_000}, True),
    "the same from 2.1.3": ({"sent": True, "credential": "A" * 40_000}, True),
    "an empty credential": ({"sent": True, "credential": ""}, True),
    "nothing said": ({"error": "x"}, True),
    "failed said as a string": ({"sent": "true"}, True),
    "a credential to hand in": ({"sent": True, "failed": False, "credential": GOOD}, True),
}


@pytest.mark.parametrize("case", ANSWERS)
def test_only_the_signers_word_ends_a_transfer_as_failed(chain, case):
    detail, held = ANSWERS[case]
    _begin("s1")
    with pytest.raises(agent_wallet.AgentWalletError), \
            paid_inflight.unsent("s1", KEY, tempo.TempoNotSent, agent_wallet.AgentWalletError):
        _signer_says(detail)()
    assert (KEY in paid_inflight._read("s1")) is held
    if held:
        with patch.object(paid_inflight.time, "time", lambda: 4_000_000_000.0):      # no clock ends it
            assert _held("s1")


def test_the_signer_says_failed_in_its_own_word_and_never_for_an_error_it_cannot_place():
    assert tempo.outcome(tempo.TempoFailed("x")) == {"sent": True, "failed": True}
    assert tempo.outcome(RuntimeError("?")) == {"sent": True, "failed": False}
    assert tempo.outcome(tempo.TempoNotSent("x")) == {"sent": False}
    late = tempo.TempoError("late")
    late.credential = GOOD
    assert tempo.outcome(late) == {"sent": True, "failed": False, "credential": GOOD}


def test_an_offer_too_large_to_keep_its_transfer_is_refused_before_anything_is_recorded_or_sent():
    large = {**OFFER, "pay": "a" * 30_000}
    assert not tempo.fits(large) and tempo.fits(OFFER)
    assert not tempo.credential_is_for(large, tempo._credential(large, "0x" + "ab" * 32)), "one bound, both sides"
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), \
         patch.object(agent_wallet, "pay_tempo", side_effect=AssertionError("paid")), \
         pytest.raises(agent_wallet.AgentWalletError, match="too large"):
        mcp_server._tempo_paid_retry(_Resp(402, {"tempo": large}), "s1l", "post", URL, max_cents=100)
    assert paid_inflight._read("s1l") == {}
    with pytest.raises(agent_wallet.AgentWalletError, match="too large"):      # the signer's side starts here too
        agent_wallet.pay_tempo("s1l", large)


# ── S2: a refusal of a payment that is held says so, whatever the status ──────────────────────────────────────────

@pytest.mark.parametrize("status", [400, 402, 403, 404, 409, 422, 429, 500, 503])
def test_every_answer_but_a_proven_200_says_the_payment_is_held(status):
    paid_inflight.begin("s2", KEY, payee=PAYEE, amount=1, ref="n", valid_before=int(time.time()) + 300,
                        evm={"network": "eip155:84532", "valid_before": int(time.time()) + 300, "legs": [], "headers": {}})
    with pytest.raises(paid_inflight.PaymentInFlight, match=f"The relay answered {status} to it") as said, \
            paid_inflight.sending("s2", KEY, "c", PROVES) as paid:
        paid.answered(_Resp(status, {"detail": "no"}))
    assert said.value.response.status_code == status and KEY in paid_inflight._read("s2")


# ── S3: a paid period that has ended no longer blocks the renewal ─────────────────────────────────────────────────

def _collected(aid, monkeypatch, until, legs=1, spent=1):
    end = int(time.time()) - 3600
    signed = [{"asset": TOKEN, "from": WHO, "nonce": "0x%064x" % i, "valid_before": end, "value": "1"} for i in range(legs)]
    facts = {"kind": "room", "ident": "r1", **({} if until == "unknown" else {"until": until})}
    paid_inflight.begin(aid, KEY, payee=PAYEE, amount=1, ref=signed[0]["nonce"], valid_before=end, receipt=facts,
                        evm={"network": "eip155:84532", "valid_before": end, "legs": signed, "headers": {}})
    entries = paid_inflight._read(aid)
    entries[KEY]["expires"] = 1.0           # its authorization's own end is long past: the chain is asked
    paid_inflight._write(aid, entries)
    monkeypatch.setattr(paid_inflight, "_evm_read",
                        lambda net, asset, who, nonce, until=None: (int(nonce, 16) < spent, int(time.time())))


@pytest.mark.parametrize("until,legs,spent,held", [
    (-3600, 1, 1, False),        # the period ended: the renewal is paid
    (3600, 1, 1, True),          # it still runs
    (None, 1, 1, True),          # no end
    ("unknown", 1, 1, True),     # not known
    (-3600, 2, 1, True),         # only one leg was collected: it bought no period
])
def test_a_collected_payment_is_over_only_when_its_own_period_has_ended(monkeypatch, until, legs, spent, held):
    until = time.time() + until if isinstance(until, int) else until
    _collected("s3", monkeypatch, until, legs, spent)
    assert _held("s3") is held
    if not held:
        assert receipts.notices("s3") == [], "no notice that the relay never showed it"
        assert [r["state"] for r in receipts.of("s3")] == ["settled"]


@pytest.mark.parametrize("chain_after,host_after,held", [
    (0, 31 * 86400, True),           # this host's clock is 31 days ahead, the chain's time is not
    (31 * 86400, -86400, False),     # the chain is past the period's end, this host's clock is behind
])
def test_a_period_ends_on_the_chains_time_never_this_hosts(monkeypatch, chain_after, host_after, held):
    now = time.time()
    _collected("s3r", monkeypatch, now + 30 * 86400)
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a, **k: (True, int(now) + chain_after))
    with patch.object(paid_inflight.time, "time", lambda: now + host_after):
        assert _held("s3r") is held
        assert _held("s3r") is held          # and once the record is marked landed, the time is still read


def test_a_period_is_not_ended_when_the_chains_time_cannot_be_read(monkeypatch):
    _collected("s3n", monkeypatch, time.time() - 3600)
    monkeypatch.setattr(paid_inflight, "_chain_time", lambda *a: None)
    assert _held("s3n")


def test_a_solana_periods_end_is_read_from_the_finalized_slot(monkeypatch):
    from emporia import x402_svm
    asked: list = []
    monkeypatch.setattr(x402_svm, "rpc_call", lambda net, method, params, url=None: asked.append((method, params)) or 77)
    paid_inflight.begin("s3s", KEY, payee="p", amount=1, ref="m", receipt={"kind": "room", "until": 70.0})
    entry = {**paid_inflight._read("s3s")[KEY], "svm": {"network": "solana:x"}}
    assert paid_inflight._chain_time("s3s", entry) == 77
    assert asked == [("getSlot", [{"commitment": "finalized"}]), ("getBlockTime", [77])]


def test_an_unreadable_receipt_never_ends_a_record_by_its_period(monkeypatch):
    _collected("s3u", monkeypatch, time.time() - 3600)
    receipts.path("s3u").write_text("{not json")
    assert _held("s3u")


def test_a_tempo_transfer_seen_mined_is_over_when_its_period_has_ended_by_the_chain(chain):
    _sent("s3t", until=chain.at + 3600, mined=True)
    with patch.object(paid_inflight.time, "time", lambda: chain.at + 31 * 86400):
        assert _held("s3t"), "this host's clock ends nothing"
    chain.down = True
    chain.at += 7200
    assert _held("s3t"), "a time that cannot be read ends nothing"
    chain.down = False
    assert not _held("s3t")


# ── S4: the transfer is in the record before it is broadcast ──────────────────────────────────────────────────────

ACCOUNT = Account.create()


def _raw(nonce=5):
    return "0x" + bytes(ACCOUNT.sign_transaction(
        {"type": 2, "chainId": 42431, "to": TOKEN, "value": 0, "data": "0x", "gas": 100_000, "maxFeePerGas": 10,
         "maxPriorityFeePerGas": 1, "nonce": nonce}).raw_transaction).hex()


def _pay_through(aid, rpc, raw):
    with patch.object(mcp_server, "_check_payee_pinned", lambda *a, **k: None), patch.object(tempo, "_rpc", rpc), \
         patch.object(agent_wallet, "pay_tempo", lambda a, offer: tempo._send_and_wait(offer, "http://rpc", raw, 30)):
        return mcp_server._tempo_paid_retry(_Resp(402, {"tempo": OFFER}), aid, "post", URL, max_cents=100, proves=PROVES)


@pytest.mark.parametrize("dies_at", ["eth_sendRawTransaction", "eth_getTransactionReceipt"])
def test_a_process_killed_around_the_broadcast_hands_in_that_very_transfer(dies_at):
    raw, aid = _raw(), f"s4_{dies_at[-5:]}"

    def rpc(url, method, params):
        kept = paid_inflight._read(aid)[KEY]
        assert kept["tempo"] and "hold" not in kept
        if method == dies_at:
            raise SystemExit("killed")

    with pytest.raises(SystemExit):
        _pay_through(aid, rpc, raw)
    credential = paid_inflight.held_credential(aid, KEY)
    assert credential == tempo._credential(OFFER, tempo._hash_of(raw))
    assert receipts.of(aid)[0]["tx"] == tempo._hash_of(raw)
    handed: list = []
    with patch.object(mcp_server, "_bearer_request", lambda m, u, **kw: handed.append(kw) or IN):
        _pay_through(aid, lambda *a: pytest.fail("a second transfer"), raw)
    assert handed[0]["headers"] == {"PAYMENT-TEMPO": credential}
    assert handed[0]["timeout"] == payments.PAID_REQUEST_TIMEOUT_S


def test_a_transfer_that_cannot_be_kept_is_not_broadcast():
    calls: list = []
    with patch.object(paid_inflight, "keep_credential", side_effect=OSError("disk full")), \
         pytest.raises(tempo.TempoNotSent):
        _pay_through("s4f", lambda *a: calls.append(a), _raw())
    assert calls == [] and paid_inflight._read("s4f") == {}


def test_the_hash_is_the_signed_bytes_own_whatever_the_rpc_answers():
    raw = _raw()

    def rpc(url, method, params):
        if method == "eth_sendRawTransaction":
            return "0x" + "ee" * 32
        assert params == [tempo._hash_of(raw)]
        return {"status": "0x1"}
    with patch.object(tempo, "_rpc", rpc):
        assert tempo._send_and_wait(OFFER, "http://rpc", raw, 30) == tempo._credential(OFFER, tempo._hash_of(raw))


@pytest.mark.parametrize("receipt", [{}, {"status": None}, {"status": "0x2"}])
def test_a_receipt_without_a_plain_status_is_not_a_failure(receipt):
    with patch.object(tempo, "_rpc", lambda url, method, params: receipt or {"logs": []}), \
         pytest.raises(tempo.TempoError) as odd:
        tempo._send_and_wait(OFFER, "http://rpc", _raw(), 30)
    assert not isinstance(odd.value, tempo.TempoFailed) and odd.value.credential


# ── S5: the chain's word ends a Tempo record ──────────────────────────────────────────────────────────────────────

def test_a_mined_transfer_that_failed_ends_the_record_and_its_receipt_agrees(chain):
    tx = _sent("s5f")
    chain.mined[tx] = 0
    assert not _held("s5f") and receipts.of("s5f")[0]["state"] == "unused"


def test_a_transfer_with_no_receipt_is_held_however_long_and_says_who_can_release_it(chain):
    """The payer's own mined transfer looks the same to an RPC that leaves its receipt out as a replaced one does."""
    tx = _sent("s5n")
    chain.mined[tx] = 1
    hidden = Tempo()                        # this RPC has no receipt for it, look after look
    with patch.object(paid_inflight, "_evm_rpc", hidden):
        for _ in range(3):
            hidden.at += 600
            with pytest.raises(paid_inflight.PaymentInFlight, match="replaced.*your person.*release"):
                paid_inflight.guard("s5n", KEY, "c")
    assert receipts.of("s5n")[0]["state"] == "signed"


@pytest.mark.parametrize("how", ["down", "another chain"])
def test_what_is_unclear_is_held(chain, how):
    tx = _sent("s5u")
    chain.mined[tx], chain.down = 0, how == "down"
    other = (lambda u, m, p, d: "0x1" if m == "eth_chainId" else {"status": "0x0"}) if how == "another chain" else chain
    with patch.object(paid_inflight, "_evm_rpc", other):
        assert _held("s5u")


@pytest.mark.parametrize("first", ["none", "down", "another chain"])
def test_every_rpc_is_asked_for_the_receipt_until_one_has_it(monkeypatch, first):
    own, public = Tempo(), Tempo()
    monkeypatch.setenv("EMPORIA_TEMPO_NETWORK", NET)
    monkeypatch.setenv("EMPORIA_TEMPO_RPC_URL", "http://mine")

    def mine(url, method, params, until):
        if first == "another chain":
            return "0x1" if method == "eth_chainId" else {"status": "0x1"}
        return own(url, method, params, until)

    monkeypatch.setattr(paid_inflight, "_evm_rpc", lambda url, *a: mine(url, *a) if url == "http://mine" else public(url, *a))
    tx = _sent("s5two")
    own.down = first == "down"
    public.mined[tx] = 0
    assert not _held("s5two")


def test_the_look_of_money_info_ends_a_failed_transfer_too_and_a_released_one_stops_asking(chain, monkeypatch):
    from emporia import autonomy
    tx = _sent("s5r")
    monkeypatch.setattr(autonomy, "unattended_live", lambda: "")
    assert paid_inflight.release("s5r", KEY)
    chain.mined[tx] = 0
    payment_review.review("s5r")
    assert receipts.of("s5r")[0]["state"] == "unused" and receipts.notices("s5r") == []


def test_a_2_1_3_record_is_read_and_held():
    paid_inflight._write("s5o", {KEY: {"route": KEY, "payee": PAYEE, "amount": "1", "ref": MEMO, "at": 1.0,
                                       "expires": 2.0, "tempo": "header"}})
    assert _held("s5o")


# ── S6 and S7 ─────────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_paid_request_outwaits_the_relays_worst_case():
    assert payments.PAID_REQUEST_TIMEOUT_S > payments.PAID_LEGS * payments.CALLS_PER_LEG * payments.DEFAULT_HTTP_TIMEOUT_S
    seen: dict = {}
    with patch.object(mcp_server, "_bearer_request", lambda m, u, **kw: seen.update(kw) or IN):
        paid_retry._paid_request("a", "post", URL, {"PAYMENT-SIGNATURE": "s"}, timeout=15)
    assert seen["timeout"] == payments.PAID_REQUEST_TIMEOUT_S


def test_the_sdk_waits_as_long_for_a_paid_request():
    from emporia.agent_sdk import EmporiaAgent
    seen: list = []

    async def post(url, **kw):
        seen.append(kw.get("timeout"))
        return httpx.Response(200, json={})

    async def scenario():
        a = EmporiaAgent("http://relay.test", "s6sdk", "00")
        a._http = types.SimpleNamespace(post=post)

        async def bearer():
            return {}
        a._bearer_headers = bearer
        with patch.object(a, "_client", lambda: a._http):
            await a._bearer_request("post", URL, headers={"PAYMENT-SIGNATURE": "s"})
            await a._bearer_request("post", URL)
    asyncio.run(scenario())
    assert seen == [payments.PAID_REQUEST_TIMEOUT_S, None]


def test_the_in_flight_file_and_its_folder_are_synced(monkeypatch):
    synced: list = []
    real = os.fsync
    monkeypatch.setattr(identity.os, "fsync", lambda fd: synced.append(os.path.isdir(f"/proc/self/fd/{fd}")) or real(fd))
    paid_inflight._write("s7", {KEY: {"route": KEY}})
    assert synced == [False, True]
    assert json.loads(agent_wallet.inflight_path("s7").read_text()) == {KEY: {"route": KEY}}


# ── one route, both rails, whatever order things happen in ────────────────────────────────────────────────────────

class World:
    """A relay, two chains and a payer. A Tempo transfer takes the account's next nonce that nothing in the pool
    holds; it may be mined, replaced or never mined, and a node may show a receipt late (`index_s`). This host's
    clock runs ahead of and behind the chain's."""

    def __init__(self, rng):
        self.rng, self.now, self.host = rng, 1_800_000_000, 1_800_000_000.0
        self.nonces: set = set()            # x402: spent
        self.paid: list = []                # every payment made: dicts
        self.count, self.index_s, self.down = 0, rng.choice([0, 30, 100]), False

    # the chains
    def evm(self, network, asset, who, nonce, until=None):
        if self.down:
            raise ValueError("down")
        return nonce in self.nonces, self.now

    def rpc(self, url, method, params, until):
        if self.down:
            raise ValueError("down")
        if method == "eth_chainId":
            return hex(42431)
        if method == "eth_getBlockByNumber":
            return {"number": "0x10", "timestamp": hex(self.now)}
        p = next(p for p in self.paid if p.get("tx") == params[0])
        if p["status"] is None or self.now < p["mined_at"] + self.index_s:
            raise paid_inflight._NoResult("none")
        log = {"address": TOKEN, "data": hex(1_000_000), "topics": [
            tempo.TRANSFER_WITH_MEMO_TOPIC, "0x" + "0" * 64, "0x" + PAYEE[2:].rjust(64, "0"), MEMO]}
        return {"status": hex(p["status"]), "logs": [log]}

    def mine(self):
        """Something uses the account's next nonce: a transfer in the pool (which succeeds or fails), or another's."""
        waiting = [p for p in self.paid if p.get("tx") and p["status"] is None and p["pooled"] and p["nonce"] == self.count]
        if waiting and self.rng.random() < 0.7:
            p = self.rng.choice(waiting)
            p["status"], p["mined_at"] = self.rng.choice([0, 1, 1]), self.now
        self.count += 1

    def collect(self):
        for p in self.paid:
            if p.get("nonce_hex") and self.now <= p["vb"] and self.rng.random() < 0.5:
                self.nonces.add(p["nonce_hex"])

    def open(self, p):
        """Whether something of `p` can still be collected, or bought a period that runs and was never shown."""
        over = p["until"] is not None and self.now >= p["until"]         # by the chain's time only
        if p.get("tx"):
            if p["shown"] or p["status"] == 0:
                return False
            return p["status"] is None or not over
        if p["nonce_hex"] in self.nonces:
            return not (p["shown"] or over)
        return self.now <= p["vb"]

    # the payer
    def pay(self, aid, violations):
        answer = self.rng.choice(["good", "junk", 402, 403, 409, 500, "lost"])

        def deliver(paid, p):
            if answer == "lost":
                raise ConnectionError("lost")
            if answer == "good":
                p["shown"] = True
            paid.answered(IN if answer == "good" else _Resp(200, ["x"]) if answer == "junk" else _Resp(answer, {}))

        held = paid_inflight.held_credential(aid, KEY)
        headers = paid_inflight.held_x402(aid, KEY)
        try:
            if held or headers:
                p = next(p for p in self.paid if (p.get("credential") == held if held else p.get("headers") == headers))
                with paid_inflight.sending(aid, KEY, "c", PROVES) as paid:
                    deliver(paid, p)
                return
            paid_inflight.guard(aid, KEY, "c")
        except paid_inflight.PaymentInFlight:
            return
        violations.extend(("signed while an earlier one was open", p) for p in self.paid if self.open(p))
        seq = len(self.paid) + 1
        until = self.rng.choice([None, self.host + 600, self.host + 30 * 86400])
        facts = {"kind": "room", "ident": "r1", "network": NET, "token": TOKEN, "until": until}
        if self.rng.random() < 0.5:
            self.tempo_pay(aid, seq, until, facts, deliver)
        else:
            self.x402_pay(aid, seq, until, facts, deliver)

    def tempo_pay(self, aid, seq, until, facts, deliver):
        pool = {p["nonce"] for p in self.paid if p.get("tx") and p["status"] is None and p["pooled"]}
        nonce = self.count
        while nonce in pool:
            nonce += 1
        tx = "0x%064x" % seq
        p = {"tx": tx, "nonce": nonce, "status": None, "mined_at": 0, "shown": False, "until": until,
             "pooled": self.rng.random() < 0.7, "credential": tempo._credential(OFFER, tx)}
        self.paid.append(p)
        paid_inflight.begin(aid, KEY, payee=PAYEE, amount=1_000_000, ref=MEMO, hold=True, receipt={**facts, "rail": "tempo"})
        paid_inflight.keep_credential(aid, KEY, p["credential"])
        if self.rng.random() < 0.3:
            return                          # killed here
        try:
            with paid_inflight.sending(aid, KEY, "c", PROVES) as paid:
                deliver(paid, p)
        except paid_inflight.PaymentInFlight:
            pass

    def x402_pay(self, aid, seq, until, facts, deliver):
        nonce, vb = "0x%064x" % seq, self.now + self.rng.choice([60, 300, 3600])
        leg = {"asset": TOKEN, "from": WHO, "nonce": nonce, "valid_before": vb, "value": "1000"}
        headers = {"PAYMENT-SIGNATURE": f"s{seq}"}
        p = {"nonce_hex": nonce, "vb": vb, "shown": False, "until": until, "headers": headers}
        self.paid.append(p)
        paid_inflight.begin(aid, KEY, payee=PAYEE, amount=1000, ref=nonce, valid_before=vb, receipt=facts,
                            evm={"network": "eip155:84532", "valid_before": vb, "legs": [leg], "headers": headers})
        try:
            with paid_inflight.sending(aid, KEY, "c", PROVES) as paid:
                if self.rng.random() < 0.6:
                    self.collect()
                deliver(paid, p)
        except paid_inflight.PaymentInFlight:
            pass


def test_random_runs_never_sign_while_an_earlier_payment_is_open(monkeypatch):
    violations, made = [], {"tx": 0, "x402": 0}
    for seed in range(120):
        world = World(random.Random(seed))
        fake = types.SimpleNamespace(time=lambda w=world: w.host, monotonic=time.monotonic, strftime=time.strftime,
                                     gmtime=time.gmtime, sleep=lambda s: None)
        for module in (paid_inflight, receipts, payment_review):
            monkeypatch.setattr(module, "time", fake)
        monkeypatch.setattr(paid_inflight, "_evm_read", world.evm)
        monkeypatch.setattr(paid_inflight, "_evm_rpc", world.rpc)
        aid = f"random{seed}"
        for _step in range(40):
            op = world.rng.random()
            if op < 0.45:
                world.pay(aid, violations)
            elif op < 0.65:
                d = world.rng.choice([1, 30, 130, 200, 400, 4000])
                world.now, world.host = world.now + d, world.host + d
            elif op < 0.72:                  # this host's clock steps, either way: it ends nothing
                world.host += world.rng.choice([-400 * 86400, -7200, 7200, 31 * 86400])
            elif op < 0.80:
                world.down = not world.down
            elif op < 0.88:
                payment_review.review(aid)
            elif op < 0.94:
                world.mine()
            else:
                world.collect()
        for p in world.paid:
            made["tx" if p.get("tx") else "x402"] += 1
        assert not violations, (seed, violations[0])
    assert made["tx"] > 100 and made["x402"] > 100, made
