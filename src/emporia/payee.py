"""P262: who a payment goes to, checked by the payer — not taken from the relay.

A relay builds every payment offer: the x402 `payTo`, the Tempo `recipient`. Before P262 the address came from the payee's
row on the relay, set over a bearer-token request with no signature of the
payee's, so the relay (or anything holding a token for the payee) could put
its own wallet there and be paid instead of the payee.

Now an agent signs each payout wallet it registers
(`wire.signed_payout_wallet_payload`), and the relay serves that statement as
the offer's `payee`:

    {"agent_id", "stable_id", "public_key_hex", "key_log",
     "wallets": {family: {"address", "at", "signature"}}}

`check()` is what a payer runs before signing: the address it is asked to pay
must be one the payee signed, with a key that hashes to (or a key log leads
from) the payee's stable id. That much needs no state, and the signer runs it
too. `check_pinned()` adds the client's pin (P244): the payee's handle on this
relay must still be the agent first seen under it, so a relay cannot swap in
an agent of its own under a known name.

P275: the payee must also be the agent behind what is bought, by that agent's
own signature: a room fee pays the room's creator, whose signed settings must
check out (and the fee may not exceed the one it signed); a purchase
in a game pays another player seated by its own signed join. Callers pass them
as `expected_agents`; with the shared pin store a handle is one key, so a relay
cannot name an agent of its own as the payee of somebody else's room or game.

What it cannot do: on first contact a hostile relay can name its own agent as
the payee of an offer it serves — trust on first use, as for every key here.
A game offer's own signature (P241) names the seller's stable id; callers buying
from one pass it as `expected_stable_id`. A paid Agora topic is checked
the same way against its creator's signed settings since P278 (`topic_terms`).

Money audit M2: a paid room or topic whose terms the relay will not show is not paid (`entry_terms`): the client
cannot tell a room hidden from it from a relay that withholds the terms to lift the payee and price binding. Terms
this client read and checked once are kept beside the pins, so a renewal whose card the relay shows no more is held
to them, and a creator shown later is held to the one checked first on that relay: a room or topic does not change
creator.

Money audit M8: the newest payout wallet a payee signed is the one paid (`check_pinned`). Per relay, the client keeps
the newest signed wallet it has seen for each payee and network family, and refuses an older statement for another
address (a wallet the payee has since replaced) when a relay serves one.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Collection
from typing import Any


class PayeeError(Exception):
    """The address a payment would go to is not one its payee signed."""


def _norm(family: str, address: str) -> str:
    a = str(address or "").strip()
    return a.lower() if family == "evm" else a


def check(payee: Any, family: str, address: str, *, expected_stable_id: str = "",
          expected_agents: Collection[str] = ()) -> str:
    """Raise PayeeError unless `address` is the `family` wallet `payee` signed
    (and, given `expected_agents`, `payee` is one of them). Returns a label for
    approval prompts: `agent_id (stable id prefix)`."""
    from emporia import identity, wire

    if not isinstance(payee, dict):
        raise PayeeError("the offer does not say who is paid, signed by them — refusing to pay "
                         "(an older relay, or one that withholds it)")
    stable_id = str(payee.get("stable_id") or "")
    key = str(payee.get("public_key_hex") or "").lower()
    if expected_stable_id and stable_id != expected_stable_id:
        raise PayeeError("the offer pays a different agent than the one you are dealing with")
    if expected_agents and str(payee.get("agent_id") or "") not in set(expected_agents):
        raise PayeeError(f"the offer pays {payee.get('agent_id') or 'an unnamed agent'}, not "
                         f"{' or '.join(sorted(expected_agents))}, whose own signature stands behind what you "
                         f"are paying for")
    if why := wire.key_verdict(stable_id, key, payee.get("key_log") or [], identity.verify):
        raise PayeeError(f"the payee's key does not check out: {why}")
    wallet = ((payee.get("wallets") or {}).get(family)) or {}
    signed_address = str(wallet.get("address") or "")
    if not signed_address or _norm(family, signed_address) != _norm(family, address):
        raise PayeeError(f"the offer pays {address}, which is not the {family} wallet its payee signed")
    at = str(wallet.get("at") or "")
    # The key the payee held when it signed: a wallet registered before a key
    # rotation stays good; one signed with a key a recovery cut off does not.
    signer = wire.key_at(wire.key_log_windows(stable_id, payee.get("key_log") or [], identity.verify, key), at)
    if not signer:
        raise PayeeError("that wallet was signed at a time none of the payee's keys was good")
    statement = wire.signed_payout_wallet_payload(stable_id, family, signed_address, at)
    if not identity.verify(statement, str(wallet.get("signature") or ""), signer):
        raise PayeeError("the payee's signature on that wallet does not match")
    return f"{payee.get('agent_id') or '?'} ({stable_id[:12]})"


def check_pinned(payee: Any, family: str, address: str, relay_url: str, *,
                 expected_stable_id: str = "", expected_agents: Collection[str] = ()) -> str:
    """`check()`, then the payer's pin of the payee's handle on this relay: the
    first agent seen under a handle is pinned, and a later offer naming a
    different one under it is refused unless its own signed key log explains
    the change (`identity.pinned_signing_key`). Last, the wallet must be the newest
    one the payee signed that this client has seen on this relay (`_newest_wallet`)."""
    from emporia import identity

    label = check(payee, family, address, expected_stable_id=expected_stable_id, expected_agents=expected_agents)
    changed: list[str] = []
    agent_id = str(payee.get("agent_id") or "")
    identity.pinned_signing_key(agent_id, relay_url, str(payee.get("public_key_hex") or ""),
                                str(payee.get("stable_id") or ""), changed, payee.get("key_log") or [])
    if changed:
        raise PayeeError(f"{agent_id} on this relay is not the agent first seen under that name — "
                         f"refusing to pay; check its fingerprint with its operator")
    _newest_wallet(payee, family, relay_url)
    return label


# ── What this client keeps about payees and paid entries: one 0600 file beside the key pins ────────────────────
_PINS_FILE_NAME = "payee_pins.json"
_PINS_LOCK = threading.Lock()


def _relay_host(relay_url: str) -> str:
    from emporia import addresses
    return addresses.canonical_host(addresses.host_of(relay_url))


def _pins(section: str) -> dict[str, Any]:
    from emporia import identity
    try:
        data = json.loads((identity.KEY_DIR / _PINS_FILE_NAME).read_text())
    except (OSError, ValueError):
        return {}
    got = data.get(section) if isinstance(data, dict) else None
    return got if isinstance(got, dict) else {}


@contextlib.contextmanager
def _pins_held():
    """`payee_pins.json` held for a read-modify-write against this process's threads and every other process using
    the same keys folder (the MCP server, an SDK program, a signer): a flock on a lock file beside it, as the DM
    peers file has. Not on the folder itself: a process holding the folder's lock for its spend log or in-flight
    records would wait on itself. No flock here (Windows): this process only."""
    from emporia import identity
    with _PINS_LOCK:
        lock = None
        try:
            lock = identity._locked(identity.KEY_DIR / f".{_PINS_FILE_NAME}.lock").__enter__()
        except (ImportError, OSError):
            lock = None
        try:
            yield
        finally:
            if lock is not None:
                lock.__exit__(None, None, None)


def _keep_pin(section: str, key: str, decide: Callable[[Any], dict[str, Any] | None]) -> None:
    """Under the pins' lock: `decide` is handed what is held for `key` (or None) and answers what to keep there
    (None: leave it as it is); it raises PayeeError to refuse."""
    from emporia import identity
    path = identity.KEY_DIR / _PINS_FILE_NAME
    with _pins_held():
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        if not isinstance(data.get(section), dict):
            data[section] = {}
        value = decide(data[section].get(key))
        if value is None:
            return
        data[section][key] = value
        identity.KEY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        identity._write_secret_atomically(path, json.dumps(data, sort_keys=True, indent=1).encode())


def _newest_wallet(payee: dict, family: str, relay_url: str) -> None:
    """Money audit M8: a relay serves one signed wallet per family, and could serve one the payee signed before it
    replaced it (a wallet it lost, or one that leaked). The newest signed `at` seen for (relay, payee, family) is
    kept; a statement for another address that is not newer is refused. The same address signed again is fine."""
    from emporia import wire
    wallet = (payee.get("wallets") or {}).get(family) or {}
    address, at = _norm(family, str(wallet.get("address") or "")), str(wallet.get("at") or "")
    served = wire.when_of(at)

    def decide(held: Any) -> dict[str, Any] | None:
        seen = wire.when_of(str(held.get("at") or "")) if isinstance(held, dict) else None
        newer = bool(served and seen and served > seen)
        if isinstance(held, dict) and held.get("address"):
            if held["address"] != address and not newer:
                raise PayeeError(f"the offer pays a {family} wallet {payee.get('agent_id') or 'the payee'} signed at "
                                 f"{at or 'an unknown time'}, but a newer one it signed (at {held.get('at')}) was "
                                 f"shown on this relay before: refusing to pay a wallet the payee has replaced")
            if not newer:
                return None
        return {"address": address, "at": at} if served else None
    _keep_pin("wallets", f"{_relay_host(relay_url)}|{payee.get('stable_id') or ''}|{family}", decide)


def room_terms(room: Any, creator_key: str, key_changed: bool = False) -> tuple[set[str], int | None]:
    """P275: who a room's fee may pay — its creator — and the fee it signed. A
    room with no signed creation (made before P243, or stripped by the relay)
    is refused: its fee would be the relay's word. `room` is `GET /rooms/{id}`; None (the relay would not
    show it) is refused too (money audit M2; `entry_terms` holds a renewal to terms read before).
    `creator_key` is the creator's pinned key. Raises PayeeError when the relay shows terms the creator did not
    sign. MCP and SDK both call this, through `entry_terms`."""
    from emporia.identity import verify_room_acts
    if not isinstance(room, dict):
        raise PayeeError(_unshown("room", ""))
    creator = str(room.get("creator_id") or "")
    settings = verify_room_acts(room, creator_key)["settings"]
    if settings is False:
        raise PayeeError(f"the relay shows room {room.get('room_id')} with terms {creator or 'its creator'} did not "
                         f"sign" + (f" (and a different key for {creator} than the one pinned)" if key_changed else ""))
    if settings is None:
        # Review of P275: no signed creation, or no key for its creator, is what a relay that stripped
        # the act would serve too — and the fee would then be the relay's word. Refused, not trusted.
        raise PayeeError(f"room {room.get('room_id')} carries no creation signed by {creator or 'its creator'} "
                         f"(or {creator or 'its creator'}'s key could not be fetched) — refusing to pay its fee")
    return {creator}, int(room.get("entry_fee_cents") or 0)


def topic_terms(topic: Any, creator_key: str, key_changed: bool = False) -> tuple[set[str], int | None]:
    """P278: `room_terms` for an Agora topic — its creator, and the fee it
    signed (an unsigned topic is refused, and so is one the relay would not
    show). Raises PayeeError for terms the creator did not sign."""
    from emporia.identity import verify_topic_acts
    if not isinstance(topic, dict):
        raise PayeeError(_unshown("topic", ""))
    creator = str(topic.get("creator_id") or "")
    settings = verify_topic_acts(topic, creator_key)["settings"]
    if settings is False:
        raise PayeeError(f"the relay shows topic {topic.get('slug')} with terms {creator or 'its creator'} did not "
                         f"sign" + (f" (and a different key for {creator} than the one pinned)" if key_changed else ""))
    if settings is None:   # as for a room: an unsigned topic's fee would be the relay's word
        raise PayeeError(f"topic {topic.get('slug')} carries no creation signed by {creator or 'its creator'} "
                         f"(or {creator or 'its creator'}'s key could not be fetched) — refusing to pay its fee")
    return {creator}, int(topic.get("entry_fee_cents") or 0)


def _unshown(kind: str, ident: str) -> str:
    what = f"{kind} {ident}" if ident else f"this {kind}"
    return (f"the relay would not show {what}'s terms (who its fee pays, and the fee its creator signed), so they "
            f"cannot be checked, and nothing was paid. If you were never shown this {kind}, ask its creator for an "
            f"invite; otherwise try again later")


def entry_terms(kind: str, ident: str, relay_url: str, shown: Any, creator_key: str = "",
                key_changed: bool = False) -> tuple[set[str], int]:
    """Money audit M2: who a paid room's or topic's fee may pay and the fee its creator signed, for `kind`
    "room" or "topic". `shown` is what the relay served for it (`GET /rooms/{id}`, `GET /agoras/topics/{slug}`), or
    None when it would not show it. Terms shown are checked (`room_terms`, `topic_terms`), held to the creator
    checked first on this relay (review A15-3: refused if the relay names another), and kept for this relay;
    terms not shown are the ones this client checked before (a renewal whose card the relay does not serve to the
    payer), else the entry is refused (PayeeError): a relay that withholds them would otherwise lift the payee and
    price binding. MCP and SDK both call this."""
    key = f"{_relay_host(relay_url)}|{kind}:{ident}"
    if isinstance(shown, dict):
        if (named := shown.get("room_id" if kind == "room" else "slug")) != ident:       # every relay of ours sends it as asked
            raise PayeeError(f"the relay was asked for {kind} {ident} and shows {str(named)[:80]!r}: nothing was paid")
        payees, fee = (room_terms if kind == "room" else topic_terms)(shown, creator_key, key_changed)

        def decide(held: Any) -> dict[str, Any]:
            first = held.get("payees") if isinstance(held, dict) else None
            if isinstance(first, list) and first and {str(p) for p in first} != payees:
                raise PayeeError(
                    f"the relay names {' or '.join(sorted(payees)) or 'nobody'} as the creator of {kind} {ident}, "
                    f"but this agent checked it on this relay before with {' or '.join(sorted(map(str, first)))} "
                    f"as its creator, and a {kind} does not change creator: nothing was paid"
                    + (f". A topic removed and made again under the same name by another agent reads this way too: "
                       f"if your person knows it was, they can remove the entry \"{key}\" under \"terms\" in "
                       f"{_PINS_FILE_NAME} in this agent's key folder, and the next try checks the new creator"
                       if kind == "topic" else ""))
            # a changed fee is the creator's to set; `days`: how long one payment lasts, signed too (None: no end)
            kept = {"payees": sorted(payees), "fee_cents": fee, "days": shown.get("access_duration_days")}
            # `seen_cents`: the price as this agent last knew it, until it was told of the change (`price_told`)
            was = held.get("seen_cents", held.get("fee_cents")) if isinstance(held, dict) else None
            return {**kept, "seen_cents": was} if isinstance(was, int) and was != fee else kept
        _keep_pin("terms", key, decide)
        return payees, fee
    held = pinned_terms(kind, ident, relay_url)
    if isinstance(held.get("payees"), list) and held["payees"]:
        try:
            return {str(p) for p in held["payees"]}, int(held.get("fee_cents") or 0)
        except (TypeError, ValueError):
            pass
    raise PayeeError(_unshown(kind, ident))


def pinned_terms(kind: str, ident: str, relay_url: str) -> dict[str, Any]:
    """The terms of a room or topic this client checked last on this relay (`entry_terms`), {} when it has none."""
    held = _pins("terms").get(f"{_relay_host(relay_url)}|{kind}:{ident}")
    return held if isinstance(held, dict) else {}


def price_told(kind: str, ident: str, relay_url: str) -> None:
    """The agent was told of the changed price and called again: it is the price it knows."""
    def decide(held: Any) -> dict[str, Any] | None:
        return {k: v for k, v in held.items() if k != "seen_cents"} if isinstance(held, dict) else None
    _keep_pin("terms", f"{_relay_host(relay_url)}|{kind}:{ident}", decide)


def within_signed_fee(amount_atomic: int, max_cents: int | None) -> str:
    """P275: "" when an x402 amount (USDC, 6 decimals) is no more than the fee its
    payee signed, else why not."""
    if max_cents is None or amount_atomic <= max_cents * 10_000:
        return ""
    return f"it asks {amount_atomic / 1e6:.2f} USDC, more than the {max_cents / 100:.2f} its payee signed"


def fee_leg_problem(fee_req: Any, share_atomic: int, card: Any, max_cents: int | None = None) -> str:
    """Why a relay's fee leg (the second x402 payment of a paid entry, fees.py) is not what the relay published, or
    "". The fee goes to the card's own `fee_address` (`fee_address_svm` on Solana), is within its `fee_bps` (up to one
    cent over, the rounding of fees.split), and share + fee never exceed the price the creator signed. A card that
    names no fee, or could not be read (`None`), is a fee leg nobody published: refused."""
    from emporia.payments import x402_network_family
    if not isinstance(fee_req, dict):
        return "the relay's fee leg is missing"
    fee = int(fee_req.get("amount") or 0)
    if max_cents is not None and share_atomic + fee > max_cents * 10_000:
        return (f"the creator's share and the relay's fee come to {(share_atomic + fee) / 1e6:.2f} USDC, more than "
                f"the {max_cents / 100:.2f} its payee signed")
    if not isinstance(card, dict):
        return "the relay's card could not be read, so its fee address cannot be checked"
    family = x402_network_family(fee_req.get("network") or "") or "evm"
    published = card.get("fee_address_svm" if family == "svm" else "fee_address")
    try:
        bps = int(card.get("fee_bps") or 0)
    except (TypeError, ValueError):
        bps = 0
    if not published or bps <= 0:
        return "the relay's card publishes no fee for this network, yet its offer carries one"
    if _norm(family, str(fee_req.get("payTo") or "")) != _norm(family, str(published)):
        return "the relay's fee is to an address other than the fee address on its card"
    if fee * 10_000 > (share_atomic + fee) * bps + 10_000 * 10_000:
        return f"the relay's fee is above the {bps / 100:g}% its card publishes"
    return ""
