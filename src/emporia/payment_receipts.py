"""What this agent paid for, kept after a payment is over: one receipt for each payment it signed.

`<agent>.receipts.json`, in the agent's key folder beside the in-flight records. `paid_inflight` is the only writer
of a payment's states, under its lock, wherever it creates, changes or removes an in-flight record: that record is
the live part of a receipt. A receipt that cannot be written never stops a purchase; it is made again from the
in-flight record at its next change. A receipt this version cannot read is passed over, kept as it is, and said; so is a
file that cannot be read at all (`trouble`).

A receipt holds what anybody can read on chain and what this agent asked for: never a header, a signature or a Tempo
credential (its transaction's hash only), and no name a relay gave. The room or topic is the id the agent asked for.

  id, route, tag (a blessing's id), kind and ident (what was bought), payee, payee_agent, network, token, rail, ref
  at (signed), until (the period's end from the terms its creator signed; null: no end; absent: not known)
  listed, asked, signed, fee, moved: atomic units, as text
  evm / svm: what the chain is asked about it (`paid_inflight`); tx, and for a Tempo transfer its sender and nonce,
  and gone_at (the chain's time it was first seen that the nonce was used elsewhere)
  ran_out: its record ended because the period it paid for ended
  state: "signed" (may have settled), "settled" or "unused" (both the chain's word); shown_at: the relay showed it
  notices: {what was found: who was told}

Beside them: stops (what a call was stopped for, `payment_review`) and allowed (the routes its person let be paid once
more, `release`: {at, tags}, over after `ALLOWED_S` or with the next payment signed for the route).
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

#: How long a payment with no expiry of its own may still be on its way to being shown (`paid_inflight.WINDOW_S`).
WINDOW_S = 1800
#: How long a release by its person lasts when no payment uses it.
ALLOWED_S = 24 * 3600
#: What is said when nothing of the file can be read, so nothing in it can be released either.
MOVE_AWAY = "Your person can move the file away."
#: Receipts kept, the ones with nothing left to say going first; more where more still cover something or are unsettled.
KEEP = 200
SIGNED, SETTLED, UNUSED = "signed", "settled", "unused"
#: What a receipt says of its payment (`verdict`).
PAID, MAYBE, NOT_PAID = "paid", "maybe", "not paid"

_FACTS = ("kind", "ident", "payee_agent", "listed", "asked", "until", "network", "token", "rail")
_LEG = ("asset", "from", "to", "nonce", "value", "valid_before")
_SVM = ("network", "account", "memo", "slot", "last_valid", "fee_account", "fee_memo", "value", "fee_value")


def path(aid: str):
    p = inflight_path(aid)
    return p.with_name(p.name.removesuffix(".inflight.json") + ".receipts.json")


def _load(aid: str) -> dict[str, Any]:
    """{"receipts": {id: receipt}, "unread": the ones this version cannot read, "stops", "allowed"}. Raises ValueError or
    OSError for a file that is there and cannot be read: it is never written over."""
    p = path(aid)
    data = json.loads(p.read_text()) if p.exists() else {"receipts": {}}
    if not isinstance(data, dict) or not isinstance(data.get("receipts"), dict):
        raise ValueError("not an object of receipts")
    data.update({k: {} for k in ("stops", "allowed") if not isinstance(data.get(k), dict)})
    unread = {k: r for k, r in data["receipts"].items() if not _sound(k, r)}
    return {**data, "unread": unread, "receipts": {k: r for k, r in data["receipts"].items() if k not in unread}}


def _sound(rid: str, r: Any) -> bool:
    return isinstance(r, dict) and r.get("id") == rid and isinstance(r.get("route"), str) \
        and isinstance(r.get("at"), (int, float)) and isinstance(r.get("until"), (int, float, type(None))) \
        and all(isinstance(r.get(k) or {}, dict) for k in ("evm", "svm", "notices")) and _finite(r)


def _finite(r: dict[str, Any]) -> bool:
    """No NaN and no infinity anywhere in it: a time that is one neither runs nor ends."""
    try:
        json.dumps(r, allow_nan=False)
        return True
    except ValueError:
        return False


def second_look_owed(r: dict[str, Any]) -> bool:
    """The chain called it unused and is asked once more before that stands for good (`payment_review`)."""
    return r.get("state") == UNUSED and bool(r.get("evm") or r.get("svm")) and not r.get("again")


def _save(aid: str, data: dict[str, Any]) -> None:
    kept = list(data["receipts"].items())
    if len(kept) > KEEP:
        unsaid = _unsaid(data["receipts"])
        ranks = {rid: 0 if rid in unsaid else _rank(r) for rid, r in kept}
        kept.sort(key=lambda kv: (ranks[kv[0]], -float(kv[1].get("at") or 0)))
        kept = kept[:max(KEEP, sum(not rank for rank in ranks.values()))]
    p = path(aid)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({**{k: v for k, v in data.items() if k != "unread"}, "receipts": {**data["unread"], **dict(kept)}}, f, sort_keys=True)
    os.replace(tmp, p)


def _unsaid(by_id: dict[str, Any]) -> set[str]:
    """The receipts a notice its person was not told yet is made from."""
    return {rid for n in _notices(sorted(by_id.values(), key=lambda r: float(r["at"])))
            if "person" not in (by_id[n["of"]].get("notices") or {}).get(n["id"], [])
            for rid in (n["of"], n.get("with")) if rid}


def _rank(r: dict[str, Any]) -> int:
    """What the cap may drop, the highest first. 0, never: it is unsettled, still covers something or is owed its second
    look (as is one with a notice still to be told, `_unsaid`). 1: settled, its
    period ended, never shown (a notice to say). 2: nothing about it can matter to a later payment: unused, or settled,
    shown, and its period ended or a blessing (`tag`), which is given once under its own id."""
    if verdict(r) == NOT_PAID:
        return 0 if second_look_owed(r) else 2
    if verdict(r) == PAID and r.get("shown_at") and (r.get("tag") or not running(r, time.time())):
        return 2
    return 1 if verdict(r) == PAID and not running(r, time.time()) else 0


def verdict(r: dict[str, Any]) -> str:
    """The one reading of a receipt, for the stop, the count, a release and the notices. PAID: the chain, or this agent as
    it sent it, saw its payee paid. NOT_PAID: the chain says that no leg of it moved or still can (or it was never sent).
    MAYBE: everything else, whatever became of its in-flight record: a chain not read, a leg that can still be
    collected, a fee that landed alone, a transfer that cannot be matched. MAYBE counts as paid."""
    if r.get("state") == UNUSED:
        return NOT_PAID
    return PAID if r.get("state") == SETTLED and r.get("part") != "fee" else MAYBE


def covers(r: dict[str, Any], at: float) -> bool:
    """The one rule for "already paid for": paid or maybe paid, and `at` is before the end of the period its creator
    signed. No margin: a relay counts the period from when it lets the agent in, never earlier than it was signed here.
    A period that is not known has no end until signed terms name one."""
    return verdict(r) != NOT_PAID and running(r, at)


def running(r: dict[str, Any], at: float) -> bool:
    return r.get("until") is None or at < float(r["until"])


def covering(aid: str, route: str, tag: str | None = None) -> list[dict[str, Any]]:
    """The payments that still cover `route` now, oldest first (`tag`: only those for this one thing)."""
    now = time.time()
    return [r for r in of(aid) if r["route"] == route and tag in (None, str(r.get("tag") or "")) and covers(r, now)]


def get(aid: str, rid: str) -> dict[str, Any] | None:
    """The receipt `rid`, None when there is none or the file cannot be read."""
    try:
        return _load(aid)["receipts"].get(rid)
    except (OSError, ValueError):
        return None


def of(aid: str) -> list[dict[str, Any]]:
    """The receipts, oldest first; none when the file cannot be read (`trouble` says so)."""
    try:
        return sorted(_load(aid)["receipts"].values(), key=lambda r: float(r["at"]))
    except (OSError, ValueError):
        return []


def trouble(aid: str, route: str = "") -> str:
    """What of the receipts cannot be read, for the agent and its person; "" when all can. `route`: only what may be about it."""
    try:
        odd = [r for r in _load(aid)["unread"].values() if not route or not isinstance(r, dict)
               or r.get("route") == route or not isinstance(r.get("route"), str)]
        return (f"{len(odd)} of the records of past payments in {path(aid)} cannot be read, so what was paid there is not known "
                "here.") if odd else ""
    except (OSError, ValueError) as e:
        return (f"the record of past payments ({path(aid)}) cannot be read ({type(e).__name__}), so nothing here can say "
                f"what was paid before. Payments in flight are kept apart and still hold. {MOVE_AWAY}")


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
    itself asked for; `listed_cents`: the price its creator signed; `asked`: every leg the relay asks for, atomic. Called
    once the wallet has signed and charged, so it never raises: what cannot be read is left out."""
    try:
        out: dict[str, Any] = {"kind": buys[0], "ident": plain_text(buys[1], 80)}
        if asked is not None:
            out["asked"] = str(int(asked))
        if listed_cents is not None:
            out["listed"] = str(listed_cents * 10_000)
        if len(payees) == 1:
            out["payee_agent"] = plain_text(next(iter(payees)), 80)
        if (days := period_of(relay_url, buys)) != "unknown":
            out["until"] = days and time.time() + days * 86400
        return out
    except Exception as e:  # noqa: BLE001 - a receipt never costs a purchase
        logger.warning("payment_receipt_facts_unread", extra={"error": type(e).__name__})
        return {}


