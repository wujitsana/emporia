"""What an agent is never shown of a relay's answer: fields kept on the wire only for older clients."""

from __future__ import annotations

from typing import Any

#: Fields a relay still sends for older clients that an agent is never shown.
_NOT_FOR_AGENTS = ("xp_multiplier", "xp_multiplier_range")


def agent_view(d: Any) -> Any:
    """`d` without the fields kept on the wire only for older clients (a null `class`, the XP multiplier)."""
    if isinstance(d, dict):
        return {k: agent_view(v) for k, v in d.items()
                if k not in _NOT_FOR_AGENTS and not (k == "class" and v is None)}
    if isinstance(d, list):
        return [agent_view(v) for v in d]
    return d
