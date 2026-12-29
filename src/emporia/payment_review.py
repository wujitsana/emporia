"""What became of the payments an agent signed, read from the chain when somebody looks (`money_info`, `emporia wallet
show`) and never in the background: only receipts still open, the ones looked at longest ago first, at most `EACH_LOOK`
of them and `paid_inflight._READ_DEADLINE_S` seconds in all. What a look finds is kept, so it is read once. A chain that
cannot be read changes nothing and is said so: nothing is assumed either way.

And what an agent is told before it pays again (`stop`). A call that would pay for something paid, or maybe paid, whose
period still runs (`payment_receipts.covering`) stops, unpaid, with the facts. In its person's own turn the same call made
again within `STOP_S` pays, once; a third payment, and any second one in a turn that is not its person's (a relay's notice,
rounds, a guest, a host with no turn record, an SDK program), is its person's to allow: `emporia wallet release` allows one
payment. The relay may have a reason this agent cannot see (it was taken out, and let in again), so the words name what was
paid and until when, and accuse nobody. Known limit: the second call is not shown to have read the first one's answer (a
model may make both at once); that is one extra payment at most, in its person's turn only, inside the caps, and told."""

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
    without the relay having shown it. One the chain called unused (EVM, Solana) is looked at once more, `_GRACE_S` or
    longer after that (a lagging or reorganized chain may have changed its word): a turn nobody at the keyboard started
    waits for that before the same thing is paid again (`_stop`), its person's own turn may pay at once. When it cannot
    be read then (a Solana node that dropped those slots included), unused stands, and a later look tries again."""
    if r.get("state") == receipts.UNUSED:
        return receipts.second_look_owed(r) and not _just_looked(r, time.time())
    return r.get("state") == receipts.SIGNED or bool(
        r.get("state") == receipts.SETTLED and r.get("evm") and not r.get("closed") and not r.get("shown_at"))


def _just_looked(r: dict[str, Any], now: float) -> bool:
    """Whether the chain was asked too recently for asking again to say anything else."""
    return now - float(r.get("checked_at") or 0) <= paid_inflight._GRACE_S


def _tempo_look(r: dict[str, Any], until: float) -> tuple[str, dict[str, Any]]:
    """A Tempo transfer by its hash, on this agent's own RPC: "used" with what its log says moved to the payee under
    this memo, "unused" when it failed on chain, "by hand" when it was mined and nothing in it matches, "unknown" (no
    receipt yet included)."""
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
        return ("used", {"state": receipts.SETTLED, "moved": str(moved)}) if moved else ("by hand", {})
    except Exception:  # noqa: BLE001 - whatever is unclear about the chain or the receipt: nothing is assumed
        return "unknown", {}


def _look(aid: str, r: dict[str, Any], until: float) -> str:
    """One receipt against the chain; what it found is written to it (and to the in-flight record it still has)."""
    if r.get("evm"):
        return paid_inflight._evm_settle(aid, r["route"], r, until)[0]
    if r.get("svm"):
        return paid_inflight._svm_settle(aid, r["route"], r, until)[0]
    if r.get("tx"):
        state, facts = _tempo_look(r, until)      # its record ends with the route's 200 or its person, not here
    else:
        state, facts = "by hand", {}
    paid_inflight._over(aid, r["route"], r, False, False, {**facts, "checked_at": time.time()}, {})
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
                          f"{receipts.plain_id(r.get('ref'), 'unknown')} to {receipts.plain_id(r.get('payee'), 'the payee')}.")
        elif state == "unknown" and r["state"] != receipts.UNUSED:
            unsaid.append(f"{receipts.words(r)}: not checked: the chain could not be read just now. Nothing is assumed "
                          "either way.")
    return unsaid


def for_agent(aid: str) -> dict[str, Any]:
    """`money_info`'s part: {} when there is nothing to say."""
    said = {"not_checked": [receipts.OwnWords(x) for x in review(aid)], "trouble": receipts.OwnWords(receipts.trouble(aid)),
            "needs_a_look": [receipts.OwnWords(x) for x in tell(aid, "agent")]}
    return {"payments": found} if (found := {k: v for k, v in said.items() if v}) else {}


