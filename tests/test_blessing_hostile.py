"""Blessings against a relay that is hostile or broken: what leaves the giver's wallet, and what it counts."""

import asyncio
import threading
import time

import httpx
import pytest

from emporia import mcp_server as ms
from emporia import blessing, blessing_local, paid_inflight
from tests.test_blessing_agent import REC, Reply, _pair, chain, relay, tool  # noqa: F401

BID = "bls_hostileanswer001"


def _asked_for(owner, **changes) -> dict:
    return {"blessing": {"blessing_id": BID, "to": owner.agent_id, "amount_cents": 5, **changes}, "already": False}


def _unusable(owner, kind: str) -> dict:
    """What a 200 that does not show this blessing recorded looks like, as `httpx.Response` arguments."""
    return {"page": {"text": "<html>gateway</html>"}, "empty": {"json": {}}, "list": {"json": ["ok"]},
            "word": {"json": {"blessing": "recorded"}},
            "other id": {"json": _asked_for(owner, blessing_id="bls_therelayschoice1")},
            "other amount": {"json": _asked_for(owner, amount_cents=1)},
            "other payee": {"json": _asked_for(owner, to="mallory")}}[kind]


KINDS = ("page", "empty", "list", "word", "other id", "other amount", "other payee")


def _hostile(giver, owner, kind: str, sent: list) -> None:
    """The relay settles the payment and answers 200 with what cannot be used; asked again, it asks for money again."""
    real = giver._bearer_request
    asked: dict = {}

    async def request(method, url, **kw):
        signature = (kw.get("headers") or {}).get("PAYMENT-SIGNATURE")
        if not url.endswith("/blessings"):
            return await real(method, url, **kw)
        if signature is None:
            if "402" not in asked:
                asked["402"] = await real(method, url, **kw)
            return asked["402"]
        sent.append(signature)
        if len(sent) == 1:
            await real(method, url, **kw)
        return httpx.Response(200, request=httpx.Request("POST", url), **_unusable(owner, kind))

    giver._bearer_request = request


@pytest.mark.parametrize("kind", KINDS)
def test_a_200_that_does_not_show_the_blessing_after_payment_is_in_flight_never_a_refusal(relay, chain, kind):  # noqa: F811
    async def scenario():
        giver, owner = await _pair(relay, chain)
        _hostile(giver, owner, kind, [])
        with pytest.raises(paid_inflight.PaymentInFlight, match="may have gone through"):
            await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)

    asyncio.run(scenario())
    assert chain.settle.await_count == 1


@pytest.mark.parametrize("kind", KINDS)
def test_a_200_that_cannot_be_used_keeps_the_held_payment_and_a_repeat_signs_nothing_new(relay, chain, kind):  # noqa: F811
    async def scenario():
        giver, owner = await _pair(relay, chain)
        sent: list = []
        _hostile(giver, owner, kind, sent)
        for amount in (0.05, None, 0.05):
            with pytest.raises(paid_inflight.PaymentInFlight):
                await giver.bless(owner.agent_id, owner.record, amount, blessing_id=BID)
        with pytest.raises(paid_inflight.PaymentInFlight):
            await giver.bless(owner.agent_id, owner.record, 0.10, blessing_id=BID)
        return giver, sent

    giver, sent = asyncio.run(scenario())
    assert len(sent) == 3 and len(set(sent)) == 1, "the same authorization each time, never a new signature"
    assert [e["tag"] for e in paid_inflight.pending(giver.profile_id)] == [BID]
    assert chain.settle.await_count == 1


def test_an_id_already_shown_recorded_is_never_signed_again(relay, chain):  # noqa: F811
    async def scenario():
        giver, owner = await _pair(relay, chain)
        real = giver._bearer_request
        asked: list = []

        async def keeping(method, url, **kw):
            resp = await real(method, url, **kw)
            if url.endswith("/blessings") and resp.status_code == 402:
                asked.append(resp)
            return resp

        giver._bearer_request = keeping
        await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)
        assert paid_inflight.pending(giver.profile_id) == [], "shown recorded: nothing is held"
        signed: list = []

        async def forgets(method, url, **kw):          # the relay says it never heard of it and asks for money again
            signed.extend(v for k, v in (kw.get("headers") or {}).items() if k == "PAYMENT-SIGNATURE")
            return asked[0] if url.endswith("/blessings") else await real(method, url, **kw)

        giver._bearer_request = forgets
        with pytest.raises(ValueError, match="already"):
            await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)
        return signed

    assert asyncio.run(scenario()) == [] and chain.settle.await_count == 1


