"""Emporia's CLI rows as the key guard judges them, for the tests that pin which commands are a person's, which ask and which are free.

`matches(text, kind)` says whether the guard's CLI rows (`guard_emporia_rows`, read against the recorded command tree) hit `text` as a
person-only command (`"person_only"`), a sensitive one (`"sensitive"`) or a relay control (`"relay_control"`). It asks the rules that
the key guard itself runs (`guard_rules.emporia_rule`), never a copy of them.
"""
from __future__ import annotations

from tests.helpers.plugin import load_plugin_module

_gc = load_plugin_module("guard_calls", "emporia_rows_helper_calls")
_gr = load_plugin_module("guard_rules", "emporia_rows_helper_rules")
_rows = load_plugin_module("guard_emporia_rows", "emporia_rows_helper_rows")

RULE_OF = {"person_only": "emporia.person_only", "sensitive": "emporia.sensitive", "relay_control": "emporia.relay_control"}
TABLES = {"person_only": _rows.PERSON_ONLY, "sensitive": _rows.SENSITIVE, "relay_control": _rows.RELAY_CONTROL}


def rule_ids(text: str) -> set[str]:
    reading = _gc.read(text)
    return {f.rule_id for f in _gr.emporia_rule(reading.calls, text)}


def matches(text: str, kind: str) -> bool:
    return RULE_OF[kind] in rule_ids(text)


def cli_class(command: str) -> str | None:
    """The one list the guard puts `command` in (person-only first, as the guard asks), else None."""
    ids = rule_ids(command)
    for kind in ("person_only", "sensitive", "relay_control"):
        if RULE_OF[kind] in ids:
            return kind
    return None
