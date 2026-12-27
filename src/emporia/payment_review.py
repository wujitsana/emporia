"""What became of the payments an agent signed, read from the chain when somebody looks (`money_info`, `emporia wallet
show`) and never in the background: only receipts still open, the ones looked at longest ago first, at most `EACH_LOOK`
of them and `paid_inflight._READ_DEADLINE_S` seconds in all. What a look finds is kept, so it is read once. A chain that
cannot be read changes nothing and is said so: nothing is assumed either way."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

from emporia import paid_inflight, tempo
from emporia import payment_receipts as receipts

EACH_LOOK = 5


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
    said = {"not_checked": review(aid), "trouble": receipts.trouble(aid)}
    return {"payments": found} if (found := {k: v for k, v in said.items() if v}) else {}


def print_for_person(aid: str, offline: bool = False) -> None:
    """`emporia wallet show`'s part."""
    unsaid = [] if offline else review(aid)
    for line in [*unsaid, *filter(None, [receipts.trouble(aid)])]:
        print(f"  payment {line}")
