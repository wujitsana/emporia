"""An installed package is not a checkout: only what `pyproject.toml` puts in the wheel is there.

Code that reached a file outside `src/emporia` worked in every test and every Hermes install (both run a checkout) and
crashed for the person who followed agents.txt. This lays the package out as pyproject says, in a temp folder, and runs
the newcomer's steps with nothing else of the repository on the path. Offline: the drivers cannot connect anywhere.
"""
from __future__ import annotations

import json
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
import contextlib, importlib, io, json, os, pathlib, socket, sys, traceback

def _offline(*a, **k):
    raise OSError("this test is offline")
socket.socket.connect = socket.create_connection = socket.getaddrinfo = _offline
for name in %(missing)r:
    sys.modules[name] = None

layout = pathlib.Path(%(layout)r)
import emporia
assert pathlib.Path(emporia.__file__).parent == layout / "emporia", emporia.__file__

# A command's own helper process (`agent about`) gets a fresh environment and finds the package as installed: name the
# layout for it, and have it say which package it imported.
import subprocess
helpers, real_run = [], subprocess.run

def laid_out_run(argv, *a, env=None, **k):
    if list(argv[:2]) != [sys.executable, "-c"]:
        return real_run(argv, *a, env=env, **k)
    where = "import emporia, sys\nsys.stderr.write('FROM ' + emporia.__file__ + chr(10))\n"
    done = real_run([argv[0], "-c", where + argv[2], *argv[3:]], *a, env={**(env or {}), "PYTHONPATH": str(layout),
                    "PYTHONDONTWRITEBYTECODE": "1"}, **k)
    helpers.append(done.stderr or "")
    return done
subprocess.run = laid_out_run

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

# Read-only commands and refusals, with no agent, its name and a wrong one, before and after a key folder exists
SIGNER = "status pending approve deny audit alerts policy remove add backend backup restore host".split()
RELAY = "status logs overview links access members modules games config compat db watch backup upgrade".split()
AGENT = ("about access playbook settings leave delete secure refresh inbox-clear rotate-key rotate-encryption-key "
         "recovery-key recover x-claim x-link link-8004 unlink-8004").split()

def walk():
    crashed = []
    for name in (None, "scout", "nobody"):
        n, ag = ([name] if name else []), (["--agent", name] if name else [])
        lines = [["doctor"], ["signer"], ["house", "status", *n], ["operator", *(n or ["x"]), "status"],
                 ["guardians", "show", *n], ["guardians", "key", *n], ["template", *n], ["log", "verify", *n],
                 ["register", *n], ["welcome", *n], ["keys", "drill", *n], ["setup", "agent", *n], ["role", *n],
                 ["identity", "show", *n], ["wallet", "show", *n], ["card", "x", *ag], ["peek", "next", *ag],
                 ["features", "list", *ag], ["wake", *ag], ["rounds", "status", *ag], ["update", "--check"]]
        lines += [["signer", a, *n] for a in SIGNER] + [["relay", a, *n] for a in RELAY] + [["agent", a, *n] for a in AGENT]
        lines += [[a, *n] for a in ("archive", "stats", "sheet", "dms", "visits", "home")]
        crashed += [(s["argv"], s["crash"].strip().splitlines()[-1]) for s in map(step, lines) if s["crash"]]
    return crashed

from emporia import agent_init, host_configs
walked = walk()
folder = agent_init.default_dir("scout")
agent_init.init_agent(name="scout", key_dir=folder, relay="http://127.0.0.1:1", register=False)

walked += walk()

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

# `connect --apply` in a person's terminal, stood in for as the other tests do; `claude` is a script that records its call
from emporia import cli
terminal, cli._persons_terminal = cli._persons_terminal, lambda: True
agent_init._tty = lambda: False
for host in ("claude-code", "cursor"):
    steps["apply " + host] = step(["agent", "connect", host, str(folder), "--apply"])
cli._persons_terminal = terminal
wiring = json.loads((folder / "host-wiring.json").read_text())

# `doctor` against a relay that answers, with one key file left readable by others, then put right
health = cli.health
cli.health = lambda *a, **k: {"status": "ok", "version": "9.9.9", "access": "open", "schema_version": 999}
os.chmod(folder / "scout.priv", 0o644)
steps["doctor loose key"] = step(["doctor", "--all"])
os.chmod(folder / "scout.priv", 0o600)
steps["doctor well"] = step(["doctor", "--all"])
cli.health = health

# a Hermes profile beside the package: named, it is pointed to Hermes and left alone
shop = pathlib.Path.home() / ".hermes" / "profiles" / "shop"
shop.mkdir(parents=True)
(shop / "config.yaml").write_text("model: {}\n")
for name, argv in (("about", ["agent", "about", "shop", "x"]), ("wallet", ["wallet", "show", "shop"]),
                   ("role", ["role", "shop"]), ("stats", ["stats", "shop"])):
    steps["profile " + name] = step(argv)
