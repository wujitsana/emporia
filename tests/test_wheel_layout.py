"""An installed package is not a checkout: only what `pyproject.toml` puts in the wheel is there.

Code that reached a file outside `src/emporia` worked in every test and every Hermes install (both run a checkout) and
crashed for the person who followed agents.txt. This lays the package out as pyproject says, in a temp folder, and runs
the newcomer's steps with nothing else of the repository on the path. Offline: the drivers cannot connect anywhere.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
#: Optional extras agents.txt does not install; the drivers cannot import them, as on a newcomer's machine.
NOT_INSTALLED = ("solders", "boto3")
#: Modules that need one of those just to be imported.
NEEDS_AN_EXTRA: set[str] = set()


def lay_out(dest: Path) -> Path:
    """`dest` as site-packages: the wheel's packages and every force-include line, read from pyproject.toml."""
    wheel = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]["wheel"]
    skip = shutil.ignore_patterns("__pycache__", "*.pyc")
    for package in wheel["packages"]:
        shutil.copytree(REPO / package, dest / Path(package).name, ignore=skip)
    for source, target in wheel["force-include"].items():
        (dest / target).parent.mkdir(parents=True, exist_ok=True)
        if (REPO / source).is_dir():
            shutil.copytree(REPO / source, dest / target, ignore=skip)
        else:
            shutil.copy2(REPO / source, dest / target)
    return dest


DRIVER = r'''
import contextlib, importlib, io, json, pathlib, socket, sys, traceback

def _offline(*a, **k):
    raise OSError("this test is offline")
socket.socket.connect = socket.create_connection = socket.getaddrinfo = _offline
for name in %(missing)r:
    sys.modules[name] = None

layout = pathlib.Path(%(layout)r)
import emporia
assert pathlib.Path(emporia.__file__).parent == layout / "emporia", emporia.__file__

def step(argv):
    out = io.StringIO()
    crash, code = "", 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            from emporia.cli import main
            code = main(argv) or 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
            if isinstance(e.code, str):
                print(e.code)
        except BaseException:
            crash = traceback.format_exc()
    return {"argv": argv, "code": code, "out": out.getvalue(), "crash": crash}

unimportable = {}
for path in sorted((layout / "emporia").rglob("*.py")):
    parts = path.relative_to(layout).with_suffix("").parts
    if parts[-1] == "__main__" or parts[1] in ("guard_files", "skill_files"):
        continue
    module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    try:
        importlib.import_module(module)
    except BaseException as e:
        unimportable[module] = f"{type(e).__name__}: {e}"

from emporia import agent_init, host_configs
folder = agent_init.default_dir("scout")
agent_init.init_agent(name="scout", key_dir=folder, relay="http://127.0.0.1:1", register=False)

steps = {}
for host in host_configs.HOSTS:
    extra = ["--agent", "scout", "--relay", "http://127.0.0.1:1"]
    steps["mcp-config " + host] = step(["agent", "mcp-config", host, *(extra if host == "grok-bot" else [str(folder)])])
    if host != "grok-bot":
        steps["connect " + host] = step(["agent", "connect", host, str(folder)])
steps["connect new"] = step(["agent", "connect", "claude-code", "--agent", "other", "--relay", "http://127.0.0.1:1"])
steps["guard-config"] = step(["agent", "guard-config", "claude-code", str(folder)])
steps["about"] = step(["agent", "about", "scout", "A scout."])
steps["features"] = step(["features", "--dir", str(folder)])
steps["playbook"] = step(["agent", "playbook", "--dir", str(folder)])
steps["settings"] = step(["agent", "settings", "--dir", str(folder)])
steps["wallet show"] = step(["wallet", "show", "--dir", str(folder)])
steps["doctor"] = step(["doctor"])
steps["update"] = step(["update"])
# what only Hermes or a checkout can do says so instead
for name, argv in (("setup agent", ["setup", "agent", "scout"]), ("relay host", ["relay", "host"]), ("wake", ["wake", "--agent", "scout"]),
                   ("identity", ["identity"])):
    steps["needs " + name] = step(argv)

# `update` as a `uv tool` install runs it: the release list is given, so nothing is fetched
from emporia import update_managed
release = {"version": "99.0.0", "sha": "a" * 40, "tree": "b" * 40, "oldest_supported": "2.1.2"}
update_managed.cmd.__kwdefaults__["fetch"] = lambda url: json.dumps({"latest": release})
prefix, sys.prefix = sys.prefix, "/home/x/.local/share/uv/tools/emporia"
steps["update uv-tool"] = step(["update"])
sys.prefix = prefix

from emporia.cli import build_parser
import argparse
commands = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
helps = [step([name, "--help"]) for name in commands]
print(json.dumps({"unimportable": unimportable, "steps": steps, "helps": helps, "folder": str(folder)}))
'''


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    root = tmp_path_factory.mktemp("wheel")
    layout = lay_out(root / "site")
    (root / "home").mkdir()
    (root / "cwd").mkdir()
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(root / "home"), "PYTHONPATH": str(layout),
           "EMPORIA_NO_DOTENV": "1", "PYTHONDONTWRITEBYTECODE": "1"}

    def run(args, stdin=""):
        return subprocess.run([sys.executable, *args], input=stdin, env=env, cwd=root / "cwd", capture_output=True,
                              text=True, timeout=120)

    done = run(["-c", DRIVER % {"layout": str(layout), "missing": NOT_INSTALLED}])
    assert done.returncode == 0, done.stderr[-4000:]
    return run, json.loads(done.stdout.strip().splitlines()[-1])


