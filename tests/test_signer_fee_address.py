"""The signer pays a relay's fee only to the fee address it learned itself (signer_fee.py).

No network, no real signer process: the card read is patched, the signer app is the in-process one of
tests/test_signer.py."""
import os
import stat
from unittest.mock import patch

import pytest

pytest.importorskip("eth_account")
from eth_account import Account

from emporia import agent_wallet, identity, signer, signer_alerts, signer_fee
from emporia.agent_wallet import AgentWalletError
from tests.test_signer import AGENT, _challenge_for, held  # noqa: F401

BASE = "eip155:84532"
RELAY = "http://relay"
GOOD = Account.create().address
OTHER = Account.create().address


def set_relays(**env):
    """The person's relay list, in the signer's policy for AGENT."""
    current = dict(signer.policy(AGENT).get("env", {}))
    signer.save_policy(AGENT, {**current, **env})


def pin_fee_address(address, relay=RELAY):
    """The signer already learned `address` as `relay`'s fee address."""
    set_relays(EMPORIA_RELAY_URL=relay)
    signer_fee._pin(AGENT, relay, {"fee_address": address, "relay_id": "r" * 16})


def _entry(fee_to, resource="http://relay/r", creator_cents=200):
    body = _challenge_for(creator_cents)
    fee = {"x402Version": 2, "resource": {"url": resource}, "accepts": [dict(
        body["x402"]["accepts"][0], amount=str(2 * 10_000), payTo=fee_to)]}
    return {**body, "x402_fee": fee}


def _post_fee(app, fee_to, resource="http://relay/r"):
    """What a 2.1.2 client sends for a fee leg: the same body as agent_wallet.sign_entry makes today."""
    creator = agent_wallet.sign_exact(AGENT, _challenge_for(200))
    assert creator
    fee = _entry(fee_to, resource)["x402_fee"]
    token = os.environ["EMPORIA_SIGNER_TOKEN"]
    return app.post("/v1/x402", json={"body": {"x402": fee}, "network": BASE, "fee_leg": True,
                                      "creator_amount": 200 * 10_000},
                    headers={"authorization": f"Bearer {token}", "x-emporia-agent": AGENT})


def _fee_signed():
    return [r for r in signer.audit_rows() if r.get("agent") == AGENT and r.get("op") == "x402"
            and r.get("result") == "signed"]


def test_a_fee_leg_to_the_pinned_address_signs_both_legs(held):  # noqa: F811
    pin_fee_address(GOOD)
    headers = agent_wallet.sign_entry(AGENT, _entry(GOOD))
    assert set(headers) == {"PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE"}


def test_a_fee_leg_to_another_address_is_refused_and_nothing_is_signed(held, monkeypatch):  # noqa: F811
    _, app = held
    pin_fee_address(GOOD)
    alerts = []
    monkeypatch.setattr(signer_alerts, "notify", lambda *a: alerts.append(a))
    r = _post_fee(app, OTHER)
    assert r.status_code == 403
    why = r.json()["detail"]["error"]
    assert "fee address" in why and f"emporia signer policy {AGENT} fee-address {RELAY}" in why
    assert len(_fee_signed()) == 1                        # the creator's leg only: the fee leg was never signed
    assert alerts and alerts[0][1] == "refused"           # and the person is told through the signer's own alerts


def test_a_first_use_read_from_a_relay_not_in_the_policy_is_refused(held):  # noqa: F811
    _, app = held
    set_relays(EMPORIA_RELAY_URL=RELAY)
    with patch.object(signer_fee, "read_card", side_effect=AssertionError("must not be read")):
        r = _post_fee(app, GOOD, resource="http://elsewhere.example/r")
    assert r.status_code == 403 and "not one of this agent's relays" in r.json()["detail"]["error"]
    assert not signer_fee.pins_path(AGENT).exists()


def test_an_unreachable_relay_on_first_use_refuses_only_the_fee_leg(held):  # noqa: F811
    _, app = held
    set_relays(EMPORIA_RELAY_URL=RELAY)
    down = AgentWalletError("not paid: this signer could not read http://relay's card to learn its fee address")
    with patch.object(signer_fee, "read_card", side_effect=down):
        r = _post_fee(app, GOOD)                          # _post_fee signs the creator's leg first, and that works
    assert r.status_code == 403 and "learn its fee address" in r.json()["detail"]["error"]
    assert len(_fee_signed()) == 1
    assert not signer_fee.pins_path(AGENT).exists()       # nothing pinned from a failed read


