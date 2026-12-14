"""The settings that loosen what an agent's server enforces, and where each came from (rel-any, D9).

On a host that is not Hermes the server takes its person-only settings from its process environment, which the host's MCP entry
writes. Whoever can write that entry is the person there, so these are not blocked here; they are *shown*: `my_settings` (the agent
sees what it runs under) and `emporia doctor` (the person sees what an entry set). Names, the value of the switch itself (never a
secret) and the source (`config.setting_source`: `env`, `dotenv:<path>`).
"""
from __future__ import annotations

import os
from typing import Any
from collections.abc import Mapping

def table() -> dict[str, tuple[str, str]]:
    """name: (the rule for the value that loosens it, what it does). Read from the settings' own rows (`loosens` and `effect` on a
    row, `settings_registry.loosening_rows`): a setting that loosens something says so where it is defined, and is listed here
    with no second list to forget it in."""
    from emporia import settings_registry
    return {name: (rule, effect) for name, rule, effect in settings_registry.loosening_rows()}


def active(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """The loosening settings this process (or the given mapping) runs with: `setting`, `value`, `source`, `effect` each. A value
    loosens by the setting's own parse (`settings_registry.loosens`): mainnet `on` is as live as `1`."""
    from emporia import settings_registry
    e = os.environ if env is None else env
    out = []
    for name, (rule, effect) in table().items():
        value = str(e.get(name, "")).strip()
        if not settings_registry.loosens(value, rule, name):
            continue
        source = "env"
        if env is None:
            from emporia import config
            source = config.setting_source(name)
        out.append({"setting": name, "value": value, "source": source, "effect": effect})
    return out