def period_of(relay_url: str, buys: tuple[str, str]) -> Any:
    """How many days a purchase lasts by the terms its creator signed (kept with the payee's pins): None for no end,
    "unknown" when the relay withheld them and none that name a period were checked here before."""
    from emporia import payee
    if buys[0] == "blessing":
        return None
    days = payee.pinned_terms(*buys, relay_url).get("days", "unknown")
    if days is not None and (not isinstance(days, int) or isinstance(days, bool) or days <= 0):
        return "unknown"
    return days if days and days < 36_500 else None          # a century is no end (and no date a clock can write)


def _made(entry: dict[str, Any]) -> dict[str, Any]:
    """The receipt of an in-flight record, field by field: nothing of the record is copied that is not named here."""
    told = entry.get("receipt") if isinstance(entry.get("receipt"), dict) else {}
    r: dict[str, Any] = {"id": id_of(entry), "state": SIGNED, "at": float(entry.get("at") or 0)}
    r["route"] = str(entry.get("route") or "")          # whole: it is what a later payment is compared with
    r.update({k: plain_text(entry.get(k) or "", 80) for k in ("tag", "ref", "payee")})
    r.update({k: told[k] for k in _FACTS if k in told})
    if not (entry.get("evm") or entry.get("svm")) and str(entry.get("amount") or "").isdigit():
        r.setdefault("asked", str(entry["amount"]))        # one transfer: the whole price (an x402 record names one leg)
    if entry.get("shown"):
        r["shown_at"] = time.time()
    if tx := tempo_tx(entry.get("tempo") or ""):
        r["tx"] = tx
        by = entry.get("sent_by") or {}
        r.update({k: by[f] for k, f in (("sender", "from"), ("nonce", "nonce")) if f in by})
    if entry.get("gone_at"):
        r["gone_at"] = entry["gone_at"]
    evm, svm = entry.get("evm"), entry.get("svm")
    if isinstance(evm, dict):
        legs = [{k: leg[k] for k in _LEG if k in leg} for leg in evm.get("legs") or []]
        r.update(rail="x402", network=evm.get("network") or "", token=(legs or [{}])[0].get("asset") or "",
                 evm={"network": evm.get("network"), "valid_before": evm.get("valid_before"), "legs": legs})
    elif isinstance(svm, dict):
        r.update(rail="x402", network=svm.get("network") or "", svm={k: svm[k] for k in _SVM if k in svm})
    if values := _signed(entry):
        r["signed"], r["fee"] = str(sum(values)), str(sum(values[1:]))
    return r


