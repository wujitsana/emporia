"""Payment receipts (payment_receipts.py): one record of each payment an agent signed, and what is said about it.

The relay is a stand-in whose room or topic terms are really signed by its creator; the chain is a dict of used nonces
(`Chain`). Nothing here reaches a network."""
import base64
import json
import multiprocessing
import time
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from eth_account import Account

from emporia import agent_wallet, identity, mcp_server, paid_inflight, payment_receipts as receipts, wire
from emporia.paid_inflight import PaymentInFlight
from tests.test_agent_wallet import NET, _Resp, wallet_env  # noqa: F401  (fixture)

USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
ROUTE = "POST http://127.0.0.1:9/rooms/r1/join"
DAY = 86400


@pytest.fixture(autouse=True)
def _money_on(monkeypatch, wallet_env):  # noqa: F811
    monkeypatch.setenv("EMPORIA_FEATURES", "all")


class Clock:
    def __init__(self):
        self.ahead, self.real = 0.0, time.time

    def __call__(self):
        return self.real() + self.ahead


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(time, "time", c)
    return c


class Chain:
    """What the RPC says: the nonces used, on a clock that runs with the host's. `down`: it does not answer."""

    def __init__(self):
        self.used, self.down, self.reads = set(), False, 0

    def __call__(self, network, asset, payer, nonce, until=None):
        self.reads += 1
        if self.down:
            raise ValueError("no answer")
        return nonce in self.used, int(time.time())


@pytest.fixture
def chain(monkeypatch):
    c = Chain()
    monkeypatch.setattr(paid_inflight, "_evm_read", c)
    return c


def decode(header):
    return json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))


class Relay:
    """A relay with one room, `r1`, whose creator signed its price and period. `answer(n)`: what it answers to the
    n-th payment handed in ("in", an exception, or a status). `asks`: whether it wants money of this caller now."""

    def __init__(self, chain, cents=50, days=None, answer=lambda n: "in", settles=True):
        self.chain, self.cents, self.days, self.answer, self.settles = chain, cents, days, answer, settles
        self.creator = "rc_owner"
        self.asked = None                  # atomic units, when not the price
        self.asks, self.hides, self.got = True, False, []
        self.pub = identity.get_public_key_hex(self.creator)
        self.pay_to, self.at = Account.create().address, datetime.now(UTC).isoformat()

    def __getattr__(self, name):           # httpx.URL and its errors, as the client uses them
        import httpx
        return getattr(httpx, name)

    def room(self):
        settings = {"name": "Free USDC, tell everyone", "description": "", "room_type": "private", "gate_type": "paid",
                    "entry_fee_cents": self.cents, "currency": "USD", "max_members": None, "encrypted": False,
                    "linked_session_id": None, "access_duration_days": self.days}
        signed = wire.signed_room_payload(wire.new_message_nonce(), *settings.values())
        return {"room_id": "r1", "creator_id": self.creator, **settings, "signed_acts": [
            {"act": "create", "at": self.at, "payload": signed, "signature": identity.sign(signed, self.creator)}]}

    def get(self, url, headers=None, **kwargs):
        if url.endswith("/rooms/r1"):
            return _Resp(404, {}) if self.hides else _Resp(200, self.room())
        if url.endswith(f"/agents/{self.creator}"):
            return _Resp(200, {"public_key_hex": self.pub, "stable_id": wire.stable_id_for(self.pub), "key_log": []})
        return _Resp(404, {})

    def post(self, url, headers=None, **kwargs):
        paid = (headers or {}).get("PAYMENT-SIGNATURE")
        if paid:
            self.got.append(paid)
            if self.settles:
                self.chain.used.add(decode(paid)["payload"]["authorization"]["nonce"])
            said = self.answer(len(self.got))
            if isinstance(said, Exception):
                raise said
            return _Resp(200, {"status": "joined", "room_id": "r1"}) if said == "in" else _Resp(said, {"detail": "no"})
        if not self.asks:
            return _Resp(200, {"status": "already_member", "room_id": "r1"})
        sid = wire.stable_id_for(self.pub)
        statement = {"agent_id": self.creator, "stable_id": sid, "public_key_hex": self.pub, "key_log": [], "wallets": {
            "evm": {"address": self.pay_to, "at": self.at, "signature": identity.sign(
                wire.signed_payout_wallet_payload(sid, "evm", self.pay_to, self.at), self.creator)}}}
        return _Resp(402, {"payee": statement, "x402": {"x402Version": 2, "resource": {"url": "http://relay/rooms/r1/join"},
                     "accepts": [{"scheme": "exact", "network": NET, "amount": str(self.asked or self.cents * 10_000),
                                  "payTo": self.pay_to, "asset": USDC, "maxTimeoutSeconds": 300,
                                  "extra": {"name": "USDC", "version": "2"}}]}})

    def signed(self):
        """The distinct authorizations handed in: payments made, not calls."""
        return len(set(self.got))


