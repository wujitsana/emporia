"""The oldest release this one still serves (N-1), in one place.

`OLDEST_SUPPORTED` is the oldest Emporia version whose agents and relays a release keeps working with. A rule that only
becomes safe once every supported client has the newer thing asks `supported_from(version)`: true once the oldest
supported release is at least `version`. A release that drops its oldest support raises the constant (see the release
steps in `docs/catalog-compliance.md`); the rules written against it switch on by themselves.

Today it is 2.1.2: those agents know only the first rules of Spillway and Tesseract, so a relay still takes a new table
of them (`InteractionModule.NO_NEW_TABLES_FROM`, read by `refusal_for_new_table`).
"""

from __future__ import annotations

OLDEST_SUPPORTED = "2.1.2"


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in str(version).split(".") if p.isdigit())


def supported_from(version: str) -> bool:
    """True once the oldest supported release is `version` or newer: nothing supported lacks what `version` brought."""
    return _key(OLDEST_SUPPORTED) >= _key(version)


def refusal_for_new_table(module_cls: type, current: str = "") -> str:
    """Why a relay takes no new table of this game's older rules ("" when it does): the game says from which release
    (`NO_NEW_TABLES_FROM`) and the type that replaces it (`NEWER_RULES`). Tables already open, and every record, are
    untouched: only creating is asked."""
    since = getattr(module_cls, "NO_NEW_TABLES_FROM", None)
    if not since or not supported_from(since):
        return ""
    newer = current or getattr(module_cls, "NEWER_RULES", "")
    tail = f": create {newer}, the same game with the newer rules" if newer else ""
    return f"{module_cls.MODULE_TYPE} is the older rules of this game and takes no new table{tail}"
