"""Money audit 12-10, client side: a hostile relay (or one working with a room's creator) cannot make the agent pay
more, pay the wrong party, or pay twice.

M1  the fee leg signed is the fee leg checked (MCP, wallet, signer; the SDK signs what it checked)
M2  a paid entry whose terms the relay will not show is not paid (MCP rooms and topics, SDK)
M3  an x402 payment ends on a 200 or on the chain's word, never on a relay's refusal or this host's clock
M8  only the newest payout wallet a payee signed is paid
M7  the in-flight texts name a payment's state plainly

No network: every chain read is replaced here, and the sockets are closed by conftest anyway."""
from __future__ import annotations

import asyncio
import base64
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

pytest.importorskip("eth_account")
from eth_account import Account

from emporia import agent_wallet, autonomy, identity, mcp_server, paid_inflight, payee, signer, wire, x402_payer
from emporia.agent_sdk import EmporiaAgent
from tests.test_agent_wallet import NET, _Resp, wallet_env  # noqa: F401  (fixture)
from tests.test_money_fixes import _post
from tests.test_payee_binding import _creator_relay, _join_paying
from tests.test_signer import AGENT, _challenge_for, held  # noqa: F401  (fixture)
from emporia import signer_fee
from tests.test_signer_fee_address import pin_fee_address

USDC = "0x036CbD53842c5426634e7929541eC2318f3dCF7e"


@pytest.fixture(autouse=True)
def _money_feature_on(monkeypatch):
    monkeypatch.setenv("EMPORIA_FEATURES", "all")


def _hex(n: int, byte: str) -> str:
    return "0x" + byte * n


def _leg(amount: int, to: str, extra: dict | None = None, scheme: str = "exact") -> dict:
    return {"scheme": scheme, "network": NET, "amount": str(amount), "payTo": to, "asset": USDC,
            "maxTimeoutSeconds": 300, "extra": {"name": "USDC", "version": "2"} if extra is None else extra}


def _decode(header: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))


# ── M1: the fee leg checked is the fee leg signed ─────────────────────────────────────────────────────────────────

FEE_TO = Account.create().address
OTHER = Account.create().address
CARD = {"fee_bps": 100, "fee_address": FEE_TO}


@pytest.fixture
def card_ok(monkeypatch):
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: {"ok": True})
    monkeypatch.setattr(mcp_server.fetch, "get", lambda url, **k: SimpleNamespace(json=lambda: CARD))


def _with_fee(relay, accepts: list[dict]):
    relay.challenge["x402_fee"] = {"x402Version": 2, "resource": {"url": "http://relay/rooms/r1/join"},
                                   "accepts": accepts}
    return relay


def test_mcp_pins_the_fee_body_to_the_entry_it_checked_and_hands_over_the_card(wallet_env, card_ok, monkeypatch):  # noqa: F811
    """A decoy fee entry the card allows (but the wallet would skip), then one to an address of the relay's choosing
    at 3%: the wallet is given the checked entry alone, with the card and the signed price to check it again."""
    decoy = _leg(10_000, FEE_TO, extra={})
    chosen = _leg(30_000, OTHER)
    relay = _with_fee(_creator_relay("mh_decoy_owner", 100, 990_000), [decoy, chosen])
    seen = {}

    def sign_entry(aid, body, network="", **kw):
        seen.update(body=body, **kw)
        raise agent_wallet.AgentWalletError("stopped here")
    monkeypatch.setattr(agent_wallet, "sign_entry", sign_entry)
    out = _join_paying(relay, "mh_decoy_payer")
    assert out["success"] is False and "stopped here" in out["error"]
    assert seen["body"]["x402_fee"]["accepts"] == [decoy], "only the fee entry checked goes to signing"
    assert seen["card"] == CARD and seen["max_cents"] == 100


def test_mcp_signs_no_decoy_fee_entry_end_to_end(wallet_env, card_ok):  # noqa: F811
    """The same decoy against the real wallet: the checked entry cannot be signed, so nothing is, and the creator's
    charge is given back. The entry the relay wanted signed never is."""
    relay = _with_fee(_creator_relay("mh_decoy_owner2", 100, 990_000), [_leg(10_000, FEE_TO, extra={}),
                                                                         _leg(30_000, OTHER)])
    out = _join_paying(relay, "mh_decoy_payer2")
    assert out["success"] is False
    assert not any("PAYMENT-SIGNATURE" in c["headers"] for c in relay.calls)
    assert agent_wallet.ledger_spent("mh_decoy_payer2") == 0


def test_mcp_pays_an_honest_fee_leg_to_the_cards_address(wallet_env, card_ok):  # noqa: F811
    relay = _with_fee(_creator_relay("mh_fee_owner", 100, 990_000), [_leg(10_000, FEE_TO)])
    out = _join_paying(relay, "mh_fee_payer")
    assert out["success"] is True, out
    paid = relay.calls[-1]["headers"]
    assert _decode(paid["PAYMENT-SIGNATURE-FEE"])["accepted"]["payTo"] == FEE_TO


def test_the_wallet_checks_the_fee_entry_it_signs_against_the_card(wallet_env, monkeypatch):  # noqa: F811
    """sign_entry itself, handed a card: a fee leg to an address off the card, or with a card that does not check out,
    is not signed and the creator's charge is given back. (Handed no card at all, it keeps the older checks: the
    next test.)"""
    from conftest import payee_for
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: {"ok": c is CARD})
    agent_wallet.generate("mh_wallet")
    to = Account.create().address

    def body(fee_to: str) -> dict:
        return {"x402": {"x402Version": 2, "resource": {"url": "http://relay/r"}, "accepts": [_leg(990_000, to)]},
                "x402_fee": {"x402Version": 2, "resource": {"url": "http://relay/r"}, "accepts": [_leg(10_000, fee_to)]},
                "payee": payee_for(evm=to)}
    with pytest.raises(agent_wallet.AgentWalletError, match="fee address on its card"):
        agent_wallet.sign_entry("mh_wallet", body(OTHER), card=CARD)
    with pytest.raises(agent_wallet.AgentWalletError, match="card could not be read"):
        agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card=dict(CARD))          # a card that does not verify
    with pytest.raises(agent_wallet.AgentWalletError, match="card could not be read"):
        agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card={})                  # handed, but empty
    with pytest.raises(agent_wallet.AgentWalletError, match="its payee signed"):
        agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card=CARD, max_cents=99)  # 0.99 + 0.01 over 0.99
    assert agent_wallet.ledger_spent("mh_wallet") == 0
    assert set(agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card=CARD, max_cents=100)) == {
        "PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE"}


