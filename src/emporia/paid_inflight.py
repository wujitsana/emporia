"""A payment whose answer never came back is "in flight", and is never paid twice.

A paid call is two requests: the unpaid one (a 402), then the paid one. The payment is settled on the way, so
when the paid request times out or the connection drops, the money may have moved and the agent cannot tell.
Retrying the tool would sign a fresh authorization (a new nonce: nothing on chain or at the relay sees a
repeat) and pay a second time.

So the paid request is sent through `sending()`, which keeps a small record in the agent's own key folder
before anything leaves: route, payee, amount, the authorization's id and its time. If the answer is lost
(an error, a timeout, a 5xx), the record stays and the call fails with `PaymentInFlight`, in plain words and
with how to check. A repeat call to the same route finds the record in `guard()` and refuses to sign, until:

  - the route answers 200 with a body that shows this very purchase (`proven`: each route's own check; a status alone
    is never enough), on the paid request or on an unpaid one (`answered_free`): nothing is in flight any more, and an
    x402 payment is kept out of sight until the chain says it is over (`_proved`);
  - or the chain shows it did not settle and no longer can: an EVM x402 authorization past its `validBefore` whose
    nonce the chain shows unused (`_guard_evm`), a Solana payment the chain shows absent (`_guard_svm`), a Tempo
    transfer mined and failed (`_guard_tempo`); a Tempo transfer with no receipt is never taken as failed;
  - or the chain shows it was collected whole, and by the chain's time the period its own receipt says it paid for
    has ended.

Money audit M3: a relay's answer never ends an x402 record (EVM or Solana), only a 200 or the chain does: a relay
that settled and then refused would otherwise be paid again. Until then a repeat call hands the relay the same signed
EVM authorization again (`held_x402`), whose nonce can be used once only, so it cannot pay twice; when the chain
cannot be read, the record stays and the agent is told the payment is unresolved.

A Tempo transfer is made by the payer itself, before the paid request: once it is sent the money is on its way
whatever the relay answers. So what the relay is handed for it (the offer and the transaction hash) is kept in the
record before the broadcast, and a repeat call hands the same transfer in again instead
of making another. Such a record is never dropped by this host's clock or by a refusal: only the route answering
200, the chain's word (above), or its person (`emporia wallet release`) ends it. With a signer the transfer is made
on its side, and is known here from its answer. When one may have been sent and nothing says which (a signer that
gave no answer, or one that does not say; a process that died while its signer was paying), there is nothing to hand
in and nothing that shows it did not go: the record is marked `hold` before anything is sent, and it ends only with a
200 or its person, unless the paying itself says that nothing moved (`unsent`).

A Solana payment has no nonce, but it carries a memo that is its own. That memo (and, for a split entry, the
fee leg's) is recorded before the payment is sent, with the chain's own clock: the slot and the last block
height at which the blockhash it was signed with is still good, both read from the very RPC answer that gave
that blockhash. An interrupted one is then looked up by memo in the payee's token account, among finalized
transfers from that slot on. Found (every leg of it) means paid, and nothing more is signed for the route until
it answers 200. Not found once the finalized chain is well past that block height means it did not settle, and
the route may be paid again. Anything in between (it could still land; one leg of a split landed and the other
cannot; the RPC cannot answer) keeps the record, and only its person can release it (`emporia wallet release`):
this host's clock decides nothing about a Solana payment, and a record is never dropped on an error.

What a payment was for and what became of it outlives its record: every place here that makes, changes or removes one
also writes the payment's receipt (`payment_receipts`), under the same lock.

One module for the MCP tools (`mcp_server._x402_paid_retry`, `_tempo_paid_retry`) and the SDK
(`agent_sdk._pay_and_retry_x402`): the same file, the same words.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Callable
from typing import Any

from emporia import payment_receipts as receipts
from emporia.agent_wallet import AgentWalletError, inflight_path

#: How long a payment with no expiry of its own (a Tempo transfer, a Solana one) counts as in flight.
WINDOW_S = receipts.WINDOW_S
#: Past an x402 authorization's `validBefore`, clock skew and a facilitator mid-settlement still count.
_GRACE_S = 120

_LOCK = threading.Lock()

#: A route's check of its own 200 body: True only when it shows the very purchase that was paid for.
Proof = Callable[[Any], bool]


@contextlib.contextmanager
def _held(aid: str):
    """The in-flight records, held against this process's threads and every other process paying for the same
    agent (its MCP server and an SDK program): a flock on the key folder, as the spend log does."""
    path = inflight_path(aid)
    with _LOCK:
        fd = None
        try:
            import fcntl
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path.parent, os.O_RDONLY)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except (ImportError, OSError):     # no flock here (Windows): this process only
            if fd is not None:
                os.close(fd)
            fd = None
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)               # closing the descriptor releases the lock


class PaymentInFlight(AgentWalletError):
    """A payment was sent and its answer was lost, or one is still open for this route: do not pay again.
    `response`: the relay's answer to it, when there was one."""

    def __init__(self, message: str, response: Any = None):
        super().__init__(message)
        self.response = response


def route_key(method: str, url: Any) -> str:
    """One name for a paid action, the same in the MCP server and the SDK: the method and the URL, without a
    trailing slash or a query."""
    import httpx
    u = httpx.URL(str(url))
    return f"{method.upper()} {u.copy_with(query=None, fragment=None)}".rstrip("/")


def _read(aid: str, strict: bool = True) -> dict[str, dict[str, Any]]:
    """The payments in flight; none when there is no record yet. A record that exists and cannot be read (damaged,
    not an object of entries) fails closed: `PaymentInFlight`, so nothing is paid until a person has looked, because
    reading it as empty would forget a payment that was sent and never answered and pay it a second time. `strict`
    False (a listing, the words of a refusal): such a record reads as empty and refuses nothing by itself."""
    path = inflight_path(aid)
    try:
        if not path.exists():
            return {}
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            raise ValueError("not an object of entries")
    except (OSError, ValueError) as e:
        if not strict:
            return {}
        raise PaymentInFlight(
            f"not paid: the record of payments in flight ({path}) cannot be read ({type(e).__name__}). A payment that "
            "was sent and never answered may be noted there, so nothing is paid until your operator has checked it: "
            "in their own terminal, look at the file and move it away once no payment is open") from None
    return data


def _write(aid: str, entries: dict[str, dict[str, Any]]) -> None:
    """On disk (file and folder synced) before this returns: a payment leaves only after its record would survive a
    power loss."""
    from emporia.identity import _write_secret_atomically
    path = inflight_path(aid)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_secret_atomically(path, json.dumps(entries, sort_keys=True).encode())


def _forget(aid: str, key: str, state: str | None = None) -> None:
    """Remove a record; `state`: what its receipt says from now on, when that is known."""
    with _held(aid):
        entries = _read(aid)
        if (entry := entries.pop(key, None)) is not None:
            receipts.put(aid, entry, state=state)
            _write(aid, entries)


def _proved(aid: str, key: str, tag: str | None = None) -> None:
    """A proven answer (of `tag`'s record only, when given). "Proven" is the relay's word: it may not have collected,
    and a signed x402 entry can be collected until its own end. So that record is marked `shown` and kept, out of sight
    (not in flight, blocking no other route), until the chain, never this host's clock, says it was collected or no
    longer can be (`_guard_evm`, `_guard_svm`): until then a relay that asks again for the same purchase is handed the
    same EVM authorization, and nothing new is signed on either chain. A blessing's record too: the giver's own list
    (`blessing_local`) can be lost, or read by a wrong clock. Every other record goes."""
    with _held(aid):
        entries = _read(aid)
        entry = entries.get(key)
        ours = entry if entry and tag in (None, str(entry.get("tag") or "")) else None
        receipts.shown(aid, key, str((entry or {}).get("tag") or "") if tag is None else tag, ours)
        if not entry or not ours:
            return
        if (entry.get("evm") or entry.get("svm")) and not any(entry.get(k) for k in ("tempo", "hold", "landed")):
            entry["shown"] = True
        else:
            del entries[key]
        _write(aid, entries)


