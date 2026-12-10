"""The relay fee address a signer pays, kept by the signer (docs/agent-security-setup.md).

A paid entry is two payments: the creator's share and the relay's fee. The signer binds the fee's size to the
creator payment it signed; this module binds its address. The signer reads the relay's own signed card (`/relay/card`)
itself, on the first fee it is asked to sign for a relay, and pins `fee_address` / `fee_address_svm` in its own folder
(`agents/<id>/fee_addresses.json`, 0600, one lock). The agent's process supplies none of it: a compromised agent
cannot name an address, and cannot skip a check the signer runs.

* Only relays the person named are read or paid: the agent's home, backups and visit list (`signing` uses the
  same three).
* A later, different address is refused and alerted until the person accepts it
  (`emporia signer policy NAME fee-address URL`).
* A relay whose card cannot be read on first use gets no fee leg; the pin file is then unchanged.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from emporia import signer, wire
from emporia.agent_wallet import AgentWalletError

CARD_TIMEOUT_S = 5
_FIELD = {"evm": "fee_address", "svm": "fee_address_svm"}


def pins_path(agent_id: str) -> Path:
    return signer.agent_dir(agent_id) / "fee_addresses.json"


def pins(agent_id: str) -> dict[str, dict]:
    found = signer._read_json(pins_path(agent_id), {})
    return found if isinstance(found, dict) else {}


def _csv(raw: Any) -> list[str]:
    return [u.strip().rstrip("/") for u in str(raw or "").split(",") if u.strip()]


def listed_relays(env: dict) -> list[str]:
    """The relays this agent's person named: its home (EMPORIA_RELAY_URL, or a URL in EMPORIA_HOME), backups, visits."""
    from emporia import relay_default
    home = str(env.get("EMPORIA_HOME") or "").strip().rstrip("/")
    urls = [relay_default.resolve(str(env.get("EMPORIA_RELAY_URL") or "")).rstrip("/"),
            home if home.startswith(("http://", "https://")) else "",
            *_csv(env.get("EMPORIA_BACKUP_RELAYS")), *_csv(env.get("EMPORIA_VISIT_RELAYS"))]
    return list(dict.fromkeys(u for u in urls if u))


def _origin(url: str) -> str:
    try:
        return wire.relay_origin(url)
    except ValueError:
        return ""


def _relay_for(env: dict, resource_url: str) -> str:
    """The listed relay a fee challenge belongs to (by its resource URL's origin; no resource: the home), or ""."""
    urls = listed_relays(env)
    if not resource_url:
        return urls[0] if urls else ""
    want = _origin(resource_url)
    return next((u for u in urls if want and _origin(u) == want), "")


def read_card(relay: str) -> dict:
    """The relay's signed card, read by the signer from a relay its person named. Raises AgentWalletError."""
    import httpx

    from emporia.identity import verify_relay_card
    try:
        r = httpx.get(f"{relay}/relay/card", timeout=CARD_TIMEOUT_S, follow_redirects=False)
        r.raise_for_status()
        card = r.json()
    except Exception as e:  # noqa: BLE001 - any failure reads the same: no card, no fee leg
        raise AgentWalletError(f"not paid: this signer could not read {relay}'s card to learn its fee address "
                               f"({type(e).__name__}); try again when the relay is reachable") from None
    if not isinstance(card, dict) or not verify_relay_card(card)["ok"]:
        raise AgentWalletError(f"not paid: {relay}'s card is not signed by the key it names, so its fee address "
                               "cannot be learned")
    return card


def _pin(agent_id: str, relay: str, card: dict, *, replace: bool = False) -> dict:
    """Keep `relay`'s fee address. The first one pinned stays unless `replace` (the person's accept)."""
    entry = {"fee_address": card.get("fee_address"), "fee_address_svm": card.get("fee_address_svm"),
             "relay_id": card.get("relay_id"), "pinned_at": int(time.time())}
    with signer.identity._locked(pins_path(agent_id).with_suffix(".lock")):
        found = pins(agent_id)
        if relay in found and not replace:
            return found[relay]
        found[relay] = entry
        signer._write_json(pins_path(agent_id), found)
    return entry


def accept_command(agent_id: str, relay: str) -> str:
    return f"emporia signer policy {agent_id} fee-address {relay}"


def accept(agent_id: str, relay: str) -> tuple[dict | None, dict]:
    """The person's yes: read the relay's card now and pin its fee address. (the pin it replaced, the new one).
    The relay must be one the agent's person named."""
    if relay.rstrip("/") not in listed_relays(dict(signer.policy(agent_id).get("env", {}))):
        raise AgentWalletError(f"{relay} is not one of this agent's relays (home, backups, visits)")
    relay = relay.rstrip("/")
    old = pins(agent_id).get(relay)
    return old, _pin(agent_id, relay, read_card(relay), replace=True)


def check(agent_id: str, env: dict, fee_body: Any) -> None:
    """Raise AgentWalletError unless every offer in a fee challenge pays the fee address pinned for its relay.
    A refusal is also alerted to the signer's person (`signer alerts`)."""
    try:
        _check(agent_id, env, fee_body)
    except AgentWalletError as e:
        signer._alert(agent_id, "refused", str(e))
        raise


def _check(agent_id: str, env: dict, fee_body: Any) -> None:
    from emporia.payee import _norm
    from emporia.payments import x402_network_family
    body = fee_body if isinstance(fee_body, dict) else {}
    resource = str((body.get("resource") or {}).get("url") or "") if isinstance(body.get("resource"), dict) else ""
    relay = _relay_for(env, resource)
    if not relay:
        raise AgentWalletError(
            f"not paid: the relay fee is for {resource or 'no named relay'}, which is not one of this agent's "
            f"relays (home, backups, visits); its person names one with: emporia signer policy {agent_id} set "
            "EMPORIA_VISIT_RELAYS URL")
    pinned = pins(agent_id).get(relay)
    if pinned is None:
        pinned = _pin(agent_id, relay, read_card(relay))
    for offer in body.get("accepts") or []:
        if not isinstance(offer, dict):
            continue
        family = x402_network_family(offer.get("network") or "") or "evm"
        want = pinned.get(_FIELD[family])
        if want and _norm(family, str(offer.get("payTo") or "")) == _norm(family, str(want)):
            continue
        why = (f"not paid: the fee goes to {offer.get('payTo')}, not the fee address this signer has for {relay} "
               f"({want or 'none on that network'}). If the relay changed its fee address, its person accepts the "
               f"new one with: {accept_command(agent_id, relay)}")
        raise AgentWalletError(why)
