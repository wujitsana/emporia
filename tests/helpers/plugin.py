"""Load a module of the Hermes plugin by file, the way the plugin's own tests need it."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

PLUGIN = Path(__file__).resolve().parents[2] / "hermes_plugin" / "emporia"


def load_plugin_module(name: str, module_name: str = "emporia_{name}") -> ModuleType:
    """The plugin file `<name>.py` executed as a fresh module called `module_name` (with `{name}` filled in)."""
    spec = importlib.util.spec_from_file_location(module_name.format(name=name), PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def bare_package(name: str, monkeypatch=None) -> None:
    """Make `name.<file>` import a file of the plugin, without running the plugin's entry (`__init__.py`, which needs
    `hermes_sdk`)."""
    package = ModuleType(name)
    package.__path__ = [str(PLUGIN)]
    if monkeypatch is None:
        sys.modules.setdefault(name, package)
    else:
        monkeypatch.setitem(sys.modules, name, package)


def _a_persons_turn(session_id: str = "", task_id: str = "") -> bool:
    """The key guard's `_no_person`, answered "this is the person's own turn"."""
    return False


def _the_prefix_names_emporias_tools(name) -> bool:
    """`_common.is_own_tool`, answered by the prefix alone (the profile's config.yaml is not read)."""
    return isinstance(name, str) and name.startswith("mcp__emporia__")


def person_turns_by_default() -> None:
    """Make every copy of the key guard a test loads read a call as the person's own turn, unless the test says
    otherwise.

    The guard asks `_no_person(session_id, task_id)` before it puts an "approve" verdict to the person, and a turn it
    cannot place is nobody's (2.1.3 audit N-3): with no turn table, which is how nearly every test calls it, each
    "approve" would be a block. Tests of the verdicts themselves mean "in the person's turn", so that is the default
    here, set in this one place; a test of a guest's or an unknown turn patches `_no_person` (or calls the function as
    shipped, kept as `_no_person_shipped`).

    The guard is loaded many ways (by path under many names, as `hermes_plugin.emporia.key_guard`, as a submodule of
    the plugin package under a test's own name), so this stands at the one place they all pass: the loader that
    executes a source file. Only a module run from a `key_guard.py` that has the guard's two names is touched."""
    from importlib.machinery import SourceFileLoader
    shipped = SourceFileLoader.exec_module
    if getattr(shipped, "_emporia_person_default", False):
        return

    def exec_module(self, module):
        shipped(self, module)
        if (str(getattr(module, "__file__", "") or "").endswith("_common.py") and hasattr(module, "is_own_tool")
                and not hasattr(module, "_is_own_tool_shipped")):
            module._is_own_tool_shipped = module.is_own_tool
            module.is_own_tool = _the_prefix_names_emporias_tools
        if (str(getattr(module, "__file__", "") or "").endswith("key_guard.py") and hasattr(module, "_no_person")
                and hasattr(module, "pre_tool_call") and not hasattr(module, "_no_person_shipped")):
            module._no_person_shipped = module._no_person
            module._no_person = _a_persons_turn

    exec_module._emporia_person_default = True
    SourceFileLoader.exec_module = exec_module
