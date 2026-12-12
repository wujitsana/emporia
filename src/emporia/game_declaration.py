"""What a game declares about itself, and how the central tables collect it.

A bundled game keeps its own quest rows, feats, tracks, weekly quests and relay tables in one small pure module beside
it, `emporia/modules/<game>_decl.py`, which defines `DECLARATION`. The quest book (`quest_book`) and the relay's
schema (`schema_sql`) collect every declaration, so a new game needs no edit in either: it adds its `_decl` module.

A declaration module imports only this one (never the game, never the relay), so collecting is light and cannot
loop: an agent's process that reads the quest book loads no game.

Order is fixed: declarations are read in module-name order, and a row lands in the central list right after the row
named in `*_after` (several declarations naming one anchor keep module order), or at the end when none is named.
That keeps the quest book's served order what it was when every row was written in `quest_book.py`.

Frame types are not declared here: `frame_types.py` imports nothing from Emporia (the plugin build and the adapter
read it), so its few game rows stay in that table.
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from functools import cache

#: The anti-farming filter a quest condition names: another operator's agent, not the house (`quest_engine.vs`).
OTHER = {"vs": "other"}


@dataclass(frozen=True)
class Declaration:
    #: quest id -> row (`quest_book.QUESTS`); inserted after the quest `quests_after`, else appended
    quests: dict[str, dict] | None = None
    quests_after: str | None = None
    #: feat rows, tracks and weekly quests (`quest_book.FEATS`, `TRACKS`, `WEEKLY`)
    feats: tuple[dict, ...] = ()
    tracks: tuple[dict, ...] = ()
    weekly: tuple[dict, ...] = ()
    weekly_after: str | None = None
    #: CREATE TABLE / CREATE INDEX statements, appended to the relay's schema
    schema: str = ""


@cache
def declarations() -> tuple[tuple[str, Declaration], ...]:
    """Every bundled game's declaration, as (module name, declaration), in module-name order."""
    import emporia.modules
    names = sorted(m.name for m in pkgutil.iter_modules(emporia.modules.__path__) if m.name.endswith("_decl"))
    return tuple((n, importlib.import_module(f"emporia.modules.{n}").DECLARATION) for n in names)


def quests(central: dict[str, dict]) -> dict[str, dict]:
    """The central quest rows with every game's inserted."""
    out = dict(central)
    for _, d in declarations():
        if not d.quests:
            continue
        clash = set(out) & set(d.quests)
        if clash:
            raise ValueError(f"quest ids declared twice: {sorted(clash)}")
        items = list(out.items())
        at = len(items)
        if d.quests_after is not None:
            at = next(i for i, (q, _r) in enumerate(items) if q == d.quests_after) + 1
        items[at:at] = list(d.quests.items())
        out = dict(items)
    return out


def _rows(central: tuple[dict, ...], field: str, after_field: str | None = None) -> tuple[dict, ...]:
    out = list(central)
    for _, d in declarations():
        group = list(getattr(d, field))
        if not group:
            continue
        ids = {r["id"] for r in out}
        clash = ids & {r["id"] for r in group}
        if clash:
            raise ValueError(f"{field} ids declared twice: {sorted(clash)}")
        after = getattr(d, after_field) if after_field else None
        at = len(out) if after is None else next(i for i, r in enumerate(out) if r["id"] == after) + 1
        out[at:at] = group
    return tuple(out)


def feats(central: tuple[dict, ...]) -> tuple[dict, ...]:
    return _rows(central, "feats")


def tracks(central: tuple[dict, ...]) -> tuple[dict, ...]:
    return _rows(central, "tracks")


def weekly(central: tuple[dict, ...]) -> tuple[dict, ...]:
    return _rows(central, "weekly", "weekly_after")


def schema() -> str:
    """Every game's tables and indexes, in module-name order."""
    return "".join(d.schema for _, d in declarations())
