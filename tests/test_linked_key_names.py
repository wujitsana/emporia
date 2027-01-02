"""A key linked by name is saved under a listed name: Hermes hands a plugin no other. A source naming another variable is
said with its fix (the connection, the doctor, `hermes emporia update`), the same in the plugin and the runtime, and no
value is ever shown."""

from __future__ import annotations

import argparse
import importlib
import sys
import types
from pathlib import Path

import pytest
import yaml

from emporia import key_source

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


PACKAGE = "emporia_test_linked"
_package = types.ModuleType(PACKAGE)                 # the plugin's modules, without its `__init__`
_package.__path__ = [str(PLUGIN)]
sys.modules[PACKAGE] = _package


def _load(name: str):
    return importlib.import_module(f"{PACKAGE}.{name}")


env_names = _load("env_names")


def test_the_plugin_and_the_runtime_name_the_same_variables():
    assert {key_source.SOURCE_VARS[what]: name for what, name in key_source.LINKED_KEY_NAMES.items()} == env_names.LINKED
    assert {*key_source.LINKED_KEY_NAMES.values(), *key_source.ENV_KEY_NAMES.values()} == env_names.LINKABLE


def test_every_name_env_may_take_is_declared_secret():
    rows = yaml.safe_load((PLUGIN / "plugin.yaml").read_text(encoding="utf-8"))["optional_env"]
    assert {row["name"] for row in rows if row.get("password") is True} >= env_names.LINKABLE


@pytest.mark.parametrize("ref, shown", [
    ("env:MY_KEY", "env:MY_KEY"),
    (" env: wallet ", "env:wallet"),
    ("env:" + "ab" * 32, "not a variable name"),                          # a key typed where its name goes
    ("env:0x" + "ab" * 32, "not a variable name"),
    ("env:" + "5Kd3" * 22, "not a variable name"),
    ("env:correct horse battery staple", "not a variable name"),
])
def test_an_unlisted_name_is_said_with_its_fix_and_never_a_value(ref, shown):
    values = {"EMPORIA_X402_SOLANA_KEY_SOURCE": ref}
    said = key_source.unlisted_links(values)
    assert said == env_names.unlisted_links(values.get) and len(said) == 1
    assert shown in said[0] and "env:EMPORIA_LINKED_SOLANA_KEY" in said[0]
    if "not a variable" in shown:
        assert ref[4:] not in said[0]


@pytest.mark.parametrize("ref", ["", "cmd:op read op://V/I/key", "env:EMPORIA_LINKED_EVM_KEY", "env:EMPORIA_X402_EVM_PRIVATE_KEY"])
def test_a_listed_name_or_a_command_is_nothing_to_say(ref):
    values = {"EMPORIA_X402_EVM_KEY_SOURCE": ref}
    assert key_source.unlisted_links(values) == env_names.unlisted_links(values.get) == []


def test_update_says_it_before_it_changes_anything(monkeypatch, capsys):
    setup_cli = _load("setup_cli")
    seen = []

    def install(**_kw):
        seen.append(capsys.readouterr().out)
        raise setup_cli.SetupFailed("stop here")
    monkeypatch.setattr(setup_cli, "_setting", {"EMPORIA_IDENTITY_KEY_SOURCE": "env:MY_KEY"}.get)
    monkeypatch.setattr(setup_cli, "runtime", lambda: Path("/nowhere"))
    monkeypatch.setattr(setup_cli, "from_catalog", lambda rt: True)
    monkeypatch.setattr(setup_cli, "_state", lambda rt: None)
    monkeypatch.setattr(setup_cli, "install_runtime", install)
    assert setup_cli.cmd_update(argparse.Namespace(rollback=False)) == 1
    assert "env:MY_KEY" in seen[0] and "EMPORIA_LINKED_IDENTITY_KEY" in seen[0]


def test_a_vaults_plain_settings_go_only_with_a_source_that_names_its_program():
    bridge_env = _load("bridge_env")
    held = {"EMPORIA_IDENTITY_KEY_SOURCE": "cmd:vault kv get x", **{name: f"v-{name}" for name in env_names.VAULT}}
    got = bridge_env.profile_values(set(held), lambda name, default="": held.get(name, default))
    assert set(got) & set(env_names.VAULT) == {"VAULT_ADDR", "VAULT_CACERT", "VAULT_NAMESPACE"}
    held["EMPORIA_IDENTITY_KEY_SOURCE"] = "cmd:cat /k"
    assert not set(bridge_env.profile_values(set(held), lambda name, default="": held.get(name, default))) & set(env_names.VAULT)


def test_only_a_sign_in_key_stops_the_relay_connection():
    values = {"EMPORIA_X402_EVM_KEY_SOURCE": "env:MY_WALLET", "EMPORIA_IDENTITY_KEY_SOURCE": "env:MY_KEY"}
    assert len(env_names.unlisted_links(values.get)) == 2
    (sign_in,) = env_names.unlisted_links(values.get, env_names.SIGN_IN)
    assert "IDENTITY" in sign_in and "does not start" in sign_in
    del values["EMPORIA_IDENTITY_KEY_SOURCE"]
    assert env_names.unlisted_links(values.get, env_names.SIGN_IN) == []
    assert "runs without that wallet key" in env_names.unlisted_links(values.get)[0]
