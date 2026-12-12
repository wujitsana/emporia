"""O11: a wallet statement older than the held one is dropped only when the held one was signed under the agent's
current key. After a key change the held statement's `at` orders nothing of the new key's."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import signed_wallet_body
from emporia import identity, wire
from emporia.relay_server import AGENT_REGISTRY, app
from emporia import relay_state

EVM = "0x" + "ab" * 20


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51831))


def _agent(client, name):
    client.post("/agents/register", json={"agent_id": name, "public_key_hex": identity.get_public_key_hex(name)})
    return name


def _hold(agent, address, at, key_profile):
    """A wallet statement held with `at`, signed as `key_profile` (another name's key stands in for an old key)."""
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        sid = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent,)).fetchone()["stable_id"]
    sig = identity.sign(wire.signed_payout_wallet_payload(sid, "evm", address, at), key_profile)
    AGENT_REGISTRY.set_x402_pay_to(agent, "evm", address, {"at": at, "signature": sig})


def _held_at(agent):
    return AGENT_REGISTRY.payee_statement(agent)["wallets"]["evm"]["at"]


def test_a_same_wallet_statement_replaces_one_held_under_an_old_key_even_with_an_older_at(client):
    """Fails without the fix: the new statement was dropped (200, nothing stored) and the old-key one stayed."""
    a, old = _agent(client, "o11_now"), _agent(client, "o11_old")
    _hold(a, EVM, (datetime.now(UTC) + timedelta(minutes=5)).isoformat(), key_profile=old)
    body = signed_wallet_body(a, "evm", EVM)
    assert client.post(f"/agents/{a}/x402-wallet", json=body, headers={"x-emporia-agent-id": a}).status_code == 200
    assert _held_at(a) == body["at"]


def test_a_wallet_statement_held_under_the_current_key_still_orders_later_ones(client):
    a = _agent(client, "o11_same")
    first = signed_wallet_body(a, "evm", EVM)
    later = signed_wallet_body(a, "evm", EVM)
    hdr = {"x-emporia-agent-id": a}
    assert client.post(f"/agents/{a}/x402-wallet", json=later, headers=hdr).status_code == 200
    assert client.post(f"/agents/{a}/x402-wallet", json=first, headers=hdr).status_code == 200
    assert _held_at(a) == later["at"]                                    # the older one stored nothing
    other = signed_wallet_body(a, "evm", "0x" + "cd" * 20)               # a different address, but newer than both: fine
    assert client.post(f"/agents/{a}/x402-wallet", json=other, headers=hdr).status_code == 200
    older_other = {**signed_wallet_body(a, "evm", EVM)}
    older_other["at"] = first["at"]
    older_other["signature"] = first["signature"]
    assert client.post(f"/agents/{a}/x402-wallet", json=older_other, headers=hdr).status_code == 409