def test_the_signer_checks_the_fee_leg_against_the_card_it_is_handed(held, monkeypatch):  # noqa: F811
    """The signer re-applies the check on the card it is handed: a fee leg to an address off the card, or with a card
    that does not verify, is refused; the card's own address passes."""
    _, app = held
    fee_to = Account.create().address
    card = {"fee_bps": 100, "fee_address": fee_to}
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: {"ok": c == card})
    signer._CREATOR_LEGS.clear()
    assert agent_wallet.sign_exact(AGENT, _challenge_for(200))         # the creator's share, signed by the signer
    leg = dict(_challenge_for(2)["x402"]["accepts"][0])

    def fee_leg(to: str, **extra) -> httpx.Response:
        fee = {"x402Version": 2, "resource": {"url": "http://relay/r"}, "accepts": [dict(leg, payTo=to)]}
        return _post(app, "/v1/x402", {"body": {"x402": fee}, "network": leg["network"], "fee_leg": True, **extra})
    # the signer's own pin of the relay's fee address passes each leg here, so what refuses is the card check
    elsewhere = Account.create().address
    pin_fee_address(elsewhere)
    r = fee_leg(elsewhere, card=card)
    assert r.status_code == 403 and "fee address on its card" in r.text, r.text
    signer_fee.pins_path(AGENT).unlink()   # a pin is never overwritten: start this relay's record again
    pin_fee_address(fee_to)
    r = fee_leg(fee_to, card={**card, "fee_address": "0x" + "ab" * 20})            # not the card that verifies
    assert r.status_code == 403, r.text
    r = fee_leg(fee_to, card=card, max_cents=202)                                  # 2.00 + 0.02
    assert r.status_code == 200 and _decode(r.json()["header"])["accepted"]["payTo"] == fee_to, r.text


def test_an_older_client_behind_this_signer_still_pays_a_fee_leg_under_the_older_checks(held, monkeypatch):  # noqa: F811
    """N-1 (review A15-1): a 2.1.2 client hands the signer no card. Its fee leg keeps exactly the 2.1.2 checks (bound
    to a creator leg this signer signed, under the 3% cap) and is signed; the card is never asked for."""
    _, app = held
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: pytest.fail("no card was handed over"))
    signer._CREATOR_LEGS.clear()
    leg = dict(_challenge_for(2)["x402"]["accepts"][0])
    fee_to = Account.create().address
    pin_fee_address(fee_to)                # what the signer learned at `signer add`: its own check, the client's aside

    def fee_leg(amount_cents: int) -> httpx.Response:
        fee = {"x402Version": 2, "resource": {"url": "http://relay/r"},
               "accepts": [dict(leg, payTo=fee_to, amount=str(amount_cents * 10_000))]}
        return _post(app, "/v1/x402", {"body": {"x402": fee}, "network": leg["network"], "fee_leg": True})
    r = fee_leg(2)
    assert r.status_code == 403, r.text                                    # no creator leg signed yet: as in 2.1.2
    assert agent_wallet.sign_exact(AGENT, _challenge_for(200))
    r = fee_leg(7)
    assert r.status_code == 403 and "more than" in r.text, r.text          # over the 3% cap: as in 2.1.2
    r = fee_leg(2)
    assert r.status_code == 200 and _decode(r.json()["header"])["accepted"]["payTo"] == fee_to, r.text


def test_the_wallet_handed_no_card_keeps_the_older_fee_checks(wallet_env, monkeypatch):  # noqa: F811
    """The wallet side of the same: sign_entry with no card (an older caller) signs a fee leg under the 3% cap and
    refuses one over it, without asking for a card."""
    from conftest import payee_for
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: pytest.fail("no card was handed over"))
    agent_wallet.generate("mh_old_client")
    to = Account.create().address

    def body(fee: int) -> dict:
        return {"x402": {"x402Version": 2, "resource": {"url": "http://relay/r"}, "accepts": [_leg(990_000, to)]},
                "x402_fee": {"x402Version": 2, "resource": {"url": "http://relay/r"}, "accepts": [_leg(fee, OTHER)]},
                "payee": payee_for(evm=to)}
    with pytest.raises(agent_wallet.AgentWalletError, match="more than"):
        agent_wallet.sign_entry("mh_old_client", body(40_000))                     # 4% of the whole
    assert set(agent_wallet.sign_entry("mh_old_client", body(10_000))) == {"PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE"}


def test_the_sdk_signs_the_fee_entry_it_checked_never_another(monkeypatch):
    """The SDK twin (`sdk_fee.fee_leg`) checks one entry and signs that same one: a second entry to another address is
    never what gets signed."""
    from emporia.sdk_fee import fee_leg
    from tests.test_fee_leg_card import _Agent
    monkeypatch.setattr(identity, "verify_relay_card", lambda c: {"ok": True})
    monkeypatch.setattr("emporia.agent_wallet.refund_daily", lambda *a, **k: None)
    checked = _leg(10_000, FEE_TO, scheme="upto")
    detail = {"x402_fee": {"resource": {"url": "http://relay/x"}, "accepts": [checked, _leg(29_000, OTHER)]}}
    got = asyncio.run(fee_leg(_Agent(CARD), detail, {"network": NET, "amount": "990000"}, 100))
    accepted = _decode(got["PAYMENT-SIGNATURE-FEE"])["accepted"]
    assert accepted["payTo"] == FEE_TO and accepted["amount"] == "10000"


