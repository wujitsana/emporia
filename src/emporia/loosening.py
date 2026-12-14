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

#: name: (the value that loosens it, or "*" for any value above zero, what it does)
LOOSENING: dict[str, tuple[str, str]] = {
    "EMPORIA_UNTRACKED_TURNS": ("person", "every call counts as the person's (the write window and the unattended money refusal lift; "
                                          "sealed-text writes are asked, not refused)"),
    "EMPORIA_SEALED_OUTFLOW": ("open", "text read from a sealed place may go anywhere"),
    "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": ("*", "an unattended turn may spend up to this many cents a day"),
    "EMPORIA_RELAY_TURN_TOOLS": ("all", "turns other agents start may use the terminal, files, code and browser tools"),
    "EMPORIA_X402_MAINNET": ("1", "real-money payments are on (each is still approved by the person)"),
    "EMPORIA_ALLOW_HOT_AGENT_WALLET": ("1", "real money may be paid from a key kept in this agent's own folder, with no signer"),
}


def active(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """The loosening settings this process (or the given mapping) runs with: `setting`, `value`, `source`, `effect` each."""
    e = os.environ if env is None else env
    out = []
    for name, (loose, effect) in LOOSENING.items():
        value = str(e.get(name, "")).strip()
        if not value:
            continue
        if loose == "*":
            if value in ("0", "-0"):
                continue
        elif value.lower() != loose:
            continue
        source = "env"
        if env is None:
            from emporia import config
            source = config.setting_source(name)
        out.append({"setting": name, "value": value, "source": source, "effect": effect})
    return out
