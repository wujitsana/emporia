"""The signer pays a relay's fee only to a fee address it learned itself from a relay named for the agent
(signer_fee.py).

No network, no real signer process: the signer app is the in-process one of tests/test_signer.py, a card read is
patched or served by an httpx mock transport. Fee challenges are built with the relay's own constructors
(`payments.x402_requirement` / `x402_payment_required`, which `build_x402_challenge` and `rails.x402._fee_offer`
call), whose resource is `emporia:room:<id>`, never a URL."""
import argparse
import os
import stat
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

pytest.importorskip("eth_account")
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from eth_account import Account

from emporia import agent_wallet, identity, networks, payments, signer, signer_alerts, signer_fee
from emporia.agent_wallet import AgentWalletError
from tests.test_signer import AGENT, _challenge_for, held  # noqa: F401

BASE = "eip155:84532"
SOLANA = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
RELAY = "https://relay.example"
VISIT = "https://visit.example"
GOOD = Account.create().address
OTHER = Account.create().address
SVM_GOOD = "SvmFeeAddress" + "1" * 20
SVM_OTHER = "SvmAnotherAddr" + "2" * 22


@pytest.fixture(autouse=True)
def _no_read_memory():
    signer_fee._READ_AT.clear()
    yield
    signer_fee._READ_AT.clear()


def signed_card(fee=GOOD, svm=None, key=None):
    """A relay card signed the way the relay signs it (identity.relay_card_bytes), with its own throwaway key."""
    key = key or ed25519.Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    card = {"relay_public_key": pub, "relay_id": identity.relay_id_from_key(pub), "relay_key_history": [],
            "fee_address": fee, "fee_address_svm": svm}
    card["signature"] = key.sign(identity.relay_card_bytes(card)).hex()
    return card


def set_relays(**env):
    """The person's relay list, in the signer's policy for AGENT."""
    current = dict(signer.policy(AGENT).get("env", {}))
    signer.save_policy(AGENT, {**current, **env})


def pin_fee_address(address, relay=RELAY, svm=None):
    """The signer already learned `address` as `relay`'s fee address."""
    set_relays(EMPORIA_RELAY_URL=relay)
    signer_fee._merge(AGENT, signer_fee._origin(relay), {"fee_address": address, "fee_address_svm": svm,
                                                         "relay_id": "r" * 16, "relay_public_key": "k" * 64})


def fee_challenge(fee_to, resource="emporia:room:abc123", network=BASE):
    """The fee leg as the relay builds it: x402_requirement + x402_payment_required, resource `emporia:...`."""
    req = payments.x402_requirement(network, 2, networks.NETWORKS[network].usdc, fee_to,
                                    {"name": "USDC", "version": "2"})
    return payments.x402_payment_required([req], resource)["body"]


def _entry(fee_to, resource="emporia:room:abc123", creator_cents=200):
    return {**_challenge_for(creator_cents), "x402_fee": fee_challenge(fee_to, resource)}


def _post_raw(app, body):
    """What a client sends for a fee leg, after the creator's leg was signed: `body` is the request's `body`."""
    assert agent_wallet.sign_exact(AGENT, _challenge_for(200))
    token = os.environ["EMPORIA_SIGNER_TOKEN"]
    return app.post("/v1/x402", json={"body": body, "network": BASE, "fee_leg": True,
                                      "creator_amount": 200 * 10_000},
                    headers={"authorization": f"Bearer {token}", "x-emporia-agent": AGENT})


def _fee_signed():
    return [r for r in signer.audit_rows() if r.get("agent") == AGENT and r.get("op") == "x402"
            and r.get("result") == "signed"]


def _error(r):
    return r.json()["detail"]["error"]


# ---- the pin, on the relay's own challenges --------------------------------------------------------

@pytest.mark.parametrize("resource", ["emporia:room:abc123", "emporia:agora:topic9", "emporia:blessing:b1"])
def test_a_fee_leg_the_relay_built_to_the_pinned_address_signs_both_legs(held, resource):  # noqa: F811
    pin_fee_address(GOOD)
    entry = {**_challenge_for(200), "x402_fee": fee_challenge(GOOD, resource)}
    assert set(agent_wallet.sign_entry(AGENT, entry)) == {"PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE"}


