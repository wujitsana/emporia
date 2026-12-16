"""A relay started from a Hermes profile reads that profile's settings (N-1: 2.1.2 found the file by where the code sat).

The relay's settings are written to `<this profile>/.env` by `relay config set`, `relay games`, `relay seed` and
`setup --relay local` (`relay_host._relay_env_path`). Since the walk from the code's location became a developer's switch
(`config.load_profile_dotenv`), every start names that file for the relay child (`cli.relay._relay_child_env`): the
plugin's `relay start|restart`, the bridge's restart after a reboot, and a start from a shell.

The profile here has no `config.yaml`, so its `.env` is read as a file (no Hermes in the suite); beside a `config.yaml`
the same read goes through Hermes (`emporia.profile_env`, catalog rule 11).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from emporia.cli import relay, relay_config, relay_host

ROOT = Path(__file__).resolve().parents[1]
READS = "import os, emporia.config; print(os.environ.get('EMPORIA_SEASON', '') + '|' + os.environ.get('EMPORIA_GAMES', ''))"


@pytest.fixture
def started(tmp_path, monkeypatch):
    """A profile at tmp_path/profile whose relay is "started" by a stand-in child: (the profile, what each start was given)."""
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setattr(relay_host, "this_profile", lambda: profile)
    monkeypatch.setattr(relay, "_relay_files", lambda: (tmp_path / "emporia-relay.pid", tmp_path / ".relay.log"))
    state = {"up": False, "envs": []}
    monkeypatch.setattr(relay, "health", lambda timeout=3.0, url="": {"status": "ok"} if state["up"] else None)

    class Child:
        pid = 999999999

        def __init__(self, argv, env=None, **_kw):
            state["envs"].append(env)
            state["up"] = True

        def poll(self):
            return None
    # only the relay module's own name: the real subprocess (used below to read the settings) is left alone
    monkeypatch.setattr(relay, "subprocess", types.SimpleNamespace(Popen=Child, DEVNULL=subprocess.DEVNULL))
    for name in ("EMPORIA_DOTENV", "EMPORIA_HANDED_NAMES", "EMPORIA_SEASON", "EMPORIA_GAMES"):
        monkeypatch.delenv(name, raising=False)
    return profile, state


def _set(name: str, value: str) -> None:
    assert relay_config.cmd_relay_config(argparse.Namespace(url="set", names=[name, value], dir="")) == 0


def _child_reads(env: dict) -> str:
    """What a new process with the relay child's environment holds once the settings are loaded, as the relay loads them."""
    out = subprocess.run([sys.executable, "-c", READS], env={**env, "PYTHONPATH": str(ROOT / "src")}, capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_a_relay_config_set_value_is_what_the_restarted_relay_reads(started, monkeypatch):
    profile, state = started
    _set("EMPORIA_SEASON", "season-7")
    _set("EMPORIA_GAMES", "default,cv-auction")
    # the plugin's command: it holds the agent's values by name and EMPORIA_NO_DOTENV=1, and the relay gets neither
    monkeypatch.setenv("EMPORIA_HANDED_NAMES", "EMPORIA_KEYS_DIR,EMPORIA_SEASON")
    monkeypatch.setenv("EMPORIA_KEYS_DIR", "/agent/keys")
    monkeypatch.setenv("EMPORIA_SEASON", "the-agents-own")
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.setenv("EMPORIA_DOTENV", str(profile / "another.env"))
    assert relay.cmd_relay(argparse.Namespace(action="start", lines=40)) == 0
    env = state["envs"][0]
    assert env["EMPORIA_DOTENV"] == str(profile / ".env")
    assert "EMPORIA_KEYS_DIR" not in env and "EMPORIA_NO_DOTENV" not in env and "EMPORIA_SEASON" not in env
    assert _child_reads(env) == "season-7|default,cv-auction"
    # changed and started again: the new value
    _set("EMPORIA_GAMES", "default,two-thirds")
    state["up"] = False
    assert relay._start_relay(relay._relay_start_env()) == 0
    assert _child_reads(state["envs"][1]) == "season-7|default,two-thirds"


def test_the_bridges_restart_names_the_same_file(started, tmp_path, monkeypatch):
    profile, state = started
    _set("EMPORIA_SEASON", "season-7")
    pid_file = tmp_path / "emporia-relay.pid"
    pid_file.write_text("999999999")                      # left by a relay that died with the container
    pid_file.with_suffix(".url").write_text("http://127.0.0.1:8088")
    monkeypatch.setenv("EMPORIA_HANDED_NAMES", "EMPORIA_KEYS_DIR,VAULT_ADDR")
    monkeypatch.setenv("EMPORIA_KEYS_DIR", "/agent/keys")
    monkeypatch.setenv("VAULT_ADDR", "https://vault.alpha")
    monkeypatch.setenv("EMPORIA_DOTENV", str(profile / "agent.env"))
    assert relay.ensure_local_relay("http://localhost:8088") == "started"
    env = state["envs"][0]
    assert [k for k in env if k.startswith("EMPORIA_") and k != "EMPORIA_RELAY_LOG"] == ["EMPORIA_DOTENV"] and env["EMPORIA_DOTENV"] == str(profile / ".env")
    assert "VAULT_ADDR" not in env
    assert _child_reads(env).startswith("season-7|")


def test_from_a_shell_a_persons_own_file_is_kept_and_no_profile_adds_nothing(started, monkeypatch):
    profile, state = started
    assert relay._start_relay(relay._relay_start_env()) == 0          # a shell: everything inherited, and the file named
    assert state["envs"][0]["EMPORIA_DOTENV"] == str(profile / ".env") and state["envs"][0]["PATH"] == os.environ["PATH"]
    monkeypatch.setenv("EMPORIA_DOTENV", "/somewhere/else.env")
    state["up"] = False
    assert relay._start_relay(relay._relay_start_env()) == 0
    assert state["envs"][1]["EMPORIA_DOTENV"] == "/somewhere/else.env"
    monkeypatch.delenv("EMPORIA_DOTENV")
    monkeypatch.setattr(relay_host, "this_profile", lambda: None)      # a checkout outside Hermes: as before
    state["up"] = False
    assert relay._start_relay(relay._relay_start_env()) == 0
    assert {k: v for k, v in state["envs"][2].items() if k != "EMPORIA_RELAY_LOG"} == dict(os.environ)   # only the log path added
