"""`emporia agent guard-config HOST KEY_DIR [--turn person|unattended]`: prints the hook wiring for a host (stdout; notes on stderr),
as `agent mcp-config` prints the server entry. It writes nothing and changes nothing.

The turn kind is the person's to write here (never the call's): `unattended` (the default) turns every question into a refusal;
`person` lets the host ask. A command that crashes, is missing or runs out of time becomes exit 2, which a hook host reads as a block.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

from emporia import host_configs, managed
from emporia.guard import hosts


HOOK_TIMEOUT = 30        # seconds Claude Code waits for the hook: longer than the guard's own deadline (`check.DEADLINE`)
FAIL_LINE = "Blocked by Emporia: the guard did not answer (it crashed, ran out of time or is missing), so this call does not run."


class WiringError(ValueError):
    pass


def command_path() -> str:
    """The `emporia` command as this install has it, as an absolute path (a hook runs with the host's own PATH). In a managed
    install it is named through the `runtime` link, so an update never changes the path a host holds."""
    stable = managed.stable_bin("emporia")
    if stable:
        return stable
    beside = Path(sys.executable).parent / "emporia"
    found = str(beside) if beside.is_file() else (shutil.which("emporia") or "")
    return found or f"{shlex.quote(sys.executable)} -m emporia.cli"


def hook_command() -> str:
    """What a hook runs: this install's Python and the guard's own entry (`python -m emporia.guard`), not `emporia`, which loads every
    command's parser before it reads one argument. `emporia guard check|turn` still answers the same (wirings printed before)."""
    return f"{shlex.quote(managed.stable_python())} -m emporia.guard"


def check_wiring() -> int:
    from emporia.guard import check
    return check.WIRING


def check_deadline() -> int:
    from emporia.guard import check
    return check.DEADLINE


def build(host: str, key_dir: str, turn: str = "unattended") -> tuple[str, list[str]]:
    """(the JSON for the host's settings file, notes)."""
    if host not in hosts.HOSTS or host == "generic":
        raise WiringError(f"no wiring for {host!r}: hosts with a hook row are {', '.join(h for h in hosts.HOSTS if h != 'generic')}. "
                          "Any other host with a pre-tool hook: run `emporia guard check --host generic` with the call as "
                          '{"tool": ..., "args": {...}, "cwd": ...} on stdin; exit 2 blocks (`--format exit`).')
    if not key_dir:
        raise WiringError("name the agent's key folder: `emporia agent guard-config claude-code KEY_DIR`")
    if turn not in ("person", "unattended", "relay"):
        raise WiringError("--turn is person, unattended or relay")
    folder = os.path.abspath(os.path.expanduser(key_dir))
    command = (f"{hook_command()} check --host {host} --dir {shlex.quote(folder)} --turn {turn} "
               f"--wiring {check_wiring()} || {{ echo {shlex.quote(FAIL_LINE)} >&2; exit 2; }}")
    deny = [f"{t}(/{folder}/**)" for t in ("Read", "Edit")] + list(host_configs.CLAUDE_CODE_DENY)
    if root := managed.managed_root():       # the code the guard itself runs from: the agent's file tools may not edit it
        deny.append(f"Edit(/{root}/**)")
    kind = {"person": "person", "unattended": "own", "relay": "relay"}[turn]
    base = f"{hook_command()} turn"
    record = lambda cmd: [{"hooks": [{"type": "command", "command": f"{cmd} || true", "timeout": 10}]}]
    entry = {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}],
                       # the turn record: the server learns whose turn it is from the person's wiring (per-turn budgets and labels)
                       "UserPromptSubmit": record(f"{base} begin --dir {shlex.quote(folder)} --kind {kind}"),
                       "Stop": record(f"{base} end --dir {shlex.quote(folder)}")},
             "permissions": {"deny": deny}}
    notes = [
        "Merge this into ~/.claude/settings.json (user level: a project file is where the agent's own file tools can edit it). "
        "Restart Claude Code after saving: a running session keeps the hooks it started with.",
        f"--turn {turn}: " + ("a call that needs a person's yes is asked in Claude Code's own prompt." if turn == "person" else
                              "a call that needs a person's yes is refused (use --turn person for a session you sit at; a "
                              "headless or scheduled run keeps unattended)."),
        "The UserPromptSubmit and Stop hooks write the turn record (`emporia guard turn`): the server then knows this is a "
        f"{'person' if turn == 'person' else 'relay-started' if turn == 'relay' else 'unattended'} turn and keeps its per-turn "
        "budget and sealed-text label as Hermes does. Without them the server limits writes by a rolling window instead.",
        "A crashed or missing command exits 2, which blocks the call; so does a guard that runs out of time (it stops itself after "
        f"{check_deadline()} s, before the host's {HOOK_TIMEOUT} s: a host lets a hook that times out go on, so the guard must end "
        "first). A call too large to judge in time is asked in a person's turn and refused in any other. A hook wired to no agent "
        "blocks every call.",
        "This is a speed bump against a shell (a command can be disguised or built at run time). The walls are another OS user or "
        "a container for the agent's keys, and the signer for real money.",
        "Keep the key folder out of where a coding session works (`~/.emporia/agents/NAME`, never inside a project): a "
        "command that names a folder holding it is refused, as on Hermes.",
        "The hook protocol is written from Claude Code's public documentation and is not yet confirmed on a live session: the "
        "release notes list the points to check once, on a throwaway session."]
    return json.dumps(entry, indent=2), notes


def config_cli(a: argparse.Namespace) -> int:
    try:
        text, notes = build(a.url_or_name, a.name or "", getattr(a, "turn", "unattended"))
    except WiringError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    print(text)
    for n in notes:
        print(f"# {n}", file=sys.stderr)
    return 0