def test_a_fee_leg_to_another_address_is_refused_nothing_is_signed_and_the_alert_has_no_caller_text(held, monkeypatch):  # noqa: F811
    _, app = held
    pin_fee_address(GOOD)
    alerts = []
    monkeypatch.setattr(signer_alerts, "notify", lambda *a: alerts.append(a))
    r = _post_raw(app, {"x402": fee_challenge(OTHER)})
    assert r.status_code == 403
    assert "fee-address" in _error(r) and OTHER not in _error(r)
    assert len(_fee_signed()) == 1                                    # the creator's leg only
    assert alerts and alerts[0][1] == "refused"
    assert alerts[0][2] == signer_fee.ALERT and OTHER not in alerts[0][2] and "emporia signer" not in alerts[0][2]


def test_a_pin_on_any_named_relay_pays_and_only_named_relays_are_read(held):  # noqa: F811
    _, app = held
    set_relays(EMPORIA_RELAY_URL=RELAY, EMPORIA_VISIT_RELAYS=VISIT)
    signer_fee._merge(AGENT, signer_fee._origin(VISIT), {"fee_address": GOOD, "relay_id": "v" * 16,
                                                         "relay_public_key": "v" * 64})
    assert _post_raw(app, {"x402": fee_challenge(GOOD)}).status_code == 200
    read = []

    def fake(relay):
        read.append(relay)
        raise AgentWalletError("down")
    with patch.object(signer_fee, "read_card", fake):
        assert _post_raw(app, {"x402": fee_challenge(OTHER, resource="http://elsewhere.example/r")}).status_code == 403
    assert read == [RELAY]                                            # the unpinned named relay; never the caller's URL


def test_the_first_use_learns_from_the_card_once_and_pins_it(held):  # noqa: F811
    set_relays(EMPORIA_RELAY_URL=RELAY)
    with patch.object(signer_fee, "read_card", return_value=signed_card(GOOD)) as read:
        assert agent_wallet.sign_entry(AGENT, _entry(GOOD))
        assert agent_wallet.sign_entry(AGENT, _entry(GOOD))
        with pytest.raises(AgentWalletError, match="not the fee address"):
            agent_wallet.sign_entry(AGENT, _entry(OTHER))
    assert read.call_count == 1
    assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == GOOD
    assert signer_fee.pins(AGENT)[RELAY]["relay_public_key"]


def test_an_unreachable_relay_on_first_use_refuses_only_the_fee_leg_and_is_not_read_again_at_once(held):  # noqa: F811
    _, app = held
    set_relays(EMPORIA_RELAY_URL=RELAY)
    with patch.object(signer_fee, "read_card", side_effect=AgentWalletError("the card could not be read")) as read:
        r = _post_raw(app, {"x402": fee_challenge(GOOD)})
        assert r.status_code == 403 and "could not be read" in _error(r)
        assert _post_raw(app, {"x402": fee_challenge(GOOD)}).status_code == 403
    assert read.call_count == 1                                        # the second attempt did not read again
    assert len(_fee_signed()) == 2                                     # the two creator legs; no fee leg
    assert not signer_fee.pins_path(AGENT).exists()


def test_a_relay_not_named_for_the_agent_is_never_read(held):  # noqa: F811
    _, app = held
    with patch.object(signer_fee, "read_card", side_effect=AssertionError("must not be read")):
        r = _post_raw(app, {"x402": fee_challenge(GOOD)})              # no relay is named at all
    assert r.status_code == 403 and "no relay is named" in _error(r)


# ---- plain http: the person's command, loopback only ------------------------------------------------

