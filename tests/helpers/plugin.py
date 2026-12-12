"""Load a module of the Hermes plugin by file, the way the plugin's own tests need it."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

PLUGIN = Path(__file__).resolve().parents[2] / "hermes_plugin" / "emporia"


def load_plugin_module(name: str, module_name: str = "emporia_{name}") -> ModuleType:
    """The plugin file `<name>.py` executed as a fresh module called `module_name` (with `{name}` filled in)."""
    spec = importlib.util.spec_from_file_location(module_name.format(name=name), PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
