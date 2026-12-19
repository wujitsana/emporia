"""A program that prints its words (echo, printf) is not taken to list the keys for a quoted word it cannot know (release
check 12-19).

From a folder that holds the Hermes home (a terminal starts in `~`), an unknown word can be any name in it, the keys folder
among them, so `echo "$(date)"`, `echo "$X"` and `printf "%s\\n" "$PATH"` were blocked as reaching the keys (2.1.2 let each
through). A word whose unknown pieces and glob signs are all inside quotes is printed as it is and never expanded to names
(`shell_words.Value.fixed`). An unquoted one can be (`echo $X` with X=.hermes/keys/*), and a reader opens its word whatever
the quotes (`cat "$X"`), so both are judged as before."""

from __future__ import annotations

import os

import pytest

from tests.helpers.plugin import load_plugin_module
from tests.test_key_guard import guard

FREE = [
    'echo "$(date)"',
    'echo "$X"',
    'printf "%s\\n" "$PATH"',
    'echo "$(date)" > log.txt',
    'echo "v=${X:-1}"',
    'echo "Build $(git rev-parse HEAD)"',
]

STILL_BLOCKED = [
    "echo $X",                                   # unquoted: split and globbed by its value
    "echo $(date)",
    'echo "$X"*',                                # a glob sign outside the quotes
    "echo .hermes/*/*",
    'cat "$X"',                                  # a reader opens its word, quoted or not
    'ls "$X"',
    "X=.hermes/keys/*; echo $X",
    'echo "$(cat .hermes/keys/a)"',
    'echo "$(ls .hermes/keys)"',
]


@pytest.fixture
def home_folder(monkeypatch):
    """The working folder holds the Hermes home, as a terminal that starts in ~ does (the conftest's HERMES_HOME lies inside
    the test's folder, so the folder above it is its parent)."""
    hermes_home = os.environ["HERMES_HOME"]
    os.makedirs(os.path.join(hermes_home, "keys"), exist_ok=True)
    monkeypatch.setattr(guard, "_no_person", lambda *a: False)
    monkeypatch.chdir(os.path.dirname(hermes_home))
    monkeypatch.setenv("HOME", os.path.dirname(hermes_home))
    return hermes_home


def _action(cmd: str):
    return (guard.pre_tool_call("terminal", {"command": cmd.replace(".hermes", os.path.basename(os.environ["HERMES_HOME"]))})
            or {}).get("action")


@pytest.mark.parametrize("cmd", FREE)
def test_a_quoted_word_echo_prints_names_nothing(home_folder, cmd):
    assert _action(cmd) is None


@pytest.mark.parametrize("cmd", STILL_BLOCKED)
def test_a_word_that_can_name_the_keys_is_still_blocked(home_folder, cmd):
    assert _action(cmd) == "block"


def test_fixed_is_set_only_when_every_unknown_piece_is_quoted():
    sa = load_plugin_module("shell_ast", "emporia_shell_ast_fixed_test")
    sw = load_plugin_module("shell_words", "emporia_shell_words_fixed_test")

    def value(text):
        return sw.resolve(sa.parse("echo " + text).script.items[0].cmds[0].words[1])

    cases = {'"$X"': True, '"$(date)"': True, '"a $X b"': True, "'a'\"$X\"": True,
             "$X": False, '"$X"*': False, "$(date)": False, '"$X"/*': False, "a*$X": False}
    for text, fixed in cases.items():
        assert value(text).fixed is fixed, (text, value(text))
    assert value("plain").fixed is False            # spelled: never set (only the unknown reading reads it)
