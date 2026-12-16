"""The oldest release this one still serves (N-1), in one place.

`OLDEST_SUPPORTED` is the oldest Emporia version whose agents and relays a release keeps working with. A rule that only
becomes safe once every supported client has the newer thing asks `supported_from(version)`: true once the oldest
supported release is at least `version`. A release that drops its oldest support raises the constant (see the release
steps in `docs/catalog-compliance.md`); the rules written against it switch on by themselves.

Today it is 2.1.2: those agents know only the first rules of Spillway and Tesseract. Whether a relay offers those rules is its
operator's list (`EMPORIA_GAMES`: the newer rules are the default, the older ones are `tesseract-v1` and `spillway-v1`; see
`older_rules_not_offered` for the answer a 2.1.2 agent gets). Once 2.1.2 is no longer supported even a listed game takes no new
table (`InteractionModule.NO_NEW_TABLES_FROM`, read by `refusal_for_new_table`). No supported client signs a witness or a
settings claim yet, so a relay still takes an act without a witness and an entry without a claim (`witness_refusal`,
`claim_refusal`); both switch on by themselves once the constant reaches `WITNESS_FROM`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

OLDEST_SUPPORTED = "2.1.2"

#: The release whose clients all sign a witness on every act and a settings claim with every create and join (B-WITNESS-9).
WITNESS_FROM = "2.1.3"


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


def older_rules_not_offered(module_cls: type) -> str:
    """The answer to a new table of a game's older rules that this relay does not offer ("" for a game with no newer rules): it
    names the version, the rules that replace them and how to get them, so a 2.1.2 agent is told what is wrong and not that the
    game "is not a game this relay offers"."""
    newer = getattr(module_cls, "NEWER_RULES", "")
    if not newer:
        return ""
    name = getattr(module_cls, "OFFER_NAME", "")
    return (f"{module_cls.MODULE_TYPE} is the rules of an older Emporia (2.1.2 and before) and this relay does not offer them: "
            f"it plays {newer}, the same game with the newer rules, which needs Emporia 2.1.3 or later. Update Emporia"
            + (f"; or ask this relay's operator to offer {name}." if name else "."))


#: The plain answers (400) of a relay that takes no unwitnessed act and no claim-less entry in a game that draws.
NO_WITNESS = ("this game takes only witnessed acts: your tools sign with each act the log head they read and the drand "
              "round they first read it at (a witness). Update Emporia: from 2.1.3 on every act carries one")
NO_CLAIM = ("this game takes only players that sign its settings, and yours did not: update Emporia (2.1.3 and later sign "
            "them with every create and join)")


def witness_required() -> bool:
    """Whether every game that draws takes only witnessed acts and claims (B-WITNESS-9): true once the oldest supported
    release is `WITNESS_FROM`. Today (2.1.2) it is false and a relay still takes what a 2.1.2 client sends."""
    return supported_from(WITNESS_FROM)


def witness_refusal(drawing: bool, present: bool) -> str:
    """Why a relay refuses an act that carries no witness ("" when it takes it): the game draws from the beacon and the
    oldest supported client signs a witness. `present`: the act carries one. Practice tables are no exception."""
    return "" if present or not drawing or not witness_required() else NO_WITNESS


def claim_refusal(drawing: bool, claimed: bool) -> str:
    """Why a relay refuses a create or join with no signed settings claim ("" when it takes it): the game draws and the
    oldest supported client signs one. Practice tables are no exception."""
    return "" if claimed or not drawing or not witness_required() else NO_CLAIM


def says(health: Any, flag: str) -> bool:
    """Whether the relay with this /health answer says it has `flag` (a 2.1.2 relay names none of the newer flags)."""
    return isinstance(health, Mapping) and health.get(flag) is True