# ── M2: terms the relay will not show are not paid ────────────────────────────────────────────────────────────────

def _hiding(relay, path: str, status: int = 403):
    shown = relay.get

    def get(url, headers=None, **kwargs):
        return _Resp(status, {"detail": "Private room — not a member"}) if url.endswith(path) else shown(url, headers,
                                                                                                         **kwargs)
    relay.get = get
    return relay


def test_mcp_does_not_pay_a_room_whose_terms_the_relay_hides(wallet_env):  # noqa: F811
    relay = _hiding(_creator_relay("mh_hidden_owner", 100, 5_000_000), "/rooms/r1")
    out = _join_paying(relay, "mh_hidden_payer")
    assert out["success"] is False and "would not show room r1's terms" in out["error"], out
    assert "nothing was paid" in out["error"]
    assert not any("PAYMENT-SIGNATURE" in c["headers"] for c in relay.calls)


def test_mcp_does_not_pay_a_topic_whose_terms_the_relay_hides(wallet_env):  # noqa: F811
    relay = _creator_relay("mh_hidden_topic_owner", 100, 1_000_000)        # it serves no topic: a 404
    agent_wallet.generate("mh_hidden_topic_payer")
    with patch.object(mcp_server, "httpx", relay), \
         patch.object(mcp_server, "_dashboard_bearer_headers", return_value={"Authorization": "Bearer t"}):
        out = mcp_server.subscribe_agora_topic(topic_slug="club", agent_id="mh_hidden_topic_payer", pay_with_x402=True)
    assert out["success"] is False and "would not show topic club's terms" in out["error"], out
    assert not any("PAYMENT-SIGNATURE" in c["headers"] for c in relay.calls)


@pytest.mark.parametrize("kind,key", [("room", "room_id"), ("topic", "slug")])
@pytest.mark.parametrize("named", ["X1", "x2", "x1 ", None])
def test_terms_of_another_room_or_topic_than_the_one_asked_for_are_refused(wallet_env, monkeypatch, kind, key, named):  # noqa: F811
    monkeypatch.setattr(payee, f"{kind}_terms", lambda entry, *a: ({"mh_o"}, 100))
    with pytest.raises(payee.PayeeError, match=f"was asked for {kind} x1 and shows"):
        payee.entry_terms(kind, "x1", "http://relay", {key: named})
    assert payee.pinned_terms(kind, "x1", "http://relay") == {}
    assert payee.entry_terms(kind, "x1", "http://relay", {key: "x1"}) == ({"mh_o"}, 100)


def test_terms_checked_once_hold_a_renewal_the_relay_does_not_show(wallet_env):  # noqa: F811
    """A member renewing an expired window may be refused the card by an honest relay: the terms this client read and
    checked before hold it (same creator, at most the same fee). Only for that relay and that room."""
    relay = _creator_relay("mh_renew_owner", 150, 1_500_000)
    room = relay.get("http://relay/rooms/r1").json()
    key = identity.get_public_key_hex("mh_renew_owner")
    assert payee.entry_terms("room", "r1", "http://relay", room, key) == ({"mh_renew_owner"}, 150)
    assert payee.entry_terms("room", "r1", "http://relay", None) == ({"mh_renew_owner"}, 150)
    for kind, ident, url in (("room", "r2", "http://relay"), ("room", "r1", "http://other.relay"),
                             ("topic", "r1", "http://relay")):
        with pytest.raises(payee.PayeeError, match="would not show"):
            payee.entry_terms(kind, ident, url, None)


def test_the_sdk_does_not_pay_a_room_or_topic_whose_terms_the_relay_hides():
    import uuid
    a = EmporiaAgent("http://hidden.test", f"sdk_hidden_{uuid.uuid4().hex[:8]}", "00")

    async def refused(method, url, **kw):
        return httpx.Response(403, json={"detail": "Private room — not a member"}, request=httpx.Request(method, url))
    a._bearer_request = refused
    with pytest.raises(payee.PayeeError, match="would not show room r1's terms"):
        asyncio.run(a._room_terms("r1"))
    with pytest.raises(payee.PayeeError, match="would not show topic club's terms"):
        asyncio.run(a._topic_terms("club"))


# ── M3: a payment ends on a 200 or the chain's word ───────────────────────────────────────────────────────────────

ROUTE = "POST http://relay/rooms/r1/join"


def _evm_record(aid: str, *, valid_before: int, tag: str = "") -> dict:
    leg = {"asset": USDC, "from": _hex(20, "cd"), "nonce": _hex(32, "12")}
    headers = {"PAYMENT-SIGNATURE": "signed-authorization"}
    paid_inflight.begin(aid, ROUTE, payee=_hex(20, "ab"), amount=1_000_000, ref=leg["nonce"],
                        valid_before=valid_before, tag=tag,
                        evm={"network": NET, "valid_before": valid_before, "legs": [leg], "headers": headers})
    return headers


def _run_out(aid: str) -> None:
    with paid_inflight._held(aid):
        entries = paid_inflight._read(aid)
        entries[ROUTE]["expires"] = 1.0
        paid_inflight._write(aid, entries)


@pytest.mark.usefixtures("wallet_env")
def test_while_it_can_be_used_the_same_authorization_is_handed_in_and_only_for_its_own_tag():
    headers = _evm_record("mh_held", valid_before=int(time.time()) + 300)
    assert paid_inflight.held_x402("mh_held", ROUTE) == headers
    assert paid_inflight.held_x402("mh_held", ROUTE, tag="bls_other0001") == {}
    with pytest.raises(paid_inflight.PaymentInFlight):
        paid_inflight.begin("mh_held", ROUTE, payee="0x1", amount=1, valid_before=int(time.time()) + 300)
    _run_out("mh_held")
    assert paid_inflight.held_x402("mh_held", ROUTE) == {}, "run out: the chain is asked instead"
    with pytest.raises(paid_inflight.PaymentInFlight):     # nor does `begin` replace it on the clock's word
        paid_inflight.begin("mh_held", ROUTE, payee="0x1", amount=1, valid_before=int(time.time()) + 300)


