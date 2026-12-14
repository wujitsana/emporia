"""The suite never changes the machine's real Hermes (conftest `_no_real_hermes_changes`).

12-14: idle gateway entries (shop, nifty-juniper, still-whale, joyful-clover) appeared in the container's real supervisor, with
logs under /opt/data/logs/gateways/, from tests and builders that reached `hermes profile create` / `gateway install` through the
real `hermes` on PATH. A test that does fails; a stand-in `hermes` in a temporary folder and the read-only verbs run as before."""
from __future__ import annotations

import subprocess
import tempfile

import pytest

from conftest import real_hermes_verb


def _fake(tmp_path):
    exe = tmp_path / "bin" / "hermes"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    return str(exe)


def test_a_stand_in_hermes_in_a_temporary_folder_runs_everything(tmp_path):
    exe = _fake(tmp_path)
    assert real_hermes_verb([exe, "gateway", "install"]) is None
    subprocess.run([exe, "profile", "create", "shop", "--no-skills"], check=True)


def test_the_verbs_that_change_hermes_are_caught_through_a_hermes_that_is_not_a_stand_in(tmp_path, monkeypatch):
    exe = _fake(tmp_path)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/nonexistent-tmp")          # now `exe` is a "real" one
    for argv, verb in (([exe, "gateway", "install"], ("gateway", "install")),
                       ([exe, "-p", "shop", "gateway", "start"], ("gateway", "start")),
                       ([exe, "profile", "create", "shop", "--no-skills"], ("profile", "create")),
                       ([exe, "--profile", "x", "plugins", "install", "emporia", "--enable"], ("plugins", "install")),
                       ([exe, "emporia", "setup", "--here"], ("emporia", "setup"))):
        assert real_hermes_verb(argv) == verb, argv
    for argv in ([exe, "gateway", "status"], [exe, "profile", "show", "shop"], [exe, "-p", "shop", "emporia", "status"],
                 [exe, "--version"], ["/nonexistent/emporia-suite/hermes", "gateway", "install"], ["python3", "gateway", "install"]):
        assert real_hermes_verb(argv) is None, argv
    with pytest.raises(pytest.fail.Exception, match="real supervisor"):
        subprocess.run([exe, "gateway", "install"])
