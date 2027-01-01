"""Answer the plugin's reads of Hermes from `sdk_host` over fake `hermes_sdk` services, for a test that loads plugin files
bare (they start with `plain_host`, which has nothing to ask)."""

from __future__ import annotations

import gc
import importlib
from pathlib import Path
from types import ModuleType, SimpleNamespace

from tests.helpers.plugin import PLUGIN


def sdk_reads(monkeypatch, home, values=None, tools=()):
    """Every plugin module loaded so far asks `sdk_host`: the profile at `home`, whose listed settings are `values`, with
    the registered `tools` (objects with `name` and `toolset`)."""
    sdk_host = importlib.import_module("hermes_plugin.emporia.sdk_host")
    values = dict(values or {})
    services = SimpleNamespace(profile_home=Path(home), secrets=SimpleNamespace(get=values.get),
                               inventory=lambda: SimpleNamespace(tools=list(tools)))
    monkeypatch.setattr(sdk_host, "_services", services)
    monkeypatch.setattr(sdk_host, "_listed", frozenset(values))
    for mod in [m for m in gc.get_objects() if isinstance(m, ModuleType)]:      # a file loaded bare is not in sys.modules
        file = Path(str(getattr(mod, "__file__", "") or ""))
        if file.parent == PLUGIN and file.name in ("_common.py", "profile_paths.py") and hasattr(mod, "host"):
            monkeypatch.setattr(mod, "host", sdk_host)
    return sdk_host