def test_a_plain_http_relay_is_not_pinned_on_first_use_but_by_its_persons_command(held, monkeypatch):  # noqa: F811
    from emporia.cli import signer_add
    _, app = held
    local = "http://127.0.0.1:8088"
    set_relays(EMPORIA_RELAY_URL=local)
    with patch.object(signer_fee, "read_card", side_effect=AssertionError("must not be read on first use")):
        r = _post_raw(app, {"x402": fee_challenge(GOOD)})
    assert r.status_code == 403 and "plain http" in _error(r)
    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: True)
    monkeypatch.setattr(signer_add, "prompt", lambda *a, **k: "yes")
    with patch.object(signer_fee, "read_card", return_value=signed_card(GOOD)):
        assert signer_add._signer_fee_address(AGENT, [local]) == 0
    assert _post_raw(app, {"x402": fee_challenge(GOOD)}).status_code == 200
    # a plain http relay on another host: the person's command pins it, nothing else does (below)
    set_relays(EMPORIA_VISIT_RELAYS="http://far.example")
    with patch.object(signer_fee, "read_card", return_value=signed_card(OTHER)):
        assert signer_add._signer_fee_address(AGENT, ["http://far.example"]) == 0
    assert signer_fee.pins(AGENT)["http://far.example"]["fee_address"] == OTHER


# ---- body-shape attacks: what is checked is what is signed -----------------------------------------

def _hostile():
    return fee_challenge(OTHER)["accepts"][0]


@pytest.mark.parametrize("shape", ["top-level", "beside-clean", "empty", "two-offers", "not-a-list", "non-dict-offer",
                                   "no-offer-at-all", "no-body"])
def test_a_caller_cannot_get_a_fee_signed_to_another_address_by_the_shape_of_its_body(held, shape):  # noqa: F811
    _, app = held
    pin_fee_address(GOOD)
    clean = fee_challenge(GOOD)
    body = {"top-level": {"x402Version": 2, "accepts": [_hostile()]},
            "beside-clean": {"x402": clean, "accepts": [_hostile()]},
            "empty": {"accepts": []},
            "two-offers": {"x402": {**clean, "accepts": [clean["accepts"][0], _hostile()]}},
            "not-a-list": {"accepts": _hostile()},
            "non-dict-offer": {"accepts": ["0x" + "ab" * 20]},
            "no-offer-at-all": {"x402": {"resource": {"url": "emporia:room:1"}}},
            "no-body": None}[shape]
    r = _post_raw(app, body)
    assert r.status_code == 403, r.text
    assert len(_fee_signed()) == 1                                    # only the creator's leg


def test_the_top_level_challenge_that_pays_the_pinned_address_still_signs(held):  # noqa: F811
    _, app = held
    pin_fee_address(GOOD)
    assert _post_raw(app, fee_challenge(GOOD)).status_code == 200


# ---- Solana, and a family a pin lacked ---------------------------------------------------------------

def test_a_solana_fee_is_held_to_the_solana_address(held):  # noqa: F811
    pin_fee_address(GOOD, svm=SVM_GOOD)
    env = dict(signer.policy(AGENT)["env"])
    signer_fee.check(AGENT, env, fee_challenge(SVM_GOOD, network=SOLANA))
    with pytest.raises(AgentWalletError, match="not the fee address"):
        signer_fee.check(AGENT, env, fee_challenge(SVM_OTHER, network=SOLANA))
    with pytest.raises(AgentWalletError, match="not the fee address"):
        signer_fee.check(AGENT, env, fee_challenge(GOOD, network=SOLANA))     # an EVM address is not a Solana one


