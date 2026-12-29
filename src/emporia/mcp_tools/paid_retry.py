"""Paying a 402 within a call: the options a relay names, the x402 and Tempo retries, the settlement."""

from __future__ import annotations

import base64
import json
from collections.abc import Collection
from typing import Any

import httpx

from emporia import mcp_server as ms
from emporia import paid_inflight, payment_receipts, payment_review
from emporia import relay_answer
from emporia.payments import PAID_REQUEST_TIMEOUT_S
from emporia.wire import path_id as _seg


# P110: for calls that may settle on chain (capture, void): the relay waits up
# to 120s for a receipt, so the client must outwait it or it reports a failure
# for money that moved.
_CHAIN_TIMEOUT_S = 150


def _payment_options(detail: Any, resp: httpx.Response | None = None) -> list[str]:
    """P160: what a 402 offers, in words an agent can choose from — each way to
    pay, on which network, and the argument that uses it."""
    from emporia.networks import label
    d = detail if isinstance(detail, dict) else {}
    out: list[str] = []
    for req in ((d.get("x402") or {}).get("accepts") or []):
        net = req.get("network", "")
        out.append(f"USDC on {label(net)}, paid straight to the payee: pay_with_x402=True, "
                   f"pay_network='{net}'")
    if d.get("tempo"):
        out.append(f"stablecoin on {label(d['tempo'].get('network', ''))}, straight to the payee: "
                   f"pay_with_tempo=True")
    return out


def _check_payee_pinned(statement: Any, family: str, address: Any, payees: Collection[str] = ()) -> None:
    """P262: before paying, the payee's signed wallet and this agent's pin of
    who that payee is on this relay (`payee.check_pinned`); P275: and, given
    `payees`, that it is one of them. A refusal is an AgentWalletError, which
    the payment tools already report."""
    from emporia import agent_wallet, payee
    try:
        payee.check_pinned(statement, family, str(address or ""), ms._base(), expected_agents=payees)
    except payee.PayeeError as e:
        raise agent_wallet.AgentWalletError(f"not paid: {e}") from None


def _room_terms(aid: str, room_id: str) -> tuple[set[str], int | None]:
    """P275: `payee.entry_terms` for a room on this relay — its creator, and the
    fee it signed. Refuses (AgentWalletError) when the relay shows terms the
    creator did not sign, or will not show them (and none were checked here before)."""
    from emporia import payee
    from emporia.agent_wallet import AgentWalletError
    r = ms._bearer_request("get", f"{ms._base()}/rooms/{_seg(room_id)}", agent_id=aid, timeout=10)
    room = r.json() if r.status_code == 200 else None
    changed: list[str] = []
    try:
        return payee.entry_terms("room", room_id, ms._base(), room, ms._sender_public_key(
            aid, str(room.get("creator_id") or ""), changed) if isinstance(room, dict) else "", bool(changed))
    except payee.PayeeError as e:
        raise AgentWalletError(f"not paid: {e}") from None


#: How to see whether a payment landed, when the caller does not name a more exact read.
_PAID_CHECK = "list_rooms, list_agora_topics or get_session show whether you are in."


def _check_fee_leg(fee_offer: dict, requirement: dict, max_cents: int | None) -> tuple[dict, dict]:
    """The relay's fee leg against its own signed card: its fee address and bps, and share + fee within the signed price.
    Returns (the fee entry checked, the card): money audit M1, the caller pins the fee body to that entry and hands the
    card to the wallet, which checks the entry it signs again (and so does a signer)."""
    from emporia import agent_wallet, payee
    from emporia.identity import verify_relay_card
    fee_req = next((q for q in (fee_offer.get("accepts") or []) if isinstance(q, dict)
                    and q.get("network") == requirement.get("network")), None)
    try:
        card = ms.fetch.get(f"{ms._base()}/relay/card", timeout=5).json()
        card = card if verify_relay_card(card)["ok"] else None
    except Exception:  # noqa: BLE001 - no card, no check: the fee is not paid on the relay's word alone
        card = None
    if why := payee.fee_leg_problem(fee_req, int(requirement.get("amount") or 0), card, max_cents):
        raise agent_wallet.AgentWalletError(f"not paid: {why}")
    return fee_req, card


