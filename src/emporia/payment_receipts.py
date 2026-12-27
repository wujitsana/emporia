"""What this agent paid for, kept after a payment is over: one receipt for each payment it signed.

`<agent>.receipts.json`, in the agent's key folder beside the in-flight records. `paid_inflight` is the only writer
of a payment's states, under its lock, wherever it creates, changes or removes an in-flight record: that record is
the live part of a receipt. A receipt that cannot be written never stops a purchase; it is made again from the
in-flight record at its next change. A file that cannot be read is left as it is, and said (`trouble`).

A receipt holds what anybody can read on chain and what this agent asked for: never a header, a signature or a Tempo
credential (its transaction's hash only), and no name a relay gave. The room or topic is the id the agent asked for.

  id, route, tag (a blessing's id), kind and ident (what was bought), payee, payee_agent, network, token, rail, ref
  at (signed), until (the period's end from the terms its creator signed; null: no end; absent: not known)
  listed, asked, signed, fee, moved: atomic units, as text
  evm / svm: what the chain is asked about it (`paid_inflight`); tx
  state: "signed" (may have settled), "settled" or "unused" (both the chain's word); shown_at: the relay showed it
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import time
from typing import Any

from emporia.agent_wallet import inflight_path, plain_text

logger = logging.getLogger("emporia.money")

#: Receipts kept; the ones with nothing left to say go first.
KEEP = 200
SIGNED, SETTLED, UNUSED = "signed", "settled", "unused"

_FACTS = ("kind", "ident", "payee_agent", "listed", "asked", "until", "network", "token", "rail")
_LEG = ("asset", "from", "to", "nonce", "value", "valid_before")
_SVM = ("network", "account", "memo", "slot", "last_valid", "fee_account", "fee_memo", "value", "fee_value")


def path(aid: str):
    p = inflight_path(aid)
    return p.with_name(p.name.removesuffix(".inflight.json") + ".receipts.json")


def _load(aid: str) -> dict[str, Any]:
    """{"receipts": {id: receipt}, "stops": {purchase: what a call was stopped for}}. Raises ValueError or OSError for
    a file that is there and cannot be read: it is never written over."""
    p = path(aid)
    if not p.exists():
        return {"receipts": {}, "stops": {}}
    data = json.loads(p.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("receipts"), dict) \
            or not all(isinstance(r, dict) for r in data["receipts"].values()):
        raise ValueError("not an object of receipts")
    if not isinstance(data.get("stops"), dict):
        data["stops"] = {}
    return data


def _save(aid: str, data: dict[str, Any]) -> None:
    kept = sorted(data["receipts"].items(), key=lambda kv: (_over(kv[1]), -float(kv[1].get("at") or 0)))[:KEEP]
    p = path(aid)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({**data, "receipts": dict(kept)}, f, sort_keys=True)
    os.replace(tmp, p)


def _over(r: dict[str, Any]) -> bool:
    """Nothing about this receipt can matter to a later payment: unused, or settled, shown, and its period ended."""
    ends = r.get("until")
    return r.get("state") == UNUSED or bool(r.get("state") == SETTLED and r.get("shown_at") and ends and ends < time.time())


def of(aid: str) -> list[dict[str, Any]]:
    """The receipts, oldest first; none when the file cannot be read (`trouble` says so)."""
    try:
        return sorted(_load(aid)["receipts"].values(), key=lambda r: float(r.get("at") or 0))
    except (OSError, ValueError):
        return []


def trouble(aid: str) -> str:
    """Why the receipts cannot be read, for the agent and its person; "" when they can."""
    try:
        _load(aid)
        return ""
    except (OSError, ValueError) as e:
        return (f"the record of past payments ({path(aid)}) cannot be read ({type(e).__name__}), so nothing here can say "
                "what was paid before. Payments in flight are kept apart and still hold. Your person can move the file away.")


def change(aid: str, edit) -> bool:
    """`edit(data)` on the file, written only when it changed something. The caller holds `paid_inflight._held(aid)`.
    False when it could not be read or written: said in the log, and never an error to a payment."""
    try:
        data = _load(aid)
        before = json.dumps(data, sort_keys=True)
        edit(data)
        if json.dumps(data, sort_keys=True) != before:
            _save(aid, data)
        return True
    except Exception as e:  # noqa: BLE001 - a receipt never stops a purchase, and never costs one
        logger.warning("payment_receipt_not_written", extra={"agent": aid, "error": type(e).__name__})
        return False


def id_of(entry: dict[str, Any]) -> str:
    """A receipt's id, the same from its in-flight record and from itself."""
    return entry.get("id") or hashlib.sha256(json.dumps([entry.get("route"), entry.get("ref"), entry.get("at")]).encode()).hexdigest()[:16]


def facts(relay_url: str, buys: tuple[str, str], listed_cents: int | None, asked: int | None,
          payees: Any = ()) -> dict[str, Any]:
    """What a payment is for and what it should cost, for the in-flight record (its `receipt`, which older versions
    pass over) and from there the receipt. `buys`: ("room", id), ("topic", slug) or ("blessing", id), the id the agent
    itself asked for; `listed_cents`: the price its creator signed; `asked`: every leg the relay asks for, atomic. Called once the wallet has signed and charged, so it never raises: what cannot be read is left out."""
    try:
        return _facts(relay_url, buys, listed_cents, asked, payees)
    except Exception as e:  # noqa: BLE001 - a receipt never stops a purchase, and never costs one
        logger.warning("payment_receipt_facts_unread", extra={"error": type(e).__name__})
        return {}


