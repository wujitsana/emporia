"""The relay fee address a signer pays, kept by the signer (docs/agent-security-setup.md).

A paid entry is two payments: the creator's share and the relay's fee. The signer binds the fee's size to the
creator payment it signed; this module binds its address. The signer learns the fee address of each relay its person
named for the agent (home, backups, visits) from that relay's own card (`/relay/card`), and keeps it in its own folder
(`agents/<id>/fee_addresses.json`, 0600, one lock), per network family, with the relay's key and id. A fee offer is
signed only when its `payTo` is a pinned fee address of one of those relays. The agent's process supplies none of it:
the challenge it sends is parsed once here and the same object is signed.

Trust on first use: the first card read is believed, and a later, different address is refused until the person
accepts it (`emporia signer policy NAME fee-address URL`). Over plain http a first pin is made only by that command,
and only for a loopback relay; an https relay is pinned from its first read.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from emporia import identity, signer, wire
from emporia.agent_wallet import AgentWalletError

CARD_TIMEOUT_S = 5            # per connect / read step
CARD_DEADLINE_S = 10.0        # for the whole read
CARD_MAX_BYTES = 64 * 1024
LEARN_BUDGET_S = 20.0         # for reading every relay's card in one check
READ_MEMORY_S = 60            # a relay read (or failed) a moment ago is not read again
_FIELD = {"evm": "fee_address", "svm": "fee_address_svm"}
_log = logging.getLogger(__name__)
_READ_AT: dict[tuple[str, str], float] = {}
ACCEPT_HOW = "emporia signer policy NAME fee-address URL"
ALERT = ("a fee to an address this signer does not hold for this agent's relays was refused; "
         "if you did not expect a relay to change its fee address, do nothing")


def pins_path(agent_id: str) -> Path:
    return signer.agent_dir(agent_id) / "fee_addresses.json"


def pins(agent_id: str, *, strict: bool = False) -> dict[str, dict]:
    """The pins by relay origin. A file that exists and does not parse is an error when `strict` (the signer's
    check fails closed), else read as empty (the person's listing)."""
    path = pins_path(agent_id)
    if not path.exists():
        return {}
    try:
        found = json.loads(path.read_text())
        if not isinstance(found, dict):
            raise ValueError("not an object")
    except (OSError, ValueError):
        if strict:
            raise AgentWalletError("not paid: this signer's record of relay fee addresses is damaged; "
                                   "its person restores or removes fee_addresses.json") from None
        return {}
    return found


def _csv(raw: Any) -> list[str]:
    return [u.strip().rstrip("/") for u in str(raw or "").split(",") if u.strip()]


def _origin(url: str) -> str:
    try:
        return wire.relay_origin(url)
    except ValueError:
        return ""


def listed_relays(env: dict) -> dict[str, str]:
    """{origin: URL as listed} for the relays this agent's person named: its home (EMPORIA_RELAY_URL, or a URL in
    EMPORIA_HOME), backups and visits."""
    from emporia import relay_default
    home = str(env.get("EMPORIA_HOME") or "").strip().rstrip("/")
    urls = [relay_default.resolve(str(env.get("EMPORIA_RELAY_URL") or "")).rstrip("/"),
            home if home.startswith(("http://", "https://")) else "",
            *_csv(env.get("EMPORIA_BACKUP_RELAYS")), *_csv(env.get("EMPORIA_VISIT_RELAYS"))]
    out: dict[str, str] = {}
    for u in urls:
        if u and (o := _origin(u)):
            out.setdefault(o, u)
    return out


def listed_url(agent_id: str, relay: str) -> str:
    """`relay` as the person listed it, or raise: the signer reads and pins only relays named for the agent."""
    found = listed_relays(dict(signer.policy(agent_id).get("env", {}))).get(_origin(relay))
    if not found:
        raise AgentWalletError("that URL is not one of this agent's relays (home, backups, visits)")
    return found


def _loopback(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _may_pin(relay: str, accepted: bool) -> str:
    """"" when a fee address may be pinned from `relay`'s card, else why not. https: from its first read. Plain http:
    only a loopback relay, and only when its person accepted it with the command."""
    if relay.lower().startswith("https://"):
        return ""
    if not _loopback(relay):
        return "it is not reached over https"
    return "" if accepted else "a relay over plain http is pinned by its person, not on first use"


_EVM = re.compile(r"0x[0-9a-fA-F]{40}")
_SVM = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_RELAY_ID = re.compile(r"[a-z2-7]{16}")
_KEY = re.compile(r"[0-9a-f]{64}")


def _card_shapes(card: dict) -> None:
    """Raise unless the card's fee addresses, relay id and key have the shapes they must (before anything is pinned or
    shown to a person)."""
    for field, rx in (("fee_address", _EVM), ("fee_address_svm", _SVM), ("relay_id", _RELAY_ID),
                      ("relay_public_key", _KEY)):
        v = card.get(field)
        if v is None or v == "":
            continue
        if not isinstance(v, str) or not rx.fullmatch(v):
            raise ValueError(f"{field} has the wrong shape")


def id_from_key(card: dict) -> bool:
    """Whether the card's relay id is the one derived from its key (a relay with EMPORIA_RELAY_ID set has another)."""
    try:
        return card.get("relay_id") == identity.relay_id_from_key(str(card.get("relay_public_key")))
    except ValueError:
        return False


def read_card(relay: str) -> dict:
    """The relay's card, read by the signer from a relay its person named: no redirects, no content encoding, at most
    64 KiB of raw bytes, 10 seconds in all. It must be signed by the key it names, and its addresses, id and key must
    have their shapes. Raises AgentWalletError."""
    import httpx
    try:
        deadline = time.monotonic() + CARD_DEADLINE_S
        data = b""
        with _client() as client, client.stream("GET", f"{relay}/relay/card",
                                                headers={"Accept-Encoding": "identity"}) as r:
            r.raise_for_status()
            if r.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
                raise ValueError("encoded")
            for chunk in r.iter_raw():
                data += chunk
                if len(data) > CARD_MAX_BYTES:
                    raise ValueError("too large")
                if time.monotonic() > deadline:
                    raise TimeoutError("too slow")
        card = json.loads(data)
        if not isinstance(card, dict):
            raise ValueError("not a card")
        _card_shapes(card)
    except (httpx.HTTPError, OSError, ValueError, TimeoutError) as e:
        raise AgentWalletError(f"the card of {relay} could not be read ({type(e).__name__})") from None
    if not identity.verify_relay_card(card)["ok"]:
        raise AgentWalletError(f"the card of {relay} is not signed by the key it names")
    return card


def _client():
    import httpx
    return httpx.Client(timeout=CARD_TIMEOUT_S, follow_redirects=False)


def _merge(agent_id: str, origin: str, card: dict, *, replace: bool = False, accepted: bool = False) -> dict:
    """Keep the families `card` has an address for. A first pin, or the person's accept (`replace`), takes the card
    as it is; otherwise only a family the pin lacks is added, and only from the same key."""
    with signer.identity._locked(pins_path(agent_id).with_suffix(".lock")):
        found = pins(agent_id, strict=True)
        entry = found.get(origin)
        fresh = {f: str(card[f]) for f in _FIELD.values() if card.get(f)}
        if entry is None or replace:
            entry = {**fresh, "relay_id": card.get("relay_id"), "relay_public_key": card.get("relay_public_key"),
                     "pinned_at": int(time.time()), "accepted": accepted}
        else:
            if entry.get("relay_public_key") != card.get("relay_public_key"):
                raise AgentWalletError("a relay's key is not the one its fee address was pinned under")
            entry = {**entry, **{f: a for f, a in fresh.items() if not entry.get(f)}}
        found[origin] = entry
        signer._write_json(pins_path(agent_id), found)
    return entry


def accept(agent_id: str, relay: str, card: dict) -> tuple[dict | None, dict]:
    """The person's yes to `card` (the one they were shown): pin exactly it, replacing any pin. The relay must be one
    named for the agent. (the pin it replaced, the new one)"""
    relay = listed_url(agent_id, relay)
    if why := _may_pin(relay, True):
        raise AgentWalletError(f"{relay}: {why}")
    old = pins(agent_id).get(_origin(relay))
    return old, _merge(agent_id, _origin(relay), card, replace=True, accepted=True)


def _matches(agent_id: str, listed: dict[str, str], field: str, pay_to: str) -> bool:
    from emporia.payee import _norm
    family = "svm" if field == "fee_address_svm" else "evm"
    return any(e.get(field) and _norm(family, pay_to) == _norm(family, str(e[field]))
               for o, e in pins(agent_id, strict=True).items() if o in listed)


def _learn(agent_id: str, listed: dict[str, str], field: str, pay_to: str) -> list[str]:
    """Read the card of each listed relay that has no `field` pinned (each at most once a minute per agent, 20 seconds
    for all) and pin what it publishes, stopping at the first relay whose pinned address is `pay_to`. The reasons some
    could not be read (the signer's own words and the person's own URLs)."""
    notes: list[str] = []
    stop = time.monotonic() + LEARN_BUDGET_S
    for origin, relay in listed.items():
        entry = pins(agent_id, strict=True).get(origin) or {}
        if entry.get(field):
            continue
        if time.monotonic() > stop:
            notes.append("out of time reading the other relays")
            break
        if time.time() - _READ_AT.get((agent_id, origin), 0) < READ_MEMORY_S:
            notes.append(f"{relay}: read a moment ago, not again for a minute")
            continue
        if why := _may_pin(relay, bool(entry.get("accepted"))):
            notes.append(f"{relay}: {why}")
            continue
        _READ_AT[(agent_id, origin)] = time.time()
        try:
            _merge(agent_id, origin, read_card(relay))
        except AgentWalletError as e:
            notes.append(str(e))
        except Exception as e:  # noqa: BLE001 - one relay's odd failure never stops the others
            _log.warning("fee address: reading %s failed (%s)", relay, type(e).__name__)
            notes.append(f"{relay}: could not be read ({type(e).__name__})")
        else:
            if _matches(agent_id, listed, field, pay_to):
                break
    return notes


def check(agent_id: str, env: dict, challenge: Any) -> None:
    """Raise AgentWalletError unless every offer in the fee `challenge` (the object that will be signed) pays a
    fee address this signer holds for a relay named for the agent. A refusal is also alerted (`signer alerts`)."""
    try:
        _check(agent_id, env, challenge)
    except AgentWalletError as e:
        signer._alert(agent_id, "refused", ALERT)
        raise e from None


def _check(agent_id: str, env: dict, challenge: Any) -> None:
    from emporia.payments import x402_network_family
    offers = challenge.get("accepts") if isinstance(challenge, dict) else None
    if not isinstance(offers, list) or not offers or not all(isinstance(o, dict) for o in offers):
        raise AgentWalletError("not paid: the fee leg names no usable offer")
    listed = listed_relays(env)
    if not listed:
        raise AgentWalletError("not paid: no relay is named for this agent, so no fee address is known")
    for offer in offers:
        field = _FIELD.get(x402_network_family(offer.get("network") or "") or "")
        if field is None:
            raise AgentWalletError("not paid: the fee leg is on a network no fee address is held for")
        pay_to = str(offer.get("payTo") or "")
        if _matches(agent_id, listed, field, pay_to):
            continue
        notes = _learn(agent_id, listed, field, pay_to)
        if _matches(agent_id, listed, field, pay_to):
            continue
        raise AgentWalletError(
            "not paid: the fee goes to an address that is not the fee address this signer holds for any of this "
            f"agent's relays ({'; '.join(notes)[:300] or 'each was read'}). If a relay changed its fee address, "
            f"its person accepts the new one in a terminal: {ACCEPT_HOW}")
