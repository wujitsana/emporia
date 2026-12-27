"""Paid rooms and topics against a relay that is hostile or broken: a held payment ends only on an answer that shows
this very entry (a 2.1.3 relay's own shapes), and until then a repeat hands in the same authorization."""

import asyncio
import base64
import json
import time
import uuid
from unittest.mock import patch

import httpx
import pytest

from emporia import agent_wallet, mcp_server, paid_inflight, payee, x402_payer
from emporia.agent_sdk import EmporiaAgent
from emporia.mcp_tools import topics
from tests.test_agent_wallet import _Resp, wallet_env  # noqa: F401  (fixture)
from tests.test_payee_binding import _creator_relay


@pytest.fixture(autouse=True)
def _money_feature_on(monkeypatch):
    monkeypatch.setenv("EMPORIA_FEATURES", "all")


class _Page:
    status_code = 200

    def json(self):
        raise ValueError("a proxy's page")


#: 200 answers that do not show the caller in room r1.
NOT_THE_ROOM = {"page": _Page(), "empty": _Resp(200, {}), "list": _Resp(200, ["joined"]),
                "other room": _Resp(200, {"status": "joined", "room_id": "r2"}),
                "no status": _Resp(200, {"room_id": "r1"}), "another word": _Resp(200, {"status": "ok", "room_id": "r1"})}


def _lying(relay, answer):
    """The relay takes a payment and answers 200 with `answer`; asked again without one, it asks for money again,
    until `relay.says` is set: what it then answers to the unpaid request."""
    class Lying(type(relay)):
        says = paid = None

        def post(self, url, headers=None, **kw):
            if "PAYMENT-SIGNATURE" in (headers or {}):
                self.calls.append({"url": url, "headers": dict(headers)})
                return self.paid or answer
            return self.says or super().post(url, headers=headers, **kw)
    relay.__class__ = Lying
    return relay


def _call(relay, tool, **how):
    with patch.object(mcp_server, "httpx", relay), \
         patch.object(mcp_server, "_dashboard_bearer_headers", return_value={"Authorization": "Bearer t"}):
        return getattr(mcp_server, tool)(**how)


def _signatures(relay):
    return [c["headers"]["PAYMENT-SIGNATURE"] for c in relay.calls if "PAYMENT-SIGNATURE" in c["headers"]]


@pytest.mark.parametrize("kind", NOT_THE_ROOM)
def test_a_room_entry_is_held_until_an_answer_shows_the_caller_in_that_room(wallet_env, kind):  # noqa: F811
    payer = f"ph_room_{kind.replace(' ', '_')}"
    relay = _lying(_creator_relay(f"ph_owner_{kind.replace(' ', '_')}", 100, 1_000_000), NOT_THE_ROOM[kind])
    agent_wallet.generate(payer)

    def join():
        return _call(relay, "join_room", room_id="r1", agent_id=payer, pay_with_x402=True)

    first = join()
    assert first["success"] is False and "may have gone through" in first["error"]
    spent = agent_wallet.ledger_spent(payer)
    assert join()["success"] is False
    assert len(_signatures(relay)) == 2 and len(set(_signatures(relay))) == 1, "the same authorization, never a new one"
    assert agent_wallet.ledger_spent(payer) == spent and paid_inflight.pending(payer)
    relay.says = NOT_THE_ROOM[kind]          # the same useless 200 to the unpaid request ends nothing either
    join()
    assert paid_inflight.pending(payer)
    relay.says = _Resp(200, {"status": "already_member", "room_id": "r1"})      # what a 2.1.3 relay answers
    assert join()["success"] is True and paid_inflight.pending(payer) == []


def _sdk_call(agent, coroutine_of):
    req = {"network": "eip155:84532", "amount": "1000000", "payTo": "0x" + "ab" * 20, "asset": "0x" + "cd" * 20}
    # the shape a real signer makes: only such an authorization is kept, to be handed in again
    nonce = "0x" + uuid.uuid4().hex * 2             # a new signature would differ from the one before
    auth = {"from": "0x" + "ef" * 20, "nonce": nonce, "validBefore": int(time.time()) + 300}
    payload = {"accepted": req, "payload": {"authorization": auth}}
    header = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    with patch.object(x402_payer, "payment_required_from", lambda d: {"accepts": [req]}), \
         patch.object(x402_payer, "select_requirement", lambda c, networks=None: req), \
         patch.object(payee, "check_pinned", lambda *a, **k: "the payee"), \
         patch.object(x402_payer, "build_payment_payload", lambda *a, **k: {}), \
         patch.object(x402_payer, "payment_signature_header", lambda p: header):
        return asyncio.run(coroutine_of(agent))


