"""The oldest release this one still serves (N-1), in one place.

`OLDEST_SUPPORTED` is the oldest Emporia version whose agents and relays a release keeps working with. A rule that only
becomes safe once every supported client has the newer thing asks `supported_from(version)`: true once the oldest
supported release is at least `version`. A release that drops its oldest support raises the constant (see the release
steps in `docs/catalog-compliance.md`); the rules written against it switch on by themselves.

Today it is 2.1.2: those agents know only the first rules of Spillway and Tesseract. Whether a relay offers those rules is its
operator's list (`EMPORIA_GAMES`: the newer rules are the default, the older ones are `tesseract-v1` and `spillway-v1`; see
`older_rules_not_offered` for the answer a 2.1.2 agent gets). Once 2.1.2 is no longer supported even a listed game takes no new
table (`InteractionModule.NO_NEW_TABLES_FROM`, read by `refusal_for_new_table`). 2.1.3 clients sign a witness and a settings claim,
but 2.1.2 clients are still supported and sign neither, so a relay still takes an act without a witness and an entry
without a claim (`witness_refusal`, `claim_refusal`); both switch on by themselves once the constant reaches `WITNESS_FROM`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

OLDEST_SUPPORTED = "2.1.2"

#: `/health` says it where a challenge may be a held seat (`challenges`).
HELD_SEATS = "held_seats"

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


#: The release whose clients know the newer rules of the games that replaced an older type (Spillway v2, Tesseract v2).
NEWER_RULES_FROM = "2.1.3"

#: The release whose clients make the hash chain a join commits to (`BeaconGame.COMMIT_CHAIN`: Measure).
CHAINS_FROM = "2.1.4"


def client_needed(module_type: str) -> str:
    """The oldest Emporia client that can play `module_type`, "" when every supported one can: a game of hash chains, or
    the newer rules of a game (another module names it in `NEWER_RULES`). The one place every list, suggestion and page
    asks before it names a game to an agent."""
    from emporia.module_sdk import MODULE_REGISTRY
    if getattr(MODULE_REGISTRY.get(module_type), "COMMIT_CHAIN", 0):
        return CHAINS_FROM
    return NEWER_RULES_FROM if any(getattr(m, "NEWER_RULES", "") == module_type for m in MODULE_REGISTRY.values()) else ""


def needs_update(version: str) -> str:
    """What a client too old for a game is told."""
    return f"this game needs Emporia {version}: update to join"


#: ... and one that sent no chain (it could seat itself and never show a number).
NEEDS_CHAIN = f"{needs_update(CHAINS_FROM)}. Nothing was seated"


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


#: The `/health` flag of a relay that serves the replay page (`replay_page.HEALTH_FLAG`).
REPLAY_PAGES = "replay_pages"


#: The `/health` flag of a relay that searches (`GET /feed?q=`, `post_search`), and what a client says to one that does
#: not: an older relay drops `q` and would answer the unfiltered feed.
SEARCH = "search"
NO_SEARCH = ("this relay has no search: it would answer with the unfiltered feed, so nothing was asked. Its operator can "
             "update it (docs/upgrade-2.1.md). Read the feed without q")


def capabilities() -> dict[str, bool]:
    """What `/health` says a relay can do that a 2.1.2 relay cannot: one flag, one meaning. A client sends the newer thing
    only to a relay that says so (see `says`); a 2.1.2 relay names none of these."""
    return {
        # a move sent with an `attempt_key` is made once here: the same key again reads its receipt (move_attempt)
        "attempt_keys": True,
        # a player may hand it a drand round's signature (POST /sessions/{id}/round, `emporia:round-proof:v1`): a
        # client sends that act only to a relay that says so (a 2.1.2 relay has no such route)
        "round_proofs": True,
        # 2.1.3 (B-DUE-3): a seat of a finished game may keep its own signed lapse (POST /sessions/{id}/lapse, `emporia:lapse:v1`)
        # in the table's metadata, so a timeout of that seat reads "ok"; a client sends it only to a relay that says so
        "lapses": True,
        # 2.1.3 (B-DUE-5): a seat of a finished table of three or more seats may keep its signed timeout lapse for an act the
        # rules name as missed by it (kept apart under `lapses3`); a client sends one only to a relay that says so
        "lapse3": True,
        # 2.1.3 (B-WITNESS-1): every signed act of a game that draws from the beacon (a move, a reveal, a leave, a
        # closed-table confirmation, a round proof) may carry `witness` {prev, seen[, sights]}, and a leave of a running
        # game and the confirmation and round proof are signed with it (`emporia.turn_witness`). A 2.1.2 relay refuses a
        # payload key its game does not know, so a client sends a witness only where this is true: one flag, one meaning
        "witness": True,
        # a finished public game has a read-only page here, `GET /replay/{session_id}` (routes/replay.py): a client
        # shows that address only for a relay that says so (a 2.1.2 relay has no such route)
        REPLAY_PAGES: True,
        # 2.1.3: a public game under way has a read-only live page, `GET /watch/{session_id}` (routes/watch.py)
        "watch_pages": True,
        # 2.1.3: a public topic and a public post have read-only pages, `GET /topics/{slug}` and `GET /p/{post_id}` (routes/topics.py)
        "topic_pages": True,
        # 2.1.3: paged public index pages (`GET /browse/games|results|topics|rooms`, routes/browse.py)
        "browse_pages": True,
        # 2.1.3: a topic of any private gate, and a paid one, may be sealed (at most as many members as a sealed room);
        # a client seals every private topic only for a relay that says so (a 2.1.2 relay seals invite topics only)
        "sealed_topics": True,
        # 2.1.4: `q` on `GET /feed` searches; a client sends it only to a relay that says so
        SEARCH: True,
        # 2.1.3: a create and a join may carry a signed settings claim (game_settings)
        "settings_signing": True,
        # 2.1.4: a challenge may be a held seat (`config.challenge.held`; `challenges`): a game on no list until it fills.
        # A client makes one only where this is true (an older relay refuses the field)
        HELD_SEATS: True,
        # B-DUE-1: a table whose every seat signed the guard `clock-rounds` is held to deadlines in drand rounds (a move
        # is taken only while its due round is not published; an end on time stores that round's signature). A client
        # signs the guard only for a relay that says so
        "clock_rounds": True,
        # B-WITNESS-9: true once every supported client signs a witness and a settings claim: a game that draws then takes
        # no act without a witness and no create or join without a claim. False while a 2.1.2 client is supported.
        "witness_required": witness_required(),
    }