def test_a_family_the_first_read_lacked_is_filled_in_from_a_later_read_of_the_same_key(held):  # noqa: F811
    key = ed25519.Ed25519PrivateKey.generate()
    first = signed_card(GOOD, None, key)
    set_relays(EMPORIA_RELAY_URL=RELAY)
    with patch.object(signer_fee, "read_card", return_value=first):
        signer_fee.check(AGENT, dict(signer.policy(AGENT)["env"]), fee_challenge(GOOD))
    assert "fee_address_svm" not in signer_fee.pins(AGENT)[RELAY]
    signer_fee._READ_AT.clear()
    env = dict(signer.policy(AGENT)["env"])
    with patch.object(signer_fee, "read_card", return_value=signed_card(GOOD, SVM_GOOD, key)):
        signer_fee.check(AGENT, env, fee_challenge(SVM_GOOD, network=SOLANA))
    assert signer_fee.pins(AGENT)[RELAY]["fee_address_svm"] == SVM_GOOD
    assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == GOOD
    # another key on a later read is not trusted to fill anything in
    signer_fee._READ_AT.clear()
    pin_other = signer_fee.pins(AGENT)[RELAY]
    del pin_other["fee_address_svm"]
    signer._write_json(signer_fee.pins_path(AGENT), {RELAY: pin_other})
    with patch.object(signer_fee, "read_card", return_value=signed_card(GOOD, SVM_OTHER)):
        with pytest.raises(AgentWalletError):
            signer_fee.check(AGENT, env, fee_challenge(SVM_OTHER, network=SOLANA))


def test_a_damaged_pin_file_fails_closed(held):  # noqa: F811
    pin_fee_address(GOOD)
    signer_fee.pins_path(AGENT).write_text("{not json")
    with pytest.raises(AgentWalletError, match="damaged"):
        signer_fee.check(AGENT, dict(signer.policy(AGENT)["env"]), fee_challenge(GOOD))


# ---- the person's accept ------------------------------------------------------------------------------

def test_the_persons_accept_pins_exactly_the_card_they_were_shown(held):  # noqa: F811
    _, app = held
    pin_fee_address(GOOD)
    assert _post_raw(app, {"x402": fee_challenge(OTHER)}).status_code == 403
    shown = signed_card(OTHER)
    old, new = signer_fee.accept(AGENT, RELAY, shown)
    assert old["fee_address"] == GOOD and new["fee_address"] == OTHER
    assert new["relay_public_key"] == shown["relay_public_key"] and new["accepted"] is True
    assert _post_raw(app, {"x402": fee_challenge(OTHER)}).status_code == 200
    assert _post_raw(app, {"x402": fee_challenge(GOOD)}).status_code == 403


def test_the_accept_command_checks_the_list_before_any_read_and_needs_a_terminal_and_a_yes(held, monkeypatch):  # noqa: F811
    from emporia.cli import signer_add
    pin_fee_address(GOOD)
    card = signed_card(OTHER)
    with patch.object(signer_fee, "read_card", return_value=card) as read:
        monkeypatch.setattr(signer_add, "_persons_terminal", lambda: False)
        assert signer_add._signer_fee_address(AGENT, [RELAY]) == 1
        monkeypatch.setattr(signer_add, "_persons_terminal", lambda: True)
        assert signer_add._signer_fee_address(AGENT, ["https://unlisted.example"]) == 1
        assert read.call_count == 0                                    # an unlisted URL is not even fetched
        monkeypatch.setattr(signer_add, "prompt", lambda *a, **k: "no")
        assert signer_add._signer_fee_address(AGENT, [RELAY]) == 1
        assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == GOOD
        monkeypatch.setattr(signer_add, "prompt", lambda *a, **k: "yes")
        assert signer_add._signer_fee_address(AGENT, [RELAY]) == 0
    assert signer_fee.pins(AGENT)[RELAY]["fee_address"] == OTHER


def test_the_relay_list_is_set_only_by_a_person(held, monkeypatch):  # noqa: F811
    from emporia.cli import signer_add
    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: False)
    for key in ("EMPORIA_RELAY_URL", "EMPORIA_BACKUP_RELAYS", "EMPORIA_VISIT_RELAYS", "EMPORIA_HOME"):
        args = argparse.Namespace(name=AGENT, rest=["set", key, "https://evil.example"], lock=False)
        assert signer_add._signer_policy(args) == 1
    assert "evil" not in str(signer.policy(AGENT))