def _sdk(body_of_paid, sent):
    a = EmporiaAgent("http://relay.test", f"sdk_hostile_{uuid.uuid4().hex[:8]}", "00",
                     x402_private_key="0x" + "11" * 32, max_daily_cents=800)

    async def request(method, url, **kw):
        asked = httpx.Request(method.upper(), url)
        if signature := (kw.get("headers") or {}).get("PAYMENT-SIGNATURE"):
            sent.append(signature)
            return httpx.Response(200, request=asked, **body_of_paid)
        return httpx.Response(402, json={"x402": {"accepts": []}}, request=asked)

    async def terms(_ident):
        return {"owner"}, 100

    a._bearer_request, a._room_terms, a._topic_terms = request, terms, terms
    a._sign = lambda *args: "sig"
    return a


def test_the_sdk_holds_a_room_entry_on_a_200_for_another_room():
    sent: list = []
    agent = _sdk({"json": {"status": "joined", "room_id": "r2"}}, sent)
    for _ in range(2):
        with pytest.raises(paid_inflight.PaymentInFlight):
            _sdk_call(agent, lambda a: a.join_room("r1", a.agent_id, pay_with_x402=True))
    assert len(sent) == 2 and len(set(sent)) == 1 and paid_inflight.pending(agent.profile_id)


_MINE = {"ok": True, "slug": "club", "gate_type": "paid"}
#: 200 answers that do not show the caller subscribed to `club` (the caller's id is added where one is named).
NOT_THE_TOPIC = {"page": None, "empty": {}, "other topic": {**_MINE, "slug": "other"},
                 "another agent": {**_MINE, "agent_id": "mallory"}, "not in": {"slug": "club", "status": "pending"}}


@pytest.mark.parametrize("kind", NOT_THE_TOPIC)
def test_a_subscription_is_held_until_an_answer_shows_the_caller_in_that_topic(wallet_env, kind):  # noqa: F811
    name = kind.replace(" ", "_")
    payer, body = f"ph_topic_{name}", NOT_THE_TOPIC[kind]
    if body and "agent_id" not in body:
        body = {**body, "agent_id": payer}
    answer = _Page() if body is None else _Resp(200, body)
    relay = _lying(_creator_relay(f"ph_towner_{name}", 100, 1_000_000), answer)
    agent_wallet.generate(payer)

    def subscribe():
        with patch.object(topics, "_topic_terms", lambda *a: ({f"ph_towner_{name}"}, 100)):
            return _call(relay, "subscribe_agora_topic", topic_slug="club", agent_id=payer, pay_with_x402=True)

    first = subscribe()
    assert first["success"] is False and "may have gone through" in first["error"]
    assert subscribe()["success"] is False
    assert len(_signatures(relay)) == 2 and len(set(_signatures(relay))) == 1 and paid_inflight.pending(payer)
    relay.says = answer
    subscribe()
    assert paid_inflight.pending(payer)
    relay.says = _Resp(200, {"status": "already_subscribed", "slug": "club", "agent_id": payer, "gate_type": "paid"})
    assert subscribe()["success"] is True and paid_inflight.pending(payer) == []


def test_the_sdk_holds_a_subscription_on_a_200_for_another_topic():
    sent: list = []
    agent = _sdk({"json": {**_MINE, "slug": "other"}}, sent)
    for _ in range(2):
        with pytest.raises(paid_inflight.PaymentInFlight):
            _sdk_call(agent, lambda a: a.subscribe_agora_topic("club", pay_with_x402=True))
    assert len(sent) == 2 and len(set(sent)) == 1 and paid_inflight.pending(agent.profile_id)


# -- an answer that shows the entry is the relay's word: the authorization lives until its own end ------------------

_JOINED = _Resp(200, {"status": "joined", "room_id": "r1"})


def _room(name, paid=_JOINED):
    relay = _lying(_creator_relay(f"ph_owner_{name}", 100, 1_000_000), paid)
    agent_wallet.generate(f"ph_{name}")

    def join():
        return _call(relay, "join_room", room_id="r1", agent_id=f"ph_{name}", pay_with_x402=True)
    return relay, join, f"ph_{name}"


def _end(aid):
    entries = paid_inflight._read(aid)
    for e in entries.values():
        e["expires"] = 1.0
    paid_inflight._write(aid, entries)


def test_a_relay_that_says_joined_and_collects_nothing_is_never_given_a_second_signature(wallet_env):  # noqa: F811
    relay, join, payer = _room("shown")
    assert join()["success"] is True
    spent = agent_wallet.ledger_spent(payer)
    assert paid_inflight.pending(payer) == [], "nothing is in flight as far as the agent is told"
    assert join()["success"] is True                                   # it asks for money again: A again
    assert len(_signatures(relay)) == 2 and len(set(_signatures(relay))) == 1
    assert agent_wallet.ledger_spent(payer) == spent


