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


def test_plugin_mark_is_not_a_person(monkeypatch):
    for k in list(__import__("os").environ):
        if k == "CLAUDECODE" or k.startswith("HERMES_SESSION_"):
            monkeypatch.delenv(k)
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setenv("EMPORIA_AGENT_TOOL", "1")
    assert cli._persons_terminal() is False
    from emporia import chain_link
    with pytest.raises(chain_link.LinkError):
        chain_link.person_only("a wallet change")


def test_one_helper_reads_the_marks():
    from emporia import person
    assert person.agent_started({}) is False
    assert person.agent_started({"HERMES_SESSION_KEY": "k"}) and person.agent_started({"EMPORIA_AGENT_TOOL": "1"})
    assert person.at_a_terminal(True) is not person.agent_started()
    assert person.at_a_terminal(False) is False