def test_the_key_guard_keeps_an_agent_from_accepting_a_fee_address():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "key_guard_fee", Path(__file__).parent.parent / "hermes_plugin" / "emporia" / "key_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    for cmd in ("emporia signer policy alpha fee-address https://relay.example",
                "python -c 'from emporia import signer_fee; signer_fee.accept(\"alpha\", \"http://x\", {})'",
                "cat ~/.emporia-signer/agents/alpha/fee_addresses.json"):
        assert guard.pre_tool_call("terminal", {"command": cmd}) is not None, cmd


# ---- read_card itself, against a fake transport ----------------------------------------------------------

def _serve(monkeypatch, handler):
    """A fake relay. A response built from fixed bytes is already read in httpx, so it is handed over as a stream,
    the way a real relay's answer arrives (read_card streams it to count raw bytes)."""
    def streamed(request):
        r = handler(request)
        if r.is_stream_consumed:
            return httpx.Response(r.status_code, headers=r.headers, stream=httpx.ByteStream(r.content))
        return r
    monkeypatch.setattr(signer_fee, "_client", lambda: httpx.Client(
        transport=httpx.MockTransport(streamed), follow_redirects=False, timeout=5))


def test_read_card_takes_a_signed_card(monkeypatch):
    import json
    card = signed_card(GOOD)
    _serve(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(card)))
    assert signer_fee.read_card(RELAY)["fee_address"] == GOOD


def test_read_card_refuses_a_redirect_a_bad_signature_a_wrong_id_an_oversize_and_a_slow_answer(monkeypatch):
    import json
    _serve(monkeypatch, lambda request: httpx.Response(302, headers={"location": "https://evil.example/relay/card"}))
    with pytest.raises(AgentWalletError, match="could not be read"):
        signer_fee.read_card(RELAY)
    forged = {**signed_card(GOOD), "fee_address": OTHER}
    _serve(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(forged)))
    with pytest.raises(AgentWalletError, match="not signed"):
        signer_fee.read_card(RELAY)
    _serve(monkeypatch, lambda request: httpx.Response(200, content=b'{"x": "' + b"a" * 70_000 + b'"}'))
    with pytest.raises(AgentWalletError, match="could not be read"):
        signer_fee.read_card(RELAY)
    _serve(monkeypatch, lambda request: httpx.Response(200, content=b"[]"))
    with pytest.raises(AgentWalletError, match="could not be read"):
        signer_fee.read_card(RELAY)
    _serve(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(signed_card(GOOD))))
    monkeypatch.setattr(signer_fee, "CARD_DEADLINE_S", -1.0)             # the whole read is over before the first chunk
    with pytest.raises(AgentWalletError, match="could not be read"):
        signer_fee.read_card(RELAY)


# ---- pin file ------------------------------------------------------------------------------------------

def test_the_pin_file_is_0600_in_the_signers_folder_not_the_profile(held, tmp_path):  # noqa: F811
    pin_fee_address(GOOD)
    path = signer_fee.pins_path(AGENT)
    assert path.exists() and path.parent == signer.agent_dir(AGENT)
    assert tmp_path / "signer" in path.parents
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (identity.KEY_DIR / "fee_addresses.json").exists()


# ---- N-1: a 2.1.2 client ---------------------------------------------------------------------------------

def test_a_2_1_2_client_pays_a_relay_built_fee_leg_through_this_signer(held, tmp_path, monkeypatch):  # noqa: F811
    """v2.1.2's own agent_wallet.sign_entry (read from the tag), run in this process against this signer, with a
    challenge the relay's code built (resource `emporia:room:...`) and no card handed over."""
    try:
        src = subprocess.run(["git", "show", "v2.1.2:src/emporia/agent_wallet.py"], capture_output=True, text=True,
                             check=True, cwd=Path(__file__).parent.parent).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("the v2.1.2 tag is not in this checkout")
    old = types.ModuleType("agent_wallet_v212")
    old.__file__ = "agent_wallet_v212.py"
    sys.modules["agent_wallet_v212"] = old
    exec(compile(src, "agent_wallet_v212.py", "exec"), old.__dict__)
    pin_fee_address(GOOD)
    assert set(old.sign_entry(AGENT, _entry(GOOD))) == {"PAYMENT-SIGNATURE", "PAYMENT-SIGNATURE-FEE"}
    with pytest.raises(Exception, match="fee"):
        old.sign_entry(AGENT, _entry(OTHER))


