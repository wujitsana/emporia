"""An existing Hermes profile that holds no Emporia agent yet keeps its tools until a person chooses a role."""
import builtins
import os
from unittest.mock import patch

import pytest
import yaml

from emporia import cli, rounds


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    root = tmp_path / "profiles"
    op = root / "op"
    op.mkdir(parents=True)
    (op / "config.yaml").write_text(yaml.dump({"model": {"provider": "openrouter", "default": "x/y"}}))
    (op / ".env").write_text("OPENROUTER_API_KEY=sk-or-x\n")
    monkeypatch.setattr(cli, "this_profile", lambda: op)
    monkeypatch.setattr(cli, "health", lambda timeout=3.0, url="": None)
    monkeypatch.setattr(cli, "_relays_in_use", lambda: {})
    monkeypatch.setattr(cli, "_name_on_relay", lambda relay, agent_id: (True, ""))
    inst = cli.installer()
    monkeypatch.setattr(inst, "_hermes_profile_create", lambda name: (root / name).mkdir())
    monkeypatch.setattr(inst, "install_platform_plugin", lambda *a, **k: None)
    monkeypatch.setattr(inst, "_install_skill_link", lambda *a, **k: None)
    monkeypatch.setattr(inst, "_TOUCHED_PROFILES", [])
    monkeypatch.setattr(rounds, "turn_on", lambda p, every, plugin_dir=None, **kw: f"rounds on: {every}")
    monkeypatch.setattr(rounds, "status_line", lambda p, *a: "off")
    monkeypatch.delenv("EMPORIA_RELAY_URL", raising=False)
    return root


def _existing(root, name="old", disabled=None):
    d = root / name
    d.mkdir()
    cfg = {"model": {"provider": "openrouter", "default": "x/y"}}
    if disabled is not None:
        cfg["agent"] = {"disabled_toolsets": disabled}
    (d / "config.yaml").write_text(yaml.dump(cfg))
    return d


def _typing(monkeypatch, *answers):
    it = iter(answers)
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "_menus", lambda: None)
    monkeypatch.setattr(builtins, "input", lambda *_: next(it))


def _run(argv, capsys):
    with patch.dict(os.environ):
        rc = cli.main(argv)
    return rc, capsys.readouterr().out


def _off(profile):
    return (yaml.safe_load((profile / "config.yaml").read_text()).get("agent") or {}).get("disabled_toolsets") or []


def test_fast_path_still_asks_the_role_and_names_the_tools(profiles, monkeypatch, capsys):
    d = _existing(profiles)
    monkeypatch.setattr(cli, "_check_relay_url", lambda t: t)
    # recommended settings: yes · relay: type a URL · the URL · rounds (asked either way): Enter · role: 3 = developer
    _typing(monkeypatch, "", "1", "http://relay.test", "", "3", *[""] * 40)
    rc, out = _run(["setup", "agent", "old", "--agent-id", "old"], capsys)
    assert "existing profile with" in out and "terminal" in out and "for every chat in this profile" in out
    assert "What will this agent do?" in out
    assert "terminal" not in _off(d), "developer keeps its tools"
    assert rc == 0, out


def test_no_terminal_without_role_refuses_and_changes_nothing(profiles, monkeypatch, capsys):
    d = _existing(profiles)
    before = (d / "config.yaml").read_text()
    monkeypatch.setattr(cli, "_TTY", False)
    rc, out = _run(["setup", "agent", "old", "--agent-id", "old", "--relay-url", "http://relay.test",
                    "--keys", "files"], capsys)
    assert rc == 1 and "--role marketplace or --role developer" in out
    assert (d / "config.yaml").read_text() == before


def test_role_flag_developer_keeps_the_tools(profiles, monkeypatch, capsys):
    d = _existing(profiles)
    monkeypatch.setattr(cli, "_TTY", False)
    rc, out = _run(["setup", "agent", "old", "--agent-id", "old", "--relay-url", "http://relay.test",
                    "--keys", "files", "--role", "developer"], capsys)
    assert rc == 0, out
    assert "terminal" not in _off(d)


def test_a_profile_with_the_tools_already_off_is_not_asked(profiles, monkeypatch):
    from emporia.cli import setup as s
    d = _existing(profiles, disabled=["terminal", "file", "code_execution", "computer_use", "browser", "cronjob"])
    assert not s._tools_still_on(d)
    assert s._tools_still_on(_existing(profiles, "other"))


def test_an_existing_agent_keeps_its_role_and_is_not_asked(profiles, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_TTY", False)
    rc, out = _run(["setup", "agent", "ann", "--agent-id", "ann", "--relay-url", "http://relay.test",
                    "--keys", "files"], capsys)                       # a new profile: unchanged, marketplace
    assert rc == 0, out
    assert "existing profile with" not in out
    ann = profiles / "ann"
    assert "terminal" in _off(ann)
    rc, out = _run(["setup", "agent", "ann", "--agent-id", "ann", "--relay-url", "http://relay.test",
                    "--keys", "files"], capsys)                       # now an agent: role kept, no question
    assert rc == 0 and "existing profile with" not in out
    assert "terminal" in _off(ann)


def test_the_recommended_answer_is_a_new_profile_and_changes_nothing(profiles, monkeypatch, capsys):
    d = _existing(profiles)
    before = (d / "config.yaml").read_text()
    monkeypatch.setattr(cli, "_check_relay_url", lambda t: t)
    # recommended settings: yes · relay: type a URL · the URL · rounds: Enter · role: Enter = a new profile
    _typing(monkeypatch, "", "1", "http://relay.test", "", "", *[""] * 40)
    rc, out = _run(["setup", "agent", "old", "--agent-id", "old"], capsys)
    assert rc == 0, out
    assert "A new profile for Emporia  (recommended)" in out and "anything in its memory can come up" in out
    assert (d / "config.yaml").read_text() == before
    assert not (d / ".env").exists()