@pytest.mark.usefixtures("wallet_env")
@pytest.mark.parametrize("read, words, kept", [
    (lambda *a: (True, 2_000_000_000), "went through on chain", True),
    (lambda *a: (_ for _ in ()).throw(ValueError("no answer")), "unresolved", True),
    (lambda *a: (False, 1_000_000_000), "not yet on the chain's", True),          # the chain's clock is not past it
    (lambda *a: (False, 2_000_000_000), None, False),                              # unused, and past it: dropped
])
def test_past_its_deadline_only_the_chain_drops_the_record(monkeypatch, read, words, kept):
    import uuid
    aid = f"mh_chain_{uuid.uuid4().hex[:6]}"
    _evm_record(aid, valid_before=1_500_000_000, tag="bls_held00001")
    _run_out(aid)
    monkeypatch.setattr(paid_inflight, "_evm_read", read)
    if words:
        with pytest.raises(paid_inflight.PaymentInFlight, match=words) as said:
            paid_inflight.guard(aid, ROUTE, "list_rooms shows it.")
        assert "no longer" not in str(said.value)
    else:
        paid_inflight.guard(aid, ROUTE, "list_rooms shows it.")
    assert bool(paid_inflight._read(aid)) is kept
    if words == "went through on chain":
        assert paid_inflight._read(aid)[ROUTE]["landed"] is True
        monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: pytest.fail("a landed payment is not read again"))
        with pytest.raises(paid_inflight.PaymentInFlight, match="went through on chain"):
            paid_inflight.guard(aid, ROUTE, "list_rooms shows it.")


def _signed(valid_before: int, nonce_byte: str) -> str:
    payload = {"x402Version": 2, "accepted": {"network": NET, "asset": USDC, "payTo": _hex(20, "ab"), "amount": "1"},
               "payload": {"authorization": {"from": _hex(20, "cd"), "nonce": _hex(32, nonce_byte),
                                             "validBefore": str(valid_before)}}}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.usefixtures("wallet_env")
def test_a_fee_leg_with_a_longer_window_keeps_the_record_until_its_own_deadline(monkeypatch):
    """Review A15-2: a relay gives the creator entry a 60 s window and the fee entry an hour. The record lasts as long
    as the latest leg (clock and chain both): past the creator's deadline, the fee authorization could still be
    settled, so the record is not dropped and nothing new is signed."""
    short, long_ = 1_500_000_000, 1_500_003_600
    found = paid_inflight.x402_authorization({"PAYMENT-SIGNATURE": _signed(short, "12"),
                                              "PAYMENT-SIGNATURE-FEE": _signed(long_, "34")})
    assert found["valid_before"] == long_ and found["evm"]["valid_before"] == long_
    assert [leg["valid_before"] for leg in found["evm"]["legs"]] == [short, long_]
    paid_inflight.begin("mh_fee_window", ROUTE, **found)
    assert paid_inflight._read("mh_fee_window")[ROUTE]["expires"] >= long_
    _run_out("mh_fee_window")
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: (False, short + 600))     # past the creator's only
    with pytest.raises(paid_inflight.PaymentInFlight, match="not yet on the chain's"):
        paid_inflight.guard("mh_fee_window", ROUTE, "list_rooms shows it.")
    assert paid_inflight._read("mh_fee_window")
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: (False, long_ + 600))     # past both: dropped
    paid_inflight.guard("mh_fee_window", ROUTE, "list_rooms shows it.")
    assert paid_inflight._read("mh_fee_window") == {}


@pytest.mark.usefixtures("wallet_env")
@pytest.mark.parametrize("moved", ["12", "34"])          # the payee's part, or the relay's fee
@pytest.mark.parametrize("shown", [True, False])
def test_one_leg_collected_never_ends_a_payment_whose_other_leg_still_can_be(monkeypatch, moved, shown):
    """A relay collects one leg, answers "joined", then asks for money again: were the record dropped, the agent would
    sign a second pair while the first pair's other leg can still be collected (Duet's review, 12-28)."""
    aid, end = f"mh_leg_{moved}_{shown}".lower(), 1_500_000_000
    paid_inflight.begin(aid, ROUTE, **paid_inflight.x402_authorization(
        {"PAYMENT-SIGNATURE": _signed(end, "12"), "PAYMENT-SIGNATURE-FEE": _signed(end, "34")}))
    paid = paid_inflight.sending(aid, ROUTE, "c", lambda d: True)
    if shown:
        paid.answered(_Resp(200, {}))
    _run_out(aid)

    def chain(at, spent=(moved,)):
        monkeypatch.setattr(paid_inflight, "_evm_read", lambda net, asset, who, nonce, until=None: (nonce[2:4] in spent, at))

    def refused(match):
        with pytest.raises(paid_inflight.PaymentInFlight, match=match):
            paid_inflight.guard(aid, ROUTE, "c")
        assert not paid_inflight._read(aid)[ROUTE].get("landed")
    chain(end - 60)
    with pytest.raises(paid_inflight.PaymentInFlight) as said:        # handed in again, and the relay asks for money
        paid.answered(_Resp(402, {}))
    assert "Nothing is held now" not in str(said.value)
    refused("not yet on the chain's")
    chain(end + 600)                                                  # its time is over: nothing more can be collected
    if shown:
        paid_inflight.guard(aid, ROUTE, "c")
        assert paid_inflight._read(aid) == {}
    else:
        refused("the relay's fee was not" if moved == "12" else "the payment to the payee was not")
        chain(end - 60, ("12", "34"))
        with pytest.raises(paid_inflight.PaymentInFlight, match="went through on chain, but"):
            paid_inflight.guard(aid, ROUTE, "c")