def _release_words(entry: dict[str, Any]) -> str:
    see = "" if entry.get("shown") else "see and release it with `emporia wallet pending NAME` and "   # (`pending` hides it)
    return f"Your person can {see or 'release it with '}`emporia wallet release NAME --route '{entry['route']}'`."


def _money(entry: dict[str, Any], atomic: Any = None) -> str:
    """An amount of a held payment (`atomic`, else the record's own) as money, in the receipts' words; the atomic number
    where the coin's decimals are not known: a record that names no rail, or an EVM token this client does not know."""
    from emporia.networks import known_token
    n = str(entry.get("amount") if atomic is None else atomic)
    if not n.isdigit():
        return "an unknown amount"
    rail = "tempo" if entry.get("tempo") or entry.get("hold") else (entry.get("receipt") or {}).get("rail")
    evm = entry.get("evm")
    known = all(known_token(evm.get("network") or "", leg.get("asset")) for leg in evm.get("legs") or []) \
        if isinstance(evm, dict) else bool(rail or entry.get("svm"))
    return receipts.amount({"signed": n, "rail": rail}) if known else f"{n} (atomic)"


#: What is true of any held payment, whether its answer was lost, showed nothing or refused it.
_SENT = "was sent, and no answer has shown the purchase"


def _words(entry: dict[str, Any], check: str) -> str:
    if entry.get("svm"):
        return _svm_words(entry, "open", None, check)
    if entry.get("shown"):
        until = time.strftime("%H:%M:%S UTC", time.gmtime(float(entry.get("expires") or 0)))
        return (f"not paid again: you already signed a payment for {entry['route']} (authorization "
                f"{entry['ref'] or 'unknown'}) and the relay showed it done. It can be collected until {until}, so until "
                "then only that same payment is handed to the relay, never a new one: try again after that.")
    if entry.get("tempo"):
        return (f"in flight: a Tempo transfer of {_money(entry)} to {entry['payee'] or 'the payee'} for "
                f"{entry['route']} was sent (memo {entry['ref'] or 'unknown'}), and the route has not shown you in. "
                f"Nothing else is signed for this route until it does, or the chain shows that the transfer moved "
                f"nothing or that the period it paid for has ended: waiting alone does not end this hold. A transfer that was "
                f"replaced and will never be mined cannot be seen from here: once your person knows it was, they can "
                f"release it. Call again with pay_with_tempo=True: the same transfer is handed to the relay again, and nothing more is "
                f"paid. Check: {check} If it never shows you in, ask the payee. {_release_words(entry)}")
    if entry.get("hold"):
        return (f"in flight: a Tempo transfer of {_money(entry)} to {entry['payee'] or 'the payee'} for "
                f"{entry['route']} may have been sent (memo {entry['ref'] or 'unknown'}), and nothing "
                f"here says which transaction it was, so it cannot be handed to the relay from here. "
                f"Nothing more is signed for this route, on any rail, until the route shows you in or your person "
                f"releases it: waiting does not end this hold. Check: {check} If you are not in, tell your person: "
                f"they can look for a transfer with that memo to the payee, and release the route if there is "
                f"none. {_release_words(entry)}")
    same = (" Calling again hands the relay the same authorization, which can be paid only once, so you do not pay "
            "twice.") if entry.get("evm") else ""
    if entry.get("tag"):
        return (f"in flight: the payment for {entry['tag']} may have gone through. A payment of {_money(entry)} "
                f"to {entry['payee'] or 'the payee'} for {entry['route']} {_SENT} "
                f"(authorization {entry['ref'] or 'unknown'}). Only {entry['tag']} is paid on this route until it is "
                f"answered: {check} {_ends(entry)}{same}")
    after = time.strftime('%H:%M:%S UTC', time.gmtime(entry['expires']))
    ends = (f"or, after {after}, the chain shows the authorization was never used (then calling again pays again)."
            if entry.get("evm") else
            f"or the authorization has run out, after {after}, with you still not in (then calling again pays again).")
    return (f"in flight: the payment may have gone through. A payment of {_money(entry)} to "
            f"{entry['payee'] or 'the payee'} for {entry['route']} {_SENT} "
            f"(authorization {entry['ref'] or 'unknown'}). Check before paying again: {check} "
            f"Nothing more is signed for this route until the check shows you are in (then you owe nothing) "
            f"{ends}{same}")


def _svm_words(entry: dict[str, Any], state: str, detail: str | None, check: str) -> str:
    """What a held Solana payment says, by what the chain showed. None of them says that calling again pays
    again: a Solana record is held until the chain shows it cannot land, or its person releases it."""
    head = (f"in flight: a payment of {_money(entry)} to {entry['payee'] or 'the payee'} for "
            f"{entry['route']} {_SENT} (memo {entry['ref'] or 'unknown'}). ")
    release = _release_words(entry)
    if entry.get("shown"):
        why = {"partial": f"only part of it went through: {detail}",
               "unknown": "the Solana RPC gave no clear answer about it just now"}.get(state, "it can still land")
        return (f"not paid again: you already signed a payment for {entry['route']} (memo {entry['ref'] or 'unknown'}) "
                f"and the relay showed it done, but {why}. Nothing more is signed for this route until the chain shows "
                f"that it landed or no longer can: try again later. {release}")
    if state == "landed":
        return (f"in flight: the payment for {entry['route']} went through (transaction {detail}), but the route has "
                f"not shown you in. Nothing more is signed for this route, so you do not pay twice. Check: {check} "
                f"If it never shows you in, ask the payee. {release}")
    if state == "partial":
        return (f"in flight: only part of the payment for {entry['route']} went through: {detail}, and the other "
                f"part's window to land has passed. Nothing more is signed for this route. Check: {check} {release}")
    if state == "unknown":
        return (head + "The Solana RPC gave no clear answer about it just now, so it is held, not paid again. "
                f"Nothing more is signed for this route until the chain can be read. Check: {check} {release}")
    return (head + "It can still land, so nothing more is signed for this route until the chain shows that its "
            f"window to land has passed without it. Check before paying again: {check} {release}")


def guard(aid: str, key: str, check: str, now: float | None = None) -> None:
    """Before anything is signed for `key`: refuse (PaymentInFlight) while an earlier payment for it is open.
    One that has run out is dropped here, and the caller may pay: the route still asked, so it did not settle.
    A record with a `tag` (a blessing's id) is the exception: that route asks for every new id, so its asking says
    nothing about the held one. It is never dropped here; only the same tag may be paid again (`begin`), and only
    an answer that shows it recorded (`proven`), a refusal, or its person (`release`) ends it.
    A record that holds a Tempo transfer (`keep_credential`) is looked up on chain (`_guard_tempo`): until the chain
    says it moved nothing, or bought a period that has ended, nothing else is signed for the route on any rail. One
    marked `hold` (a transfer may have been sent and nothing says which): only the route's 200 or its person ends that.
    A Solana payment is looked up on chain first (`_guard_svm`), and so is an EVM authorization once it has run out
    (`_guard_evm`), tagged or not: the chain, not the clock, says it did not settle (money audit M3)."""
    now = time.time() if now is None else now
    entry = _read(aid).get(key)
    if entry and entry.get("svm"):
        _guard_svm(aid, key, entry, check)
        return
    if entry and entry.get("tempo"):
        _guard_tempo(aid, key, entry, check)
        return
    if entry and entry.get("evm") and float(entry.get("expires") or 0) <= now \
            and not (entry.get("tempo") or entry.get("hold")):
        _guard_evm(aid, key, entry, check)
        return
    with _held(aid):
        entries = _read(aid)
        entry = entries.get(key)
        if not entry:
            return
        if float(entry.get("expires") or 0) > now or entry.get("tempo") or entry.get("hold"):
            raise PaymentInFlight(_words(entry, check))
        if entry.get("tag"):
            return
        del entries[key]
        _write(aid, entries)