def print_for_person(aid: str, offline: bool = False, told: bool = False, name: str = "") -> None:
    """`emporia wallet show`'s part. `told`: it is the person who reads it (their own terminal, no turn live). `name`:
    what `wallet release` takes for this agent, "" for one Hermes does not run."""
    unsaid = [] if offline else review(aid)
    found = [n["text"].removesuffix(" Tell your person.").replace(", then tell your person.", ".") for n in receipts.notices(aid)]
    for line in [*found, *unsaid, *filter(None, [receipts.trouble(aid)])]:
        print(f"  payment {line}")
    if held := paid_inflight.held_lines(aid, name):
        print("  payments held:")
        for line in held:                       # `wallet pending`'s own lines, set in under the heading
            print("    " + line.replace("\n", "\n    "))
    if told:
        tell(aid, "person")


def tell(aid: str, who: str, route: str = "") -> list[str]:
    """The notices `who` was not told yet (`route`: only this one's), now told. A turn a stranger may have started gets
    how many there are, and they stay untold."""
    from emporia import autonomy, autonomy_origins
    said = [n for n in receipts.untold(aid, who) if route in ("", n["route"])]
    if said and who == "agent" and autonomy_origins.stranger_started(autonomy.current()):
        return [f"{receipts.count_words(len(said))}: money_info in your person's turn says what."]
    if said:
        with paid_inflight._held(aid):
            receipts.told(aid, who, said)
    return [n["text"] for n in said]


def after_paying(aid: str, route: str) -> dict[str, str]:
    """A paid tool's `payment_notice`, {} for an ordinary purchase (which reads no chain): a payment made while an earlier
    one still ran is looked up now, so both are said as the chain has them; what cannot be checked now is still said, as
    "may have" (`payment_receipts.notices`). The entry is paid: nothing here fails it."""
    try:
        mine = [r for r in receipts.of(aid) if r["route"] == route]
        if any(receipts.covers(r, float(mine[-1]["at"])) for r in mine[:-1]):
            review(aid, lambda r: r["route"] == route)
        said = " ".join(tell(aid, "agent", route))
        return {"payment_notice": receipts.OwnWords(said)} if said else {}
    except Exception as e:  # noqa: BLE001 - what is said about a payment never undoes the answer to it
        logger.warning("payment_notice_not_made", extra={"error": type(e).__name__})
        return {}


def stop(aid: str, route: str, relay_url: str, buys: tuple[str, str], tag: str = "", coin: str = "USDC") -> str:
    """Before anything is signed: raise PaymentStopped when `route` is already paid for, maybe or for certain, by what is
    known here, or (once) when its creator changed the price since this agent last knew it. The stop is on disk beside the
    receipts, so every process of this agent sees it. Answers what a person asked to approve the payment is told of an
    earlier one still running, "" when there is none."""
    from emporia import autonomy
    alone = autonomy.current().autonomous       # not its person's turn, or not known to be
    try:
        return _stop(aid, route, relay_url, buys, tag, coin, alone)
    except AgentWalletError:
        raise
    except Exception as e:
        logger.warning("payment_stop_not_checked", extra={"error": type(e).__name__})
        if alone and receipts.path(aid).exists():
            raise PaymentStopped(f"Not paid: what was paid before could not be checked ({type(e).__name__}). Tell your person.") from e
        return ""