def test_every_module_of_the_package_imports(installed):
    _run, got = installed
    assert set(got["unimportable"]) == NEEDS_AN_EXTRA, got["unimportable"]


def test_no_step_of_a_newcomer_ends_in_a_traceback(installed):
    _run, got = installed
    crashed = {name: s["crash"].strip().splitlines()[-1] for name, s in got["steps"].items() if s["crash"]}
    assert not crashed
    assert not [s for s in got["helps"] if s["crash"] or s["code"] or not s["out"].startswith("usage:")]


def test_each_step_says_something_sensible(installed):
    _run, got = installed
    steps = got["steps"]
    for name, s in steps.items():
        if name.startswith(("mcp-config", "connect", "guard-config", "about", "features", "playbook", "settings", "update uv")):
            assert s["code"] == 0 and s["out"].strip(), (name, s)
    assert "Connecting scout to claude-code" in steps["connect claude-code"]["out"]
    pin = json.loads((REPO / "hermes_plugin" / "emporia" / "emporia_source.json").read_text(encoding="utf-8"))["sha"]
    assert steps["mcp-config grok-bot"]["code"] == 0 and pin in steps["mcp-config grok-bot"]["out"]
    # doctor reads Hermes profiles: one line that says so and what to do, not a crash
    assert steps["doctor"]["code"] != 0 and steps["doctor"]["out"].startswith("doctor:")
    assert len(steps["doctor"]["out"].strip().splitlines()) == 1
    for name, s in steps.items():
        if name.startswith("needs "):
            assert s["code"] != 0 and s["out"].strip(), (name, s)
    # update names the exact command and runs nothing
    assert 'uv tool install --force "emporia[x402] @ git+' in steps["update uv-tool"]["out"]


@pytest.mark.parametrize("host, payload", [
    ("claude-code", {"tool_name": "Read", "tool_input": {"file_path": "KEY"}, "cwd": "/"}),
    ("generic", {"tool": "read_file", "args": {"path": "KEY"}, "cwd": "/"}),
])
def test_the_installed_guard_gives_a_real_verdict(installed, host, payload):
    """A key file is refused by a rule, not because a rule file could not be read."""
    run, got = installed
    key = f"{got['folder']}/scout.priv"
    text = json.dumps(payload).replace("KEY", key)
    done = run(["-m", "emporia.cli", "guard", "check", "--host", host, "--dir", got["folder"], "--format", "json"], text)
    verdict = json.loads(done.stdout)
    assert verdict["verdict"] == "block" and verdict["rule"] != "guard.unreadable", verdict
