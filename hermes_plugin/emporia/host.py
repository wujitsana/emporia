"""The one file of this plugin that imports Hermes's own modules; every other file asks here.

Each function imports inside its body and hands back what Hermes answers, raising as the import or the call raises: what a
failure means (the fallback, and how strict it is) is decided where the value is used, inside the caller's own `try`. A `try`
here that only raises the ImportError on marks an import the plugin can run without, for Hermes's index of what plugins
import. `adapter_contract` alone has none: the platform cannot run without those names. This file imports cleanly with no
Hermes installed, and is loaded as a package module or as a bare file.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace


# ── settings, secrets and homes ──

def get_secret(name: str, default: str = ""):
    """A setting or secret by name, from the profile's secret scope."""
    try:
        from agent.secret_scope import get_secret as hermes_get_secret
    except ImportError:
        raise
    return hermes_get_secret(name, default)


def current_secret_scope():
    """The secret scope of this call (None when there is none)."""
    try:
        from agent.secret_scope import current_secret_scope as held
    except ImportError:
        raise
    return held()


def current_secret_scope_home():
    """The home the current secret scope was built for."""
    try:
        from agent.secret_scope import current_secret_scope_home as held
    except ImportError:
        raise
    return held()


def hermes_home():
    """Hermes's profile home for this call (it follows a context-local override)."""
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        raise
    return get_hermes_home()


def real_home():
    """The OS user's own home, never a profile's `<profile>/home`."""
    try:
        from hermes_constants import get_real_home
    except ImportError:
        raise
    return get_real_home()


def mkdir_under_hermes_home():
    """Hermes's folder maker that refuses to bring back a deleted profile's home (the function itself)."""
    try:
        from hermes_constants import mkdir_under_hermes_home as guarded
    except ImportError:
        raise
    return guarded


# ── the terminal ──

def loaded_terminal_tool():
    """Hermes's terminal module when this process has loaded it, else None. Only looked up, never imported: an import
    would run its start-up. Its settings, overrides, backend and session folders are read from the module returned."""
    return sys.modules.get("tools.terminal_tool")


def index_terminal_reads() -> None:
    """Hermes keeps an index of the core names each catalog plugin imports, and warns the author of a core change that removes
    one. The terminal facts are read through the module object `loaded_terminal_tool` finds in `sys.modules`, which that index
    cannot see. Called only once the module is loaded, so this import is a lookup in `sys.modules`, binds nothing anything
    uses and changes nothing; a Hermes without one of the names raises ImportError here, and the caller's reads decide as
    they always did."""
    try:
        from tools.terminal_tool import (  # noqa: F401
            _get_env_config, get_session_cwd, resolve_task_overrides, task_env_type, tool_session_cwd)
    except ImportError:
        pass


# ── plugins, the gateway and its platforms ──

def portable_mcp_names_reader():
    """The function that names the MCP servers plugins ship (not on the published plugin list)."""
    try:
        from hermes_cli.plugins import get_portable_mcp_server_names_nowait
    except ImportError:
        raise
    return get_portable_mcp_server_names_nowait


def load_gateway_config():
    """This profile's gateway config."""
    try:
        from gateway.config import load_gateway_config as load
    except ImportError:
        raise
    return load()


def platform_registry():
    """Hermes's registry of gateway platforms."""
    try:
        from gateway.platform_registry import platform_registry as registry
    except ImportError:
        raise
    return registry


def adapter_contract() -> SimpleNamespace:
    """The gateway's base classes and records the platform adapter is built on. Importing them loads Hermes's whole gateway,
    so only `adapter.py` asks, when Hermes builds the platform."""
    from gateway.config import Platform
    from gateway.platforms._shared import get_scoped_secret
    from gateway.platforms.base import BasePlatformAdapter, SendResult
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.platforms.helpers import MessageDeduplicator, cancel_task
    return SimpleNamespace(
        Platform=Platform, get_scoped_secret=get_scoped_secret, BasePlatformAdapter=BasePlatformAdapter,
        SendResult=SendResult, MessageEvent=MessageEvent, MessageType=MessageType,
        MessageDeduplicator=MessageDeduplicator, cancel_task=cancel_task)


# ── session records (the dashboard) ──

def session_readers():
    """Whichever reader of session records this Hermes has: `(None, (get_hermes_home, SessionOrder, SessionQuery,
    SessionWindow, open_persistence_reader))` for the storage interface, else `(SessionDB, None)`. Raises ImportError when
    neither exists."""
    try:
        from hermes_constants import get_hermes_home
        from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow
        from persistence_assembly import open_persistence_reader
    except ImportError:
        from hermes_state import SessionDB
        return SessionDB, None
    return None, (get_hermes_home, SessionOrder, SessionQuery, SessionWindow, open_persistence_reader)