def _facts(relay_url: str, buys: tuple[str, str], listed_cents: int | None, asked: int | None, payees: Any) -> dict[str, Any]:
    kind, ident = buys
    out: dict[str, Any] = {"kind": kind, "ident": plain_text(ident, 80)}
    if asked is not None:
        out["asked"] = str(int(asked))
    if listed_cents is not None:
        out["listed"] = str(listed_cents * 10_000)
    if len(payees) == 1:
        out["payee_agent"] = plain_text(next(iter(payees)), 80)
    if (days := period_of(relay_url, buys)) != "unknown":
        out["until"] = days and time.time() + days * 86400
    return out


def period_of(relay_url: str, buys: tuple[str, str]) -> Any:
    """How many days a purchase lasts by the terms its creator signed (kept with the payee's pins): None for no end,
    "unknown" when the relay withheld them and none that name a period were checked here before."""
    from emporia import payee
    if buys[0] == "blessing":
        return None
    days = payee.pinned_terms(*buys, relay_url).get("days", "unknown")
    return days if days is None or (isinstance(days, int) and not isinstance(days, bool) and days > 0) else "unknown"


def _made(entry: dict[str, Any]) -> dict[str, Any]:
    """The receipt of an in-flight record, field by field: nothing of the record is copied that is not named here."""
    told = entry.get("receipt") if isinstance(entry.get("receipt"), dict) else {}
    r: dict[str, Any] = {"id": id_of(entry), "state": SIGNED, "at": float(entry.get("at") or 0)}
    r.update({k: plain_text(entry.get(k) or "", 400 if k == "route" else 80) for k in ("route", "tag", "ref", "payee")})
    r.update({k: told[k] for k in _FACTS if k in told})
    if not (entry.get("evm") or entry.get("svm")) and str(entry.get("amount") or "").isdigit():
        r.setdefault("asked", str(entry["amount"]))        # one transfer: the whole price (an x402 record names one leg)
    if entry.get("shown"):
        r["shown_at"] = time.time()
    evm, svm = entry.get("evm"), entry.get("svm")
    if isinstance(evm, dict):
        legs = [{k: leg[k] for k in _LEG if k in leg} for leg in evm.get("legs") or []]
        r.update(rail="x402", network=evm.get("network") or "", token=(legs or [{}])[0].get("asset") or "",
                 evm={"network": evm.get("network"), "valid_before": evm.get("valid_before"), "legs": legs})
        values = [leg.get("value") for leg in legs]
    elif isinstance(svm, dict):
        r.update(rail="x402", network=svm.get("network") or "", svm={k: svm[k] for k in _SVM if k in svm})
        values = [svm.get("value"), *([svm.get("fee_value")] if svm.get("fee_account") else [])]
    else:
        values = []
    if values and all(str(v or "").isdigit() for v in values):
        r["signed"] = str(sum(int(v) for v in values))
        r["fee"] = str(sum(int(v) for v in values[1:]))
    return r


def tempo_tx(credential: str) -> str | None:
    """The transaction's hash in what the relay is handed for a Tempo transfer: all that is kept of it here."""
    try:
        got = str(json.loads(base64.b64decode(credential))["payload"]["hash"])
        return got if re.fullmatch(r"0x[0-9a-fA-F]{64}", got) else None
    except (ValueError, KeyError, TypeError):
        return None


def put(aid: str, entry: dict[str, Any], **said: Any) -> None:
    """The one way a payment's receipt is written: made from its in-flight record when it is not there yet, then
    changed by what is now known (`said`; None leaves a field as it is). The caller holds the in-flight lock. What the
    chain settled stays settled."""
    def edit(data: dict[str, Any]) -> None:
        r = data["receipts"].setdefault(id_of(entry), _made(entry))
        if r.get("state") == SETTLED and "state" in said:
            said.pop("state")
        r.update({k: v for k, v in said.items() if v is not None})
    change(aid, edit)


def shown(aid: str, route: str, tag: str = "", entry: dict[str, Any] | None = None) -> None:
    """The relay showed this purchase: every payment for it that was not said shown yet is (`entry`: the record held
    for it, whose receipt is made if it is missing). Under the in-flight lock."""
    def edit(data: dict[str, Any]) -> None:
        if entry:
            data["receipts"].setdefault(id_of(entry), _made(entry))
        for r in data["receipts"].values():
            if r.get("route") == route and str(r.get("tag") or "") == str(tag or "") and r.get("state") != UNUSED:
                r.setdefault("shown_at", time.time())
    if entry or path(aid).exists():
        change(aid, edit)


# ── words: amounts, times and the ids the agent itself asked for ──────────────────────────────────────────────────────

def usd(atomic: Any) -> str:
    text = f"{int(atomic) / 1e6:.6f}"
    return text[:-4] + text[-4:].rstrip("0")


def coin(r: dict[str, Any]) -> str:
    return "in stablecoin" if r.get("rail") == "tempo" else "USDC"


def amount(r: dict[str, Any]) -> str:
    """What it paid, by the best that is known of it: moved on chain, else signed, else asked for."""
    known = next((r[k] for k in ("moved", "signed", "asked") if str(r.get(k) or "").isdigit()), None)
    return "an unknown amount" if known is None else f"{usd(known)} {coin(r)}"


def when(at: Any) -> str:
    t = time.gmtime(float(at or 0))
    day = "" if t[:3] == time.gmtime()[:3] else time.strftime("on %Y-%m-%d ", t)
    return f"{day}at {time.strftime('%H:%M UTC', t)}"


def thing(r: dict[str, Any]) -> str:
    """What was bought, by the id the agent asked for (never a name a relay gave)."""
    kind, ident = r.get("kind"), plain_text(r.get("ident") or "", 80)
    return f"the {kind} {ident}" if kind in ("room", "topic", "blessing") and ident else plain_text(r.get("route") or "?", 200)


def words(r: dict[str, Any]) -> str:
    return f"{amount(r)} for {thing(r)} {when(r.get('at'))}"