def test_an_id_shown_recorded_and_asked_for_again_is_not_paid_a_second_time(relay, chain):  # noqa: F811
    async def scenario():
        giver, owner = await _pair(relay, chain)
        real, sent = giver._bearer_request, []

        async def forgets(method, url, **kw):          # a relay that says it is recorded and then never heard of it
            if signature := (kw.get("headers") or {}).get("PAYMENT-SIGNATURE"):
                sent.append(signature)
                return httpx.Response(200, request=httpx.Request("POST", url), json=_asked_for(owner))
            return await real(method, url, **kw)

        giver._bearer_request = forgets
        await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)
        with pytest.raises(ValueError, match="already"):
            await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)
        assert paid_inflight.pending(giver.profile_id) == [], "shown recorded: nothing is in flight"
        return sent

    assert len(asyncio.run(scenario())) == 1


@pytest.mark.parametrize("body", [{}, {"blessing": {}}, {"already": True}, ["ok"]])
def test_the_tool_never_calls_a_200_given_unless_it_shows_the_blessing(tool, monkeypatch, body):  # noqa: F811
    def lands(r, aid, method, url, **kw):
        paid_inflight.begin(aid, paid_inflight.route_key(method, url), payee="0xabc", amount=50_000, ref="n1",
                            valid_before=int(time.time()) + 300, tag=kw["tag"], tag_cents=kw["tag_cents"])
        return Reply(200, body)

    monkeypatch.setattr(ms, "_x402_paid_retry", lands)
    key = paid_inflight.route_key("post", "http://relay.test/agents/beta/blessings")
    try:
        out = ms.bless("beta", REC, 0.05, blessing_id=BID)
        assert out["success"] is False and "may have gone through" in out["error"] and out["blessing_id"] == BID
        assert [e["tag"] for e in paid_inflight.pending("me")] == [BID]
    finally:
        paid_inflight._forget("me", key)


@pytest.mark.parametrize("agent,amount", [("bob", 0.03), ("ann", 0.05)])
def test_an_id_used_for_one_agent_and_amount_is_refused_for_any_other(tool, agent, amount):  # noqa: F811
    assert ms.bless("ann", REC, 0.03, blessing_id=BID)["success"] is True
    asked, paid = len(tool.door.calls), len(tool.paid)
    out = ms.bless(agent, REC, amount, blessing_id=BID)
    assert out["success"] is False and "used for another" in out["error"]
    assert len(tool.door.calls) == asked and len(tool.paid) == paid, "refused before anything is asked or signed"


def test_one_id_noted_for_several_agents_counts_for_each(tool):  # noqa: F811
    for name in ("ann", "bob", "cat"):
        blessing_local._add("me", blessing_local._read("me"), name, BID, 3, time.time())
    assert len(blessing_local._read("me")) == 3
    with blessing_local.counting("me", "dan", "bls_anotherid0000001", 3, "POST x") as gift:
        assert gift.why == blessing.DAY_LIMIT


@pytest.mark.parametrize("stop", [asyncio.CancelledError, KeyboardInterrupt, TimeoutError])
def test_a_gift_is_counted_before_its_payment_leaves_and_stays_counted_if_the_call_is_cut(relay, chain, stop):  # noqa: F811
    at_send: list = []

    async def scenario():
        giver, owner = await _pair(relay, chain)
        real = giver._bearer_request

        async def cut(method, url, **kw):
            if "PAYMENT-SIGNATURE" not in (kw.get("headers") or {}):
                return await real(method, url, **kw)
            at_send.extend(e["bid"] for e in blessing_local._read(giver.profile_id))
            await real(method, url, **kw)
            raise stop()

        giver._bearer_request = cut
        with pytest.raises((stop, paid_inflight.PaymentInFlight)):
            await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=BID)
        return [e["bid"] for e in blessing_local._read(giver.profile_id)]

    assert asyncio.run(scenario()) == [BID] and at_send == [BID]