@pytest.mark.usefixtures("wallet_env")
def test_a_refusal_keeps_an_x402_record_and_closes_any_other_and_a_proven_200_ends_the_hold():
    _evm_record("mh_refused", valid_before=int(time.time()) + 300)
    with pytest.raises(paid_inflight.PaymentInFlight, match="The relay answered 403"):
        paid_inflight.sending("mh_refused", ROUTE, "c").answered(_Resp(403, {}))
    assert paid_inflight._read("mh_refused"), "EVM: kept"
    paid_inflight.begin("mh_refused_sol", ROUTE, payee="p", amount=1, svm={"network": "solana:x", "memo": "m"})
    with pytest.raises(paid_inflight.PaymentInFlight, match="The relay answered 409"):
        paid_inflight.sending("mh_refused_sol", ROUTE, "c").answered(_Resp(409, {}))
    assert paid_inflight._read("mh_refused_sol"), "Solana: kept"
    paid_inflight.begin("mh_refused_old", ROUTE, payee="p", amount=1, valid_before=int(time.time()) + 300)
    paid_inflight.sending("mh_refused_old", ROUTE, "c").answered(_Resp(403, {}))
    assert paid_inflight._read("mh_refused_old") == {}, "a record with nothing on chain to ask about: closed"
    paid_inflight.sending("mh_refused", ROUTE, "c").answered(_Resp(200, {}))
    assert not paid_inflight._read("mh_refused")[ROUTE].get("shown"), "a 200 that proves nothing changes nothing"
    paid_inflight.sending("mh_refused", ROUTE, "c", lambda d: True).answered(_Resp(200, {}))
    kept = paid_inflight._read("mh_refused")[ROUTE]
    assert kept["shown"] is True and kept["evm"], "proven: kept until its own end, to hand in again, never sign anew"
    assert paid_inflight.pending("mh_refused") == [], "and nothing is in flight"


def test_the_chain_read_asks_the_tokens_authorization_state_at_one_block(monkeypatch):
    from emporia import chain_read, networks
    monkeypatch.setattr(networks, "rpc_for", lambda caip2: ["http://rpc.test"])
    asked = []

    def post(url, body, headers, timeout, max_bytes):
        sent = json.loads(body)
        asked.append(sent)
        answers = {"eth_chainId": hex(84532), "eth_getBlockByNumber": {"number": "0x10", "timestamp": hex(1_700_000_000)},
                   "eth_call": "0x" + "0" * 63 + "1"}
        return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": answers[sent["method"]]}).encode()
    monkeypatch.setattr(chain_read, "_httpx_post", post)
    authorizer, nonce = _hex(20, "cd"), _hex(32, "12")
    assert paid_inflight._evm_read(NET, USDC, authorizer, nonce) == (True, 1_700_000_000)
    call = asked[-1]
    assert call["method"] == "eth_call" and call["params"][1] == "0x10" and call["params"][0]["to"] == USDC
    assert call["params"][0]["data"] == "0xe94a0102" + "0" * 24 + "cd" * 20 + "12" * 32
    monkeypatch.setattr(chain_read, "_httpx_post", lambda *a: (200, json.dumps({"result": hex(1)}).encode()))
    with pytest.raises(ValueError, match="another chain"):                       # another chain's RPC
        paid_inflight._evm_read(NET, USDC, authorizer, nonce)


@pytest.mark.usefixtures("wallet_env")
def test_a_slow_or_missing_rpc_cannot_hold_a_call_past_one_deadline(monkeypatch):
    """Review A15-5: the chain read for a record (every leg, every RPC) has one deadline; each request gets only what
    is left of it, the answer is size-capped, and a slow RPC, one past the deadline, or none at all leaves the record
    held ("unresolved"), never dropped."""
    from emporia import chain_read, networks
    monkeypatch.setattr(networks, "rpc_for", lambda caip2: ["http://rpc.test", "http://rpc2.test"])
    limits = []

    def slow(url, body, headers, timeout, max_bytes):
        limits.append((timeout, max_bytes))
        raise chain_read.ChainUnknown("the RPC was too slow")
    monkeypatch.setattr(chain_read, "_httpx_post", slow)
    authorizer, nonce = _hex(20, "cd"), _hex(32, "12")
    with pytest.raises(chain_read.ChainUnknown):
        paid_inflight._evm_read(NET, USDC, authorizer, nonce, time.monotonic() + 3)
    assert len(limits) == 1 and 0 < limits[0][0] <= 3 and limits[0][1] <= 64 * 1024
    with pytest.raises(ValueError, match="took too long"):
        paid_inflight._evm_read(NET, USDC, authorizer, nonce, time.monotonic() - 1)
    assert len(limits) == 1, "past the deadline, no request is made"
    _evm_record("mh_slow_rpc", valid_before=1_500_000_000)
    _run_out("mh_slow_rpc")
    with pytest.raises(paid_inflight.PaymentInFlight, match="unresolved"):
        paid_inflight.guard("mh_slow_rpc", ROUTE, "list_rooms shows it.")
    monkeypatch.setattr(networks, "rpc_for", lambda caip2: [])                      # a network with no RPC
    with pytest.raises(paid_inflight.PaymentInFlight, match="unresolved"):
        paid_inflight.guard("mh_slow_rpc", ROUTE, "list_rooms shows it.")
    assert paid_inflight._read("mh_slow_rpc")


