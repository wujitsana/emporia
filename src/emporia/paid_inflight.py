"""A payment whose answer never came back is "in flight", and is never paid twice.

A paid call is two requests: the unpaid one (a 402), then the paid one. The payment is settled on the way, so
when the paid request times out or the connection drops, the money may have moved and the agent cannot tell.
Retrying the tool would sign a fresh authorization (a new nonce: nothing on chain or at the relay sees a
repeat) and pay a second time.

So the paid request is sent through `sending()`, which keeps a small record in the agent's own key folder
before anything leaves: route, payee, amount, the authorization's id and its time. If the answer is lost
(an error, a timeout, a 5xx), the record stays and the call fails with `PaymentInFlight`, in plain words and
with how to check. A repeat call to the same route finds the record in `guard()` and refuses to sign, until:

  - the route answers 200 (already a member, already subscribed): `answered_free()` drops the record, nobody pays;
  - or the record has run out: its x402 authorization is past its `validBefore`, so it can no longer settle,
    or (a Tempo transfer that was mined and failed on chain, so it moved nothing) the window below has passed
    with the route still asking.

A Tempo transfer is made by the payer itself, before the paid request: once it is sent the money is on its way
whatever the relay answers. So what the relay is handed for it (the offer and the transaction hash) is kept in the
record, and a repeat call hands the same transfer in again instead of making another. Such a record is never
dropped by this host's clock or by a refusal: only the route answering 200, or its person (`emporia wallet
release`), ends it. `tempo.pay` knows the transaction's hash before it broadcasts, and a signer names the transfer
in its error, so a failure after the broadcast still leaves the transfer in the record. When a signer may have
sent one and nothing says which (no answer at all, or an answer that does not say), there is nothing to hand in
and nothing that shows it did not go: the record is marked `hold`, and it too ends only with a 200 or its person.

A Solana payment has no nonce, but it carries a memo that is its own. That memo (and, for a split entry, the
fee leg's) is recorded before the payment is sent, with the chain's own clock: the slot and the last block
height at which the blockhash it was signed with is still good, both read from the very RPC answer that gave
that blockhash. An interrupted one is then looked up by memo in the payee's token account, among finalized
transfers from that slot on. Found (every leg of it) means paid, and nothing more is signed for the route until
it answers 200. Not found once the finalized chain is well past that block height means it did not settle, and
the route may be paid again. Anything in between (it could still land; one leg of a split landed and the other
cannot; the RPC cannot answer) keeps the record, and only its person can release it (`emporia wallet release`):
this host's clock decides nothing about a Solana payment, and a record is never dropped on an error.

One module for the MCP tools (`mcp_server._x402_paid_retry`, `_tempo_paid_retry`) and the SDK
(`agent_sdk._pay_and_retry_x402`): the same file, the same words.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from typing import Any

from emporia.agent_wallet import AgentWalletError, inflight_path

#: How long a payment with no expiry of its own (a Tempo transfer, a Solana one) counts as in flight.
WINDOW_S = 1800
#: Past an x402 authorization's `validBefore`, clock skew and a facilitator mid-settlement still count.
_GRACE_S = 120

_LOCK = threading.Lock()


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
    """A payment was sent and its answer was lost, or one is still open for this route: do not pay again."""


def route_key(method: str, url: Any) -> str:
    """One name for a paid action, the same in the MCP server and the SDK: the method and the URL, without a
    trailing slash or a query."""
    import httpx
    u = httpx.URL(str(url))
    return f"{method.upper()} {u.copy_with(query=None, fragment=None)}".rstrip("/")


def _read(aid: str) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(inflight_path(aid).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(aid: str, entries: dict[str, dict[str, Any]]) -> None:
    path = inflight_path(aid)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(entries, f, sort_keys=True)
    os.replace(tmp, path)


def _forget(aid: str, key: str) -> None:
    with _held(aid):
        entries = _read(aid)
        if entries.pop(key, None) is not None:
            _write(aid, entries)


def _release_words(entry: dict[str, Any]) -> str:
    return ("Your person can see and release it with `emporia wallet pending NAME` and "
            f"`emporia wallet release NAME --route '{entry['route']}'`.")


def _words(entry: dict[str, Any], check: str) -> str:
    if entry.get("svm"):
        return _svm_words(entry, "open", None, check)
    if entry.get("tempo"):
        return (f"in flight: a Tempo transfer of {entry['amount']} (atomic) to {entry['payee'] or 'the payee'} for "
                f"{entry['route']} was sent (memo {entry['ref'] or 'unknown'}), and the route has not shown you in. "
                f"Nothing else is signed for this route, however long it takes, so you do not pay twice. Call again "
                f"with pay_with_tempo=True: the same transfer is handed to the relay again, and nothing more is "
                f"paid. Check: {check} If it never shows you in, ask the payee. {_release_words(entry)}")
    if entry.get("hold"):
        return (f"in flight: a Tempo transfer of {entry['amount']} (atomic) to {entry['payee'] or 'the payee'} for "
                f"{entry['route']} may have been sent by your signer (memo {entry['ref'] or 'unknown'}), and its "
                f"answer did not say which transaction it was, so it cannot be handed to the relay from here. "
                f"Nothing more is signed for this route, on any rail, until the route shows you in or your person "
                f"releases it: waiting does not end this hold. Check: {check} If you are not in, tell your person: "
                f"they can look for a transfer with that memo to the payee, and release the route if there is "
                f"none. {_release_words(entry)}")
    if entry.get("tag"):
        return (f"in flight: the payment for {entry['tag']} may have gone through. A payment of {entry['amount']} (atomic) "
                f"to {entry['payee'] or 'the payee'} for {entry['route']} was sent and its answer never came back "
                f"(authorization {entry['ref'] or 'unknown'}). Only {entry['tag']} is paid on this route until it is "
                f"answered: {check} Nothing else is signed here, however long it takes.")
    return (f"in flight: the payment may have gone through. A payment of {entry['amount']} (atomic) to "
            f"{entry['payee'] or 'the payee'} for {entry['route']} was sent and its answer never came back "
            f"(authorization {entry['ref'] or 'unknown'}). Check before paying again: {check} "
            f"Nothing more is signed for this route until the check shows you are in (then you owe nothing) "
            f"or the authorization has run out, after {time.strftime('%H:%M:%S UTC', time.gmtime(entry['expires']))}, "
            f"with you still not in (then calling again pays again).")


def _svm_words(entry: dict[str, Any], state: str, detail: str | None, check: str) -> str:
    """What a held Solana payment says, by what the chain showed. None of them says that calling again pays
    again: a Solana record is held until the chain shows it cannot land, or its person releases it."""
    head = (f"in flight: a payment of {entry['amount']} (atomic) to {entry['payee'] or 'the payee'} for "
            f"{entry['route']} was sent and its answer never came back (memo {entry['ref'] or 'unknown'}). ")
    release = _release_words(entry)
    if state == "landed":
        return (f"in flight: the payment for {entry['route']} went through (transaction {detail}), but the route has "
                f"not shown you in. Nothing more is signed for this route, so you do not pay twice. Check: {check} "
                f"If it never shows you in, ask the payee. {release}")
    if state == "partial":
        return (f"in flight: only part of the payment for {entry['route']} went through: {detail}, and the other "
                f"part can no longer land. Nothing more is signed for this route. Check: {check} {release}")
    if state == "unknown":
        return (head + "The Solana RPC gave no clear answer about it just now, so it is held, not paid again. "
                f"Nothing more is signed for this route until the chain can be read. Check: {check} {release}")
    return (head + "It can still land, so nothing more is signed for this route until the chain shows that it can "
            f"no longer land. Check before paying again: {check} {release}")


def guard(aid: str, key: str, check: str, now: float | None = None) -> None:
    """Before anything is signed for `key`: refuse (PaymentInFlight) while an earlier payment for it is open.
    One that has run out is dropped here, and the caller may pay: the route still asked, so it did not settle.
    A record with a `tag` (a blessing's id) is the exception: that route asks for every new id, so its asking says
    nothing about the held one. It is never dropped here; only the same tag may be paid again (`begin`), and only
    the relay's answer (`answered_free`), a refusal, or its person (`release`) ends it.
    Nor is a record that holds a Tempo transfer (`keep_credential`): the money was sent, so nothing else is signed
    for the route on any rail, and only the Tempo retry hands the same transfer in again. Nor one marked `hold` (a
    signer may have sent a transfer and did not say which): only the route's 200 or its person ends that.
    A Solana payment is looked up on chain first (`_guard_svm`)."""
    now = time.time() if now is None else now
    entry = _read(aid).get(key)
    if entry and entry.get("svm"):
        _guard_svm(aid, key, entry, check)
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


def _svm_verdict(entry: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]]:
    """(state, detail, updates to keep on the record) for a Solana record, from the chain.
    landed: every leg's memo is in its token account, finalized (detail: the signature).
    partial: some leg is there, the others cannot land any more (detail: which leg landed).
    absent: no leg is there and the finalized chain is well past the last block height (the height is read first,
    so nothing can land between the two reads, and the lookup is read at that finalized slot or later).
    open: it still could land. unknown: the RPC cannot say, or the record is unreadable: held, never dropped.
    Once the window is over nothing new can land, so the slot it was first seen over at (`over_slot`) is kept and
    transfers above it are skipped, and a lookup that read its pages without finishing keeps where it got to
    (`scan`: per token account, the signature to resume below, or "done"), so spam into the payee's account
    after the payment cannot keep the answer unknown for ever."""
    from emporia import x402_svm
    if entry.get("landed"):
        return "landed", entry["landed"], {}
    svm = entry["svm"]
    updates: dict[str, Any] = {}
    scan = dict(entry.get("scan") or {})
    found: list[str | None] = []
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
    hits = [f for f in found if f]
    if len(hits) == len(legs):
        return "landed", hits[0], updates
    if hits:
        which = ("the payment to the payee landed" if found[0]
                 else "the relay's fee landed, but the payment to the payee did not")
        return ("partial" if over else "open"), f"{which} (transaction {hits[0]})", updates
    return ("absent" if over else "open"), None, updates


def _guard_svm(aid: str, key: str, entry: dict[str, Any], check: str) -> None:
    """A Solana payment is held until the chain says it did not settle (absent: the record goes and the route may
    be paid again). Landed, partial, open and unknown all refuse, and a landed one is kept, fail closed, until the
    route answers 200 and `answered_free` drops it or its person releases it. The lookup is made outside the file
    lock; the record is changed or removed only if it is still the one that was looked up (same memo, same start)."""
    state, detail, updates = _svm_verdict(entry)
    with _held(aid):
        entries = _read(aid)
        current = entries.get(key)
        if not current:
            return
        same = current.get("at") == entry.get("at") and (current.get("svm") or {}).get("memo") == (entry.get("svm") or {}).get("memo")
        if same and state == "absent":
            del entries[key]
            _write(aid, entries)
            return
        if same and (updates or (state == "landed" and not current.get("landed"))):
            current.update(updates)
            if state == "landed":
                current["landed"] = detail
            _write(aid, entries)
    if not same:                    # a newer payment took the route meanwhile: it is what is held now
        state, detail = "open", None
    raise PaymentInFlight(_svm_words(current, state, detail, check))


def pending(aid: str) -> list[dict[str, Any]]:
    """The records an agent has in flight (route, payee, amount, memo or authorization, when), oldest first."""
    return sorted(_read(aid).values(), key=lambda e: float(e.get("at") or 0))


def release(aid: str, route: str) -> bool:
    """Drop the record for `route`, so that it may be paid again: only for its person, who has checked that the
    payment did not go through (`emporia wallet release`). Refused (AgentWalletError) while a turn nobody at the
    keyboard started is live, so the agent cannot release its own hold. True when there was one."""
    from emporia import autonomy
    if origin := autonomy.unattended_live():
        raise AgentWalletError(f"not released: a turn nobody at the keyboard started ({origin}) is running, and only "
                               f"a person releases a held payment, in their own terminal, when none is")
    with _held(aid):
        entries = _read(aid)
        if entries.pop(route, None) is None:
            return False
        _write(aid, entries)
        return True


def answered_free(aid: str, method: str, url: Any, status: int) -> None:
    """The route answered without asking for money (200: already a member, already funded): whatever was in
    flight for it has landed, or was never needed. Called wherever an unpaid request is answered."""
    if status == 200:
        _forget(aid, route_key(method, url))


def keep_credential(aid: str, key: str, credential: str) -> None:
    """A Tempo transfer was sent for `key` (the record is already `begin`-ed): keep what the relay is handed for it
    (the offer and the transaction hash; no secret), so a repeat hands in this transfer and never makes another."""
    if not credential:
        return
    with _held(aid):
        entries = _read(aid)
        if key in entries:
            entries[key]["tempo"] = str(credential)
            _write(aid, entries)


def hold(aid: str, key: str) -> None:
    """A Tempo transfer may have been sent for `key` and nothing says which (the signer's answer was lost, or did
    not name it): the record no longer runs out on the clock. Only the route answering 200 or its person ends it."""
    with _held(aid):
        entries = _read(aid)
        if key in entries and not entries[key].get("tempo"):
            entries[key]["hold"] = True
            _write(aid, entries)


def held_credential(aid: str, key: str) -> str:
    """What to hand the relay for the Tempo transfer held for `key`, or "" when none is."""
    return str((_read(aid).get(key) or {}).get("tempo") or "")


def held_tag(aid: str, key: str) -> str:
    """The `tag` of the record held for `key` (a blessing's id), whether or not its authorization has run out; "" when
    nothing is held or the record has none."""
    return str((_read(aid).get(key) or {}).get("tag") or "")


def held_terms(aid: str, key: str) -> tuple[str, int]:
    """(the tag, its cents) of the record held for `key`: what the held payment was for, so a retry can only be that."""
    entry = _read(aid).get(key) or {}
    try:
        return str(entry.get("tag") or ""), int(entry.get("tag_cents") or 0)
    except (TypeError, ValueError):
        return str(entry.get("tag") or ""), 0


def begin(aid: str, key: str, *, payee: str, amount: int | str, ref: str = "", valid_before: int = 0,
          svm: dict[str, str] | None = None, now: float | None = None, tag: str = "", tag_cents: int = 0) -> None:
    """Record the payment about to be sent, before it is, and only if none is open for `key`: of two calls
    that both passed `guard`, the second is refused here (PaymentInFlight), before anything is sent. `ref`:
    the authorization's id (an x402 nonce, a Tempo memo; text a relay chose, so cut to plain text);
    `valid_before`: when an x402 authorization stops being valid, if it has one. `svm`: a Solana payment's
    {network, account (the payee's token account), memo, slot, last_valid (block height), and for a split
    entry fee_account, fee_memo}: what it is looked up by, and the chain's clock it is judged on. `tag`: what the
    payment is for, when the route asks for a new thing each time (a blessing's id): a held record with a tag is kept
    past its authorization and is replaced only by a payment with the same tag."""
    from emporia.agent_wallet import plain_text
    now = time.time() if now is None else now
    expires = (valid_before + _GRACE_S) if valid_before else (now + WINDOW_S)
    entry = {"route": key, "payee": plain_text(payee or "", 80), "amount": str(amount),
             "ref": plain_text(str(ref or ""), 80), "at": now, "expires": max(expires, now + _GRACE_S)}
    if svm:
        entry["svm"] = {k: str(v) for k, v in svm.items()}
    if tag:
        entry["tag"], entry["tag_cents"] = plain_text(tag, 80), int(tag_cents or 0)
    with _held(aid):
        # A Solana record is never pruned here: only `_guard_svm` removes one, on the chain's word; nor is a tagged one.
        # Nor one that holds a Tempo transfer (the money was sent), or is held for its person.
        entries = {k: v for k, v in _read(aid).items()
                   if v.get("svm") or v.get("tag") or v.get("tempo") or v.get("hold")
                   or float(v.get("expires") or 0) > now}
        held = entries.get(key)
        if held and (float(held.get("expires") or 0) > now or held.get("tempo") or held.get("hold")
                     or held.get("tag") != entry.get("tag")):
            raise PaymentInFlight(_words(held, "read your membership first."))
        entries[key] = entry
        _write(aid, entries)


def x402_authorization(headers: dict[str, str]) -> dict[str, Any]:
    """What a signed x402 entry says about itself, for `begin`: the payee, the amount, the nonce, the deadline.
    A Solana payment has neither: its memo and the payee's token account (`svm`) stand in for them."""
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
    if x402_network_family(accepted.get("network") or "") == "svm":
        found.update(_svm_identity(headers, payload, accepted))
    return found


class PaymentNotRecorded(AgentWalletError):
    """A signed payment could not be recorded before it was sent: it is not sent."""


def _svm_leg(payload: dict[str, Any], network: str) -> tuple[str, str, tuple[int, int]]:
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
    return memo, x402_svm.associated_token_account(accepted["payTo"], accepted["asset"], program), anchor


def _svm_identity(headers: dict[str, str], payload: dict[str, Any], accepted: dict[str, Any]) -> dict[str, Any]:
    """`ref` (the memo) and `svm` of a signed Solana payment (and its fee leg), anchored on the slot and last valid
    block height of the RPC answer each was signed against (two legs: the earlier slot, the later height). When any
    of it cannot be read the payment is NOT sent (PaymentNotRecorded): nothing has gone out yet, and a payment that
    could not be recorded could not be told from one that was never made."""
    from emporia.payments import extract_x402_payload
    try:
        network = accepted["network"]
        memo, account, anchor = _svm_leg(payload, network)
        svm = {"network": network, "account": account, "memo": memo}
        anchors = [anchor]
        if fee := extract_x402_payload(headers.get("PAYMENT-SIGNATURE-FEE")):
            svm["fee_memo"], svm["fee_account"], fee_anchor = _svm_leg(fee, network)
            anchors.append(fee_anchor)
        svm["slot"], svm["last_valid"] = min(a[0] for a in anchors), max(a[1] for a in anchors)
    except Exception as e:      # whatever it was, the payment is not sent
        raise PaymentNotRecorded(
            f"not paid: this Solana payment could not be recorded before it was sent ({e}). "
            f"Nothing was sent. Try the payment again.") from e
    return {"ref": memo, "svm": svm}


class sending:
    """`with sending(aid, key, check) as paid:` around the paid request (the record is already `begin`-ed).
    An error from the request leaves the record and raises PaymentInFlight; `paid.answered(resp)` takes the
    answer: a relay's own refusal (below 500) closes the record, a server error (500 and up) keeps it."""

    def __init__(self, aid: str, key: str, check: str):
        self.aid, self.key, self.check = aid, key, check

    def __enter__(self) -> sending:
        return self

    def answered(self, resp: Any) -> None:
        """A 402 or a 5xx may be a payment whose outcome the relay could not tell (a settle that timed out, a
        receipt not yet seen): the record stays and only a repeat is held; the answer still goes back to the
        caller. Raises for a 5xx. Anything else is the relay's own refusal, and closes the record. A record that
        holds a Tempo transfer is closed by a 200 only: a refusal does not bring the money back."""
        if resp.status_code >= 500:
            raise PaymentInFlight(self._words())
        if held_credential(self.aid, self.key):
            if resp.status_code == 200:
                _forget(self.aid, self.key)
            return
        if resp.status_code != 402:
            _forget(self.aid, self.key)

    def _words(self) -> str:
        entry = _read(self.aid).get(self.key) or {"route": self.key, "payee": "", "amount": "?", "ref": "",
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
    on chain."""
    try:
        yield
    except refusals as e:
        if not getattr(e, "maybe_sent", False):     # a signer's timeout or failed answer may follow a broadcast
            _forget(aid, key)
        elif credential := str(getattr(e, "credential", "") or ""):     # the signer named the transfer it sent
            keep_credential(aid, key, credential)
        elif getattr(e, "hold", False):             # it may have sent one, and nothing says which
            hold(aid, key)
        raise
    except Exception as e:
        # A transfer that was broadcast and not yet mined names itself: it is kept, and handed in on a repeat.
        keep_credential(aid, key, str(getattr(e, "credential", "") or ""))
        raise