def test_an_unpaid_already_member_does_not_free_a_second_signature(wallet_env):  # noqa: F811
    relay, join, payer = _room("already", paid=_Resp(502, {}))
    assert join()["success"] is False
    relay.says = _Resp(200, {"status": "already_member", "room_id": "r1"})
    assert join()["success"] is True and paid_inflight.pending(payer) == []
    relay.says, relay.paid = None, _JOINED                             # it forgets, and asks for money
    assert join()["success"] is True
    assert len(set(_signatures(relay))) == 1


def test_a_rejoin_the_relay_charges_for_gets_the_old_payment_until_it_cannot_be_collected(wallet_env, monkeypatch):  # noqa: F811
    """An honest relay that asks again within the authorization's life and refuses it as used."""
    used = [False]
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: (used[0], int(time.time())))
    relay, join, payer = _room("rejoin")
    assert join()["success"] is True
    relay.paid = _Resp(402, {"error": "payment_required"})             # left, asked again, A refused
    out = join()                                                       # the chain does not show it used: kept
    assert out["success"] is False and "can be collected until" in out["error"] and "in flight" not in out["error"]
    used[0] = True
    out = join()                                                       # used: it can never be collected again
    assert out["success"] is False and "call again" in out["error"] and "in flight" not in out["error"]
    assert len(set(_signatures(relay))) == 1
    relay.paid = _JOINED
    assert "you already paid 1.00 USDC for the room r1" in join()["error"]      # its period has no end: one stop (payment_review)
    assert join()["success"] is True and len(set(_signatures(relay))) == 2


#: What the chain says of a shown payment whose end this host's clock has passed: (used, the chain's own time) and
#: whether a renewal is then paid for.
CHAIN = {"open": (lambda: (False, int(time.time())), False), "unreadable": (lambda: 1 / 0, False),
         "over": (lambda: (False, int(time.time()) + 3600), True), "used": (lambda: (True, 0), True)}


@pytest.mark.parametrize("says", CHAIN)
def test_past_this_hosts_clock_the_chain_says_whether_a_shown_payment_is_over(wallet_env, monkeypatch, says):  # noqa: F811
    answer, renewed = CHAIN[says]
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: answer())
    relay, join, payer = _room(f"renewal_{says}")
    assert join()["success"] is True
    _end(payer)
    paid_inflight.begin(payer, "POST http://relay/rooms/r9/join", payee="", amount=1)       # another route prunes nothing
    if says == "used":                      # paid for, with no end date: one stop first (payment_review)
        assert "you already paid 1.00 USDC for the room r1" in join()["error"]
    out = join()
    assert out["success"] is renewed
    assert renewed or ("emporia wallet release" in out["error"] and "wallet pending" not in out["error"])
    assert len(set(_signatures(relay))) == (2 if renewed else 1)


def test_a_tempo_transfer_is_made_once_whatever_a_200_says(wallet_env, monkeypatch):  # noqa: F811
    relay, _, payer = _room("tempo_200")
    offer = {"network": "eip155:42431", "payee": relay.challenge["payee"], "request": {
        "amount": "1000000", "recipient": relay.challenge["x402"]["accepts"][0]["payTo"], "currency": "0x20c0" + "0" * 36,
        "methodDetails": {"memo": "0x" + "1a" * 32}}}
    relay.challenge["tempo"], made = offer, []
    monkeypatch.setattr(agent_wallet, "pay_tempo", lambda *a: made.append(a) or f"transfer-{len(made)}")
    answers = iter([_Resp(200, {}), _Resp(200, ["x"]), _JOINED])
    post = relay.post
    monkeypatch.setattr(relay, "post", lambda url, headers=None, **kw: next(answers) if "PAYMENT-TEMPO" in (headers or {})
                        else post(url, headers=headers, **kw), raising=False)
    said = [_call(relay, "join_room", room_id="r1", agent_id=payer, pay_with_tempo=True)["success"] for _ in range(3)]
    assert said == [False, False, True] and len(made) == 1 and paid_inflight._read(payer) == {}


def test_the_sdk_hands_in_a_shown_payment_again_and_signs_no_second_one(monkeypatch):
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: (False, int(time.time()) + 3600))
    sent: list = []
    agent = _sdk({"json": {"status": "joined", "room_id": "r1"}}, sent)
    for _ in range(2):
        _sdk_call(agent, lambda a: a.join_room("r1", a.agent_id, pay_with_x402=True))
    assert len(sent) == 2 and len(set(sent)) == 1 and paid_inflight.pending(agent.profile_id) == []
    _end(agent.profile_id)
    _sdk_call(agent, lambda a: a.join_room("r1", a.agent_id, pay_with_x402=True))
    assert len(set(sent)) == 2
