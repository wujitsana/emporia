"""The `emporia …` commands a hint names, as this install runs them.

A checkout puts `emporia` on PATH. The Hermes plugin (`hermes emporia setup`) installs the
runtime into a profile's `plugin-data/emporia/runtime` and puts nothing on PATH: there the same
commands are `hermes emporia …`, which passes them through to this runtime (found by the
end-to-end run: doctor and the tools' refusals named commands a plugin-only user could not run).
Hermes parses only what the plugin declares, so a word starting with `-` needs `--` after the command.
Hints are written for the `emporia` CLI and pass through `localize` where they are shown.
"""
from __future__ import annotations

import re
from pathlib import Path

_RUNTIME = Path(__file__).resolve().parents[2]          # <runtime>/src/emporia/cli_hints.py
#: An installed package: only what the wheel carries is there, so no installer, Dockerfile, `uv.lock` or `.git` beside
#: it. What needs those says so; it never opens a missing file.
PACKAGE_ONLY = not (_RUNTIME / "installer" / "install.py").is_file()


def via_plugin(runtime: Path = _RUNTIME) -> bool:
    """This runtime came with the Hermes plugin (it sits in a profile's plugin-data)."""
    return ((runtime.name == "runtime" or runtime.name.startswith("runtime-"))      # `runtime-<sha12>`: the folder the link names
            and runtime.parent.name == "emporia"
            and runtime.parent.parent.name == "plugin-data")


# The CLI's commands (tests keep this in step with emporia.cli).
COMMANDS = ("agent", "archive", "card", "delete", "dms", "doctor", "features", "guard", "guardians", "home", "house", "identity", "keys", "lab", "log",
            "operator", "peek", "quickstart", "register", "relay", "role", "rounds", "setup", "sheet", "signer", "stats", "template", "update", "visits",
            "wake", "wallet", "welcome")
# `--profile NAME` never reaches the runtime through `hermes emporia …`: Hermes takes it, anywhere
# on its command line, as its own profile switch. So a hint naming one becomes `hermes -p NAME …`.
_COMMAND = re.compile(r"(?<![\w./-])emporia (?:setup agent(?: (?P<agent>[\w-]+))?\b"
                      r"|(?P<scoped>doctor) --profile (?P<doc>[\w-]+)"
                      r"|(?:" + "|".join(COMMANDS) + r")\b)")
_LAUNCHED = re.compile(r"hermes(?: -p [\w-]+)? $")


#: One word of a command line, quoted or bare; anything else ends the command.
_WORD = re.compile(r"""(?:[ \t]|\\\n)+(\[*(?:"[^"\n]*"|'[^'\n]*'|(?:\$\{[^}\n]*\}|[\w<>{}$./:=@+*…\[\]-])+))""")
#: The plugin's own commands: Hermes declares their options. Every other command's words are the runtime's.
_OWN = ("doctor", "setup", "update")
#: What `hermes emporia setup` declares (the plugin's `cli_table`; a test holds the printed commands to it).
_SETUP_OPTIONS = ("--agent-profile", "--here", "--relay", "--help", "-h")


def _option_after(text: str, at: int) -> str:
    """The first word starting with `-` in the command line that goes on at `at`, "" when there is none before `--`."""
    while word := _WORD.match(text, at):
        at, bare = word.end(), word[1].lstrip("[").rstrip("].:")
        if bare == "--":
            break
        if len(bare) > 1 and bare.startswith("-"):
            return bare.split("=")[0]
    return ""


def _plugin_form(m: re.Match) -> str:
    option = _option_after(m.string, m.end())
    if m.group(0).startswith("emporia setup agent"):       # the plugin's setup is the agent's
        dashes = " --" if option and option not in _SETUP_OPTIONS else ""
        return f"hermes emporia setup --agent-profile {m.group('agent') or 'NAME'}{dashes}"
    if m.group("doc"):                                      # the plugin's doctor is this profile's
        return f"hermes -p {m.group('doc')} emporia {m.group('scoped')}"
    name = m.group(0).split()[1]
    dashed = option and (name not in _OWN or name == "setup" and option not in _SETUP_OPTIONS)
    return f"hermes {m.group(0)}{' --' if dashed else ''}"


def localize(text: str, plugin: bool | None = None) -> str:
    """`text` with each `emporia COMMAND …` as this install runs it."""
    if not text or not (via_plugin() if plugin is None else plugin):
        return text
    return _COMMAND.sub(lambda m: m.group(0) if _LAUNCHED.search(text, 0, m.start()) else _plugin_form(m), text)


def command(rest: str) -> str:
    """`emporia REST`, as this install runs it."""
    return localize(f"emporia {rest}")