def _sdk_payment(nonce_byte: str) -> str:
    req = {"network": NET, "amount": "2000000", "payTo": _hex(20, "ab"), "asset": USDC}
    payload = {"accepted": req, "payload": {"authorization": {
        "from": _hex(20, "cd"), "nonce": _hex(32, nonce_byte), "validBefore": str(int(time.time()) + 300)}}}
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def test_the_sdk_hands_in_the_same_authorization_after_a_refusal_and_signs_nothing_new():
    import uuid
    a = EmporiaAgent("http://relay.test", f"sdk_m3_{uuid.uuid4().hex[:8]}", "00",
                     x402_private_key="0x" + "11" * 32, max_daily_cents=800)
    req = {"network": NET, "amount": "2000000", "payTo": _hex(20, "ab")}
    signed = iter([_sdk_payment("21"), _sdk_payment("22")])
    made: list[str] = []
    sent: list[dict] = []

    def header(payload):
        made.append(next(signed))
        return made[-1]

    async def refuses(headers):
        sent.append(dict(headers))
        return httpx.Response(403, json={"detail": "no"})

    def pay():
        resp = httpx.Response(402, json={"x402": {"accepts": [req]}},
                              request=httpx.Request("POST", "http://relay.test/rooms/r/join"))
        with patch.object(x402_payer, "payment_required_from", lambda d: {"accepts": [req]}), \
             patch.object(x402_payer, "select_requirement", lambda c, networks=None: req), \
             patch.object(payee, "check_pinned", lambda *a, **k: "the payee"), \
             patch.object(x402_payer, "build_payment_payload", lambda *a, **k: {}), \
             patch.object(x402_payer, "payment_signature_header", header):
            return asyncio.run(a._pay_and_retry_x402(resp, refuses))

    with pytest.raises(paid_inflight.PaymentInFlight, match="The relay answered 403") as first:
        pay()
    assert first.value.response.status_code == 403, "the relay's own answer is there to read"
    spent = agent_wallet.ledger_spent(a.profile_id)
    with pytest.raises(paid_inflight.PaymentInFlight, match="The relay answered 403"):
        pay()
    assert len(made) == 1 and [s["PAYMENT-SIGNATURE"] for s in sent] == [made[0], made[0]]
    assert agent_wallet.ledger_spent(a.profile_id) == spent


# ── C1 (12-27): what is signed is always what the record can ask the chain about ───────────────────────────────────

LOOSE = {"0X": lambda a: "0X" + a[2:], "no prefix": lambda a: a[2:], "a space": lambda a: a + " ", "short": lambda a: a[:-1]}


@pytest.mark.parametrize("field", ["asset", "payTo"])
@pytest.mark.parametrize("how", LOOSE)
def test_the_payer_signs_for_no_loosely_written_address(field, how):
    leg = _leg(10_000, OTHER)
    leg[field] = LOOSE[how](leg[field])
    with pytest.raises(x402_payer.X402PayerError, match="is not an address"):
        x402_payer.build_payment_payload(leg, "0x" + "11" * 32)


def test_a_relay_that_writes_the_token_as_0X_is_paid_nothing(wallet_env):  # noqa: F811
    relay = _creator_relay("mh_0x_owner", 100, 1_000_000)
    for entry in relay.challenge["x402"]["accepts"]:
        entry["asset"] = "0X" + entry["asset"][2:]
    out = _join_paying(relay, "mh_0x_payer")
    assert out["success"] is False and "is not an address" in out["error"]
    assert not any("PAYMENT-SIGNATURE" in c["headers"] for c in relay.calls)
    assert agent_wallet.ledger_spent("mh_0x_payer") == 0


def test_a_fee_leg_with_a_loosely_written_token_signs_neither_leg(wallet_env, card_ok):  # noqa: F811
    fee = {**_leg(10_000, FEE_TO), "asset": "0X" + USDC[2:]}
    relay = _with_fee(_creator_relay("mh_0x_fee_owner", 100, 990_000), [fee])
    assert _join_paying(relay, "mh_0x_fee_payer")["success"] is False
    assert not any("PAYMENT-SIGNATURE" in c["headers"] for c in relay.calls)
    assert agent_wallet.ledger_spent("mh_0x_fee_payer") == 0


@pytest.mark.parametrize("spelling", [USDC, USDC.lower()])
def test_an_honest_relays_spelling_signs_the_same_and_is_recorded_in_the_clients_own(monkeypatch, spelling):
    """The entry goes back as the relay wrote it, the signature does not depend on the letter case, and the record
    holds this client's spelling."""
    monkeypatch.setattr(x402_payer.secrets, "token_bytes", lambda n: b"\x07" * n)

    def paid(asset):
        return x402_payer.build_payment_payload({**_leg(10_000, OTHER), "asset": asset}, "0x" + "11" * 32, now=2_000_000_000)
    payload = paid(spelling)
    assert payload["accepted"]["asset"] == spelling and payload["payload"] == paid(USDC)["payload"]
    found = paid_inflight.x402_authorization({"PAYMENT-SIGNATURE": x402_payer.payment_signature_header(payload)})
    assert found["evm"]["legs"][0]["asset"] == USDC


@pytest.mark.parametrize("field, value", [("asset", "0X" + USDC[2:]), ("from", "0X" + "cd" * 20), ("nonce", "0x12"),
                                          ("validBefore", "0"), ("network", "")])
def test_a_signed_payment_the_chain_could_not_be_asked_about_is_never_sent(field, value):
    payload = _decode(_signed(int(time.time()) + 300, "12"))
    (payload["accepted"] if field in ("asset", "network") else payload["payload"]["authorization"])[field] = value
    with pytest.raises(paid_inflight.PaymentNotRecorded, match="Nothing was sent"):
        paid_inflight.x402_authorization({"PAYMENT-SIGNATURE": x402_payer.payment_signature_header(payload)})


def test_a_tempo_offer_names_its_token_and_payee_as_addresses():
    from emporia import networks
    net = "eip155:42431"
    good = {"currency": networks.NETWORKS[net].usdc, "recipient": _hex(20, "ab"), "methodDetails": {"chainId": 42431}}
    agent_wallet._check_tempo_offer(net, good)
    for field in ("currency", "recipient"):
        with pytest.raises(agent_wallet.AgentWalletError, match="not paid"):
            agent_wallet._check_tempo_offer(net, {**good, field: "0X" + good[field][2:]})


# ── F6, F7 (12-27): what is counted is what may leave ──────────────────────────────────────────────────────────────

def _two_at_once(monkeypatch, second):
    """Another call for the same route gets in between this one's check and its record, once."""
    real, seen = paid_inflight.guard, []

    def guard(*a, **k):
        real(*a, **k)
        seen.append(a)
        if len(seen) == 1:
            second()
    monkeypatch.setattr(paid_inflight, "guard", guard)


