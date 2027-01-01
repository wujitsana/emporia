"""The reads of Hermes the plugin's modules make (`_common.host`), answered from `hermes_sdk`'s services.

`install()` makes the plugin's modules ask here; `use` binds the services at setup. A read the SDK has no route for
raises ImportError ("Hermes cannot say"), which each caller takes as its strict answer. The profile's own home and settings
have a route: when Hermes does not answer them (the profile was removed or moved, the plugin unloaded, or nothing is bound
yet) the home raises `WrongProfile` and a setting is as one not listed. The process's own values are never read instead: in a
gateway that serves several profiles they are another's.
"""

from __future__ import annotations

import errno
import os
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
    unreadable = UNREADABLE_LIST if name.endswith("_ALLOWED_USERS") else default
    if name not in _listed:
        return unreadable
    try:
        value = _bound().secrets.get(name)
    except Exception:  # noqa: BLE001 — whatever Hermes raises, it did not say
        return unreadable
    return default if value is None else value


def current_secret_scope():
    """The names that can be read; the SDK lists no others."""
    _bound()
    return dict.fromkeys(_listed)


def current_secret_scope_home():
    return str(hermes_home())


def hermes_home():
    try:
        return _bound().profile_home
    except Exception as exc:
        raise profile_paths.WrongProfile(f"Hermes does not say which profile this is for ({exc}).") from exc


def real_home():
    raise ImportError("hermes_sdk does not say the user's own home")


def mkdir_under_hermes_home():
    return _make_below_a_live_profile


def _make_below_a_live_profile(path: Path | str) -> None:
    """Make a folder, but never the home of a profile under this Hermes: one deleted or renamed while this process still
    serves it must not come back. Made one by one below the home, so it cannot return between the look and the making either."""
    target = Path(os.path.abspath(path))
    profiles = profile_paths.of(hermes_home()).root / "profiles"
    line = (target, *target.parents)
    home = next((i for i, folder in enumerate(line) if folder.parent == profiles and not folder.name.startswith(".")), None)
    if home is None:
        target.mkdir(parents=True, exist_ok=True)
        return
    if not line[home].is_dir() or (profiles / ".deleted" / line[home].name).exists():      # Hermes's own record of a deletion
        raise FileNotFoundError(errno.ENOENT, "this profile is gone", str(line[home]))
    for folder in reversed(line[:home]):
        folder.mkdir(exist_ok=True)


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
