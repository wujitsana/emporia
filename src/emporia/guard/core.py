"""Finds the guard's rule files and loads them as one private package, with no Hermes in the interpreter.

The rules live once, in `hermes_plugin/emporia/` (the plugin's own folder, which the catalog installs). A checkout loads them
from there; the wheel carries the files the guard needs as `emporia/guard_files/` (`pyproject.toml` force-includes them, the
portable skill's pattern), so an installed command finds them. `GUARD_FILES` is the one list; a test walks the rule files'
imports and fails when one is missing from it.

The package is built by hand (`types.ModuleType` with a `__path__`), so the plugin's `__init__.py` never runs and no hook is
registered; its modules' relative imports work as they do in Hermes.
"""
from __future__ import annotations

import importlib
import sys
import types
from importlib import resources
from pathlib import Path
from types import SimpleNamespace

PACKAGE = "emporia_guard_rules"
PACKAGED = "guard_files"
CHECKOUT = Path(__file__).resolve().parents[3] / "hermes_plugin" / "emporia"

#: What the key guard, the sealed-text sink test and the relay-turn allow list import, and the data they read.
GUARD_FILES = (
    "_common.py", "_shell.py", "desktop_guard.py", "guard_facts.py", "hermes_policy.py", "hermes_tree.py", "hermes_tree.json",
    "job_call.py", "key_guard.py", "key_guard_config.py", "key_guard_doc_ask.py", "key_guard_hermes.py", "key_guard_inline.py",
    "key_guard_named.py", "key_guard_names.py", "key_guard_shape.py", "notices.py", "profile_paths.py", "relay_turn.py",
    "rounds_marker.py", "shell_read.py", "turn_flight.py", "turn_kinds.py", "turn_table.py", "verdict.py", "wake_scope.py", "x_proof.py",
)


def rules_dir() -> Path | None:
    """The folder holding the rule files: the installed package's copy, else a checkout's, else None."""
    candidates = (Path(str(resources.files("emporia") / PACKAGED)), CHECKOUT)
    return next((d for d in candidates if (d / "key_guard.py").is_file()), None)


class NoRules(RuntimeError):
    """This install has no copy of the guard's rule files."""


def load() -> SimpleNamespace:
    """The rule modules as a namespace: `key_guard`, `desktop_guard`, `relay_turn`, `common`, `verdict`, `facts`. Loaded once a
    process."""
    if PACKAGE not in sys.modules:
        folder = rules_dir()
        if folder is None:
            raise NoRules("the guard's rule files are not in this install")
        pkg = types.ModuleType(PACKAGE)
        pkg.__path__ = [str(folder)]
        sys.modules[PACKAGE] = pkg
    mods = {name: importlib.import_module(f"{PACKAGE}.{mod}") for name, mod in (
        ("key_guard", "key_guard"), ("desktop_guard", "desktop_guard"), ("relay_turn", "relay_turn"), ("common", "_common"),
        ("verdict", "verdict"), ("facts", "guard_facts"))}
    return SimpleNamespace(**mods)


def configure(rules: SimpleNamespace, *, home: str, rows: list[dict] | None, unattended: bool) -> None:
    """Point the rules at this host: `home` is the folder a place lookup counts as the profile's, `rows` the places to guard
    (None: the plugin's own, for a Hermes profile driven from another host), `unattended` whether a question may not be asked."""
    rules.common.HOME = (lambda: home) if home else None
    rules.key_guard.PLACE_ROWS = rows
    rules.key_guard._no_person = lambda session_id, task_id: unattended      # the wiring says the turn kind, never the call
    rules.key_guard._count_person_stop = lambda answer: None                 # the plugin's own counter is Hermes's
