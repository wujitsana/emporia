"""The reads of Hermes for a host that is not Hermes: there is nothing to ask, so each answers or raises as a missing
Hermes does, and each caller takes its own fallback. The neutral guard (`emporia.guard`) runs with these.

Imports nothing of the plugin or of Hermes."""

from __future__ import annotations


def _absent(module: str):
    raise ModuleNotFoundError(f"No module named {module!r}", name=module)


def get_secret(name: str, default: str = ""):
    _absent("agent")


def current_secret_scope():
    _absent("agent")


def current_secret_scope_home():
    _absent("agent")


def hermes_home():
    _absent("hermes_constants")


def real_home():
    _absent("hermes_constants")


def mkdir_under_hermes_home():
    _absent("hermes_constants")


def loaded_terminal_tool():
    return None


def index_terminal_reads() -> None:
    return None


def portable_mcp_names_reader():
    _absent("hermes_cli")


def load_gateway_config():
    _absent("gateway")


def platform_registry():
    _absent("gateway")
