"""The reads `host.py` answers from Hermes's own modules, answered from `hermes_sdk`'s services, under the same names.

`install()` makes the plugin's modules ask here; `use` binds the services at setup. A read the SDK has no route for
raises ImportError ("Hermes cannot say"), which each caller takes as its strict answer. Every read before `use` does too.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from . import _common, profile_paths

#: A `*_ALLOWED_USERS` the manifest does not list: two ids, so no reader takes it, or the list it stands in for, as
#: naming one person.
UNREADABLE_LIST = "unreadable,unreadable"
_services: Any = None
_listed: frozenset[str] = frozenset()


def install() -> None:
    _common.host = profile_paths.host = sys.modules[__name__]


def use(services: Any, manifest: Path) -> None:
    """Answer from `services`; `manifest` is this plugin's `plugin.yaml`, whose names are all `secrets.get` answers."""
    global _services, _listed
    rows = _common.yaml_loader()(manifest.read_text(encoding="utf-8"))
    _listed = frozenset(row["name"] if isinstance(row, dict) else row
                        for key in ("requires_env", "optional_env") for row in rows.get(key) or ())
    _services = services


def _bound() -> Any:
    if _services is None:
        raise ImportError("no hermes_sdk services are bound")
    return _services


# ── settings, secrets and homes ──

def get_secret(name: str, default: str = ""):
    services = _bound()
    if name not in _listed:
        return UNREADABLE_LIST if name.endswith("_ALLOWED_USERS") else default
    value = services.secrets.get(name)
    return default if value is None else value


def current_secret_scope():
    """The names that can be read; the SDK lists no others."""
    _bound()
    return dict.fromkeys(_listed)


def current_secret_scope_home():
    return str(_bound().profile_home)


def hermes_home():
    return _bound().profile_home


def real_home():
    raise ImportError("hermes_sdk does not say the user's own home")


def mkdir_under_hermes_home():
    raise ImportError("hermes_sdk has no folder maker")


# ── the terminal (the folder is pinned on each call: `folder_track`) ──

def loaded_terminal_tool():
    return None


def index_terminal_reads() -> None:
    return None


# ── plugins, the gateway and its platforms ──

def portable_mcp_names_reader():
    """Which other servers take Emporia's prefix, from the tools Hermes has registered: a tool with it that is not in the
    toolset of the server named `emporia`."""
    services = _bound()

    def names() -> list[str]:
        others = any(t.name.lower().startswith(_common.TOOL_PREFIX) and t.toolset != "mcp-emporia"
                     for t in services.inventory().tools)
        return ["emporia"] if others else []
    return names


def load_gateway_config():
    raise ImportError("hermes_sdk does not say which platforms have a home channel")


def platform_registry():
    raise ImportError("hermes_sdk does not say whether a platform is ready")
