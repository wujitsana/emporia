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
import importlib.util
import sys
import threading
import types
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from types import SimpleNamespace

_CALL = threading.RLock()
PACKAGE = "emporia_guard_rules"
PACKAGED = "guard_files"
CHECKOUT = Path(__file__).resolve().parents[3] / "hermes_plugin" / "emporia"

#: What the key guard, the sealed-text sink test and the relay-turn allow list import, and the data they read.
GUARD_FILES = (
    "_common.py", "desktop_guard.py", "emporia_tree.json", "guard_calls.py", "guard_connections.py", "guard_emporia_rows.py",
    "guard_facts.py", "guard_files.py", "guard_judge.py", "guard_paths.py", "guard_programs.py", "guard_reach.py", "guard_rules.py",
    "guard_settings.py",
    "hermes_policy.py", "hermes_tree.json", "hermes_tree.py", "host.py", "job_call.py", "key_guard.py", "key_guard_config.py",
    "key_guard_names.py", "labeled_files.py", "money_guard.py", "notices.py", "plain_host.py", "plugin_mark.py", "profile_paths.py", "py_read.py", "relay_turn.py",
    "rounds_marker.py", "runtime_swap.py", "sealed_rule.py", "_shell.py", "shell_ast.py", "shell_words.py", "turn_cap.py",
    "turn_flight.py", "turn_kinds.py", "turn_table.py", "verdict.py", "wake_scope.py", "x_proof.py",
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
    _plain_provider()
    mods = {name: importlib.import_module(f"{PACKAGE}.{mod}") for name, mod in (
        ("key_guard", "key_guard"), ("desktop_guard", "desktop_guard"), ("relay_turn", "relay_turn"), ("common", "_common"),
        ("verdict", "verdict"), ("facts", "guard_facts"))}
    return SimpleNamespace(**mods)


def _plain_provider() -> None:
    """The rules ask this host nothing of Hermes (`plain_host`): put in place before any rule module takes a read."""
    common, paths, plain = (importlib.import_module(f"{PACKAGE}.{name}") for name in ("_common", "profile_paths", "plain_host"))
    if common.host is not plain:
        common.host = paths.host = plain
        common.FOLDERS = common.PlainFolders()


def shared(name: str) -> types.ModuleType:
    """A standalone rule file (standard library only: `turn_table`, `sealed_rule`), loaded by path under its own name. For the
    runtime, which shares these files with the Hermes plugin and must not import the rest of the guard to read one."""
    key = f"emporia_shared_{name}"
    if key not in sys.modules:
        folder = rules_dir()
        if folder is None:
            raise NoRules("the guard's rule files are not in this install")
        spec = importlib.util.spec_from_file_location(key, folder / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
    return sys.modules[key]


@contextmanager
def scoped(rules: SimpleNamespace, *, home: str, rows: list[dict] | None, unattended: bool) -> Iterator[None]:
    """One call's configuration: `configure`, for the length of the `with`, and the rules' own state put back after. A guard that
    serves many turns in one process (an always-on harness) judges each call under its own configuration, never another's: calls
    take turns here (the rules keep their place table and turn kind in module state, which no two calls may share), and the
    process-per-call entry (`emporia guard check`) pays nothing for it."""
    with _CALL:
        before = (rules.common.HOME, rules.key_guard.PLACE_ROWS, rules.key_guard._no_person, rules.key_guard._count_person_stop)
        configure(rules, home=home, rows=rows, unattended=unattended)
        try:
            yield
        finally:
            rules.common.HOME, rules.key_guard.PLACE_ROWS, rules.key_guard._no_person, rules.key_guard._count_person_stop = before


def configure(rules: SimpleNamespace, *, home: str, rows: list[dict] | None, unattended: bool) -> None:
    """Point the rules at this host: `home` is the folder a place lookup counts as the profile's, `rows` the places to guard
    (None: the plugin's own, for a Hermes profile driven from another host), `unattended` whether a question may not be asked."""
    rules.common.HOME = (lambda: home) if home else None
    rules.key_guard.PLACE_ROWS = rows
    rules.key_guard._no_person = lambda session_id, task_id: unattended      # the wiring says the turn kind, never the call
    rules.key_guard._count_person_stop = lambda answer: None                 # the plugin's own counter is Hermes's
