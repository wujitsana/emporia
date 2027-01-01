"""Session facts from a fake context with one method for each fact (`ctx.turn_origin()`, ...), shaped as `hermes_sdk`'s
`ctx.session` for `session_facts.use`. A fact whose method the fake lacks is not offered."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

#: fact name -> the fake context's method
_METHODS = {"turn_origin": "turn_origin", "fork_origin": "fork_origin", "in_delegated_child": "in_delegated_child",
            "turn_client": "turn_client", "viewers": "session_viewers", "source": "session_source",
            "surface": "session_surface", "cron": "current_cron_execution"}


class _Session:
    def __init__(self, calls: dict) -> None:
        self._calls = calls

    def __getattr__(self, name: str) -> Any:
        value = self._calls[name]()
        if name != "viewers":
            return value
        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
            raise TypeError("not a list of viewers")
        return tuple(SimpleNamespace(name=v.get("name")) for v in value)

    def in_delegated_child(self) -> Any:
        return self._calls["in_delegated_child"]()


class Facts:
    def __init__(self, ctx: Any) -> None:
        self._calls = {name: fn for name, method in _METHODS.items() if callable(fn := getattr(ctx, method, None))}

    def offers(self, name: str) -> bool:
        return name in self._calls

    def session(self) -> Any:
        return _Session(self._calls)