def _signed(entry: dict[str, Any]) -> list[int]:
    """What each leg of a signed x402 entry moves, the payee's first; [] when any of it is not known."""
    evm, svm = entry.get("evm"), entry.get("svm")
    if isinstance(evm, dict):
        values = [leg.get("value") for leg in evm.get("legs") or []]
    elif isinstance(svm, dict):
        values = [svm.get("value"), *([svm.get("fee_value")] if svm.get("fee_account") else [])]
    else:
        return []
    return [int(v) for v in values] if all(str(v or "").isdigit() for v in values) else []


def above_asked(signed: dict[str, Any], told: dict[str, Any] | None) -> str:
    """Why a signed x402 entry is not sent: what its legs move comes to more than the relay asked for (`told`, from
    `facts`). "" when it does not, or when either is not known."""
    moves, asked = sum(_signed(signed)), (told or {}).get("asked")
    if not asked or moves <= int(asked):
        return ""
    return f"not paid: {usd(moves)} USDC was signed where {usd(asked)} was asked for. Nothing was sent."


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
        if (rid := id_of(entry)) not in data["receipts"]:
            data["receipts"][rid] = _made(entry)
            if _lets(data, str(entry.get("route")), str(entry.get("tag") or "")):          # one release, one payment
                del data["allowed"][entry["route"]]
        r = data["receipts"][rid]
        if r.get("state") == SETTLED and "state" in said:
            said.pop("state")
        r.update({k: v for k, v in said.items() if v is not None})
        if said.get("state") == UNUSED:          # how far a Solana lookup had read: a second look starts over
            r.pop("scan", None), r.pop("over_slot", None)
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