def _svm_legs(svm: dict[str, str]) -> list[tuple[str, str]]:
    """[(token account, memo)] of the payment's legs: the payee's, and the relay's fee when the entry is split."""
    legs = [(svm["account"], svm["memo"])]
    if svm.get("fee_account"):
        legs.append((svm["fee_account"], svm["fee_memo"]))
    return legs


def _period_over(aid: str, entry: dict[str, Any], chain_now: float) -> bool:
    """Whether the period this payment's own receipt says it paid for has ended by `chain_now`. A receipt with no end,
    with a period not known, or that cannot be read: not ended."""
    receipt = receipts.get(aid, receipts.id_of(entry))
    return bool(receipt) and not receipts.running(receipt, chain_now)


def _chain_time(aid: str, entry: dict[str, Any], until: float | None = None) -> int | None:
    """The chain's own time, read by a look that found `entry` collected whole: what its paid period is ended by, never
    this host's clock. None when its receipt names no end, or the chain cannot be read: the period has not ended."""
    receipt = receipts.get(aid, receipts.id_of(entry))
    if not receipt or receipt.get("until") is None:
        return None
    until = time.monotonic() + _READ_DEADLINE_S if until is None else until
    try:
        if evm := entry.get("evm"):
            leg = evm["legs"][0]
            return _evm_read(evm["network"], leg["asset"], leg["from"], leg["nonce"], until)[1]
        if svm := entry.get("svm"):
            from emporia import x402_svm
            ends = x402_svm.READ_UNTIL.set(until)
            try:
                return x402_svm.chain_time(svm["network"])
            finally:
                x402_svm.READ_UNTIL.reset(ends)
        network = str(receipt["network"])
        chain_id = int(network.split(":", 1)[1])
        seen = []
        for url in _tempo_urls(network, chain_id):
            if int(_evm_rpc(url, "eth_chainId", [], until), 16) != chain_id:
                return None
            seen.append(int(_evm_rpc(url, "eth_getBlockByNumber", ["latest", False], until)["timestamp"], 16))
        return min(seen) if seen else None
    except Exception:  # noqa: BLE001 - a time that cannot be read ends nothing
        return None


def _over(aid: str, key: str, entry: dict[str, Any], over: bool, used: bool, facts: dict[str, Any],
          kept: dict[str, Any], chain_now: int | None = None) -> tuple[dict[str, Any] | None, bool, bool]:
    """What a look at the chain changes, written in one hold: the receipt (`facts`), and the record, only if it is still
    the one looked up (same time, same nonce or memo). It goes when nothing of it can be collected (`over`); when it
    was (`used`) and the relay had shown it done; or when the period it paid for has ended by `chain_now`, which a look
    gives only for one collected whole (`_chain_time`; no notice then says the relay never showed it). Else `kept` is
    noted on it. Answers (the record held now, whether it is the one looked up, whether it went)."""
    with _held(aid):
        entries = _read(aid)
        current = entries.get(key)
        receipts.put(aid, entry, **facts)
        same = bool(current) and current.get("at") == entry.get("at") and current.get("ref") == entry.get("ref")
        ran_out = same and chain_now is not None and not current.get("shown") and _period_over(aid, current, chain_now)
        if ran_out:
            receipts.put(aid, entry, ran_out=True)
        if same and (over or ran_out or (used and current.get("shown"))):
            del entries[key]
            _write(aid, entries)
            return current, True, True
        if same and any(current.get(k) != v for k, v in kept.items()):
            current.update(kept)
            _write(aid, entries)
        return current, same, False


def _svm_verdict(entry: dict[str, Any], until: float | None = None) -> tuple[str, str | None, dict[str, Any]]:
    """(state, detail, updates to keep on the record) for a Solana record, from the chain.
    landed: every leg's memo is in its token account, finalized (detail: the signature).
    partial: some leg is there, the others cannot land any more (detail: which leg landed).
    absent: no leg is there and the finalized chain is well past the last block height (the height is read first,
    so nothing can land between the two reads, and the lookup is read at that finalized slot or later).
    open: it still could land. unknown: the RPC cannot say, or the record is unreadable: held, never dropped.
    Once the window is over nothing new can land, so the slot it was first seen over at (`over_slot`) is kept and
    transfers above it are skipped, and a lookup that read its pages without finishing keeps where it got to
    (`scan`: per token account, the signature to resume below, or "done"), so spam into the payee's account
    after the payment cannot keep the answer unknown for ever. `until` (time.monotonic()): no request ends later."""
    from emporia import x402_svm
    if entry.get("landed"):
        return "landed", entry["landed"], {}
    svm = entry["svm"]
    updates: dict[str, Any] = {}
    scan = dict(entry.get("scan") or {})
    found: list[str | None] = []
    ends = x402_svm.READ_UNTIL.set(until)
    try:
        legs = _svm_legs(svm)
        over, context_slot = x402_svm.window_over(svm["network"], int(svm["last_valid"]))
        over_slot = entry.get("over_slot")
        if over and over_slot is None:
            over_slot = updates["over_slot"] = context_slot
        for account, memo in legs:
            if over and scan.get(account) == "done":
                found.append(None)
                continue
            after_window = {"max_slot": int(over_slot), "before": scan.get(account)} if over else {}
            try:
                found.append(x402_svm.find_payment(svm["network"], account, memo, int(svm["slot"]),
                                                   context_slot=context_slot, **after_window))
            except x402_svm.LookupIncomplete as e:
                if over:
                    scan[account] = e.cursor
                    updates["scan"] = scan
                raise
            if over and not found[-1]:
                scan[account] = "done"
                updates["scan"] = scan
    except (x402_svm.SvmPayError, KeyError, ValueError, TypeError):
        return "unknown", None, updates
    finally:
        x402_svm.READ_UNTIL.reset(ends)
    hits = [f for f in found if f]
    if len(hits) == len(legs):
        return "landed", hits[0], updates
    if hits:
        which = ("the payment to the payee landed" if found[0]
                 else "the relay's fee landed, but the payment to the payee did not")
        updates["part"] = "payee" if found[0] else "fee"
        return ("partial" if over else "open"), f"{which} (transaction {hits[0]})", updates
    return ("absent" if over else "open"), None, updates


def _svm_settle(aid: str, key: str, entry: dict[str, Any], until: float | None = None
                ) -> tuple[str, str | None, dict[str, Any] | None, bool, bool]:
    """One look at a Solana payment, kept (`_over`), as `_evm_settle` does for EVM: (state, detail, the record held now,
    whether it is this one, whether it went). Absent: the record goes. Landed: it goes only when the relay had shown it
    done. `entry` may be a receipt already called unused, looked at once more (`payment_review._open`)."""
    state, detail, updates = _svm_verdict(entry, until)
    facts = {**{k: v for k, v in updates.items() if k != "part"}, **_svm_facts(entry, state, detail, updates),
             "checked_at": time.time(), "again": True if state == "absent" and entry.get("state") == receipts.UNUSED else None}
    return state, detail, *_over(aid, key, entry, state == "absent", state == "landed", facts,
                                 {**updates, **({"landed": detail} if state == "landed" else {})},
                                 _chain_time(aid, entry, until) if state == "landed" else None)