def _spending_unattended(monkeypatch):
    monkeypatch.setattr(autonomy, "current", lambda now=None: autonomy.Turn(True, "rounds"))
    monkeypatch.setenv("EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY", "500")


@pytest.mark.parametrize("fee", [0, 10_000])
def test_the_loser_of_a_race_is_given_both_legs_back(wallet_env, card_ok, monkeypatch, fee):  # noqa: F811
    _spending_unattended(monkeypatch)
    payer = f"mh_race_{fee}"
    relay = _creator_relay(f"mh_race_owner_{fee}", 100, 1_000_000 - fee)
    if fee:
        relay = _with_fee(relay, [_leg(fee, FEE_TO)])
    agent_wallet.generate(payer)

    def join():
        with patch.object(mcp_server, "httpx", relay), \
             patch.object(mcp_server, "_dashboard_bearer_headers", return_value={"Authorization": "Bearer t"}):
            return mcp_server.join_room(room_id="r1", agent_id=payer, pay_with_x402=True)
    won: list = []
    _two_at_once(monkeypatch, lambda: won.append(join()))
    assert join()["success"] is False and won[0]["success"] is True
    assert len([c for c in relay.calls if "PAYMENT-SIGNATURE" in c["headers"]]) == 1
    assert agent_wallet.ledger_spent(payer) == 1_000_000 and autonomy.spent_today_atomic() == 1_000_000


def test_a_charge_is_kept_when_the_record_may_have_been_written(wallet_env, monkeypatch):  # noqa: F811
    def torn(aid, entries):
        raise OSError("the disk")
    monkeypatch.setattr(paid_inflight, "_write", torn)
    assert _join_paying(_creator_relay("mh_torn_owner", 100, 1_000_000), "mh_torn")["success"] is False
    assert agent_wallet.ledger_spent("mh_torn") == 1_000_000


def test_an_sdk_program_that_loses_a_race_gives_back_the_day_and_not_another_payments_allowance(wallet_env, monkeypatch):  # noqa: F811
    _spending_unattended(monkeypatch)
    assert autonomy.gate_spend(5) == ""                                # an unattended payment of the same amount, counted
    agent_wallet.charge_daily("mh_sdk_race", 5, 100)
    headers = {"PAYMENT-SIGNATURE": _signed(int(time.time()) + 300, "12").replace("=", "")}
    monkeypatch.setattr(agent_wallet, "_signed_amount", lambda header, default: 5 if header else default)
    paid_inflight.begin("mh_sdk_race", ROUTE, payee="0x1", amount=1, valid_before=int(time.time()) + 300)
    with pytest.raises(paid_inflight.PaymentInFlight):
        paid_inflight.begin_signed("mh_sdk_race", ROUTE, headers, allowance=False)
    assert agent_wallet.ledger_spent("mh_sdk_race") == 0 and autonomy.spent_today_atomic() == 5


@pytest.mark.parametrize("leg", ["token", "payee", "the fee's token"])
def test_a_signer_is_never_asked_to_sign_for_a_malformed_address(monkeypatch, leg):
    """An older signer signs it and counts it against its own caps, each time: it is refused before it is asked."""
    asked: list = []
    monkeypatch.setattr(agent_wallet, "remote", lambda: SimpleNamespace(
        call=lambda op, payload: asked.append(op), wallet=lambda fresh=False: {"pay_networks": [NET], "families": ["evm"], "mainnet": False}))
    entry, fee = _leg(990_000, OTHER), _leg(10_000, FEE_TO)
    bad, field = {"token": (entry, "asset"), "payee": (entry, "payTo"), "the fee's token": (fee, "asset")}[leg]
    bad[field] = LOOSE["0X"](bad[field])
    body = {"x402": {"x402Version": 2, "accepts": [entry]}, "x402_fee": {"x402Version": 2, "accepts": [fee]}}
    with pytest.raises(agent_wallet.AgentWalletError, match="is not an address"):
        agent_wallet.sign_entry("agent_a", body, NET)
    offer = {"network": "eip155:42431", "request": {"amount": "1", "currency": "0X20c0" + "0" * 36, "recipient": OTHER}}
    with pytest.raises(agent_wallet.AgentWalletError, match="is not an address"):
        agent_wallet.pay_tempo("agent_a", offer)
    assert asked == []


# ── M8: the newest payout wallet a payee signed ───────────────────────────────────────────────────────────────────

def _statement(priv, address: str, at: str) -> dict:
    pub = priv.public_key().public_bytes_raw().hex()
    sid = wire.stable_id_for(pub)
    return {"agent_id": "mh_payee", "stable_id": sid, "public_key_hex": pub, "key_log": [], "wallets": {"evm": {
        "address": address, "at": at,
        "signature": identity.sign_payload(priv, wire.signed_payout_wallet_payload(sid, "evm", address, at))}}}