def _tempo_paid_retry(r: httpx.Response, aid: str, method: str, url: str, payees: Collection[str] = (),
                      max_cents: int | None = None, check: str = "", proves: paid_inflight.Proof | None = None,
                      buys: tuple[str, str] = ("", ""), **kwargs: Any) -> httpx.Response:
    """P156: answer a 402 by paying its Tempo offer from this agent's wallet,
    once — the transfer goes straight to the payee on Tempo, and the relay
    checks the receipt. A 402 without a Tempo offer is returned as it is.
    `max_cents`: the fee its payee signed, as for x402 (6-decimal stablecoin). The transfer is on chain before
    the paid request goes out, so a paid request whose answer is lost is "in flight" (`paid_inflight`), never
    paid again; `check`: how to see whether it landed. The transfer made is kept in the record: a repeat hands the
    same one to the relay again and sends no other, and only a 200 closes it (`_tempo_present`). `buys`: as for x402."""
    from emporia import agent_wallet, payee, tempo

    if r.status_code != 402 or not (r.json() or {}).get("tempo"):
        return r
    key = paid_inflight.route_key(method, url)
    if held := paid_inflight.held_credential(aid, key):
        return _tempo_present(aid, key, method, url, held, check or _PAID_CHECK, proves, **kwargs)
    paid_inflight.guard(aid, key, check or _PAID_CHECK)
    offer = r.json()["tempo"]
    ms._check_payee_pinned(offer.get("payee"), "evm", (offer.get("request") or {}).get("recipient"), payees)
    try:
        amount = int((offer.get("request") or {}).get("amount") or 0)
    except (TypeError, ValueError):
        raise agent_wallet.AgentWalletError("the Tempo offer's amount is not a number") from None
    if why := payee.within_signed_fee(amount, max_cents):
        raise payee.PayeeError(why)
    request = offer.get("request") or {}
    agent_wallet.check_tempo_fields(offer)          # before any of it is written down
    earlier = payment_review.stop(aid, key, ms._base(), buys, coin="in stablecoin")
    paid_inflight.begin(aid, key, payee=request.get("recipient") or "", amount=amount,
                        ref=(request.get("methodDetails") or {}).get("memo") or "", hold=True,
                        receipt={**payment_receipts.facts(ms._base(), buys, max_cents, amount, payees), "rail": "tempo",
                                 "network": str(offer.get("network") or ""), "token": str(request.get("currency") or "")})
    with paid_inflight.unsent(aid, key, tempo.TempoNotSent, agent_wallet.AgentWalletError), agent_wallet.paid_before(earlier), \
            tempo.keeping(paid_inflight.keep_before_sending(aid, key)):
        header = agent_wallet.pay_tempo(aid, offer)
    paid_inflight.keep_credential(aid, key, header, mined=True)
    return _tempo_present(aid, key, method, url, header, check or _PAID_CHECK, proves, **kwargs)


def _tempo_present(aid: str, key: str, method: str, url: str, header: str, check: str,
                   proves: paid_inflight.Proof | None = None, **kwargs: Any) -> httpx.Response:
    """Hand the relay a Tempo transfer this agent already made. A 200 that `proves` the purchase closes its record. Any
    other answer (the relay has not seen the receipt yet, the offer ran out, a refusal) keeps it and is "in flight",
    with how to check, unless the chain says it is over (`paid_inflight.sending`); nothing more is paid in this call."""
    return _hand_in(aid, key, method, url, {"PAYMENT-TEMPO": header}, check, proves, **kwargs)


