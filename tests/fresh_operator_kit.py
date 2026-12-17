"""Helpers for tests/test_fresh_operator.py: a fake `hermes`, a pseudo-terminal driver and a throwaway local relay.

Nothing here touches the real HOME, HERMES_HOME or any real profile: every child runs in an environment built from
nothing (as `emporia.quickstart.clean_env` does), with its own HOME and HERMES_HOME under one temporary folder.
"""
from __future__ import annotations

import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def checkout_inside_a_profile() -> bool:
    """True when this checkout sits inside a Hermes profile (.../profiles/NAME/...). A setup run from there writes its
    agent profiles beside that one, whatever HERMES_HOME says (the CLI's `hermes_root` falls back to the profile that
    holds the code), so these end-to-end runs would leave profiles in the real profiles folder."""
    from emporia import hermes_layout
    return hermes_layout.containing_profile(REPO) is not None


PLUGIN_SETUP = REPO / "hermes_plugin" / "emporia" / "setup_cli.py"

#: the fake `hermes`: records every call (one JSON line) in `hermes_calls.jsonl` beside its `bin` folder and answers
#: what setup asks of it. `gateway service-status` answers the state in `bin/gateway_state` (running | stopped | none);
#: `profile create NAME` makes $HERMES_HOME/profiles/NAME/config.yaml; `config get` answers nothing; `cron` and
#: `plugins` succeed. The log and the gateway state are found from the fake's own path, never from the environment:
#: the plugin hands its runtime an allowlisted environment (`setup_cli._base_env`: PATH, HOME, HERMES_HOME, ...), so a
#: FAKE_* variable never reaches the `hermes` calls the runtime makes (`hermes --version` is one of them).
FAKE_HERMES = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
here = Path(__file__).resolve().parent
with open(here.parent / "hermes_calls.jsonl", "a") as f:
    f.write(json.dumps(argv) + "\n")
try:
    gateway = (here / "gateway_state").read_text().strip() or "running"
except OSError:
    gateway = "running"
home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
words = [a for a in argv if a not in ("--profile", "-p")]
if "--version" in argv:
    print("Hermes Agent v1.0.6"); sys.exit(0)
if words[:2] == ["profile", "show"]:
    sys.exit(0 if (home / "profiles" / words[2]).is_dir() else 1)
if words[:2] == ["profile", "create"]:
    p = home / "profiles" / words[2]; p.mkdir(parents=True, exist_ok=True)
    (p / "config.yaml").write_text("model:\n  default: fake-model\n  provider: fake\n"); print("created"); sys.exit(0)
if words[:2] == ["gateway", "status"]:
    print("Gateway is running" if gateway == "running" else "Gateway is not running")
    sys.exit(0)
if words[:2] == ["gateway", "service-status"]:
    print(json.dumps({"installed": gateway != "none", "running": gateway == "running"})); sys.exit(0)
if "emporia" in words and "notices" in words and "channel" in words:
    print(json.dumps({"channels": [], "choice": ""})); sys.exit(0)
if words[:1] == ["cron"] and "list" in words:
    print("[]"); sys.exit(0)
sys.exit(0)
'''


def child_env(root: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    """An environment built from nothing: no HERMES_SESSION_*, no host mark, no EMPORIA_* of the caller. `FAKE_GATEWAY`
    in `extra` (running | stopped | none) is the gateway state the fake `hermes` answers for this root."""
    home = root / "home"
    (home / ".hermes" / "profiles").mkdir(parents=True, exist_ok=True)
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "hermes"
    if not fake.exists():
        fake.write_text(FAKE_HERMES)
        fake.chmod(0o755)
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", "HOME": str(home),
           "HERMES_HOME": str(home / ".hermes"), "EMPORIA_NO_DOTENV": "1", "EMPORIA_ALLOW_ROOT": "1",
           "EMPORIA_PLAIN_MENUS": "1", "TMPDIR": str(root), "TERM": "dumb",
           "PYTHONPATH": os.pathsep.join([str(REPO / "src"), str(REPO)]),
           "FAKE_GATEWAY": "running"}
    env.update(extra or {})
    (bin_dir / "gateway_state").write_text(env["FAKE_GATEWAY"])      # read by the fake from its own folder
    return env


def hermes_calls(root: Path) -> list[list[str]]:
    log = root / "hermes_calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@dataclass
class Session:
    """What a run on a pseudo-terminal showed: its output, the prompts seen, the answers sent, its exit code."""
    output: str = ""
    prompts: list[str] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    code: int = -1

    @property
    def lines(self) -> list[str]:
        return [ln for ln in self.output.splitlines() if ln.strip()]


def run_on_terminal(argv: list[str], env: dict[str, str], script: list[tuple[str, str]], *, cwd: Path,
                    timeout: float = 240.0, then_enter_on: str = "") -> Session:
    """Run `argv` on a pseudo-terminal. `script` is a list of (prompt pattern, answer): an answer is sent only
    when its pattern has appeared in the output since the last one (never on a timer), so a slow machine never
    gets a stray answer. A pattern that never appears fails the run with what was shown. `then_enter_on`: once the
    script is used up, Enter is sent whenever the output since the last answer matches this pattern (the "ask each
    one" path, whose questions are all answered with their recommended option)."""
    pid, fd = pty.fork()
    if pid == 0:                                    # the child
        os.chdir(cwd)
        os.execvpe(argv[0], argv, env)
    s, pending, deadline = Session(), list(script), time.monotonic() + timeout
    buf = ""
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(fd, 4096).decode("utf-8", "replace")
                except OSError:
                    break
                if not chunk:
                    break
                s.output += chunk.replace("\r\n", "\n")
                buf += chunk.replace("\r\n", "\n")
            if pending and re.search(pending[0][0], buf):
                s.prompts.append(pending[0][0])
                s.answers.append(pending[0][1])
                os.write(fd, (pending[0][1] + "\n").encode())
                buf = ""
                pending.pop(0)
            elif not pending and then_enter_on and re.search(then_enter_on, buf):
                s.prompts.append(then_enter_on)
                s.answers.append("")
                os.write(fd, b"\n")
                buf = ""
        else:
            os.kill(pid, signal.SIGKILL)
            raise AssertionError(f"timed out; output so far:\n{s.output[-3000:]}")
    finally:
        try:
            _, status = os.waitpid(pid, 0)
            s.code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            pass
    assert not pending, f"prompt never appeared: {pending[0][0]!r}; output:\n{s.output[-3000:]}"
    return s


def run_plain(argv: list[str], env: dict[str, str], *, cwd: Path, timeout: float = 240.0) -> subprocess.CompletedProcess:
    """Run with no terminal at all (stdin closed)."""
    return subprocess.run(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout)


def setup_argv(*flags: str) -> list[str]:
    """The plugin's setup_cli.py loaded by path, run as a program: `main.py setup FLAGS` (its argparse is registered
    the way Hermes does, by `register_cli`)."""
    driver = REPO / "tests" / "fresh_operator_driver.py"
    return [sys.executable, str(driver), "setup", *flags]


def tree_listing(path: Path) -> list[str]:
    """Every file and folder under `path` (relative), for before/after comparisons."""
    if not path.exists():
        return []
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))