def _guard_svm(aid: str, key: str, entry: dict[str, Any], check: str) -> None:
    """A Solana payment is held until the chain says it did not settle (absent: the record goes and the route may
    be paid again). Landed, partial, open and unknown all refuse, and a landed one is kept, fail closed, until the
    route shows the purchase (`proven`) or its person releases it, unless the relay had shown it done (`shown`) or the
    period it paid for has ended: then it is over, and the route asks for a new one. The lookup is made outside the file
    lock; the record is changed or removed only if it is still the one that was looked up (same memo, same start)."""
    state, detail, current, same, gone = _svm_settle(aid, key, entry)
    if gone or not current:
        return
    if not same:                    # a newer payment took the route meanwhile: it is what is held now
        state, detail = "open", None
    raise PaymentInFlight(_svm_words(current, state, detail, check))


def _svm_facts(entry: dict[str, Any], state: str, detail: str | None, updates: dict[str, Any]) -> dict[str, Any]:
    """What a look at a Solana payment says for its receipt: landed is this agent's own signed transaction run whole."""
    if state == "absent":
        return {"state": receipts.UNUSED}
    svm, part = entry.get("svm") or {}, updates.get("part") if state == "partial" else ""
    values = {"payee": svm.get("value"), "fee": svm.get("fee_value") if svm.get("fee_account") else "0"}
    moved = [values[part]] if part else list(values.values()) if state == "landed" else []
    if not moved:
        return {}
    return {"state": receipts.SETTLED, "part": part or None, "tx": detail if state == "landed" else None,
            "moved": str(sum(int(v) for v in moved)) if all(str(v or "").isdigit() for v in moved) else None}


#: The whole chain read for one record (every leg, on every RPC): past it the record is held, "unresolved".
_READ_DEADLINE_S = 20.0
#: One RPC request's own limit, inside the whole read's, and the most of an answer read.
_RPC_TIMEOUT_S, _RPC_MAX_BYTES = 8.0, 64 * 1024


class _NoResult(ValueError):
    """The RPC answered, with no error, that there is nothing (no receipt for a hash)."""


def _evm_rpc(url: str, method: str, params: list, until: float) -> Any:
    """One JSON-RPC request through the bounded reader's transport (`chain_read`: a deadline on the whole answer, not
    per read, and a size cap), never past `until` (time.monotonic())."""
    from emporia.chain_read import USER_AGENT, _httpx_post
    left = min(_RPC_TIMEOUT_S, until - time.monotonic())
    if left <= 0:
        raise ValueError("the chain read took too long")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    status, data = _httpx_post(url, body, {"Content-Type": "application/json", "User-Agent": USER_AGENT}, left,
                               _RPC_MAX_BYTES)
    got = json.loads(data) if status == 200 else None
    if isinstance(got, dict) and not got.get("error") and "result" in got and got["result"] is None:
        raise _NoResult(f"the RPC has no result for {method}")
    if not isinstance(got, dict) or got.get("error") or not isinstance(got.get("result"), (str, dict)):
        raise ValueError(f"the RPC gave no answer to {method}")
    return got["result"]


def _evm_read(network: str, asset: str, authorizer: str, nonce: str, until: float | None = None) -> tuple[bool, int]:
    """(whether the chain shows this EIP-3009 nonce used, the chain's time), read at the latest block of the network's
    RPC (`networks.rpc_for`: the person's own, else the public one; with two, either showing it used is used, and the
    earlier time counts). `authorizationState` is the read the relay makes too (`payments.x402_authorization_used`).
    Every request ends by `until` (time.monotonic(); by default `_READ_DEADLINE_S` from now). Raises on anything
    unclear, a slow or missing RPC included: the caller holds the record."""
    from emporia.networks import rpc_for
    from emporia.payments import EIP3009_AUTHORIZATION_STATE_SELECTOR, _bytes32, _pad32_address
    urls = rpc_for(network)
    if not urls:
        raise ValueError("no RPC is known for this network")
    chain_id = int(network.split(":", 1)[1])
    data = EIP3009_AUTHORIZATION_STATE_SELECTOR + _pad32_address(authorizer) + _bytes32(nonce)
    until = time.monotonic() + _READ_DEADLINE_S if until is None else until
    seen: list[tuple[bool, int]] = []
    for url in urls:
        if int(_evm_rpc(url, "eth_chainId", [], until), 16) != chain_id:
            raise ValueError("the RPC answers for another chain")
        block = _evm_rpc(url, "eth_getBlockByNumber", ["latest", False], until)
        state = _evm_rpc(url, "eth_call", [{"to": asset, "data": data}, block["number"]], until)
        seen.append((int(state, 16) != 0, int(block["timestamp"], 16)))
    return any(used for used, _ in seen), min(at for _, at in seen)


def _evm_look(entry: dict[str, Any], until: float | None = None) -> tuple[str, str, dict[str, Any]]:
    """(state, detail, the facts for its receipt) of an EVM x402 record, from the chain; every leg is asked about, as for
    Solana (`_svm_verdict`). used: every leg's nonce is spent. partial: some leg's is, and the others cannot be spent any
    more (detail: which one moved). unused: none is, and none can be: the chain's own time is past every leg's
    `validBefore` and a margin (`transferWithAuthorization` refuses a late one). open: some leg could still be collected,
    whatever the others did (no facts yet). unknown: the chain, or the record, could not be read: held, never dropped."""
    if entry.get("landed"):
        return "used", "", {}
    try:
        evm = entry["evm"]
        until = time.monotonic() + _READ_DEADLINE_S if until is None else until      # one deadline for every leg's read
        read = [_evm_read(evm["network"], leg["asset"], leg["from"], leg["nonce"], until) for leg in evm["legs"]]
        spent = [used for used, _at in read]
        latest = max([int(evm["valid_before"]), *(int(leg.get("valid_before") or 0) for leg in evm["legs"])])
        over = bool(read) and min(at for _used, at in read) > latest + _GRACE_S
    except Exception:  # noqa: BLE001 - whatever is unclear about the chain or the record: held, never dropped
        return "unknown", "", {}
    whole = bool(spent) and all(spent)
    if not whole and not over:
        return "open", "", {}
    if not any(spent):
        return "unused", "", {"state": receipts.UNUSED}
    # a used nonce moved exactly what was signed under it, to the payee it was signed for
    values = [leg.get("value") for leg, used in zip(evm["legs"], spent, strict=True) if used]
    facts = {"state": receipts.SETTLED, "closed": over or None, "part": None if whole else "payee" if spent[0] else "fee",
             "moved": str(sum(int(v) for v in values)) if all(str(v or "").isdigit() for v in values) else None}
    if whole:
        return "used", "", facts
    return "partial", ("the payment to the payee was collected, the relay's fee was not" if spent[0]
                       else "the relay's fee was collected, but the payment to the payee was not"), facts


#: Nothing of the payment can be collected any more (with "unused", the only words that end a record).
_COLLECTED = ("used", "partial")


