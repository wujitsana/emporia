"""`emporia.cli` is a package behind one facade: a name patched on it reaches every module that calls it."""
import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from emporia import cli

ROOT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "EMPORIA_NO_DOTENV": "1"}
MODULES = [importlib.import_module(f"emporia.cli.{name}") for name in cli._MODULES]


def test_a_patch_on_the_facade_reaches_every_module_that_holds_the_name(monkeypatch):
    holders = [m for m in MODULES if "health" in vars(m)]
    assert len(holders) > 3                      # defined in common, imported by the commands that call it
    sentinel = object()
    monkeypatch.setattr(cli, "health", sentinel)
    assert all(vars(m)["health"] is sentinel for m in holders) and cli.health is sentinel
    monkeypatch.undo()
    assert all(vars(m)["health"] is not sentinel for m in holders) and cli.health is not sentinel


def test_a_patch_reaches_the_caller_in_another_module(monkeypatch):
    # `_agent_to_change` is called from the commands of other modules; the patch must change what they see
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    assert cli.signer.cmd_signer.__globals__["_persons_terminal"]() is True
    monkeypatch.setattr(cli, "_persons_terminal", lambda: False)
    assert cli.signer.cmd_signer.__globals__["_persons_terminal"]() is False


def test_a_name_no_module_holds_is_set_in_all_and_removed_from_all(monkeypatch):
    monkeypatch.setattr(cli, "input", lambda *_a: "y", raising=False)   # the builtin, as a module global
    assert all(vars(m)["input"]("?") == "y" for m in MODULES)
    monkeypatch.undo()
    assert not any("input" in vars(m) for m in MODULES)


def test_the_tty_switch_reaches_every_module(monkeypatch):
    monkeypatch.setattr(cli, "_TTY", False)
    cli._set_tty(True)
    try:
        assert all(vars(m)["_TTY"] is True for m in MODULES if "_TTY" in vars(m))
    finally:
        cli._set_tty(False)


def test_every_module_imports_first_without_the_others():
    for name in cli._MODULES:
        out = subprocess.run([sys.executable, "-c", f"import emporia.cli.{name}"], capture_output=True, text=True, env=ENV)
        assert out.returncode == 0, (name, out.stderr[-300:])


@pytest.mark.parametrize("name", ["--help", "--version"])
def test_python_dash_m_emporia_cli_runs(name):
    out = subprocess.run([sys.executable, "-m", "emporia.cli", name], capture_output=True, text=True, env=ENV)
    assert out.returncode == 0 and "emporia" in out.stdout