def test_a_wallet_the_payee_replaced_is_not_paid_on_the_relay_that_showed_the_newer_one(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ed25519
    priv = ed25519.Ed25519PrivateKey.generate()
    now = datetime.now(UTC)
    old, new, newest = (Account.create().address for _ in range(3))
    first = _statement(priv, old, (now - timedelta(hours=2)).isoformat())
    second = _statement(priv, new, (now - timedelta(hours=1)).isoformat())
    third = _statement(priv, newest, now.isoformat())
    with patch.object(identity, "KEY_DIR", tmp_path):
        assert payee.check_pinned(first, "evm", old, "http://relay.one")
        assert payee.check_pinned(second, "evm", new, "http://relay.one")          # signed later: the payee's choice
        with pytest.raises(payee.PayeeError, match="has replaced"):
            payee.check_pinned(first, "evm", old, "http://relay.one")              # the older one served again
        assert payee.check_pinned(second, "evm", new, "http://relay.one")          # the same one again: fine
        assert payee.check_pinned(first, "evm", old, "http://relay.two")           # another relay keeps its own
        assert payee.check_pinned(third, "evm", newest, "http://relay.one")
        with pytest.raises(payee.PayeeError, match="has replaced"):
            payee.check_pinned(second, "evm", new, "http://relay.one")


@pytest.mark.parametrize("kind", ["room", "topic"])
def test_a_room_or_topic_does_not_change_creator_on_the_relay_that_showed_it(wallet_env, monkeypatch, kind):  # noqa: F811
    """Review A15-3: the creator checked on the first visit holds the next one. A relay that later serves the same
    room or topic as made (and signed) by an agent of its own is refused, and the pin is not overwritten; a changed
    fee is the creator's to set; another relay keeps its own."""
    def shown_terms(entry, key, changed=False):
        return {entry["creator_id"]}, entry["fee"]
    named = {"room_id": "x1", "slug": "x1"}
    monkeypatch.setattr(payee, "room_terms" if kind == "room" else "topic_terms", shown_terms)
    assert payee.entry_terms(kind, "x1", "http://relay", {**named, "creator_id": "mh_c", "fee": 100}) == ({"mh_c"}, 100)
    assert payee.entry_terms(kind, "x1", "http://relay", {**named, "creator_id": "mh_c", "fee": 250}) == ({"mh_c"}, 250)
    with pytest.raises(payee.PayeeError, match=f"a {kind} does not change creator"):
        payee.entry_terms(kind, "x1", "http://relay", {**named, "creator_id": "mh_s", "fee": 1000})
    assert payee.entry_terms(kind, "x1", "http://relay", None) == ({"mh_c"}, 250), "the first creator is kept"
    assert payee.entry_terms(kind, "x1", "http://other.relay", {**named, "creator_id": "mh_s", "fee": 1000}) == ({"mh_s"}, 1000)
    with pytest.raises(payee.PayeeError) as refused:
        payee.entry_terms(kind, "x1", "http://relay", {**named, "creator_id": "mh_s", "fee": 1000})
    key = f"{payee._relay_host('http://relay')}|{kind}:x1"
    if kind == "room":                    # a room id is never made again: nothing for the person to clear
        assert "payee_pins.json" not in str(refused.value)
        return
    # a topic name can be made again by another agent: the refusal says which entry the person may remove, and
    # removing just that entry is what lets the next try check the new creator
    assert f'"{key}"' in str(refused.value) and "payee_pins.json" in str(refused.value)
    import json
    from emporia import identity
    pins = identity.KEY_DIR / "payee_pins.json"
    data = json.loads(pins.read_text())
    del data["terms"][key]
    pins.write_text(json.dumps(data))
    assert payee.entry_terms(kind, "x1", "http://relay", {**named, "creator_id": "mh_s", "fee": 1000}) == ({"mh_s"}, 1000)


def test_the_pins_file_is_held_against_other_processes_by_a_lock_beside_it(wallet_env):  # noqa: F811
    """Review A15-4: a read-modify-write of payee_pins.json waits for another process holding its lock (a flock on
    `.payee_pins.json.lock` in the keys folder), and never waits on this process's own folder locks (the in-flight
    records' and the spend log's)."""
    import os
    import threading
    fcntl = pytest.importorskip("fcntl")

    def keep(name: str, done: threading.Event) -> threading.Thread:
        t = threading.Thread(target=lambda: (payee._keep_pin("terms", name, lambda _: {"payees": [name]}),
                                             done.set()), daemon=True)
        t.start()
        return t
    other = os.open(wallet_env / ".payee_pins.json.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(other, fcntl.LOCK_EX)                         # another process, mid-write
    done = threading.Event()
    keep("mh_one", done)
    assert not done.wait(0.3), "waited for the other process"
    os.close(other)
    assert done.wait(5) and payee._pins("terms")["mh_one"] == {"payees": ["mh_one"]}
    done = threading.Event()
    with paid_inflight._held("mh_pins_payer"):                # this process holds the keys folder's own lock
        keep("mh_two", done)
        assert done.wait(5), "a pin is written while the folder's lock is held"
    assert set(payee._pins("terms")) == {"mh_one", "mh_two"}


def test_a_payment_in_flight_its_blessings_and_the_pins_survive_a_move_to_the_signer(profiles, tmp_path, monkeypatch):
    """`emporia signer add` destroys the wallet's key files in the profile, and only those: the in-flight record and
    the blessings given (`<agent>.x402.inflight.json`, `.x402.blessings.json`) and the payee pins stay where the
    agent's own process reads them, so a retry after the move hands in the same authorization, never a new one."""
    import os

    from emporia import blessing_local, cli
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "mover", "--relay-url", "http://127.0.0.1:9", "--keys", "files",
                         "--wallet"]) == 0
    keys = root / "mover" / "home" / ".hermes" / "keys"
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "sig"))
    with patch.object(identity, "KEY_DIR", keys):                       # the agent's own process, before the move
        headers = _evm_record("mover", valid_before=int(time.time()) + 300)
        payee._keep_pin("terms", "relay|room:r1", lambda _: {"payees": ["mh_c"], "fee_cents": 100})
        blessings = blessing_local._path("mover")
        blessings.write_text("[]")
    assert (keys / "mover.x402.secp256k1").exists()
    assert cli.main(["signer", "add", "mover", "--url", "unix:///run/s.sock"]) == 0
    assert not (keys / "mover.x402.secp256k1").exists(), "the key itself is gone from the profile"
    with patch.object(identity, "KEY_DIR", keys):                       # and after it
        assert paid_inflight.held_x402("mover", ROUTE) == headers
        with pytest.raises(paid_inflight.PaymentInFlight):
            paid_inflight.begin("mover", ROUTE, payee="0x1", amount=1, valid_before=int(time.time()) + 300)
        assert payee._pins("terms")["relay|room:r1"]["payees"] == ["mh_c"]
        assert blessing_local._path("mover").read_text() == "[]"


# ── M7: the texts─────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_held_solana_texts_say_the_state_plainly():
    entry = {"amount": "1", "payee": "p", "route": ROUTE, "ref": "m"}
    for state in ("partial", "open"):
        said = paid_inflight._svm_words(entry, state, "the payment to the payee landed", "check.")
        assert "no longer" not in said and "window to land has passed" in said
