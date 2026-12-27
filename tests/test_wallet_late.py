"""A wallet added after setup: `wallet create` changes no setting of the person's. It prints the commands that do."""
from __future__ import annotations

import os
from unittest.mock import patch


from emporia import cli


def _late_wallet(profiles, name):
    """A profile that chose its features before it had a wallet, as setup leaves one."""
    root, _ = profiles
    with patch.dict(os.environ):
        cli.main(["setup", "agent", name, "--keys", "files"])
    env = root / name / ".env"
    kept = [ln for ln in env.read_text().splitlines() if not ln.startswith(("EMPORIA_FEATURES=", "EMPORIA_BLESSING"))]
    env.write_text("\n".join([*kept, "EMPORIA_FEATURES=archive", "EMPORIA_BLESSINGS=ask", "EMPORIA_BLESSING_AMOUNT=0.05"]) + "\n")
    return env


def test_wallet_create_without_a_terminal_changes_no_setting_and_prints_the_commands(profiles, capsys):
    env = _late_wallet(profiles, "late")
    before = env.read_text()
    assert cli.main(["wallet", "create", "late"]) == 0
    assert env.read_text() == before
    out = capsys.readouterr().out
    assert "`emporia features on money --agent late`" in out and "`emporia setup agent late --blessings own|ask|off" in out


def test_wallet_create_in_a_terminal_that_answers_yes_to_everything_still_changes_neither(profiles, monkeypatch, capsys):
    """An agent with a yes for `wallet create`, its marks cleared and a pseudo-terminal, is at such a terminal."""
    env = _late_wallet(profiles, "later")
    before = env.read_text()
    asked: list = []

    def yes(prompt=""):
        asked.append(prompt)
        return "y" if "[y/N]" in prompt else ""

    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "health", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_menus", lambda: None)
    monkeypatch.setattr("builtins.input", yes)
    capsys.readouterr()
    assert cli.main(["wallet", "create", "later", "--wallet"]) == 0
    kept = ("EMPORIA_FEATURES=", "EMPORIA_BLESSING")
    assert [ln for ln in env.read_text().splitlines() if ln.startswith(kept)] == \
        [ln for ln in before.splitlines() if ln.startswith(kept)]
    assert not [p for p in asked if "money" in p.lower() or "blessing" in p.lower()]
    out = capsys.readouterr().out
    assert "`emporia features on money --agent later`" in out and "emporia setup agent later --blessings" in out


def test_wallet_create_says_nothing_of_money_tools_that_are_already_on(profiles, capsys):
    env = _late_wallet(profiles, "onalready")
    env.write_text(env.read_text().replace("EMPORIA_FEATURES=archive", "EMPORIA_FEATURES=money"))
    capsys.readouterr()
    assert cli.main(["wallet", "create", "onalready"]) == 0
    out = capsys.readouterr().out
    assert "features on money" not in out and "--blessings" in out