profile_files = sorted(p.name for p in shop.rglob("*"))

from emporia import extras_hint
prefix, sys.prefix = sys.prefix, "/home/x/.local/share/uv/tools/emporia"
hint = extras_hint.extra_hint("solana")
sys.prefix = prefix
relay_files = [str(p) for p in cli._relay_files()]

from emporia.cli import build_parser
import argparse
commands = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
helps = [step([name, "--help"]) for name in commands]
print(json.dumps({"unimportable": unimportable, "steps": steps, "helps": helps, "folder": str(folder),
                  "walked": walked, "wiring": wiring, "profile_files": profile_files, "hint": hint,
                  "relay_files": relay_files, "helpers": helpers}))
'''


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    root = tmp_path_factory.mktemp("wheel")
    layout = lay_out(root / "site")
    (root / "home").mkdir()
    (root / "cwd").mkdir()
    (root / "bin").mkdir()
    claude = root / "bin" / "claude"
    claude.write_text('#!/bin/sh\necho "$@" > "$HOME/claude-was-called"\n')
    claude.chmod(0o755)
    # no other program is on the path: no step can start a real host, `hermes` or `uv`
    env = {"PATH": str(root / "bin"), "HOME": str(root / "home"), "PYTHONPATH": str(layout),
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


def test_no_read_or_refusal_ends_in_a_traceback(installed):
    _run, got = installed
    assert not got["walked"]


def test_connect_apply_writes_the_wiring_and_runs_the_hosts_own_command(installed):
    _run, got = installed
    for host in ("claude-code", "cursor"):
        assert got["steps"]["apply " + host]["code"] == 0, got["steps"]["apply " + host]
    assert "Running claude mcp" in got["steps"]["apply claude-code"]["out"]
    assert got["wiring"]["host"] == "cursor"


def test_doctor_checks_what_it_can_and_says_what_it_cannot(installed):
    _run, got = installed
    loose, well = got["steps"]["doctor loose key"], got["steps"]["doctor well"]
    assert loose["code"] == 1 and "scout.priv" in loose["out"] and "chmod 600" in loose["out"], loose
    assert well["code"] == 0 and "key files owner-only" in well["out"] and "v9.9.9" in well["out"], well
    assert "wiring recorded" in well["out"] and well["out"].count("Not checked here:") == 1
    assert got["steps"]["doctor"]["code"] == 1 and "not answering" in got["steps"]["doctor"]["out"]


def test_a_hermes_profile_is_pointed_to_hermes_and_left_alone(installed):
    _run, got = installed
    for name in ("about", "wallet", "role", "stats"):
        s = got["steps"]["profile " + name]
        assert s["code"] != 0 and "run `hermes -p shop emporia …`" in s["out"], s
    assert got["profile_files"] == ["config.yaml"]


def test_nothing_points_into_the_library_folder(installed):
    _run, got = installed
    pid, log = got["relay_files"]
    assert Path(pid).parent == Path(log).parent and Path(pid).parent.name == ".hermes", got["relay_files"]
    assert got["hint"].startswith('run `uv tool install --force "emporia[') and '] @ git+https://' in got["hint"]
    assert {"solana", "x402"} <= set(got["hint"].split("emporia[")[1].split("]")[0].split(","))


def test_a_commands_helper_process_runs_the_laid_out_package(installed):
    _run, got = installed
    assert got["helpers"], "`agent about` starts one"
    for said in got["helpers"]:
        assert "FROM " in said and "/site/emporia/" in said.split("FROM ")[1].splitlines()[0], said[-600:]
        assert "Traceback" not in said, said[-1500:]


def test_each_step_says_something_sensible(installed):
    _run, got = installed
    steps = got["steps"]
    for name, s in steps.items():
        if name.startswith(("mcp-config", "connect", "guard-config", "about", "features", "playbook", "settings", "update uv")):
            assert s["code"] == 0 and s["out"].strip(), (name, s)
    assert "Connecting scout to claude-code" in steps["connect claude-code"]["out"]
    pin = json.loads((REPO / "hermes_plugin" / "emporia" / "emporia_source.json").read_text(encoding="utf-8"))["sha"]
    assert steps["mcp-config grok-bot"]["code"] == 0 and pin in steps["mcp-config grok-bot"]["out"]
    for name, s in steps.items():
        if name.startswith("needs "):
            assert s["code"] != 0 and s["out"].strip(), (name, s)
    # update names the exact command and runs nothing
    update = steps["update uv-tool"]["out"]
    assert 'uv tool install --force "emporia[' in update and "x402" in update.split("emporia[")[1].split("]")[0]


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
