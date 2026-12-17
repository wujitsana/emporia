"""Catalog rule 11, first review: every `hermes` child the plugin starts gets the allowlisted environment, never the
parent's provider keys. Covers `notices.run_hermes` (and so `rounds_trouble`, reached from the dashboard backend), the
dashboard backend's `hermes cron` calls and the notices job's script."""
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "hermes_plugin" / "emporia"
FAKE_KEYS = {"OPENROUTER_API_KEY": "sk-fake-1", "ANTHROPIC_API_KEY": "sk-fake-2", "HERMES_YOLO_MODE": "1",
             "PYTHONPATH": "/x", "PYTHONHOME": "/y", "EMPORIA_X402_EVM_KEY": "0xfake", "GITHUB_TOKEN": "ghp_fake"}


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _allowed(env: dict) -> bool:
    common = _load("emporia_common_envt", "_common.py")
    return all(k in common.TOOL_ENV or k in common.HERMES_ENV or k.startswith("LC_") for k in env)


@pytest.fixture
def parent_env(monkeypatch):
    for k, v in FAKE_KEYS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("EMPORIA_HERMES_BIN", "/fake/hermes")


def _spy(monkeypatch, mod):
    seen = []

    def run(argv, **kw):
        seen.append(kw.get("env"))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(mod.subprocess, "run", run)
    return seen


def test_notices_children_get_only_the_allowlist(monkeypatch, parent_env, tmp_path):
    notices = _load("emporia_notices_envt", "notices.py")
    seen = _spy(monkeypatch, notices)
    notices.run_hermes(["cron", "list", "--all"], tmp_path)
    notices.rounds_trouble(tmp_path)
    assert seen and all(e is not None and _allowed(e) for e in seen)
    assert not set(FAKE_KEYS) & set(seen[0]) and seen[0]["HERMES_HOME"] == str(tmp_path) and seen[0]["PATH"] == "/usr/bin:/bin"


def test_the_dashboard_backends_hermes_cron_gets_only_the_allowlist(monkeypatch, parent_env):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    spec = importlib.util.spec_from_file_location("emporia_plugin_api_envt", PLUGIN / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    seen = _spy(monkeypatch, api)
    api._hermes_cron("list", "--all")
    assert seen and _allowed(seen[0]) and not set(FAKE_KEYS) & set(seen[0])


def test_the_notices_job_script_passes_only_the_allowlist(monkeypatch, parent_env, tmp_path):
    notices = _load("emporia_notices_envt2", "notices.py")
    text = notices.script_text("/fake/hermes")
    assert "__PASS_ENV__" not in text and "__HERMES__" not in text
    ns = {"__file__": str(tmp_path / "scripts" / "x.py"), "__name__": "not_main"}
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(kw["env"]) or types.SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(Path, "exists", lambda self: True)
    exec(compile(text.replace("\nmain()\n", "\n"), "script", "exec"), ns)
    ns["main"]()
    assert seen and _allowed(seen[0]) and not set(FAKE_KEYS) & set(seen[0])
