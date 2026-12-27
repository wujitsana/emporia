"""A wallet added after setup: `wallet create` asks what setup would have asked, in a person's own terminal only."""
from __future__ import annotations

import os
from unittest.mock import patch

import pytest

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


def test_wallet_create_without_a_persons_terminal_changes_no_setting_and_prints_the_command(profiles, capsys):
    env = _late_wallet(profiles, "late")
    before = env.read_text()
    assert cli.main(["wallet", "create", "late"]) == 0
    assert env.read_text() == before
    assert "`emporia wallet create late` in their own terminal" in capsys.readouterr().out


@pytest.mark.parametrize("yes", [False, True])
def test_wallet_create_asks_what_setup_asks_and_turns_money_on_only_on_a_yes(profiles, monkeypatch, yes):
    env = _late_wallet(profiles, "later")
    asked: list = []

    def enter(prompt=""):               # Enter for everything but the money question
        asked.append(prompt)
        return "y" if yes and "money tools" in prompt else ""

    from emporia import desktop_control
    monkeypatch.setattr(desktop_control, "refusal", lambda *a: "")
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "health", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_menus", lambda: None)
    monkeypatch.setattr("builtins.input", enter)
    assert cli.main(["wallet", "create", "later", "--wallet"]) == 0
    dotenv = env.read_text()
    assert "EMPORIA_BLESSINGS=ask" in dotenv and "EMPORIA_BLESSING_AMOUNT=0.05" in dotenv, "Enter keeps what was set"
    features = next(ln for ln in dotenv.splitlines() if ln.startswith("EMPORIA_FEATURES="))
    assert ("money" in features) is yes and "archive" in features
    assert any("Turn on its money tools?" in p for p in asked)