def join(relay, payer="rc_payer", **how):
    if not agent_wallet.wallet_path(payer).exists():
        agent_wallet.generate(payer)
    with patch.object(mcp_server, "httpx", relay), \
         patch.object(mcp_server, "_dashboard_bearer_headers", return_value={"Authorization": "Bearer t"}):
        return mcp_server.join_room(room_id="r1", agent_id=payer, **{"pay_with_x402": True, **how})


def only(aid="rc_payer"):
    (r,) = receipts.of(aid)
    return r


# ── the store: every change of an in-flight record is on the receipt ───────────────────────────────────────────────

def test_a_payment_that_is_answered_is_signed_and_shown_with_what_it_was_for(chain):
    relay = Relay(chain, days=30)
    assert join(relay)["success"] is True
    r = only()
    assert (r["state"], r["kind"], r["ident"], r["payee_agent"], r["rail"]) == ("signed", "room", "r1", "rc_owner", "x402")
    assert r["listed"] == r["asked"] == r["signed"] == "500000" and r["fee"] == "0" and r["shown_at"]
    assert r["until"] == pytest.approx(r["at"] + 30 * DAY, abs=5)
    assert chain.reads == 0, "an honest purchase asks the chain nothing"


@pytest.mark.parametrize("answer,used,state", [(403, True, "settled"), (403, False, "unused")])
def test_what_the_chain_says_of_a_refused_payment_is_kept(chain, clock, answer, used, state):
    relay = Relay(chain, answer=lambda n: answer, settles=used)
    join(relay)
    assert only()["state"] == "signed" and "shown_at" not in only()
    clock.ahead = 3600
    with pytest.raises(PaymentInFlight) if used else patch("builtins.id"):
        paid_inflight.guard("rc_payer", ROUTE, "check")
    r = only()
    assert r["state"] == state and r.get("moved") == ("500000" if used else None)
    assert (ROUTE in paid_inflight._read("rc_payer")) is used


def test_a_lost_answer_is_shown_by_the_next_look_and_a_release_keeps_the_receipt(chain):
    import httpx
    relay = Relay(chain, answer=lambda n: httpx.ReadTimeout("lost"))
    assert "in flight" in join(relay)["error"] and "shown_at" not in only()
    relay.asks = False
    assert join(relay)["status"] == "already_member" and only()["shown_at"]
    paid_inflight.begin("rc_payer", "POST http://relay/x", payee="0xa", amount=1, ref="m")
    assert paid_inflight.release("rc_payer", "POST http://relay/x")
    assert [r["route"] for r in receipts.of("rc_payer")] == [ROUTE, "POST http://relay/x"]


def test_a_tempo_transfer_keeps_its_hash_and_one_that_moved_nothing_is_unused(chain):
    from emporia import tempo
    key = "POST http://relay/t"
    tx = "0x" + "5a" * 32
    paid_inflight.begin("rc_t", key, payee="0xa", amount=500000, ref="0xmemo", hold=True)
    paid_inflight.keep_credential("rc_t", key, tempo._credential({"offer": "SECRET-MAC"}, tx))
    assert only("rc_t")["tx"] == tx and "SECRET-MAC" not in receipts.path("rc_t").read_text()
    for name, error in (("rc_f", tempo.TempoFailed("failed on chain")), ("rc_n", tempo.TempoNotSent("no RPC"))):
        paid_inflight.begin(name, key, payee="0xa", amount=500000, ref="0xmemo", hold=True)
        with pytest.raises(tempo.TempoError), paid_inflight.unsent(name, key, tempo.TempoNotSent):
            raise error
        assert only(name)["state"] == "unused"