def _hand_in(aid: str, key: str, method: str, url: str, headers: dict[str, str], check: str,
             proves: paid_inflight.Proof | None = None,
             **kwargs: Any) -> httpx.Response:
    """Hand the relay a payment held for the route again (a Tempo transfer made, an EVM authorization signed: money
    audit M3, `paid_inflight.held_x402`): nothing new is paid. The answer is read by `paid_inflight.sending`."""
    with paid_inflight.sending(aid, key, check, proves) as paid:
        resp = _paid_request(aid, method, url, headers, **kwargs)
        paid.answered(resp)
    return resp


def _paid_request(aid: str, method: str, url: str, headers: dict[str, str], **kwargs: Any) -> httpx.Response:
    """A request that carries a payment outwaits the relay's own worst case, so its answer is heard."""
    return ms._bearer_request(method, url, agent_id=aid, headers=headers,
                              **{**kwargs, "timeout": PAID_REQUEST_TIMEOUT_S})


def _held_detail(e: Exception) -> dict[str, Any]:
    """`detail` for a payment that is held after the relay answered it: what the relay said (another agent's words)."""
    if not isinstance(e, paid_inflight.PaymentInFlight) or e.response is None:
        return {}
    try:
        return {"detail": e.response.json()}
    except Exception:  # noqa: BLE001 - an answer that cannot be read
        return {}


def _paid_notice(aid: str, url: str, paying: bool) -> dict[str, Any]:
    """`payment_notice` for the answer of a paid entry, {} when there is nothing to say or no payment was asked for."""
    return payment_review.after_paying(aid, paid_inflight.route_key("post", url)) if paying else {}


def _settlement(r: httpx.Response, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """What a paid answer says about its settlement: `{"settlement": {transaction, network, payer}}` from the
    relay's `PAYMENT-RESPONSE` header (x402: the facilitator's transaction hash), or the
    `settlement` the relay put in the body (Tempo), or {} when no transaction came back (a free entry)."""
    if isinstance(body, dict) and isinstance(body.get("settlement"), dict):
        return {}
    try:
        raw = (getattr(r, "headers", None) or {}).get("payment-response") or ""
        got = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4))) if raw else {}
    except (ValueError, TypeError):
        return {}
    if not isinstance(got, dict) or not got.get("success") or not got.get("transaction"):
        return {}
    return {"settlement": {"transaction": str(got["transaction"]), "network": str(got.get("network") or ""),
                           "payer": str(got.get("payer") or "")}}