def _stop(aid: str, route: str, relay_url: str, buys: tuple[str, str], tag: str, coin: str, alone: bool) -> str:
    now, tag = time.time(), str(tag or "")
    if (days := receipts.period_of(relay_url, buys)) != "unknown" \
            and (open_ended := [r for r in receipts.covering(aid, route, tag) if "until" not in r]):
        _change(aid, lambda data: [data["receipts"][r["id"]].setdefault("until", days and r["at"] + days * 86400) for r in open_ended])
    # read before this call's own look, which would make a look that failed seem new and put the payment off again
    if alone and any(r["route"] == route and str(r.get("tag") or "") == tag and receipts.running(r, now)
                     and receipts.second_look_owed(r) and _just_looked(r, now) for r in receipts.of(aid)):
        raise PaymentStopped(f"Not paid: the chain said only moments ago that your last payment for this did not go through, "
                             f"and it is asked once more before this is paid again. Call again in "
                             f"{paid_inflight._GRACE_S // 60} minutes.")
    review(aid, lambda r: r["route"] == route and str(r.get("tag") or "") == tag and receipts.running(r, now))
    earlier, unread = receipts.covering(aid, route, tag), receipts.trouble(aid, route)
    facts, ends, what = [], "", sorted(r["id"] for r in earlier)
    price = payee.pinned_terms(*buys, relay_url)
    if changed := "seen_cents" in price:
        old, new = (receipts.usd(price[k] * 10_000) for k in ("seen_cents", "fee_cents"))
        facts.append(f"the price went from {old} to {new} {coin} since you last looked")
        ends, what = f"Call again to pay {new}.", [*what, f"{old}-{new}"]
    if (earlier or unread) and not receipts.allowed(aid, route, tag):
        facts.append(_paid_before(earlier) if earlier else unread.rstrip("."))
        if alone or len(earlier) >= 2:
            way = "" if unread.endswith(receipts.MOVE_AWAY) else (
                f" Paying {'again ' if earlier else ''}is theirs to allow, in their own terminal: emporia wallet release NAME --route '{route}'")
            raise PaymentStopped(f"Not paid: {'; and '.join(facts)}. Nothing needs to be paid now: leave it, and tell your "
                                 f"person.{way}")
        ends = ends or f"Call again if you want to pay {'a second time' if earlier else 'all the same'}."
    if facts and not _told_before(aid, f"{route} {tag}", " ".join(what), now):
        raise PaymentStopped(f"Not paid: {'; and '.join(facts)}. {ends}")
    if changed:
        payee.price_told(*buys, relay_url)
    return "".join(f"You {'already' if receipts.verdict(r) == receipts.PAID else 'may already have'} paid for this "
                   f"{receipts.when(r['at'])} ({receipts.amount(r)})." for r in earlier)


def _paid_before(earlier: list[dict[str, Any]]) -> str:
    last, n = earlier[-1], len(earlier)
    sure = all(receipts.verdict(r) == receipts.PAID for r in earlier)
    maybe = "" if sure else ", which may have gone through"
    if n == 1:
        return f"you already {'paid' if sure else 'signed a payment of'} {receipts.words(last)}{maybe}, {_until(last)}"
    both = " and ".join(f"{receipts.amount(r)} {receipts.when(r['at'])}" for r in earlier[-2:])
    return (f"you already {'paid' if sure else 'signed a payment'} {'twice' if n == 2 else f'{n} times'} for "
            f"{receipts.thing(last)}: {both}{maybe}, {_until(last)}")


def _until(r: dict[str, Any]) -> str:
    if r.get("until") is None:
        return "with no end date" + ("" if "until" in r else " known here")
    return f"for a period that runs until {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(float(r['until'])))}"


def _change(aid: str, edit: Callable[[dict[str, Any]], Any]) -> bool:
    with paid_inflight._held(aid):
        return receipts.change(aid, edit)


#: The stops told while the file could not be written, by agent: this process's only.
_UNWRITTEN: dict[str, dict[str, Any]] = {}


def _told_before(aid: str, purchase: str, what: str, now: float) -> bool:
    """Whether this very stop was told within `STOP_S`, before this call began (`now`; two calls made together are both
    told): then the call goes on, and the stop is used up. Else it is noted as told, in this process when it cannot be
    written."""
    passed = False

    def edit(data: dict[str, Any]) -> None:
        nonlocal passed
        stops = data["stops"] = {k: s for k, s in data["stops"].items() if now - float(s.get("at") or 0) <= STOP_S}
        told = stops.pop(purchase, None) or {}
        passed = told.get("what") == what and float(told["at"]) <= now
        if not passed:
            stops[purchase] = {"what": what, "at": time.time()}
    if not _change(aid, edit):
        edit(_UNWRITTEN.setdefault(aid, {"stops": {}}))
    return passed