def test_the_first_fee_is_pinned_from_the_relays_own_card_and_read_once(held):  # noqa: F811
    set_relays(EMPORIA_RELAY_URL=RELAY, EMPORIA_VISIT_RELAYS="http://visit.example")
    card = {"fee_address": GOOD, "relay_id": "r" * 16}
    with patch.object(signer_fee, "read_card", return_value=card) as read:
        assert agent_wallet.sign_entry(AGENT, _entry(GOOD))
        assert agent_wallet.sign_entry(AGENT, _entry(GOOD))
    assert read.call_count == 1
    assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == GOOD
    # a card that names another address than the leg does: refused on that very first use
    with patch.object(signer_fee, "read_card", return_value={"fee_address": GOOD}):
        with pytest.raises(AgentWalletError, match="fee address"):
            agent_wallet.sign_entry(AGENT, _entry(OTHER, resource="http://visit.example/r"))


def test_the_persons_accept_updates_the_pin(held):  # noqa: F811
    _, app = held
    pin_fee_address(GOOD)
    assert _post_fee(app, OTHER).status_code == 403
    with patch.object(signer_fee, "read_card", return_value={"fee_address": OTHER, "relay_id": "r" * 16}):
        old, new = signer_fee.accept(AGENT, RELAY)
        with pytest.raises(AgentWalletError, match="not one of"):
            signer_fee.accept(AGENT, "http://not-listed.example")
    assert old["fee_address"] == GOOD and new["fee_address"] == OTHER
    assert _post_fee(app, OTHER).status_code == 200
    assert _post_fee(app, GOOD).status_code == 403


def test_the_accept_command_is_a_persons_and_asks_for_a_yes(held, monkeypatch, capsys):  # noqa: F811
    from emporia.cli import signer_add
    pin_fee_address(GOOD)
    card = {"fee_address": OTHER, "relay_id": "r" * 16}
    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: False)
    with patch.object(signer_fee, "read_card", return_value=card):
        assert signer_add._signer_fee_address(AGENT, [RELAY]) == 1
        assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == GOOD
        monkeypatch.setattr(signer_add, "_persons_terminal", lambda: True)
        monkeypatch.setattr(signer_add, "prompt", lambda *a, **k: "no")
        assert signer_add._signer_fee_address(AGENT, [RELAY]) == 1
        assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == GOOD
        monkeypatch.setattr(signer_add, "prompt", lambda *a, **k: "yes")
        assert signer_add._signer_fee_address(AGENT, [RELAY]) == 0
    assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == OTHER
    assert "pinned" in capsys.readouterr().out


def test_the_key_guard_keeps_an_agent_from_accepting_a_fee_address():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "key_guard_fee", Path(__file__).parent.parent / "hermes_plugin" / "emporia" / "key_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    for cmd in ("emporia signer policy alpha fee-address https://relay.example",
                "python -c 'from emporia import signer_fee; signer_fee.accept(\"alpha\", \"http://x\")'",
                "cat ~/.emporia-signer/agents/alpha/fee_addresses.json"):
        assert guard.pre_tool_call("terminal", {"command": cmd}) is not None, cmd


def test_a_2_1_2_client_pays_normally_because_the_signer_reads_the_card_itself(held):  # noqa: F811
    """v2.1.2's sign_entry sends {body: {x402: fee}, network, fee_leg, creator_amount} and no card (the same wire
    shape as now); the signer's own pin answers."""
    _, app = held
    pin_fee_address(GOOD)
    r = _post_fee(app, GOOD)
    assert r.status_code == 200 and r.json()["header"]


def test_the_pin_file_is_0600_in_the_signers_folder_not_the_profile(held, tmp_path):  # noqa: F811
    pin_fee_address(GOOD)
    path = signer_fee.pins_path(AGENT)
    assert path.exists() and path.parent == signer.agent_dir(AGENT)
    assert signer.signer_dir() in path.parents
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (identity.KEY_DIR / "fee_addresses.json").exists()
    assert tmp_path / "signer" in path.parents
