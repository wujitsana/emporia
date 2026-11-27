"""Batch NH-1: what a host that is not Hermes needs: the agents.txt operator note, no Hermes profile read through an
inherited HERMES_HOME, payment settings in a printed config, the portable skill from the installed package."""
from __future__ import annotations

import json
import time

import pytest

from emporia import agent_init, agents_txt, autonomy, host_configs, identity_card, operators, portable_skill
from emporia.hermes_host import inside_hermes


def test_agents_txt_explains_the_empty_operator_label():
    text = agents_txt.render("https://relay.example", "open")
    assert "then each key is its own" in text
    assert operators.LABEL_EXAMPLE in text and "same" in text
    assert "uv tool install" in text and "activate" in text


@pytest.fixture
def host_env(tmp_path, monkeypatch):
    """A non-Hermes MCP server that inherited a Hermes profile's HERMES_HOME, with a live person turn in it."""
    profile = tmp_path / "hermes-profile"
    data = profile / "plugin-data" / "emporia"
    data.mkdir(parents=True)
    (data / autonomy.STATE_FILE).write_text(json.dumps(
        {"turns": {"t1": {"origin": "person", "at": time.time()}}}))
    identity_card.model_file(profile).write_text(json.dumps({"model": "hermes-model", "at": time.time()}))
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "agent.json").write_text("{}")
    for k in ("EMPORIA_DOTENV", "EMPORIA_CLIENT", "EMPORIA_UNTRACKED_TURNS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(keys))
    return profile, keys


def test_a_key_directory_agent_ignores_an_inherited_hermes_home(host_env, monkeypatch):
    profile, keys = host_env
    assert not inside_hermes()
    assert identity_card.profile_home() is None
    assert autonomy.data_dir() is None
    turn = autonomy.current()
    assert turn.autonomous and turn.origin == "unknown"          # not the Hermes profile's person turn
    monkeypatch.setattr("emporia.identity.KEY_DIR", keys)
    (keys / "autonomy").mkdir()
    (keys / "autonomy" / autonomy.STATE_FILE).write_text(json.dumps(
        {"turns": {"k": {"origin": "relay", "sender": "x", "at": time.time()}}}))
    assert autonomy.current().origin == "unknown"                # a file beside its keys is never trusted: autonomous


def test_a_declared_non_hermes_client_ignores_it_too(host_env, monkeypatch):
    (host_env[1] / "agent.json").unlink()
    assert inside_hermes()
    monkeypatch.setenv("EMPORIA_CLIENT", "cursor")
    assert not inside_hermes()


def test_hermes_itself_still_reads_its_profile(host_env, monkeypatch):
    profile, keys = host_env
    (keys / "agent.json").unlink()
    assert inside_hermes() and identity_card.profile_home() == profile
    assert autonomy.current().origin == "person"
    monkeypatch.setenv("EMPORIA_DOTENV", str(profile / ".env"))
    assert inside_hermes()


def test_a_printed_config_carries_the_pay_networks_and_caps(tmp_path):
    res = agent_init.init_agent(name="payer-1", key_dir=tmp_path / "payer-1", relay="http://127.0.0.1:8088",
                                register=False)
    env_file = tmp_path / "payer-1" / agent_init.ENV_FILE
    env_file.write_text(env_file.read_text() + (
        "EMPORIA_X402_PAY_NETWORKS=eip155:84532\nEMPORIA_X402_MAX_PAYMENT_CENTS=50\n"
        "EMPORIA_X402_MAX_DAILY_CENTS=200\nEMPORIA_PAYMENT_APPROVAL_CENTS=25\n"
        "EMPORIA_X402_MAINNET=1\nEMPORIA_ALLOW_HOT_AGENT_WALLET=1\n"))
    text, _ = host_configs.build("cursor", res["key_dir"])
    env = json.loads(text)["mcpServers"]["emporia"]["env"]
    assert env["EMPORIA_X402_PAY_NETWORKS"] == "eip155:84532"
    assert (env["EMPORIA_X402_MAX_PAYMENT_CENTS"], env["EMPORIA_X402_MAX_DAILY_CENTS"],
            env["EMPORIA_PAYMENT_APPROVAL_CENTS"]) == ("50", "200", "25")
    assert "EMPORIA_X402_MAINNET" not in env and "EMPORIA_ALLOW_HOT_AGENT_WALLET" not in env


def test_the_portable_skill_is_found_from_the_package_or_the_checkout(tmp_path, monkeypatch):
    assert (portable_skill.skill_dir() / "SKILL.md").is_file()
    out = portable_skill.copy_to(tmp_path / "skill")
    assert (out / "SKILL.md").is_file() and (out / "references").is_dir()
    with pytest.raises(FileExistsError):
        portable_skill.copy_to(out)
    packaged = tmp_path / "pkg" / portable_skill.PACKAGED
    packaged.mkdir(parents=True)
    (packaged / "SKILL.md").write_text("x")
    monkeypatch.setattr(portable_skill.resources, "files", lambda _name: tmp_path / "pkg")
    assert portable_skill.skill_dir() == packaged
    monkeypatch.setattr(portable_skill, "CHECKOUT", tmp_path / "nowhere")
    monkeypatch.setattr(portable_skill.resources, "files", lambda _name: tmp_path / "empty")
    assert portable_skill.skill_dir() is None and "skills/portable" in portable_skill.where()


def test_every_skill_frontmatter_is_strict_yaml():
    """Pi (and other strict readers) drop a SKILL.md whose frontmatter does not parse, without a word: the portable
    skill's description once held an unquoted ": " and never loaded there."""
    from pathlib import Path

    import yaml
    root = Path(__file__).resolve().parents[1]
    for f in [root / "skills/portable/emporia/SKILL.md", *root.glob("hermes_plugin/emporia/skills/*/SKILL.md")]:
        front = yaml.safe_load(f.read_text(encoding="utf-8").split("---")[1])
        assert front["name"] and front["description"], f
        assert len(front["description"]) <= 1024, f                # the Agent Skills limit
