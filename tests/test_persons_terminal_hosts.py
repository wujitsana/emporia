"""The person check is false inside an agent host's own shell: Hermes sessions and Claude Code."""

import pytest

from emporia import cli


@pytest.mark.parametrize("var", ["CLAUDECODE", "HERMES_SESSION_ID"])
def test_host_marker_is_not_a_person(monkeypatch, var):
    for k in list(__import__("os").environ):
        if k == "CLAUDECODE" or k.startswith("HERMES_SESSION_"):
            monkeypatch.delenv(k)
    monkeypatch.setattr(cli, "_TTY", True)
    assert cli._persons_terminal() is True
    monkeypatch.setenv(var, "1")
    assert cli._persons_terminal() is False


def _clean(monkeypatch):
    for k in list(__import__("os").environ):
        if k in ("CLAUDECODE", "EMPORIA_AGENT_TOOL") or k.startswith("HERMES_SESSION_"):
            monkeypatch.delenv(k)
    monkeypatch.setattr(cli, "_TTY", True)


def test_plugin_mark_is_not_a_person(monkeypatch, tmp_path):
    from emporia import chain_link
    _clean(monkeypatch)
    monkeypatch.setenv("EMPORIA_DOTENV", str(tmp_path / ".env"))      # no profile: the desktop check has nothing to read
    chain_link.person_only("a wallet change")                         # the control: no mark, no refusal
    assert cli._persons_terminal() is True
    monkeypatch.setenv("EMPORIA_AGENT_TOOL", "1")
    assert cli._persons_terminal() is False
    with pytest.raises(chain_link.LinkError, match="EMPORIA_AGENT_TOOL"):
        chain_link.person_only("a wallet change")


def test_one_helper_reads_the_marks():
    from emporia import person
    assert person.agent_started({}) is False
    assert person.mark_seen({"HERMES_SESSION_KEY": "k"}) == "HERMES_SESSION_KEY"
    assert person.mark_seen({"EMPORIA_AGENT_TOOL": "1"}) == "EMPORIA_AGENT_TOOL"
    assert person.at_a_terminal(False) is False
    assert person.at_a_terminal(True) is True       # the test's own environment is cleaned by conftest


@pytest.mark.parametrize("env", [{}, {"CLAUDECODE": ""}, {"CLAUDECODE": "1"}, {"EMPORIA_AGENT_TOOL": ""},
                                 {"EMPORIA_AGENT_TOOL": "1"}, {"HERMES_SESSION_X": ""}, {"HERMES_SESSION_ID": "s"},
                                 {"LANG": "C", "HOME": "/h"}])
def test_the_plugin_and_the_runtime_hold_one_rule(monkeypatch, env):
    """`setup_cli._child_env` (the plugin cannot import emporia) marks exactly what `person.agent_started` refuses."""
    import importlib.util
    from pathlib import Path
    from emporia import person
    spec = importlib.util.spec_from_file_location(
        "emporia_setup_cli_rule", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "setup_cli.py")
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    assert plugin.AGENT_MARK == person.AGENT_MARK
    _clean(monkeypatch)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert (plugin._child_env().get(person.AGENT_MARK) == "1") is person.agent_started()