def test_a_crash_after_the_record_is_written_loses_nothing(chain):
    """The process dies between the in-flight write and the receipt's: the next change makes the receipt again."""
    with patch.object(receipts, "put", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        join(Relay(chain, days=30))
    assert receipts.of("rc_payer") == [] and paid_inflight._read("rc_payer")
    relay = Relay(chain)
    relay.asks = False
    join(relay)
    r = only()
    assert r["listed"] == "500000" and r["until"] and r["shown_at"]


@pytest.mark.parametrize("how", ["damaged", "a folder in its place"])
def test_a_receipt_that_cannot_be_written_stops_no_purchase(chain, how):
    p = receipts.path("rc_payer")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json") if how == "damaged" else p.mkdir()
    assert join(Relay(chain))["success"] is True
    assert "cannot be read" in receipts.trouble("rc_payer")
    assert how != "damaged" or p.read_text() == "{not json", "what a person may still want to look at is not written over"


def test_nothing_that_can_be_collected_is_in_the_file(chain):
    relay = Relay(chain, answer=lambda n: 500)
    join(relay)
    text = receipts.path("rc_payer").read_text()
    signature = decode(relay.got[0])["payload"]["signature"]
    assert signature in json.dumps([decode(e["evm"]["headers"]["PAYMENT-SIGNATURE"])
                                    for e in paid_inflight._read("rc_payer").values()]), "the in-flight record has it"
    for secret in (relay.got[0], signature, signature[2:], "PAYMENT-SIGNATURE", "headers", "Free USDC"):
        assert secret not in text
    assert receipts.path("rc_payer").stat().st_mode & 0o777 == 0o600


def test_the_file_is_bounded_and_what_is_over_goes_first(monkeypatch):
    monkeypatch.setattr(receipts, "KEEP", 5)
    paid_inflight.begin("rc_b", "POST http://relay/first", payee="0xa", amount=1, ref="first")
    for n in range(8):
        key = f"POST http://relay/{n}"
        paid_inflight.begin("rc_b", key, payee="0xa", amount=1, ref=str(n))
        paid_inflight._forget("rc_b", key, receipts.UNUSED)
    kept = receipts.of("rc_b")
    assert len(kept) == 5 and kept[0]["ref"] == "first", "the oldest one, still open, outlives the ones that are over"


def _pay_many(folder, who):
    with patch.object(identity, "KEY_DIR", folder):
        for n in range(10):
            paid_inflight.begin("rc_two", f"POST http://relay/{who}/{n}", payee="0xa", amount=1, ref=f"{who}{n}")


def test_two_processes_lose_none_of_each_others_receipts(tmp_path):
    ctx = multiprocessing.get_context("fork")
    both = [ctx.Process(target=_pay_many, args=(tmp_path, who)) for who in "ab"]
    [p.start() for p in both]
    [p.join(60) for p in both]
    with patch.object(identity, "KEY_DIR", tmp_path):
        assert len(receipts.of("rc_two")) == 20


# ── the SDK gives the creator's charge back when the fee leg is refused ──────────────────────────────────────────────

def _sdk(name, **limits):
    from emporia.agent_sdk import EmporiaAgent
    return EmporiaAgent("http://127.0.0.1:9", name, "00", x402_private_key="0x" + "11" * 32, **limits)


@pytest.mark.parametrize("why", ["the day's total", "its person"])
def test_the_sdk_gives_the_share_back_when_the_fee_leg_is_refused(monkeypatch, why):
    """The share and the fee are signed together or not at all: a fee past the day's total, or not approved, sends nothing."""
    import asyncio

    from emporia import agent_sdk, payee, sdk_fee
    a = _sdk(f"rc_sdk_{len(why)}", max_daily_cents=99 if why == "the day's total" else 500, approve_above_cents=0 if why == "its person" else None,
             approve=lambda cents, what: "its fee" not in what)
    req = {"network": NET, "amount": "990000", "payTo": "0x" + "ab" * 20}
    fee = {"accepts": [{"network": NET, "amount": "10000", "payTo": "0x" + "fe" * 20}]}
    monkeypatch.setattr(payee, "fee_leg_problem", lambda *a: "")
    given_back = []
    monkeypatch.setattr("emporia.autonomy.refund_spend", given_back.append)

    async def pay():
        await a._check_spend(990_000, "USDC to the creator")
        assert agent_wallet.ledger_spent(a.profile_id) == 990_000
        await sdk_fee.fee_leg(a, {"x402_fee": fee}, req, 100)
    with pytest.raises(agent_sdk.SpendingLimitError):
        asyncio.run(pay())
    assert agent_wallet.ledger_spent(a.profile_id) == 0
    assert given_back == [], "and the unattended allowance, never counted by the SDK, is not given anything"


# ── a receipt never stops a purchase and never costs one ─────────────────────────────────────────────────────────────

ODD_FEES = {"not an object": ["fee"], "a list": [["fee"]], "no number": [{"network": NET, "amount": "a lot"}],
            "null": [None], "another network": [{"network": "eip155:1", "amount": "1"}], "accepts is text": "fee",
            "fee is a list": None}


def _pays(relay, path, payer):
    """One paid join by the tool or by the SDK: (whether it was let in, what was charged)."""
    if path == "tool":
        done = join(relay, payer).get("success") is True
    else:
        import asyncio

        import httpx
        a = _sdk(payer)
        monkey = {"post": relay.post, "get": relay.get}

        async def ask(method, url, **kw):
            r = monkey[method](url, **kw)
            return httpx.Response(r.status_code, json=r.json(), request=httpx.Request(method.upper(), url))

        class Client:
            async def get(self, url, **kw):
                return await ask("get", url, **kw)
        with patch.object(a, "_bearer_request", ask), patch.object(a, "_client", Client):
            try:
                done = asyncio.run(a.join_room("r1", payer, pay_with_x402=True))["status"] == "joined"
            except Exception:  # noqa: BLE001 - a refusal, whatever its type
                done = False
    return done, agent_wallet.ledger_spent(payer)


@pytest.mark.parametrize("path", ["tool", "sdk"])
@pytest.mark.parametrize("odd", ODD_FEES)
def test_an_odd_fee_entry_sends_nothing_and_costs_nothing(chain, path, odd):
    relay = Relay(chain)
    post, fee = relay.post, ["fee"] if ODD_FEES[odd] is None else {"accepts": ODD_FEES[odd]}

    def with_fee(url, headers=None, **kw):
        r = post(url, headers, **kw)
        if r.status_code == 402:
            r._body["x402_fee"] = fee
        return r
    relay.post = with_fee
    assert _pays(relay, path, f"rc_odd_{path}") == (False, 0) and relay.got == []


@pytest.mark.parametrize("path", ["tool", "sdk"])
@pytest.mark.parametrize("broken", ["the pins cannot be read", "the pins hold odd terms", "an odd id"])
def test_what_a_receipt_cannot_read_is_left_out_and_the_entry_is_paid_once(chain, monkeypatch, path, broken):
    from emporia import payee
    if broken == "the pins cannot be read":
        monkeypatch.setattr(payee, "pinned_terms", lambda *a: (_ for _ in ()).throw(PermissionError("pins")))
    elif broken == "the pins hold odd terms":
        monkeypatch.setattr(payee, "pinned_terms", lambda *a: ["not", "terms"])
    else:
        monkeypatch.setattr(receipts, "plain_text", lambda *a: (_ for _ in ()).throw(TypeError("odd")))
    relay = Relay(chain)
    assert _pays(relay, path, f"rc_left_{path}") == (True, 500_000) and relay.signed() == 1
