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

from emporia import agent_wallet, identity, mcp_server, paid_inflight, payee, signer, wire, x402_payer
from emporia.agent_sdk import EmporiaAgent
from tests.test_agent_wallet import NET, _Resp, wallet_env  # noqa: F401  (fixture)
from tests.test_money_fixes import _post
from tests.test_payee_binding import _creator_relay, _join_paying
from tests.test_signer import AGENT, _challenge_for, held  # noqa: F401  (fixture)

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
    """sign_entry itself: a fee leg to an address off the card, or with no card that checks out, is not signed and
    the creator's charge is given back."""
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
        agent_wallet.sign_entry("mh_wallet", body(FEE_TO))
    with pytest.raises(agent_wallet.AgentWalletError, match="card could not be read"):
        agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card=dict(CARD))          # a card that does not verify
    with pytest.raises(agent_wallet.AgentWalletError, match="its payee signed"):
        agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card=CARD, max_cents=99)  # 0.99 + 0.01 over 0.99
    assert agent_wallet.ledger_spent("mh_wallet") == 0
    assert set(agent_wallet.sign_entry("mh_wallet", body(FEE_TO), card=CARD, max_cents=100)) == {
        "PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE"}


def test_the_signer_checks_the_fee_leg_against_the_card_it_is_handed(held, monkeypatch):  # noqa: F811
    """The signer re-applies the check: called straight (as a compromised agent process could), a fee leg to an
    address off the card, or with no card, is refused; the card's own address passes."""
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
    r = fee_leg(Account.create().address, card=card)
    assert r.status_code == 403 and "fee address on its card" in r.text, r.text
    r = fee_leg(fee_to)
    assert r.status_code == 403 and "card could not be read" in r.text, r.text
    r = fee_leg(fee_to, card={**card, "fee_address": "0x" + "ab" * 20})            # not the card that verifies
    assert r.status_code == 403, r.text
    r = fee_leg(fee_to, card=card, max_cents=202)                                  # 2.00 + 0.02
    assert r.status_code == 200 and _decode(r.json()["header"])["accepted"]["payTo"] == fee_to, r.text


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


@pytest.mark.usefixtures("wallet_env")
def test_a_refusal_keeps_an_x402_record_and_closes_any_other_and_a_200_closes_all():
    _evm_record("mh_refused", valid_before=int(time.time()) + 300)
    paid_inflight.sending("mh_refused", ROUTE, "c").answered(_Resp(403, {}))
    assert paid_inflight._read("mh_refused"), "EVM: kept"
    paid_inflight.begin("mh_refused_sol", ROUTE, payee="p", amount=1, svm={"network": "solana:x", "memo": "m"})
    paid_inflight.sending("mh_refused_sol", ROUTE, "c").answered(_Resp(409, {}))
    assert paid_inflight._read("mh_refused_sol"), "Solana: kept"
    paid_inflight.begin("mh_refused_old", ROUTE, payee="p", amount=1, valid_before=int(time.time()) + 300)
    paid_inflight.sending("mh_refused_old", ROUTE, "c").answered(_Resp(403, {}))
    assert paid_inflight._read("mh_refused_old") == {}, "a record with nothing on chain to ask about: closed"
    paid_inflight.sending("mh_refused", ROUTE, "c").answered(_Resp(200, {}))
    assert paid_inflight._read("mh_refused") == {}


def test_the_chain_read_asks_the_tokens_authorization_state_at_one_block(monkeypatch):
    from emporia import networks
    monkeypatch.setattr(networks, "rpc_for", lambda caip2: ["http://rpc.test"])
    asked = []

    def post(url, json=None, timeout=None):
        asked.append(json)
        answers = {"eth_chainId": hex(84532), "eth_getBlockByNumber": {"number": "0x10", "timestamp": hex(1_700_000_000)},
                   "eth_call": "0x" + "0" * 63 + "1"}
        return SimpleNamespace(json=lambda: {"jsonrpc": "2.0", "id": 1, "result": answers[json["method"]]})
    monkeypatch.setattr(httpx, "post", post)
    authorizer, nonce = _hex(20, "cd"), _hex(32, "12")
    assert paid_inflight._evm_read(NET, USDC, authorizer, nonce) == (True, 1_700_000_000)
    call = asked[-1]
    assert call["method"] == "eth_call" and call["params"][1] == "0x10" and call["params"][0]["to"] == USDC
    assert call["params"][0]["data"] == "0xe94a0102" + "0" * 24 + "cd" * 20 + "12" * 32
    monkeypatch.setattr(httpx, "post", lambda url, json=None, timeout=None: SimpleNamespace(
        json=lambda: {"result": hex(1)}))                                        # another chain's RPC
    with pytest.raises(ValueError, match="another chain"):
        paid_inflight._evm_read(NET, USDC, authorizer, nonce)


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

    assert pay().status_code == 403
    spent = agent_wallet.ledger_spent(a.profile_id)
    with pytest.raises(paid_inflight.PaymentInFlight, match="The relay answered 403"):
        pay()
    assert len(made) == 1 and [s["PAYMENT-SIGNATURE"] for s in sent] == [made[0], made[0]]
    assert agent_wallet.ledger_spent(a.profile_id) == spent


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


# ── M7: the texts ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_held_solana_texts_say_the_state_plainly():
    entry = {"amount": "1", "payee": "p", "route": ROUTE, "ref": "m"}
    for state in ("partial", "open"):
        said = paid_inflight._svm_words(entry, state, "the payment to the payee landed", "check.")
        assert "no longer" not in said and "window to land has passed" in said