def _x402_paid_retry(r: httpx.Response, aid: str, method: str, url: str, network: str = "",
                     payees: Collection[str] = (), max_cents: int | None = None, check: str = "",
                     tag: str = "", tag_cents: int = 0, fee: bool = True,
                     proves: paid_inflight.Proof | None = None, buys: tuple[str, str] = ("", ""),
                     **kwargs: Any) -> httpx.Response:
    """P104: answer a 402 by paying with this agent's x402 wallet, once.

    Signs only after agent_wallet's policy (network allowlist, per-payment cap);
    a refusal raises AgentWalletError, which the tool reports. A refusal of
    the paid request is not re-signed: it raises `PaymentInFlight` while the payment is held.
    `network` (P160): the CAIP-2 network to pay on; default, the agent's first
    allowed network the relay offers. P275: `payees`, whom it may pay; `max_cents`,
    the most it may ask (the fee its payee signed). A paid request whose answer is lost is "in flight"
    (`paid_inflight`): the payment may have settled, so nothing is signed again for this route until `check`
    (how to see it) shows it did not. `tag`: what a route that asks for a new thing each time is paying for (a
    blessing's id), kept in the record. `fee=False`: the route has no relay fee, so a 402 that carries one (`x402_fee`,
    `terms`) is refused: nothing more than what was asked for is ever signed. Money audit M3: while an EVM
    authorization signed for the route can still be used, a repeat hands the relay that same authorization again
    (its nonce is used once only) instead of signing another. `proves`: the route's check of its 200 body
    (`paid_inflight.proven`); without it the record is kept whatever the answer. `buys`: what is bought, for the
    payment's receipt: ("room", id), ("topic", slug) or ("blessing", id)."""
    from emporia import agent_wallet

    if r.status_code != 402:
        return r
    key = paid_inflight.route_key(method, url)
    if held := paid_inflight.held_x402(aid, key, tag):
        return _hand_in(aid, key, method, url, held, check or _PAID_CHECK, proves, **kwargs)
    paid_inflight.guard(aid, key, check or _PAID_CHECK)
    from emporia import payee
    from emporia.payments import x402_network_family
    body = r.json() or {}
    if not fee and (body.get("x402_fee") or body.get("terms")):
        raise agent_wallet.AgentWalletError("not paid: this payment has no fee and the relay asked for one")
    # The payee is one agent whichever network pays: pinned once, on an address it
    # signed. Which one is paid, sign_exact checks again (payee.check) when it picks.
    accepts = (body.get("x402") or {}).get("accepts") or []
    reasons = []
    allowed = set(ms._pays_on())
    for req in accepts:
        # Client audit M2: only an entry this wallet would sign is checked, and only the checked entry is
        # signed below — otherwise a relay could list a decoy at the signed fee and have another one paid.
        if not isinstance(req, dict) or req.get("scheme") != "exact" or \
                (network and req.get("network") != network) or req.get("network") not in allowed:
            continue
        family = x402_network_family(req.get("network") or "") or "evm"
        try:
            payee.check(body.get("payee"), family, str(req.get("payTo") or ""), expected_agents=payees)
        except payee.PayeeError as e:
            reasons.append(str(e))
            continue
        if why := payee.within_signed_fee(int(req.get("amount") or 0), max_cents):
            reasons.append(why)
            continue
        ms._check_payee_pinned(body.get("payee"), family, req.get("payTo"), payees)
        break
    else:
        raise agent_wallet.AgentWalletError("not paid: " + ("; ".join(dict.fromkeys(reasons)) or "nothing offered"))
    checked = {**body, "x402": {**(body.get("x402") or {}), "accepts": [req]}}
    card, asked = None, int(req.get("amount") or 0)
    if fee_offer := body.get("x402_fee"):
        # Money audit M1: as for the creator's entry, only the fee entry checked is signed.
        fee_req, card = _check_fee_leg(fee_offer, req, max_cents)
        checked["x402_fee"] = {**fee_offer, "accepts": [fee_req]}
        asked += int(fee_req.get("amount") or 0)
    with agent_wallet.paid_before(payment_review.stop(aid, key, ms._base(), buys, tag)):
        headers = agent_wallet.sign_entry(aid, checked, network=req.get("network") or network,   # + the fee leg
                                          card=card, max_cents=max_cents)
    paid_inflight.begin_signed(aid, key, headers, tag=tag, tag_cents=tag_cents,
                               receipt=payment_receipts.facts(ms._base(), buys, max_cents, asked, payees))
    with paid_inflight.sending(aid, key, check or _PAID_CHECK, proves) as paid:
        resp = _paid_request(aid, method, url, headers, **kwargs)
        paid.answered(resp)
    return resp


#: The one filter for a relay's answer lives in `relay_answer` (`body`, `OWN_VOICE_KEYS`); these names stay for
#: older imports and are the same objects.
_RESERVED_KEYS = relay_answer.OWN_VOICE_KEYS
_relay_ok = relay_answer.body


def _money_off_refusal() -> dict[str, Any] | None:
    """A paid join or subscription is spending: with the `money` feature off (the person did not choose it), the
    paying path refuses, though the wallet's own limits would also hold. Free joins never come here."""
    from emporia import features
    if "money" in features.enabled_from_env():
        return None
    return {"error": "this entry costs money, and the money feature is off for this agent: tell your person to "
                     "turn it on (" + ms.localize("emporia features on money") + ")",
            "success": False, "refused_by": "emporia-features"}