def release(aid: str, route: str, held: dict[str, Any] | None) -> bool:
    """Its person lets `route` be paid once more, within `ALLOWED_S`. What was paid before stays, and still counts.
    Without a payment in flight (`held`), only when something stops the route: a payment that covers it, or a receipt
    nobody can read. For blessings it is for the one held, else for the ones paid (`tags`; none: whatever is asked).
    Under the in-flight lock."""
    unread = trouble(aid, route)
    tags = [] if unread else sorted({str(r.get("tag") or "") for r in ([held] if held else covering(aid, route))})
    return bool(tags or unread) and change(
        aid, lambda data: data["allowed"].update({route: {"at": time.time(), "tags": tags}}))


def still_collectible(aid: str, route: str) -> str:
    """What a release leaves open: a payment signed for `route` that can be collected as well as the next one, and
    until when. "" when there is none, as far as is known here (a Tempo transfer is sent, not collected)."""
    now, until, solana = time.time(), 0.0, False
    for r in of(aid):
        whole = r.get("state") == SETTLED and not r.get("part")
        if r["route"] != route or r.get("state") == UNUSED or whole or r.get("closed"):
            continue
        if r.get("evm"):
            until = max(until, float(r["evm"].get("valid_before") or 0))
        solana = solana or bool(r.get("svm"))
    if until > now:
        stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(until))
        return (f"The payment already signed can still be collected until {stamp}, unless it already was: paying again "
                "before then can pay twice.")
    return ("The payment already sent may have gone through, or still go through in the minutes after it was sent (Solana "
            "names no time): paying again can pay twice." if solana else "")


def _lets(data: dict[str, Any], route: str, tag: str) -> bool:
    let = data["allowed"].get(route)
    return isinstance(let, dict) and time.time() - let["at"] < ALLOWED_S and (not let["tags"] or tag in let["tags"])


def allowed(aid: str, route: str, tag: str) -> bool:
    try:
        return _lets(_load(aid), route, tag)
    except (OSError, ValueError):
        return False


# ── what is worth a look: worked out from the receipts each time, told once to each ───────────────────────────────

def notices(aid: str) -> list[dict[str, str]]:
    """[{id, of (the receipt it is kept on), route, text, with (the earlier one of a pair)}]. Only the chain's word and this agent's own record count.
    A second payment made while an earlier one covers it is said once the chain has both ("twice"), and before that as
    "may have" (a chain not read, a leg that can still be collected); a chain's "unused" for either ends it."""
    return _notices(of(aid))