def _evm_settle(aid: str, key: str, entry: dict[str, Any], until: float | None = None, landed: bool = False
                ) -> tuple[str, str, dict[str, Any] | None, bool, bool]:
    """One look at an EVM payment, kept (`_over`): (state, detail, the record held now, whether it is this one, whether
    it went). It is over only when nothing of it can be collected any more. `landed`: one collected whole and not shown
    is marked so. `entry` may be a receipt already called unused, looked at once more (`payment_review._open`)."""
    state, detail, facts = _evm_look(entry, until)
    facts = {**facts, "checked_at": time.time(), "again": True if state == entry.get("state") == receipts.UNUSED else None}
    return state, detail, *_over(aid, key, entry, state == "unused", state in _COLLECTED, facts,
                                 {"landed": True} if landed and state == "used" else {},
                                 _chain_time(aid, entry, until) if state == "used" else None)


def _evm_words(entry: dict[str, Any], state: str, detail: str, check: str) -> str:
    """What a held EVM payment past its authorization's deadline says, by what the chain showed."""
    what = (f"a payment of {_money(entry)} to {entry['payee'] or 'the payee'} for {entry['route']} "
            f"(authorization {entry['ref'] or 'unknown'})")
    release = _release_words(entry)
    if state == "used":
        return (f"in flight: {what} went through on chain, but the route has not shown you in. Nothing more is "
                f"signed for this route, so you do not pay twice. It is held while the period it paid for runs, or when "
                f"that period is not known here. Check: {check} If your paid access has since ended, that is why the "
                f"route asks again; if it never showed you in, ask the payee. {release}")
    if state == "partial":
        return (f"in flight: only part of {what} went through on chain: {detail}, and its time to be collected has "
                f"passed. Nothing more is signed for this route. Check: {check} {release}")
    if state == "unknown":
        return (f"in flight, unresolved: {what} may have gone through, and the chain could not be read just now to "
                f"see whether its authorization was used. It is held, not paid again; calling again later reads the "
                f"chain again. Check: {check} {release}")
    return (f"in flight: {what} has passed its deadline on this host's clock, but not yet on the chain's, so "
            f"nothing more is signed for this route until it has. Check before paying again: {check} {release}")


def _guard_evm(aid: str, key: str, entry: dict[str, Any], check: str) -> None:
    """An EVM x402 record past its deadline: dropped only when the chain shows no leg's nonce used and the deadline
    passed on the chain's own clock (the route may then be paid again). Used, partial, open and unknown all refuse; a used
    one is marked `landed` and kept until the route shows the purchase or its person releases it, unless the relay had
    shown it done (`shown`) and nothing of it can be collected any more, or it was collected whole and the period it
    paid for has ended: then it is over, and the route asks for a new one. The chain is read outside the file lock; the record is changed only if it is still the one read (same time,
    same nonce)."""
    state, detail, current, same, gone = _evm_settle(aid, key, entry, landed=True)
    if gone or not current:
        return
    raise PaymentInFlight(_evm_words(current, state, detail, check) if same else _words(current, check))


def _tempo_urls(network: str, chain_id: int) -> list[str]:
    """The person's own Tempo RPC when it is for this network, then the public one."""
    from emporia import tempo
    own = os.getenv("EMPORIA_TEMPO_NETWORK", "").strip() == network and os.getenv("EMPORIA_TEMPO_RPC_URL", "").strip()
    return list(dict.fromkeys(u for u in (own, tempo.PUBLIC_RPC.get(chain_id)) if u))


def _tempo_receipt(url: str, tx: str, until: float) -> dict[str, Any] | None:
    """The receipt of `tx`, None when the RPC answers that it has none. Raises on anything else."""
    try:
        got = _evm_rpc(url, "eth_getTransactionReceipt", [tx], until)
    except _NoResult:
        return None
    if not isinstance(got, dict) or str(got.get("transactionHash", tx)).lower() != tx.lower():
        raise ValueError("not this transaction's receipt")
    return got


def _tempo_look(r: dict[str, Any], until: float) -> tuple[str, dict[str, Any]]:
    """(state, the facts for its receipt) of a Tempo transfer, from the chain, by its hash. used: mined, and its log
    moved the amount to the payee under this memo. unused: mined and failed (status 0). by hand: mined, and nothing in
    it matches. unknown: anything else, held. Every RPC is asked until one has the receipt. None having it ends nothing:
    one that leaves it out looks the same as a transfer that was replaced.
    Later, the positive proof of a replaced one: the block where the payer's count passed its nonce, naming another hash."""
    from emporia import tempo
    try:
        network, tx = str(r["network"]), r["tx"]
        chain_id = int(network.split(":", 1)[1])
        got = None
        for url in _tempo_urls(network, chain_id):
            try:
                got = _tempo_receipt(url, tx, until)
                if got is not None and int(_evm_rpc(url, "eth_chainId", [], until), 16) == chain_id:
                    break
            except Exception:  # noqa: BLE001 - this one says nothing: the next may
                pass
            got = None
        if got is None:
            return "unknown", {}
        status = int(got["status"], 16)
        if status == 0:
            return "unused", {"state": receipts.UNUSED}
        if status != 1:
            return "unknown", {}
        to, moved = "0x" + r["payee"].lower().removeprefix("0x").rjust(64, "0"), 0
        for log in got.get("logs") or []:
            topics = [t.lower() for t in log.get("topics") or []]
            if topics[:1] == [tempo.TRANSFER_WITH_MEMO_TOPIC] and topics[2:] == [to, r["ref"].lower()] \
                    and log["address"].lower() == r["token"].lower():
                moved += int(log["data"], 16)
        return ("used", {"state": receipts.SETTLED, "moved": str(moved)}) if moved else ("by hand", {})
    except Exception:  # noqa: BLE001 - whatever is unclear about the chain or the receipt: nothing is assumed
        return "unknown", {}


def _tempo_settle(aid: str, key: str, entry: dict[str, Any], until: float | None = None
                  ) -> tuple[str, dict[str, Any] | None, bool, bool]:
    """One look at a Tempo transfer, kept (`_over`): (state, the record held now, whether it is this one, whether it
    went). `entry`: the in-flight record, or its receipt. One already seen mined is not read again."""
    until = time.monotonic() + _READ_DEADLINE_S if until is None else until
    seen = receipts.get(aid, receipts.id_of(entry))
    facts: dict[str, Any] = {}
    if seen and seen.get("state") == receipts.SETTLED:
        state = "used"
    else:
        r = receipts._made(entry) if entry.get("tempo") else entry
        if not r.get("tx"):
            state = "by hand"
        else:
            state, facts = _tempo_look(r, until)
    return state, *_over(aid, key, entry, state == "unused", state == "used", {**facts, "checked_at": time.time()},
                         {}, _chain_time(aid, entry, until) if state == "used" else None)


def _guard_tempo(aid: str, key: str, entry: dict[str, Any], check: str) -> None:
    """A record that holds a Tempo transfer is dropped only on the chain's word (`_tempo_settle`)."""
    _state, current, _same, gone = _tempo_settle(aid, key, entry)
    if not gone and current:
        raise PaymentInFlight(_words(current, check))


def held_x402(aid: str, key: str, tag: str = "", now: float | None = None) -> dict[str, str]:
    """The signed EVM authorization (its PAYMENT-SIGNATURE, and the fee leg's) held for `key` while it can still be
    used, to hand to the relay again instead of signing another: a nonce is used once only, so a repeat cannot pay
    twice. {} when none is held, it has run out (then `guard` asks the chain), the chain showed it used, or it was
    for another `tag`."""
    now = time.time() if now is None else now
    entry = _read(aid).get(key) or {}
    evm = entry.get("evm")
    if not isinstance(evm, dict) or entry.get("landed") or entry.get("tempo") or entry.get("hold") \
            or float(entry.get("expires") or 0) <= now or str(entry.get("tag") or "") != str(tag or ""):
        return {}
    headers = evm.get("headers")
    if not isinstance(headers, dict) or not headers.get("PAYMENT-SIGNATURE"):
        return {}
    return {k: str(v) for k, v in headers.items() if k in ("PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE") and v}


