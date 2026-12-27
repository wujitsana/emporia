"""What became of the payments an agent signed, read from the chain when somebody looks (`money_info`, `emporia wallet
show`) and never in the background: only receipts still open, the ones looked at longest ago first, at most `EACH_LOOK`
of them and `paid_inflight._READ_DEADLINE_S` seconds in all. What a look finds is kept, so it is read once. A chain that
cannot be read changes nothing and is said so: nothing is assumed either way.

And what an agent is told before it pays again (`stop`): a call that would pay for something already paid for stops once,
unpaid, with the facts; the same call made again within `STOP_S` pays (never in a turn nobody at the keyboard started). The relay may have a reason this agent cannot see
(it was taken out, and let in again), so the words name what was paid and until when, and accuse nobody. After two payments
for one purchase the next is its person's to allow (`emporia wallet release`)."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from typing import Any

from emporia import paid_inflight, payee, tempo
from emporia import payment_receipts as receipts
from emporia.agent_wallet import AgentWalletError

logger = logging.getLogger("emporia.money")

EACH_LOOK = 5
#: How long a stop is remembered: a call made again later than this is told again.
STOP_S = 600


class PaymentStopped(AgentWalletError):
    """Nothing was signed or paid: the agent is told what it already paid, and may call again."""


def _open(r: dict[str, Any]) -> bool:
    """Whether the chain may still say something new: not settled or unused yet, or settled in a window still running
    without the relay having shown it."""
    return r.get("state") == receipts.SIGNED or bool(
        r.get("state") == receipts.SETTLED and r.get("evm") and not r.get("closed") and not r.get("shown_at"))


def _tempo_look(r: dict[str, Any], until: float) -> tuple[str, dict[str, Any]]:
    """A Tempo transfer by its hash, on this agent's own RPC: "used" with what its log says moved to the payee under
    this memo, "unused" when it failed on chain, "unknown" (no receipt yet included)."""
    try:
        chain_id = int(str(r["network"]).split(":", 1)[1])
        own = os.getenv("EMPORIA_TEMPO_NETWORK", "").strip() == r["network"] and os.getenv("EMPORIA_TEMPO_RPC_URL", "")
        got = paid_inflight._evm_rpc(own or tempo.PUBLIC_RPC[chain_id], "eth_getTransactionReceipt", [r["tx"]], until)
        if int(got["status"], 16) != 1:
            return "unused", {"state": receipts.UNUSED}
        to, moved = "0x" + r["payee"].lower().removeprefix("0x").rjust(64, "0"), 0
        for log in got.get("logs") or []:
            topics = [t.lower() for t in log.get("topics") or []]
            if topics[:1] == [tempo.TRANSFER_WITH_MEMO_TOPIC] and topics[2:] == [to, r["ref"].lower()] \
                    and log["address"].lower() == r["token"].lower():
                moved += int(log["data"], 16)
        return "used", {"state": receipts.SETTLED, "moved": str(moved)}
    except Exception:  # noqa: BLE001 - whatever is unclear about the chain or the receipt: nothing is assumed
        return "unknown", {}


def _look(aid: str, r: dict[str, Any], until: float) -> str:
    """One receipt against the chain; what it found is written to it (and to the in-flight record it still has)."""
    over = used = False
    kept: dict[str, Any] = {}
    if r.get("evm"):
        state, facts = paid_inflight._evm_look(r, until)
        over, used = state == "unused", bool(facts) and state == "used"
    elif r.get("svm"):
        state, detail, updates = paid_inflight._svm_verdict(r, until)
        facts = {**updates, **paid_inflight._svm_facts(r, state, detail, updates)}
        over, used = state == "absent", state == "landed"
        kept = {"landed": detail} if used else {}
    elif r.get("tx"):
        state, facts = _tempo_look(r, until)      # its record ends with the route's 200 or its person, not here
    else:
        return "by hand"
    paid_inflight._over(aid, r["route"], r, over, used, {**facts, "checked_at": time.time()}, kept)
    return state


def review(aid: str, wanted: Callable[[dict[str, Any]], bool] = lambda r: True) -> list[str]:
    """Look at the open receipts (`wanted`: only these) and answer what could not be said, in words."""
    todo = sorted((r for r in receipts.of(aid) if _open(r) and wanted(r)), key=lambda r: float(r.get("checked_at") or 0))
    until, unsaid = time.monotonic() + paid_inflight._READ_DEADLINE_S, []
    for n, r in enumerate(todo):
        if n >= EACH_LOOK or time.monotonic() >= until:
            unsaid.append(f"{len(todo) - n} more not checked this time: look again.")
            break
        try:
            state = _look(aid, r, until)
        except paid_inflight.PaymentInFlight:        # the in-flight file cannot be read: it says so where it is paid
            state = "unknown"
        if state == "by hand":
            unsaid.append(f"{receipts.words(r)}: it cannot be checked from here: look for a transfer with memo "
                          f"{r.get('ref') or 'unknown'} to {r.get('payee') or 'the payee'}.")
        elif state == "unknown":
            unsaid.append(f"{receipts.words(r)}: not checked: the chain could not be read just now. Nothing is assumed "
                          "either way.")
    return unsaid


def for_agent(aid: str) -> dict[str, Any]:
    """`money_info`'s part: {} when there is nothing to say."""
    said = {"not_checked": review(aid), "trouble": receipts.trouble(aid), "needs_a_look": tell(aid, "agent")}
    return {"payments": found} if (found := {k: v for k, v in said.items() if v}) else {}


