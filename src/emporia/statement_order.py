"""Ordering of an agent's signed statements about where it is paid (protocol 3.5a).

The +-10 minute window of `routes.agents._signed_at` alone lets a statement the agent signed minutes ago be posted
again, with its session token, after it signed a different one. Like an encryption key, a wallet or an
accept-networks list is refused (409) when its `at` is not later than the one held and the value differs. The same
value may be signed again at any time, but an older statement of it is not stored: it would pull the held `at`
back, and an older statement of another value would then be "later" than the held one again (a replay).
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from emporia import identity, wire

_WHY = "a later statement of yours is already held here; sign a new one (its at must be later)"


def _older(held_at: str, at: str) -> bool:
    held, new = wire.when_of(held_at), wire.when_of(at)
    return bool(held and new and new <= held)


def _signed_by_current_key(who: dict[str, Any], family: str, held: dict[str, Any]) -> bool:
    payload = wire.signed_payout_wallet_payload(str(who.get("stable_id") or ""), family, str(held.get("address") or ""),
                                                str(held.get("at") or ""))
    return identity.verify(payload, str(held.get("signature") or ""), str(who.get("public_key_hex") or ""))


def refuse_older_wallet(registry: Any, agent_id: str, network_family: str, address: str, at: str) -> bool:
    """409 when `at` is not later than the held wallet statement for the family and the address differs. True when the
    address is the held one and `at` is not later: answer 200 and store nothing (the newer statement stays). Only a
    held statement signed under the agent's current key counts; after a key change the new statement replaces it."""
    who = registry.payee_statement(agent_id) or {}
    held = (who.get("wallets") or {}).get(network_family) or {}
    if not held.get("address") or not _older(str(held.get("at") or ""), at):
        return False
    if not _signed_by_current_key(who, network_family, held):
        return False      # signed under a key the agent has since replaced: its `at` orders nothing of the new key's
    if held["address"] != address:
        raise HTTPException(409, f"the wallet statement is older than {_WHY}")
    return True


def refuse_older_networks(registry: Any, agent_id: str, networks: list[str], at: str) -> bool:
    """409 when `at` is not later than the held accept-networks list and the list differs. True when the list is the
    held one and `at` is not later: answer 200 and store nothing."""
    held = registry.accepts_networks_statement(agent_id) or {}
    if not held or not _older(str(held.get("at") or ""), at):
        return False
    if sorted(held.get("networks") or []) != sorted(networks):
        raise HTTPException(409, f"the networks statement is older than {_WHY}")
    return True