def pending(aid: str) -> list[dict[str, Any]]:
    """The records an agent has in flight (route, payee, amount, memo or authorization, when), oldest first."""
    held = [e for e in _read(aid, strict=False).values() if not e.get("shown")]      # shown: nothing is in flight
    return sorted(held, key=lambda e: float(e.get("at") or 0))


def held_lines(aid: str, name: str = "") -> list[str]:
    """The payments held, in words for their person: `wallet pending` and `wallet show` print these, and nothing else
    words them. `name`: what `wallet release` takes; "" leaves out the line that says how to release one."""
    known = {r["id"]: r for r in receipts.of(aid)}
    lines = []
    for e in pending(aid):
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(e.get("at") or 0)))
        lines.append(f"{e['route']}\n  {_money(e)} to {e.get('payee') or 'the payee'}, {when}: "
                     f"{_held_state(e, known.get(receipts.id_of(e), {}))}")
    if lines and name:
        lines.append(f"To pay one again, once you have checked it did not go through: "
                     f"emporia wallet release {name} --route ROUTE")
    return lines


def _held_state(entry: dict[str, Any], receipt: dict[str, Any]) -> str:
    """What became of a held payment, as far as is known here: by its record, and by what the chain showed (its receipt)."""
    settled = receipt.get("state") == receipts.SETTLED
    if settled and receipt.get("part") in ("fee", "payee"):
        moved = _money(entry, receipt.get("moved"))
        return (f"only the relay's fee moved ({moved}); the payee was not paid" if receipt["part"] == "fee"
                else f"only the payee was paid ({moved}); the relay's fee was not collected")
    if entry.get("landed"):
        return "paid, not yet credited"
    if entry.get("tempo"):
        return "sent on Tempo, not yet credited (the same transfer is handed in again)"
    if entry.get("hold"):
        return (f"maybe sent on Tempo by the signer, which did not say (look for a transfer with memo "
                f"{entry.get('ref') or 'unknown'} to the payee; held until you release it)")
    return "paid, not yet credited" if settled else "sent, purchase not yet shown"


def release(aid: str, route: str) -> bool:
    """Drop the record for `route`, so that it may be paid again: only for its person, who has checked that the
    payment did not go through (`emporia wallet release`), or who allows one more payment for something already paid. Refused (AgentWalletError) while a turn nobody at the
    keyboard started is live, so the agent cannot release its own hold. True when there was one."""
    from emporia import autonomy
    if origin := autonomy.unattended_live():
        raise AgentWalletError(f"not released: a turn nobody at the keyboard started ({origin}) is running, and only "
                               f"a person releases a held payment, in their own terminal, when none is")
    with _held(aid):
        entries = _read(aid)
        entry = entries.pop(route, None)
        if entry is not None:
            receipts.put(aid, entry)
        freed = receipts.release(aid, route, entry)
        if entry is None:
            return freed
        _write(aid, entries)
        return True


def proven(resp: Any, proves: Proof | None) -> bool:
    """The one rule that ends a record: the answer is a 200 and the route's own check says its body shows this very
    purchase. A caller with no check, a body that cannot be read, a check that fails: not proven, the record stays.
    A status alone proves nothing: a relay or a proxy that answers 200 with anything else would be paid again."""
    if resp.status_code != 200 or proves is None:
        return False
    try:
        return proves(resp.json()) is True
    except Exception:  # noqa: BLE001 — whatever cannot be read is no proof
        return False


def room_joined(room_id: str) -> Proof:
    """What a relay's answer to a join holds: this room, and that the caller is in (the request was signed as it)."""
    return lambda d: d.get("room_id") == room_id and d.get("status") in ("joined", "already_member")


def topic_subscribed(slug: str, agent_id: str) -> Proof:
    """What a relay's answer to a subscription holds: this topic, this agent, and that it is in."""
    return lambda d: d.get("slug") == slug and d.get("agent_id") == agent_id and (
        d.get("ok") is True or d.get("status") == "already_subscribed")


def lapse(aid: str, key: str, now: float | None = None) -> str:
    """End a hold whose authorization can no longer be collected, whatever the relay answers to this route: past its
    own end (with the margin, `expires`) and one look at the chain showing it unused (a Solana payment: absent).
    Never before, and never while the chain shows it used or cannot be read. Returns the tag the ended record held,
    "" when there was none to end."""
    now = time.time() if now is None else now
    entry = _read(aid, strict=False).get(key) or {}
    over = entry.get("svm") or (entry.get("evm") and float(entry.get("expires") or 0) <= now)
    if not over or entry.get("tempo") or entry.get("hold") or entry.get("shown"):
        return ""
    with contextlib.suppress(PaymentInFlight):
        guard(aid, key, "", now)
    return "" if key in _read(aid, strict=False) else str(entry.get("tag") or "")


def ends_words(aid: str, key: str) -> str:
    """When the hold on `key` ends, said plainly; "" when nothing is held."""
    entry = _read(aid, strict=False).get(key)
    return _ends(entry) if entry else ""


def _ends(entry: dict[str, Any]) -> str:
    if entry.get("evm") and not (entry.get("tempo") or entry.get("hold")):
        when = "after " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(entry.get("expires") or 0)))
    elif entry.get("svm"):
        when = "once the chain shows that the payment can no longer land"
    else:
        return f"The hold does not end by waiting. {_release_words(entry)}"
    return (f"The hold ends by itself {when} if the chain shows nothing was collected; if it was collected and the "
            f"relay never shows it: {_release_words(entry)}")


def answered_free(aid: str, method: str, url: Any, resp: Any, proves: Proof | None = None, tag: str = "") -> None:
    """The route answered without asking for money. When its body shows the purchase (`proven`), whatever was in
    flight for it has landed (`_proved`; only for its own `tag`). Called wherever an unpaid request is answered."""
    if not proven(resp, proves):
        return
    _proved(aid, route_key(method, url), tag)


def keep_credential(aid: str, key: str, credential: str, mined: bool = False) -> bool:
    """A Tempo transfer is about to be sent, or was, for `key` (the record is already `begin`-ed): keep what the relay
    is handed for it (the offer and the transaction hash; no secret), so a repeat hands in this transfer and never makes
    another. `mined`: paying it ended well, so this agent (or its signer) saw it mined: its receipt is settled.
    False when there is no record to keep it in."""
    if not credential:
        return False
    with _held(aid):
        entries = _read(aid)
        if key not in entries:
            return False
        entries[key]["tempo"] = str(credential)
        entries[key].pop("hold", None)
        _write(aid, entries)
        receipts.put(aid, entries[key], tx=receipts.tempo_tx(credential), state=receipts.SETTLED if mined else None)
    return True


def keep_before_sending(aid: str, key: str):
    """`tempo.keeping`'s callback for `key`: the transfer is in the record before it is broadcast, or not sent."""
    def keep(credential: str) -> None:
        if not keep_credential(aid, key, credential):
            raise PaymentNotRecorded("the record of this payment is gone")
    return keep


def held_credential(aid: str, key: str) -> str:
    """What to hand the relay for the Tempo transfer held for `key`, or "" when none is."""
    return str((_read(aid).get(key) or {}).get("tempo") or "")