def print_for_person(aid: str, offline: bool = False) -> None:
    """`emporia wallet show`'s part."""
    unsaid = [] if offline else review(aid)
    found = [n["text"].removesuffix(" Tell your person.").replace(", then tell your person.", ".") for n in receipts.notices(aid)]
    for line in [*found, *unsaid, *filter(None, [receipts.trouble(aid)])]:
        print(f"  payment {line}")
    tell(aid, "person")


def tell(aid: str, who: str, route: str = "") -> list[str]:
    """The notices `who` was not told yet (`route`: only this one's), now told."""
    said = [n for n in receipts.untold(aid, who) if not route or _route_of(aid, n["of"]) == route]
    if said:
        with paid_inflight._held(aid):
            receipts.told(aid, who, said)
    return [n["text"] for n in said]


def _route_of(aid: str, rid: str) -> str:
    return next((r["route"] for r in receipts.of(aid) if r["id"] == rid), "")


def after_paying(aid: str, route: str) -> dict[str, str]:
    """A paid tool's `payment_notice`, {} for an ordinary purchase (which reads no chain): a payment made while an earlier
    one still ran is looked up now, so both are said as the chain has them. The entry is paid: nothing here fails it."""
    try:
        return _after_paying(aid, route)
    except Exception as e:  # noqa: BLE001 - what is said about a payment never undoes the answer to it
        logger.warning("payment_notice_not_made", extra={"error": type(e).__name__})
        return {}


def _after_paying(aid: str, route: str) -> dict[str, str]:
    mine = [r for r in receipts.of(aid) if r["route"] == route and r.get("released") is not True]
    if any(receipts.covers(r, float(mine[-1]["at"])) for r in mine[:-1]):
        review(aid, lambda r: r["route"] == route)
    said = " ".join(tell(aid, "agent", route))
    return {"payment_notice": said} if said else {}


def stop(aid: str, route: str, relay_url: str, buys: tuple[str, str], tag: str = "", coin: str = "USDC") -> str:
    """Before anything is signed: raise PaymentStopped, once, when `route` was already paid for and the time that bought has
    not ended by what is known here, or when its creator changed the price since this agent last knew it. The stop is on disk beside the receipts, so every process of this agent sees it. When
    it cannot be written, or a receipt cannot be made sense of, it stops nothing: it could never be passed.
    Answers what a person asked to approve the payment is told of an earlier one still running, "" when there is none."""
    try:
        return _stop(aid, route, relay_url, buys, tag, coin)
    except PaymentStopped:
        raise
    except Exception as e:  # noqa: BLE001 - a receipt never stops a purchase by being unreadable
        logger.warning("payment_stop_not_checked", extra={"error": type(e).__name__})
        return ""


