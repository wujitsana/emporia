"""`emporia agent connect HOST [KEY_DIR]`: get an agent ready for a host in one go, and say what that is.

It prints what it would do, in order, and the host's own command, and changes nothing. With `--apply` it does the
steps that are ours (make the agent when it is not made yet, copy the portable skill where the host reads skills)
and runs the host's own `add` command when the host has one. It adds no listener and holds no new secret: the
config it prints is `emporia agent mcp-config HOST`'s, and a host that reads a file is told which one, never
edited. One recommended path: no questions are asked.
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
from pathlib import Path

from emporia import agent_init, host_configs, portable_skill

#: grok-bot runs on its own computer (a message to paste, not steps here): `agent mcp-config grok-bot` is its way.
HOSTS = tuple(h for h in host_configs.HOSTS if h != "grok-bot")
SKILL_FOLDER = "emporia"


def _key_dir(a: argparse.Namespace) -> tuple[Path, bool]:
    """(the agent's key directory, whether `init` still has to make it). Raises ConfigError saying what to pass."""
    given = a.name or ""
    if given:
        folder = Path(given).expanduser()
        return folder, not (folder / agent_init.ENV_FILE).is_file()
    try:
        return host_configs.find_key_dir(a.agent), False
    except host_configs.ConfigError:
        if not (a.agent and a.relay):
            raise
        if why := agent_init.agent_problem(a.agent):
            raise host_configs.ConfigError(why) from None
        return agent_init.default_dir(a.agent), True


def _skill_target(host: str) -> Path | None:
    home = host_configs.SKILL_HOMES.get(host)
    return Path(home).expanduser() / SKILL_FOLDER if home else None


def _init_args(a: argparse.Namespace, host: str, folder: Path) -> argparse.Namespace:
    return argparse.Namespace(
        path=str(folder), name=a.agent, relay=a.relay, client=a.client or host_configs.CLIENT_OF.get(host, "custom"),
        client_version=a.client_version, model=a.model, no_declare_model=a.no_declare_model, operator_label="",
        same_as="", display_name="", no_register=False, recommended=True, json=False, features=a.features)


def run(a: argparse.Namespace) -> int:
    host = a.url_or_name
    if host == "grok-bot":
        print("connect: a Grok Bot runs on its own computer, so there are no steps here: "
              "`emporia agent mcp-config grok-bot --agent NAME --relay URL` prints the message to paste.")
        return 2
    if host not in HOSTS:
        print(f"connect: name the host: one of {', '.join(HOSTS)}")
        return 2
    try:
        folder, needs_init = _key_dir(a)
    except host_configs.ConfigError as e:
        print(f"connect: {e}")
        print("        (`emporia agent connect HOST --agent NAME --relay URL` makes the agent first)")
        return 2
    if needs_init and not (a.agent and a.relay):
        print(f"connect: {folder} holds no agent yet: give --agent NAME and --relay URL, and it is made first")
        return 2
    apply = bool(getattr(a, "apply", False))
    skill = _skill_target(host)
    steps: list[str] = []
    if needs_init:
        steps.append(f"make the agent {a.agent} in {folder} and register it on {a.relay} "
                     f"(`emporia agent init`, client {a.client or host_configs.CLIENT_OF.get(host, 'custom')})")
    if skill is not None:
        steps.append(f"copy the portable skill to {skill}" + (" (already there: left as it is)" if skill.exists() else ""))
    print(f"Connecting {a.agent or folder.name} to {host}" + ("" if apply else " (nothing is changed without --apply)"))
    command = None
    if needs_init:
        print("The config is printed once the agent is made: it carries the relay, the agent's name, "
              "the key folder's path and the settings in emporia.env, never a key.\n")
        steps.append(f"print the config and the host's own step (`emporia agent connect {host} {folder}`)")
    else:
        try:
            text, notes = host_configs.build(host, str(folder), relay=a.relay)
            env = host_configs.settings_for(host, folder)
        except host_configs.ConfigError as e:
            print(f"connect: {e}")
            return 2
        print(text)
        for n in notes:
            print(f"# {n}")
        print()
        command = host_configs.host_command(host, env, host_configs.server_command())
        steps.append(f"run the host's own command: {shlex.join(command)}" if command else
                     f"{host} has no add command: save the config printed above where it reads it (see the notes)")
    print("Steps" + (":" if apply else " it would take:"))
    for i, s in enumerate(steps, 1):
        print(f"  {i}. {s}")
    if not apply:
        print("\nTo do these steps, run it again with --apply. Without it nothing is written and no command runs.")
        return 0
    return _apply(a, host, folder, needs_init, skill)


def _apply(a: argparse.Namespace, host: str, folder: Path, needs_init: bool, skill: Path | None) -> int:
    # `--apply` makes an identity and writes the host's config: a person's change, checked as `agent init` checks it
    # (it used to call agent_init.run directly, past that check, so only a loaded guard stood in the way).
    from emporia.cli.common import _person_sets
    if not _person_sets("agent connect --apply", typed=f"agent connect {host} --agent NAME --relay URL --apply"):
        return 1
    if needs_init:
        rc = agent_init.run(_init_args(a, host, folder))
        if rc != 0:
            return rc
    if skill is not None and not skill.exists():
        try:
            skill.parent.mkdir(parents=True, exist_ok=True)
            print(f"Skill: copied to {portable_skill.copy_to(skill)}")
        except OSError as e:     # FileNotFoundError (no copy in this install) is an OSError too
            print(f"Skill: not copied ({e}); copy {portable_skill.where()} by hand")
    try:
        env = host_configs.settings_for(host, folder)
    except host_configs.ConfigError as e:
        print(f"connect: {e}")
        return 2
    command = host_configs.host_command(host, env, host_configs.server_command())
    if command is None:
        print(f"Next: save the config `emporia agent mcp-config {host} {folder}` prints where {host} reads it.")
    elif shutil.which(command[0]) is None:
        print(f"{command[0]} is not on your PATH: run this where it is installed:\n  {shlex.join(command)}")
    else:
        print(f"Running {command[0]} {command[1]} {command[2]} ...")
        done = subprocess.run(command, check=False)
        if done.returncode != 0:
            print(f"{command[0]} answered {done.returncode}: run it yourself to see why:\n  {shlex.join(command)}")
            return done.returncode
    _record_wiring(host, folder, command)
    print("Then restart the host (or reload its MCP servers) and ask the agent to call whats_next.")
    return 0


def _record_wiring(host: str, folder: Path, command: list[str] | None) -> None:
    """What this `--apply` wrote, for `emporia update` to compare before it moves the runtime: the host, the command it was
    given (a managed install names the `runtime` link), the wiring number of the hook lines this release prints, and a digest.
    Words and numbers only; a record that cannot be written is not an error."""
    import hashlib
    import json
    import time

    from emporia.guard import check
    entry = {"host": host, "command": command or [], "wiring": check.WIRING, "written_at": int(time.time())}
    entry["digest"] = hashlib.sha256(json.dumps(entry["command"]).encode()).hexdigest()[:16]
    try:
        (folder / "host-wiring.json").write_text(json.dumps(entry, indent=1) + "\n")
    except OSError:
        pass