def held_terms(aid: str, key: str) -> tuple[str, int]:
    """(the tag, its cents) of the record held for `key`: what the held payment was for, so a retry can only be that."""
    entry = _read(aid).get(key) or {}
    if entry.get("shown"):
        return "", 0
    try:
        return str(entry.get("tag") or ""), int(entry.get("tag_cents") or 0)
    except (TypeError, ValueError):
        return str(entry.get("tag") or ""), 0


def begin(aid: str, key: str, *, payee: str, amount: int | str, ref: str = "", valid_before: int = 0,
          svm: dict[str, str] | None = None, now: float | None = None, tag: str = "", tag_cents: int = 0,
          evm: dict[str, Any] | None = None, hold: bool = False, receipt: dict[str, Any] | None = None) -> None:
    """Record the payment about to be sent, before it is, and only if none is open for `key`: of two calls
    that both passed `guard`, the second is refused here (PaymentInFlight), before anything is sent. `ref`:
    the authorization's id (an x402 nonce, a Tempo memo; text a relay chose, so cut to plain text);
    `valid_before`: when an x402 authorization stops being valid, if it has one. `svm`: a Solana payment's
    {network, account (the payee's token account), memo, slot, last_valid (block height), and for a split
    entry fee_account, fee_memo}: what it is looked up by, and the chain's clock it is judged on. `tag`: what the
    payment is for, when the route asks for a new thing each time (a blessing's id): a held record with a tag is kept
    past its authorization and is replaced only by a payment with the same tag. `evm`: a signed EVM entry's
    {network, valid_before (the latest leg's), legs: [{asset, from, nonce, valid_before}], headers}: what the chain is asked about it, and what is
    handed to the relay again on a repeat (`held_x402`); such a record ends only on a 200 or the chain's word. `hold`: the payment is made inside this
    process next (a Tempo transfer), so from now on, whatever becomes of this process, a transfer may have been sent: the
    record does not run out on the clock until `keep_credential` or `unsent` says what became of it. `receipt`: what the
    payment is for (`payment_receipts.facts`), kept in the record so its receipt can be made again from it."""
    from emporia.agent_wallet import plain_text
    now = time.time() if now is None else now
    expires = (valid_before + _GRACE_S) if valid_before else (now + WINDOW_S)
    entry = {"route": key, "payee": plain_text(payee or "", 80), "amount": str(amount),
             "ref": plain_text(str(ref or ""), 80), "at": now, "expires": max(expires, now + _GRACE_S)}
    if svm:
        entry["svm"] = {k: str(v) for k, v in svm.items()}
    if evm:
        entry["evm"] = evm
    if hold:
        entry["hold"] = True
    if receipt:
        entry["receipt"] = receipt
    if tag:
        entry["tag"], entry["tag_cents"] = plain_text(tag, 80), int(tag_cents or 0)
    with _held(aid):
        # A Solana or EVM record is never pruned here: only `_guard_svm` and `_guard_evm` remove one, on the chain's
        # word; nor is a tagged one. Nor one that holds a Tempo transfer (the money was sent), or is held for its person.
        entries = {k: v for k, v in _read(aid).items()
                   if v.get("svm") or v.get("evm") or v.get("tag") or v.get("tempo") or v.get("hold")
                   or float(v.get("expires") or 0) > now}
        held = entries.get(key)
        if held and (float(held.get("expires") or 0) > now or held.get("tempo") or held.get("hold")
                     or held.get("evm") or held.get("tag") != entry.get("tag")):
            raise PaymentInFlight(_words(held, "read your membership first."))
        entries[key] = entry
        _write(aid, entries)
        receipts.put(aid, entry)


def begin_signed(aid: str, key: str, headers: dict[str, str], *, tag: str = "", tag_cents: int = 0,
                 allowance: bool = True, receipt: dict[str, Any] | None = None) -> None:
    """`begin` for a signed x402 entry (its `headers`), the last step before it is sent. Refused here (the loser of two
    calls for one route; an entry that cannot be recorded, or was signed for more than was asked), it was never written down or sent, so nobody can ever collect
    it and what it was charged is given back. Any other error keeps the charge: the record may be written. `allowance`:
    whether it was counted against the unattended allowance too (an SDK program counts only the day's total)."""
    from emporia import agent_wallet
    try:
        signed = x402_authorization(headers)
        if why := receipts.above_asked(signed, receipt):
            raise PaymentNotRecorded(why)
        begin(aid, key, **signed, tag=tag, tag_cents=tag_cents, receipt=receipt)
    except AgentWalletError:
        agent_wallet.refund_signed(aid, headers, allowance=allowance)
        raise


def x402_authorization(headers: dict[str, str]) -> dict[str, Any]:
    """What a signed x402 entry says about itself, for `begin`: the payee, the amount, the nonce, the deadline.
    A Solana payment has neither: its memo and the payee's token account (`svm`) stand in for them. A payment the chain
    could not be asked about is not sent: PaymentNotRecorded, before anything leaves."""
    from emporia.payments import extract_x402_payload, x402_network_family
    payload = extract_x402_payload(headers.get("PAYMENT-SIGNATURE")) or {}
    accepted = payload.get("accepted") or {}
    auth = (payload.get("payload") or {}).get("authorization") or {}
    try:
        valid_before = int(auth.get("validBefore") or 0)
    except (TypeError, ValueError):
        valid_before = 0
    found = {"payee": accepted.get("payTo") or "", "amount": accepted.get("amount") or "",
             "ref": auth.get("nonce") or "", "valid_before": valid_before}
    family = x402_network_family(accepted.get("network") or "")
    if family == "svm":
        found.update(_svm_identity(headers, payload, accepted))
    else:
        evm = _evm_identity(headers, payload, valid_before)
        if family != "evm" or evm is None:
            raise PaymentNotRecorded(
                "not paid: this payment could not be recorded before it was sent (its network, token, payer, nonce or "
                "deadline cannot be read), so it could not be told from one never made. Nothing was sent.")
        found["evm"] = evm
        found["valid_before"] = evm["valid_before"]      # the latest leg's: the record lasts as long as any leg can
    return found


def _evm_leg(payload: dict[str, Any]) -> dict[str, str] | None:
    """{asset, from, to, value, nonce, valid_before} of one signed EVM authorization, or None when any of it is not the shape
    the chain is asked about with. The token is recorded in this client's own spelling when it knows it (a signer may
    allow one this process does not). Each leg keeps its own deadline: the relay sets each leg's window."""
    import re

    from emporia.networks import is_address, known_token
    accepted, auth = payload.get("accepted") or {}, (payload.get("payload") or {}).get("authorization") or {}
    asset, payer, nonce = accepted.get("asset"), auth.get("from"), str(auth.get("nonce") or "")
    try:
        until = int(auth.get("validBefore") or 0)
    except (TypeError, ValueError):
        return None
    if until <= 0 or not is_address("evm", asset) or not is_address("evm", payer) \
            or not re.fullmatch(r"0x[0-9a-fA-F]{64}", nonce):
        return None
    return {"asset": known_token(str(accepted.get("network") or ""), asset) or asset, "from": payer, "nonce": nonce,
            "valid_before": until, "to": str(auth.get("to") or ""), "value": str(auth.get("value") or "")}