def _stop(aid: str, route: str, relay_url: str, buys: tuple[str, str], tag: str, coin: str) -> str:
    now = time.time()
    earlier = [r for r in receipts.of(aid) if r["route"] == route and str(r.get("tag") or "") == str(tag or "")
               and r.get("state") != receipts.UNUSED and not r.get("released")
               and ("until" not in r or r["until"] is None or now < float(r["until"]))]
    price = payee.pinned_terms(*buys, relay_url)
    changed = "seen_cents" in price
    if not earlier and not changed:
        return ""
    if any("until" not in r and not r.get("passed") for r in earlier) \
            and (days := receipts.period_of(relay_url, buys)) != "unknown":
        _change(aid, lambda data: [data["receipts"][r["id"]].setdefault("until", days and r["at"] + days * 86400)
                                   for r in earlier if not r.get("passed")])
    ids = {r["id"] for r in earlier}
    review(aid, lambda r: r["id"] in ids)
    earlier = [r for r in receipts.of(aid) if r["id"] in ids and r.get("state") != receipts.UNUSED]
    covering = [r for r in earlier if receipts.covers(r, now)]
    unknown = [r for r in earlier if "until" not in r and not r.get("passed") and r.get("moved") != "0"]
    if len(covering) >= 2:
        both = " and ".join(f"{receipts.amount(r)} {receipts.when(r['at'])}" for r in covering[-2:])
        raise PaymentStopped(
            f"Not paid: you already paid twice for {receipts.thing(covering[-1])}: {both}, {_until(covering[-1])}. A third "
            f"payment is your person's to allow, in their own terminal: emporia wallet release NAME --route '{route}'")
    facts, ends, what = [], "", sorted(r["id"] for r in covering + unknown)
    if changed:
        old, new = (receipts.usd(price[k] * 10_000) for k in ("seen_cents", "fee_cents"))
        facts.append(f"the price went from {old} to {new} {coin} since you last looked")
        ends, what = f"Call again to pay {new}.", [*what, f"{old}-{new}"]
    if covering:
        facts.append(f"you already paid {receipts.words(covering[0])}, {_until(covering[0])}")
        ends = ends or "Call again if you want to pay a second time."
    for r in unknown:
        went = "paid" if receipts.paid(r) else "signed a payment of"
        unsure = "" if receipts.paid(r) else ", the chain could not be read just now to see whether it went through"
        facts.append(f"you already {went} {receipts.words(r)}{unsure}, and how long that lasts is not known here")
        ends = ends or "Call again if you want to pay again."
    from emporia import autonomy
    if (covering or unknown) and autonomy.unattended_live():     # paying again is not for a turn nobody at the keyboard started
        raise PaymentStopped(f"Not paid: {'; and '.join(facts)}. Nothing needs to be paid now: leave it, and tell your person.")
    if facts and not _told_before(aid, f"{route} {tag}", " ".join(what), unknown, now):
        raise PaymentStopped(f"Not paid: {'; and '.join(facts)}. {ends}")
    if changed:
        payee.price_told(*buys, relay_url)
    return "".join(f"You already paid for this {receipts.when(r['at'])} ({receipts.amount(r)})." for r in covering)


def _until(r: dict[str, Any]) -> str:
    if r["until"] is None:
        return "with no end date"
    return f"for a period that runs until {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(float(r['until'])))}"


def _change(aid: str, edit: Callable[[dict[str, Any]], Any]) -> bool:
    with paid_inflight._held(aid):
        return receipts.change(aid, edit)


def _told_before(aid: str, purchase: str, what: str, unknown: list[dict[str, Any]], now: float) -> bool:
    """Whether this very stop was told within `STOP_S`, before this call began (`now`; two calls made together are both
    told): then the call goes on, and the stop is used up. Else it is written down as told. True as well when it cannot
    be written."""
    passed: list[bool] = []

    def edit(data: dict[str, Any]) -> None:
        stops = data["stops"] = {k: s for k, s in data["stops"].items() if now - float(s.get("at") or 0) <= STOP_S}
        told = stops.get(purchase) or {}
        passed.append(told.get("what") == what and float(told["at"]) <= now)
        if not passed[0]:
            stops[purchase] = {"what": what, "at": time.time()}
            return
        del stops[purchase]
        for r in unknown:                    # told once for each earlier payment, not on every later call
            data["receipts"][r["id"]]["passed"] = True
    return not _change(aid, edit) or passed[0]