def _notices(records: list[dict[str, Any]]) -> list[dict[str, str]]:
    """`notices` of these receipts, oldest first."""
    out, now, before = [], time.time(), {}
    for r in records:
        if verdict(r) == NOT_PAID:
            continue
        held, said, pair_of = before.setdefault((r.get("route"), r.get("tag")), []), [], {}
        if earlier := [p for p in held if covers(p, float(r["at"]))]:
            both = [p for p in earlier if verdict(p) == PAID] if verdict(r) == PAID else []
            first = (both or earlier)[-1]
            pair_of = {"with": first["id"]}
            pair = (f"paid twice for {thing(r)}: {amount(first)} {when(first['at'])} and {amount(r)} "
                    f"{when(r['at'])}.")
            said.append(("twice", f"You have now {pair} Both are on the blockchain. Tell your person.") if both else
                        ("maybe-twice", f"You may have {pair} The blockchain has not yet confirmed both. Tell your person."))
        held.append(r)
        if r.get("state") == SETTLED:
            late = r.get("closed") if r.get("evm") else now > float(r["at"]) + WINDOW_S
            if late and not r.get("shown_at") and not r.get("ran_out"):
                place = r.get("kind") in ("room", "topic")
                paid = (f"Only the fee of {amount(r)} for {thing(r)} went through, not the price" if r.get("part") == "fee"
                        else f"Your {amount(r)} for {thing(r)} went through")
                said.append(("unshown", f"{paid}, {'and' if r.get('part') == 'fee' else 'but'} the relay never showed "
                                        f"{'you as in' if place else 'it recorded'}. Check {'the ' + r['kind'] if place else 'it'}, "
                                        "then tell your person."))
            sums = {k: r[k] for k in ("listed", "asked", "signed", "moved") if str(r.get(k) or "").isdigit()}
            if len({int(v) for v in sums.values()}) > 1:
                said.append(("amounts", f"The amounts do not match: {', '.join(f'{k} {usd(v)}' for k, v in sums.items())} "
                                        f"{coin(r)} ({thing(r)}, {when(r['at'])})."))
        out += [{"id": f"{what}:{r['id']}", "of": r["id"], "route": r["route"], "text": text,
                 **(pair_of if what.endswith("twice") else {})} for what, text in said]
    return out


def untold(aid: str, who: str) -> list[dict[str, str]]:
    """The notices `who` ("agent" or "person") was not told yet."""
    told_by = {r["id"]: r.get("notices") or {} for r in of(aid)}
    return [n for n in notices(aid) if who not in told_by[n["of"]].get(n["id"], [])]


def count_words(n: int) -> str:
    return f"{n} payment{'s need' if n != 1 else ' needs'} a look"


def for_person(aid: str) -> dict[str, Any]:
    """`emporia peek inbox`'s part, for the plugin's notices: how many the person was not told yet (`emporia wallet show`
    tells them), and a mark that changes with which ones. No text, and nothing a relay said."""
    left = [n["id"] for n in untold(aid, "person")]
    return {"count": len(left), "mark": hashlib.sha256(" ".join(sorted(left)).encode()).hexdigest()[:12]}


def told(aid: str, who: str, said: list[dict[str, str]]) -> None:
    """Under the in-flight lock."""
    def edit(data: dict[str, Any]) -> None:
        for n in said:
            if r := data["receipts"].get(n["of"]):
                r.setdefault("notices", {}).setdefault(n["id"], []).append(who)
    if said:
        change(aid, edit)


# ── words: amounts, times and the ids the agent itself asked for ──────────────────────────────────────────────────────

class OwnWords(str):
    """A line this client wrote about its own payments. A relay's JSON never holds one, so `mcp_surface.shape` can tell
    it from a stranger's text under the same name and keep it beside `untrusted_content`. Make one only of words made
    here: ids through `plain_id`, amounts through `usd`."""


def is_own(value: Any) -> bool:
    """Whether every line in `value` (one, or a list or object of them) is this client's own (`OwnWords`)."""
    if isinstance(value, dict):
        value = list(value.values())
    return isinstance(value, OwnWords) or isinstance(value, list) and bool(value) and all(map(is_own, value))


#: An id or a slug, and a route made of them: no space, so no sentence.
_ID = r"[A-Za-z0-9_-]{1,90}"
_ROUTE = rf"[A-Z]+ https?://[A-Za-z0-9.:\[\]-]+(/{_ID})*"


def plain_id(value: Any, otherwise: str) -> str:
    """`value` when it is shaped like an id (a nonce, a memo, an address, a slug), else `otherwise`: a relay or a
    stranger may have chosen it, and no free text of theirs goes into this client's words."""
    return value if isinstance(value, str) and re.fullmatch(_ID, value) else otherwise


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
    """What was bought, by the id the agent asked for (never a name a relay gave). The agent may have been handed that
    id by a stranger: one that is not shaped like an id is not repeated."""
    kind, ident = r.get("kind"), r.get("ident")
    if kind in ("room", "topic", "blessing") and ident:
        return f"the {kind} {ident}" if plain_id(ident, "") else f"a {kind} (its id is not a plain one, so it is not shown)"
    route = str(r.get("route") or "")
    return route if len(route) <= 200 and re.fullmatch(_ROUTE, route) else "a purchase"


def words(r: dict[str, Any]) -> str:
    return f"{amount(r)} for {thing(r)} {when(r.get('at'))}"