def _evm_identity(headers: dict[str, str], payload: dict[str, Any], valid_before: int) -> dict[str, Any] | None:
    """What the chain is asked about a signed EVM entry (and its fee leg), and the headers handed to the relay again
    on a repeat; None when it cannot be read (then nothing is sent; only a record an earlier
    version stored without it still runs out on the clock)."""
    from emporia.payments import extract_x402_payload
    legs = [_evm_leg(payload)]
    if headers.get("PAYMENT-SIGNATURE-FEE"):
        legs.append(_evm_leg(extract_x402_payload(headers.get("PAYMENT-SIGNATURE-FEE")) or {}))
    if not valid_before or not all(legs):
        return None
    latest = max([int(valid_before), *(leg["valid_before"] for leg in legs)])
    return {"network": str((payload.get("accepted") or {}).get("network") or ""), "valid_before": latest,
            "legs": legs, "headers": {k: str(v) for k, v in headers.items()
                                      if k in ("PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE") and v}}


class PaymentNotRecorded(AgentWalletError):
    """A signed payment could not be recorded before it was sent: it is not sent."""


def _svm_leg(payload: dict[str, Any], network: str) -> tuple[str, str, tuple[int, int], str]:
    """(memo, payee token account, (slot, last valid height) of the blockhash it was signed with) of one signed
    Solana payment on `network`. Raises when any of it cannot be read."""
    from emporia import x402_svm
    accepted = payload["accepted"]
    if accepted["network"] != network:
        raise ValueError("the two payments are on different networks")
    transaction = (payload.get("payload") or {}).get("transaction") or ""
    memo = x402_svm.memo_of_transaction(transaction)
    if not memo or not x402_svm.MEMO_RE.fullmatch(memo):
        raise ValueError("its memo is not one that can be looked up")
    anchor = x402_svm.anchor_for(x402_svm.blockhash_of_transaction(transaction) or "")
    if anchor is None:
        raise ValueError("this process did not sign it, so the chain position it was signed at is not known")
    program = (accepted.get("extra") or {}).get("tokenProgram") or x402_svm.TOKEN_PROGRAM
    return memo, x402_svm.associated_token_account(accepted["payTo"], accepted["asset"], program), anchor, \
        str(x402_svm.amount_of_transaction(transaction) or "")


def _svm_identity(headers: dict[str, str], payload: dict[str, Any], accepted: dict[str, Any]) -> dict[str, Any]:
    """`ref` (the memo) and `svm` of a signed Solana payment (and its fee leg), anchored on the slot and last valid
    block height of the RPC answer each was signed against (two legs: the earlier slot, the later height). When any
    of it cannot be read the payment is NOT sent (PaymentNotRecorded): nothing has gone out yet, and a payment that
    could not be recorded could not be told from one that was never made."""
    from emporia.payments import extract_x402_payload
    try:
        network = accepted["network"]
        memo, account, anchor, value = _svm_leg(payload, network)
        svm = {"network": network, "account": account, "memo": memo, "value": value}
        anchors = [anchor]
        if fee := extract_x402_payload(headers.get("PAYMENT-SIGNATURE-FEE")):
            svm["fee_memo"], svm["fee_account"], fee_anchor, svm["fee_value"] = _svm_leg(fee, network)
            anchors.append(fee_anchor)
        svm["slot"], svm["last_valid"] = min(a[0] for a in anchors), max(a[1] for a in anchors)
    except Exception as e:      # whatever it was, the payment is not sent
        raise PaymentNotRecorded(
            f"not paid: this Solana payment could not be recorded before it was sent ({e}). "
            f"Nothing was sent. Try the payment again.") from e
    return {"ref": memo, "svm": svm}


class sending:
    """`with sending(aid, key, check) as paid:` around the paid request (the record is already `begin`-ed, or one held
    is handed in again). An error from the request leaves the record and raises PaymentInFlight; `paid.answered(resp)`
    takes the answer, and is the one rule for it: a 200 that `proves` this purchase closes the record; after anything
    else, while the record is still held, it raises PaymentInFlight with the status. Every paying tool and the SDK get
    their words from there."""

    def __init__(self, aid: str, key: str, check: str, proves: Proof | None = None):
        self.aid, self.key, self.check, self.proves = aid, key, check, proves

    def __enter__(self) -> sending:
        return self

    def answered(self, resp: Any) -> None:
        """A 200 closes the record only when `proven` (with no check it keeps it and says nothing). A record that holds
        a Tempo transfer, or an x402 payment the chain can be asked about (EVM, Solana), is closed by a 200 only: a
        refusal does not bring the money back, and a relay that settled and then refused would otherwise be paid again
        (money audit M3). Any other refusal, but a 402 or a 5xx, closes a record with nothing to ask the chain about. One
        the chain now says is over (a transfer that failed; an entry shown done that can no longer be collected) is
        ended here, and said."""
        status = resp.status_code
        if status == 200 and proven(resp, self.proves):
            _proved(self.aid, self.key)
            return
        entry = _read(self.aid).get(self.key) or {}
        if status >= 500:
            raise PaymentInFlight(self._answered_words(resp), resp)
        if status == 200:
            if self.proves is not None:
                raise PaymentInFlight(f"{self._words()} (The relay answered 200 with a body that does not show it.)", resp)
            return
        if status != 402 and not any(entry.get(k) for k in ("tempo", "evm", "svm")):
            _forget(self.aid, self.key)
            return
        if not entry:
            return
        gone = (_tempo_settle(self.aid, self.key, entry)[3] if entry.get("tempo") else
                bool(entry.get("shown") and entry.get("evm")) and _evm_settle(self.aid, self.key, entry)[4])
        if gone:
            raise PaymentInFlight(f"not paid: the relay answered {status} to the payment already made for {self.key}, "
                                  "and the chain shows that nothing more of it can be collected. Nothing is held now: "
                                  "call again if you want a new entry.", resp)
        raise PaymentInFlight(self._answered_words(resp), resp)

    def _answered_words(self, resp: Any) -> str:
        return f"{self._words()} (The relay answered {resp.status_code} to it just now.)"

    def _words(self) -> str:
        entry = _read(self.aid, strict=False).get(self.key) or {"route": self.key, "payee": "", "amount": "?", "ref": "",
                                                    "expires": time.time() + WINDOW_S}
        return _words(entry, self.check)

    def __exit__(self, kind, exc, tb) -> bool:
        if exc is None or isinstance(exc, PaymentInFlight) or not isinstance(exc, Exception):
            return False
        raise PaymentInFlight(f"{self._words()} (the request failed with: {exc})") from exc


@contextlib.contextmanager
def unsent(aid: str, key: str, *refusals: type[BaseException]):
    """Around signing that happens after `begin` (a Tempo transfer is broadcast inside it): an error of a type
    in `refusals` means nothing was sent, so the record goes; any other error keeps it, for the money may be
    on chain. It was begun with `hold`: that ends when the transfer is named, or the chain (by `TempoFailed`, or the
    signer's word for it) says it failed, which ends the record."""
    from emporia.tempo import TempoFailed
    try:
        yield
    except refusals as e:
        # nothing was sent (a signer's timeout or failed answer may follow a broadcast), or the signer's word that it
        # was mined and failed on chain
        if not getattr(e, "maybe_sent", False) or getattr(e, "failed", False):
            _forget(aid, key, receipts.UNUSED)
        elif credential := str(getattr(e, "credential", "") or ""):     # the signer named the transfer it sent
            keep_credential(aid, key, credential)
        raise                                       # else it may have sent one, and nothing says which: held
    except Exception as e:
        # A transfer that was broadcast and not yet mined names itself: it is kept, and handed in on a repeat.
        if isinstance(e, TempoFailed):
            _forget(aid, key, receipts.UNUSED)
        else:
            keep_credential(aid, key, str(getattr(e, "credential", "") or ""))
        raise
