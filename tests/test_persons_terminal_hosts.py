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
