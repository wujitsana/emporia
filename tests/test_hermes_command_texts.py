"""`hermes emporia` takes a word that starts with `-` only after `--`, unless the plugin declares it (`cli_table`): Hermes
parses what is declared and has nowhere to put the rest. Every shipped text that shows such a command is read here, so that a
person or an agent is never handed one Hermes refuses. The plain `emporia ...` command takes its options as always."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from emporia import cli_hints
from tests.helpers.plugin import load_plugin_module

REPO = Path(__file__).resolve().parents[1]
cli_table = load_plugin_module("cli_table")

#: Records of what was, not instructions; and built files, which repeat `dashboard/src` and `docs/` once rebuilt.
NOT_READ = ("tests/", "CHANGELOG.md", "docs/security-log.md", "docs/catalog/description-", "src/emporia/console/ui/",
            "hermes_plugin/emporia/dashboard/dist/", "hermes_plugin/emporia/desktop/plugin.js",
            "hermes_plugin/emporia/hermes_tree.json")
TEXT = (".md", ".py", ".ts", ".tsx", ".txt", ".yaml", ".yml", ".json", ".sh", ".html")
#: The words before the command: `hermes`, a profile (a name, or a field the code fills in), `emporia`.
START = re.compile(r"\bhermes (?:(?:-p|--profile) \S+ |\$?\{[^}\n]*\})?emporia(?=[ \t])")
#: One word of a command line, quoted or bare. Anything else ends the command.
WORD = re.compile(r"""(?:[ \t]|\\\n)+(\[*(?:"[^"\n]*"|'[^'\n]*'|(?:\$\{[^}\n]*\}|[\w<>{}$./:=@+*…\[\]-])+))""")


def wrong_commands(text: str) -> list[str]:
    """Each `hermes emporia ...` in `text` with an option Hermes would not take where it stands."""
    wrong = []
    for start in START.finditer(text):
        command, words, at = None, [], start.end()
        while word := WORD.match(text, at):
            at, bare = word.end(), word[1].lstrip("[").rstrip("].:")
            words.append(word[1])
            if bare == "--":
                break
            if command is None:
                command = next((c for c in cli_table.COMMANDS if c.name == bare), None)
                if command is None:
                    break                          # prose, or Hermes's own `--help`
                continue
            if not bare.startswith("-") or len(bare) < 2:
                continue
            declared = {a.name for a in command.args} | (set() if command.runtime else {"--help", "-h"})
            if bare.split("=")[0] not in declared:
                wrong.append(f"{start[0]} {' '.join(words)}")
                break
    return wrong


def _shipped() -> list[str]:
    names = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.splitlines()
    return [n for n in names if n.endswith(TEXT) and not n.startswith(NOT_READ) and not n.endswith((".test.ts", ".test.tsx"))]


def test_every_shipped_command_is_one_hermes_takes():
    names = _shipped()
    assert {"README.md", "hermes_plugin/emporia/README.md", "src/emporia/cli/card.py"} <= set(names)
    wrong = [f"{name}: {line}" for name in names
             for line in wrong_commands((REPO / name).read_text(encoding="utf-8", errors="replace"))]
    assert not wrong, "put `--` after the command (`emporia.cli_hints.hermes_command` in code):\n" + "\n".join(wrong)


@pytest.mark.parametrize("line", [
    "hermes emporia agent settings NAME --set k=v", "hermes -p shop emporia wallet limits shop --networks base-sepolia",
    "`hermes emporia setup --role marketplace`", "hermes emporia relay \\\n  host --public", "hermes emporia wallet [--help]",
    "hermes emporia stats NAME --days 30"])
def test_an_option_hermes_does_not_declare_is_found(line):
    assert wrong_commands(line)


@pytest.mark.parametrize("line", [
    "hermes emporia agent -- settings NAME --set k=v", "hermes emporia setup --relay https://r.example -- --role marketplace",
    "hermes emporia doctor --all", "hermes emporia notices on --deliver push --every daily", "hermes emporia update --rollback",
    "emporia wallet limits shop --networks base-sepolia", "hermes emporia wake closed", "hermes emporia --help",
    "run `hermes emporia status`, then `emporia card x --agent shop`"])
def test_what_hermes_takes_is_left_alone(line):
    assert not wrong_commands(line)


def test_every_hint_is_still_taken_once_it_is_printed_for_a_plugin_install():
    """Hints are written as `emporia ...` and printed through `cli_hints.localize`, which puts `hermes ` before them. A
    field the code fills in reads as a name. The two updaters of other installs are deleted from a plugin's runtime."""
    stripped = ("update_managed.py", "update_checkout.py")
    wrong = [f"{path.name}: {line}" for path in sorted((REPO / "src" / "emporia").rglob("*.py")) if path.name not in stripped
             for line in wrong_commands(cli_hints.localize(re.sub(r"\{\w+\}", "x", path.read_text(encoding="utf-8")),
                                                           plugin=True))]
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("hint,printed", [
    ("emporia wallet limits shop --networks base-sepolia", "hermes emporia wallet -- limits shop --networks base-sepolia"),
    ("emporia setup agent shop --role marketplace", "hermes emporia setup --agent-profile shop -- --role marketplace"),
    ("emporia setup relay --public", "hermes emporia setup -- relay --public"),
    ("run `emporia wake closed`, then add --help", "run `hermes emporia wake closed`, then add --help")])
def test_a_hint_with_an_option_gets_the_two_dashes(hint, printed):
    assert cli_hints.localize(hint, plugin=True) == printed


def test_setups_declared_options_are_the_ones_the_hints_know():
    setup = next(c for c in cli_table.COMMANDS if c.name == "setup")
    assert {a.name for a in setup.args} == set(cli_hints._SETUP_OPTIONS) - {"--help", "-h"}