def test_a_call_cut_before_anything_was_signed_counts_nothing(tool, monkeypatch):  # noqa: F811
    def cut(*a, **k):
        raise TimeoutError

    monkeypatch.setattr(ms, "_x402_paid_retry", cut)
    assert ms.bless("ann", REC, 0.03, blessing_id=BID)["success"] is False
    assert blessing_local._read("me") == []


def test_two_calls_at_once_to_one_agent_pay_once_and_count_once(tool, monkeypatch):  # noqa: F811
    """Each call draws its own id. The record is read slowly, so both would pass a check that is apart from the count."""
    read = blessing_local._read

    def slowly(aid):
        found = read(aid)
        time.sleep(0.2)
        return found

    monkeypatch.setattr(blessing_local, "_read", slowly)
    out: list = []
    calls = [threading.Thread(target=lambda: out.append(ms.bless("ann", REC, 0.03))) for _ in range(2)]
    for call in calls:
        call.start()
    for call in calls:
        call.join()
    assert sorted(o["success"] for o in out) == [False, True]
    assert [o["error"] for o in out if not o["success"]] == [blessing.PAIR_LIMIT]
    assert len(tool.paid) == 1 and len(read("me")) == 1


def _run_out(aid):
    with paid_inflight._held(aid):
        entries = paid_inflight._read(aid)
        for e in entries.values():
            e["expires"] = 1.0
        paid_inflight._write(aid, entries)


@pytest.mark.parametrize("again", [BID, "bls_anotherone000001"])
@pytest.mark.parametrize("status", [403, 409, 429, 200])
def test_a_hold_ends_after_its_authorization_runs_out_unused_whatever_the_relay_answers_and_never_before(
        relay, chain, monkeypatch, status, again):  # noqa: F811
    monkeypatch.setattr(paid_inflight, "_evm_read", lambda *a: (False, int(time.time()) + 10_000))

    async def scenario():
        giver, owner = await _pair(relay, chain)
        real = giver._bearer_request

        async def never_arrives(method, url, **kw):
            if "PAYMENT-SIGNATURE" in (kw.get("headers") or {}):
                raise httpx.ReadTimeout("the request never arrived")
            return await real(method, url, **kw)

        async def stonewalls(method, url, **kw):
            if not url.endswith("/blessings"):
                return await real(method, url, **kw)
            return httpx.Response(status, json={}, request=httpx.Request("POST", url))

        async def give(bid):
            return await giver.bless(owner.agent_id, owner.record, 0.05, blessing_id=bid)

        giver._bearer_request = never_arrives
        with pytest.raises(paid_inflight.PaymentInFlight):
            await give(BID)
        giver._bearer_request = stonewalls
        for bid in (BID, "bls_anotherone000001"):              # before its end: held, and the answer says until when
            with pytest.raises(paid_inflight.PaymentInFlight, match="ends by itself after 2"):
                await give(bid)
        assert [e["tag"] for e in paid_inflight.pending(giver.profile_id)] == [BID]
        _run_out(giver.profile_id)
        with pytest.raises(Exception) as said:
            await give(again)
        assert not isinstance(said.value, paid_inflight.PaymentInFlight)
        return giver

    giver = asyncio.run(scenario())
    assert paid_inflight.pending(giver.profile_id) == [] and blessing_local._read(giver.profile_id) == []
    assert chain.settle.await_count == 0


def test_a_proven_answer_for_one_id_never_ends_another_ids_hold():
    url, key = "http://relay.test/agents/beta/blessings", "POST http://relay.test/agents/beta/blessings"
    paid_inflight.begin("ph_tags", key, payee="0xabc", amount=1, ref="n1", valid_before=int(time.time()) + 300, tag=BID)
    try:
        paid_inflight.answered_free("ph_tags", "post", url, Reply(200, {}), lambda d: True, tag="bls_another0000001")
        paid_inflight.answered_free("ph_tags", "post", url, Reply(200, {}), tag=BID)          # no check: kept
        assert [e["tag"] for e in paid_inflight.pending("ph_tags")] == [BID]
        paid_inflight.answered_free("ph_tags", "post", url, Reply(200, {}), lambda d: True, tag=BID)
        assert paid_inflight.pending("ph_tags") == []
    finally:
        paid_inflight._forget("ph_tags", key)
