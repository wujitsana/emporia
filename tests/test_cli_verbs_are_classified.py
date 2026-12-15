"""Every verb of the CLI is classified, so the next one cannot be forgotten (the cheap first step of the audit's L4).

The key guard (`hermes_plugin/emporia/key_guard.py`) holds three lists of `emporia` commands: person-only
(`_PERSON_ONLY`), ask (`_SENSITIVE`) and relay control (`_RELAY_CONTROLS`). This walks every verb and choice of the
real argparse parser and requires each to be in exactly one of four sets: the three lists, or `READ` below. A new
verb or choice that is in none of them fails here with the line to add; one that is in two fails too.

`READ` is the sets of verbs an agent may run with no yes: they print something, or act only on the agent's own record
(`register` repeats what setup did; `delete` removes what the agent itself posted; `agent secure` moves secrets out of
config.yaml). A verb whose BARE form is read while some option of it widens or changes a person's setting is read here
and its option is held in `SUB_FORMS` (the forms that matter), which pins what the guard says to each.
"""
from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path

import pytest

from emporia.cli.parser import build_parser

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_verbs", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

READ = {
    ("doctor",), ("welcome",), ("card",), ("register",), ("archive",), ("stats",), ("sheet",), ("lab",), ("log", "verify"),
    ("relay",),   # bare `emporia relay` prints the grouped list of actions (rel-setup slice 12): no action, nothing run
    ("relay", "status"), ("relay", "logs"), ("relay", "links"), ("relay", "db"), ("relay", "games"),
    ("relay", "overview"), ("relay", "watch"), ("relay", "compat"),
    ("agent", "secure"), ("agent", "mcp-config"), ("agent", "guard-config"), ("guard", "check"), ("agent", "access"),
    ("house", "status"), ("operator", "status"), ("operator", "whoami"),
    ("signer",), ("signer", "logs"), ("signer", "status"), ("signer", "audit"), ("signer", "log"),
    ("guardians", "show"),
    ("delete", "post"), ("delete", "agora_topic"), ("delete", "room_message"), ("delete", "dm_message"),
    ("delete", "game_chat"),
    ("dms",), ("visits",), ("home",), ("template",),
    ("features", "list"), ("rounds", "status"),
    *[("peek", w) for w in ("card", "games", "inbox", "lore", "next", "quests", "recap", "waiting")],
    ("role",), ("identity",), ("identity", "show"), ("wallet",), ("wallet", "show"), ("wallet", "pending"),
}

#: The forms of a verb that matter, each with the set the guard puts it in ("read" is no guard at all).
SUB_FORMS = {
    "emporia visits shop": "read", "emporia visits shop --deny https://b.example": "ask",
    "emporia visits shop --allow https://b.example": "person-only",
    "emporia dms shop --block x": "read", "emporia dms shop --other-relays off": "ask",
    "emporia dms shop --other-relays on": "person-only", "emporia dms shop --unblock x": "person-only",
    "emporia wallet register shop": "ask", "emporia wallet register shop --address 0xab": "person-only",
    "emporia wallet limits shop --max-daily-cents 1": "ask", "emporia wallet accept shop --add base": "person-only",
    "emporia template": "read", "emporia template list": "read", "emporia template player": "person-only",
    "emporia home shop": "read", "emporia home shop nomad": "person-only",
    "emporia agent playbook shop": "ask", "emporia agent playbook shop --unattended-spend-cents 5": "person-only",
    "emporia setup agent shop": "ask", "emporia setup agent shop --rounds 4h": "person-only",
    "emporia agent settings shop": "person-only", "emporia agent leave https://b.example shop": "ask",
    "emporia agent init --agent x": "person-only", "emporia agent connect claude-code": "person-only",
    "emporia operator op ungroup a b": "person-only", "emporia operator op release-label a l": "person-only",
    "emporia operator op snapshot": "relay control", "emporia house create h": "ask", "emporia house run h": "relay control",
}


def paths(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()):
    """Every verb of the parser, and for a verb with a positional that has choices, one path per choice."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from paths(sub, (*path, name))
            return
    choices = [list(a.choices) for a in parser._actions if a.choices and not a.option_strings]
    if choices:
        for choice in choices[0]:
            yield (*path, choice) if choice else path
    else:
        yield path


def guard_set(command: str) -> str | None:
    """The one list of the guard `command` is in (person-only first, as the guard asks), else None."""
    if guard._person_only_cli(command):
        return "person-only"
    if guard._sensitive_cli(command):
        return "ask"
    if guard._relay_control(command):
        return "relay control"
    return None


ALL = sorted(set(paths(build_parser())))


def test_the_walk_finds_the_verbs_it_should():
    assert len(ALL) > 100 and ("wallet", "limits") in ALL and ("setup", "agent") in ALL and ("operator", "ungroup") in ALL
    assert ("relay", "start") in ALL and ("agent", "init") in ALL


@pytest.mark.parametrize("path", ALL, ids=[" ".join(p) for p in ALL])
def test_every_verb_is_in_exactly_one_of_read_ask_person_only_relay_control(path):
    command = "emporia " + " ".join(path)
    sets = [s for s in (guard_set(command), "read" if path in READ else None) if s]
    assert len(sets) == 1, (f"`{command}` is in {sets or 'none of the four sets'}: put it in one of _PERSON_ONLY, "
                            "_SENSITIVE, _RELAY_CONTROLS (hermes_plugin/emporia/key_guard.py) or READ (this file)")


def test_read_names_only_real_verbs():
    assert not READ - set(ALL), f"stale READ entries: {sorted(READ - set(ALL))}"


@pytest.mark.parametrize("command, expect", sorted(SUB_FORMS.items()))
def test_the_forms_that_matter_are_where_they_should_be(command, expect):
    assert (guard_set(command) or "read") == expect, command


def test_the_four_sets_as_this_release_has_them():
    """The sizes are not a rule: a changed number is a prompt to read the diff of the lists."""
    counts = {"read": 0, "ask": 0, "person-only": 0, "relay control": 0}
    for path in ALL:
        counts[guard_set("emporia " + " ".join(path)) or "read"] += 1
    assert counts["read"] == len(READ) and sum(counts.values()) == len(ALL)
