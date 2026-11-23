"""A payment whose answer never came back is "in flight", and is never paid twice.

A paid call is two requests: the unpaid one (a 402), then the paid one. The payment is settled on the way, so
when the paid request times out or the connection drops, the money may have moved and the agent cannot tell.
Retrying the tool would sign a fresh authorization (a new nonce: nothing on chain or at the relay sees a
repeat) and pay a second time.

So the paid request is sent through `sending()`, which keeps a small record in the agent's own key folder
before anything leaves: route, payee, amount, the authorization's id and its time. If the answer is lost
(an error, a timeout, a 5xx), the record stays and the call fails with `PaymentInFlight`, in plain words and
with how to check. A repeat call to the same route finds the record in `guard()` and refuses to sign, until:

  - the route answers 200 (already a member, already funded): `answered_free()` drops the record, nobody pays;
  - or the record has run out: its x402 authorization is past its `validBefore`, so it can no longer settle,
    or (a Tempo transfer, which does not expire) the window below has passed with the route still asking.

One module for the MCP tools (`mcp_server._x402_paid_retry`, `_tempo_paid_retry`, `fund_session`) and the SDK
(`agent_sdk._pay_and_retry_x402`, `fund_session`): the same file, the same words.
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


def _words(entry: dict[str, Any], check: str) -> str:
    return (f"in flight: the payment may have gone through. A payment of {entry['amount']} (atomic) to "
            f"{entry['payee'] or 'the payee'} for {entry['route']} was sent and its answer never came back "
            f"(authorization {entry['ref'] or 'unknown'}). Check before paying again: {check} "
            f"Nothing more is signed for this route until the check shows you are in (then you owe nothing) "
            f"or the authorization has run out, after {time.strftime('%H:%M:%S UTC', time.gmtime(entry['expires']))}, "
            f"with you still not in (then calling again pays again).")


def guard(aid: str, key: str, check: str, now: float | None = None) -> None:
    """Before anything is signed for `key`: refuse (PaymentInFlight) while an earlier payment for it is open.
    One that has run out is dropped here, and the caller may pay: the route still asked, so it did not settle."""
    now = time.time() if now is None else now
    with _held(aid):
        entries = _read(aid)
        entry = entries.get(key)
        if not entry:
            return
        if float(entry.get("expires") or 0) > now:
            raise PaymentInFlight(_words(entry, check))
        del entries[key]
        _write(aid, entries)


def answered_free(aid: str, method: str, url: Any, status: int) -> None:
    """The route answered without asking for money (200: already a member, already funded): whatever was in
    flight for it has landed, or was never needed. Called wherever an unpaid request is answered."""
    if status == 200:
        _forget(aid, route_key(method, url))


def begin(aid: str, key: str, *, payee: str, amount: int | str, ref: str = "", valid_before: int = 0,
          now: float | None = None) -> None:
    """Record the payment about to be sent, before it is, and only if none is open for `key`: of two calls
    that both passed `guard`, the second is refused here (PaymentInFlight), before anything is sent. `ref`:
    the authorization's id (an x402 nonce, a Tempo memo; text a relay chose, so cut to plain text);
    `valid_before`: when an x402 authorization stops being valid, if it has one."""
    from emporia.agent_wallet import plain_text
    now = time.time() if now is None else now
    expires = (valid_before + _GRACE_S) if valid_before else (now + WINDOW_S)
    entry = {"route": key, "payee": plain_text(payee or "", 80), "amount": str(amount),
             "ref": plain_text(str(ref or ""), 80), "at": now, "expires": max(expires, now + _GRACE_S)}
    with _held(aid):
        entries = {k: v for k, v in _read(aid).items() if float(v.get("expires") or 0) > now}
        if key in entries:
            raise PaymentInFlight(_words(entries[key], "read your membership or funding first."))
        entries[key] = entry
        _write(aid, entries)


def x402_authorization(headers: dict[str, str]) -> dict[str, Any]:
    """What a signed x402 entry says about itself, for `begin`: the payee, the amount, the nonce, the deadline.
    Best effort: a Solana payment has no nonce or deadline, and then the window decides."""
    from emporia.payments import extract_x402_payload
    payload = extract_x402_payload(headers.get("PAYMENT-SIGNATURE")) or {}
    accepted = payload.get("accepted") or {}
    auth = (payload.get("payload") or {}).get("authorization") or {}
    try:
        valid_before = int(auth.get("validBefore") or 0)
    except (TypeError, ValueError):
        valid_before = 0
    return {"payee": accepted.get("payTo") or "", "amount": accepted.get("amount") or "",
            "ref": auth.get("nonce") or "", "valid_before": valid_before}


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
        caller. Raises for a 5xx. Anything else is the relay's own refusal, and closes the record."""
        if resp.status_code >= 500:
            raise PaymentInFlight(self._words())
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
        raise
