"""Session routes (P58): opening, joining, moving in, reading and ending a game.

This is a package; `emporia.routes.sessions` is its facade. The code lives in the modules listed in
`_MODULES`, one concern each (their routes register on the one `router` of `_router.py`, in the order of
the old single file). Everything that was ever a name of the old `routes/sessions.py` is still a name here
(`from emporia.routes.sessions import sweep_service_deadlines, _store_chat` and `sessions.<name>` both work).

How a patch reaches the code. The functions call each other (and a test replaces one of them, or the clock, or
a module such as `datetime`) as the module globals they once were. Each module therefore holds its own
binding of every sibling name it uses, and the facade's module class (`_Facade`) writes a name set on
`emporia.routes.sessions` into every module that holds it: `monkeypatch.setattr(sessions, "_remind", fake)`
reaches the callers of `_remind` in all of them, exactly as when there was one namespace. A name no module
holds (a test adding one) is set in all of them, and `delattr` removes it from all. The modules import their
siblings at the bottom of the file, because they call each other while a route runs and never while they load
(so the import cycles are harmless).
"""

from __future__ import annotations

import importlib
import sys
import types

# The route modules come in the order their routes had in the old file: that order is the route table's.
_MODULES = (
    "constants",
    "create",
    "invites",
    "reads",
    "chat",
    "history",
    "reminders",
    "clocks",
    "funding",
    "rand_commits",
    "join",
    "action",
    "owed",
    "sweeps",
    "finish",
    "lifecycle",
    "round_proofs",
    "lapses",
)


def _load() -> list[types.ModuleType]:
    loaded = [importlib.import_module(f"emporia.routes.sessions.{name}") for name in _MODULES]
    for mod in loaded:     # re-export: every name that was one of the old module's
        for name, value in vars(mod).items():
            if not (name.startswith("__") and name.endswith("__")):
                globals().setdefault(name, value)
    return loaded


_LOADED = _load()


class _Facade(types.ModuleType):
    """`emporia.routes.sessions` itself: a name set or deleted here is set or deleted in every module that holds it."""

    def __setattr__(self, name: str, value: object) -> None:
        holders = [m for m in _LOADED if name in vars(m)] or _LOADED
        for mod in holders:
            setattr(mod, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        for mod in _LOADED:
            vars(mod).pop(name, None)
        super().__delattr__(name)


sys.modules[__name__].__class__ = _Facade