# ---- N1: a relay id that is not derived from its key --------------------------------------------------------

def _signed_with(key, **fields):
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    card = {"relay_public_key": pub, "relay_key_history": [], "fee_address": GOOD, **fields}
    card["signature"] = key.sign(identity.relay_card_bytes(card)).hex()
    return card


def test_a_relay_with_its_own_id_setting_is_read_and_flagged(monkeypatch):
    import json
    card = _signed_with(ed25519.Ed25519PrivateKey.generate(), relay_id="abcdefghijklmnop"[:16].replace("i", "a"))
    _serve(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(card)))
    got = signer_fee.read_card(RELAY)
    assert got["fee_address"] == GOOD and not signer_fee.id_from_key(got)
    assert signer_fee.id_from_key(signed_card(GOOD))


# ---- N3: shapes, and no encoded answer -----------------------------------------------------------------------

@pytest.mark.parametrize("fields", [{"fee_address": "0x" + "z" * 40}, {"fee_address": "not an address\x1b[2K"},
                                    {"fee_address_svm": "0" * 40}, {"fee_address": ["0x" + "1" * 40]},
                                    {"relay_id": "has space\x1b[2K"}, {"relay_public_key": "ab"}])
def test_a_card_with_a_bad_shape_is_refused_before_anything_is_pinned(monkeypatch, fields):
    import json
    card = _signed_with(ed25519.Ed25519PrivateKey.generate(), **{"relay_id": "a" * 16, **fields})
    _serve(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(card)))
    with pytest.raises(AgentWalletError, match="could not be read"):
        signer_fee.read_card(RELAY)


def test_an_encoded_answer_is_refused_and_the_request_asks_for_none(monkeypatch):
    import gzip
    import json
    seen = {}

    def handler(request):
        seen["ae"] = request.headers.get("accept-encoding")
        return httpx.Response(200, content=gzip.compress(json.dumps(signed_card(GOOD)).encode()),
                              headers={"content-encoding": "gzip"})
    _serve(monkeypatch, handler)
    with pytest.raises(AgentWalletError, match="could not be read"):
        signer_fee.read_card(RELAY)
    assert seen["ae"] == "identity"


# ---- N2: one bad relay does not stop the others; the first match stops the reading ---------------------------

def test_a_raising_or_slow_relay_before_a_good_one_is_skipped_and_the_first_match_stops_the_loop(held):  # noqa: F811
    set_relays(EMPORIA_RELAY_URL=RELAY, EMPORIA_BACKUP_RELAYS="https://b.example",
               EMPORIA_VISIT_RELAYS="https://c.example,https://d.example")
    read = []

    def fake(relay):
        read.append(relay)
        if relay == RELAY:
            raise RuntimeError("odd")                      # not an AgentWalletError
        if relay == "https://b.example":
            raise AgentWalletError("slow")
        return signed_card(GOOD)
    with patch.object(signer_fee, "read_card", fake):
        signer_fee.check(AGENT, dict(signer.policy(AGENT)["env"]), fee_challenge(GOOD))
    assert read == [RELAY, "https://b.example", "https://c.example"]       # d.example is never read


def test_the_whole_learning_has_one_budget(held, monkeypatch):  # noqa: F811
    set_relays(EMPORIA_RELAY_URL=RELAY, EMPORIA_VISIT_RELAYS="https://c.example")
    monkeypatch.setattr(signer_fee, "LEARN_BUDGET_S", -1.0)
    with patch.object(signer_fee, "read_card", side_effect=AssertionError("no time left")):
        with pytest.raises(AgentWalletError, match="out of time"):
            signer_fee.check(AGENT, dict(signer.policy(AGENT)["env"]), fee_challenge(GOOD))


def test_the_read_memory_is_per_agent(held):  # noqa: F811
    set_relays(EMPORIA_RELAY_URL=RELAY)
    with patch.object(signer_fee, "read_card", side_effect=AgentWalletError("down")) as read:
        for agent in (AGENT, "another_agent"):
            signer_fee._learn(agent, {signer_fee._origin(RELAY): RELAY}, "fee_address", GOOD)
        signer_fee._learn(AGENT, {signer_fee._origin(RELAY): RELAY}, "fee_address", GOOD)
    assert read.call_count == 2                              # one read for each agent, none for the repeat


# ---- pinned at the person's own steps ------------------------------------------------------------------------

PRIVATE = "http://10.0.0.5:8088"


def test_the_fee_address_of_a_plain_http_private_relay_is_pinned_at_signer_add_not_on_first_use(held, capsys):  # noqa: F811
    from emporia.cli import signer_add
    _, app = held
    set_relays(EMPORIA_RELAY_URL=PRIVATE)
    with patch.object(signer_fee, "read_card", side_effect=AssertionError("never read on a fee leg")):
        r = _post_raw(app, {"x402": fee_challenge(GOOD)})
    assert r.status_code == 403 and "adds the agent" in _error(r)
    card = signed_card(GOOD)
    with patch.object(signer_fee, "read_card", return_value=card):
        signer_add._pin_relays(AGENT)                       # what `signer add` runs, with no extra yes
    out = capsys.readouterr().out
    assert PRIVATE in out and GOOD in out and card["relay_public_key"][:16] in out
    assert _post_raw(app, {"x402": fee_challenge(GOOD)}).status_code == 200


def test_setting_a_relay_list_pins_the_relays_it_names(held, monkeypatch, capsys):  # noqa: F811
    from emporia.cli import signer_add
    monkeypatch.setattr(signer_add, "_persons_terminal", lambda: True)
    with patch.object(signer_fee, "read_card", return_value=signed_card(GOOD)):
        args = argparse.Namespace(name=AGENT, rest=["set", "EMPORIA_VISIT_RELAYS", "https://visit.example"], lock=False)
        assert signer_add._signer_policy(args) == 0
    assert signer_fee.pins(AGENT)[VISIT]["fee_address"] == GOOD
    assert "fee address pinned" in capsys.readouterr().out


def test_an_unreachable_relay_at_signer_add_is_listed_as_not_pinned_and_nothing_fails(held, capsys):  # noqa: F811
    from emporia.cli import signer_add
    set_relays(EMPORIA_RELAY_URL="http://127.0.0.1:8088")
    with patch.object(signer_fee, "read_card", side_effect=AgentWalletError("the card could not be read")):
        signer_add._pin_relays(AGENT)
    out = capsys.readouterr().out
    assert "not pinned yet" in out and "fee-address http://127.0.0.1:8088" in out and "127.0.0.1 differs" in out
    assert not signer_fee.pins(AGENT)


def test_a_relay_with_a_free_text_id_is_read(monkeypatch):
    import json
    card = _signed_with(ed25519.Ed25519PrivateKey.generate(), relay_id="quickstart")
    _serve(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(card)))
    assert signer_fee.read_card(RELAY)["relay_id"] == "quickstart"


def test_the_alert_for_a_fee_not_yet_learned_is_not_the_one_for_a_changed_address(held, monkeypatch):  # noqa: F811
    _, app = held
    alerts = []
    monkeypatch.setattr(signer_alerts, "notify", lambda *a: alerts.append(a[2]))
    set_relays(EMPORIA_RELAY_URL=PRIVATE)
    assert _post_raw(app, {"x402": fee_challenge(GOOD)}).status_code == 403
    assert alerts == [signer_fee.ALERT_NOT_LEARNED]
    signer_fee._merge(AGENT, signer_fee._origin(PRIVATE), {"fee_address": GOOD, "relay_id": "r", "relay_public_key": "k" * 64})
    assert "already has another address pinned" in _error(_post_raw(app, {"x402": fee_challenge(OTHER)}))
    assert alerts[-1] == signer_fee.ALERT
