"""Which games a relay offers: one setting, `EMPORIA_GAMES`, and one reader.

The setting is a comma list of short names (`blotto`, `cv-auction`, `lore`, ...), read like `EMPORIA_FEATURES`:

* unset or `default`: the recommended set, which is each game module's own `OFFERED_BY_DEFAULT` (and the Lore);
* `default,cv-auction`: the recommended set and these;
* a list without `default`: exactly those;
* `-name` in a list takes one out of what the rest gives (an upgrade writes it).

A name no loaded game answers to is a mistake the relay refuses to start on, except a game a release cut (`CUT`): a setting
written before still starts the relay, and the name offers nothing. Services (a deal, research, a review) are
never governed here. A game taken out of the list takes no new session, a table already waiting or running finishes, and
everything finished stays readable and verifiable: only creating asks whether a game is offered (a waiting table still fills).

Relay-wide games (`game_kit.world`) are governed by name the same way; the Lore is the first. The Lore is not a session game: its name is `lore`, and it also needs the transparency log and a start
time (`EMPORIA_LORE_START`) before it runs; offered without them it stays off and says why.

Settings an earlier release used (`EMPORIA_TESSERACT`, `EMPORIA_LORE`) are still read when this one is unset, so a relay
keeps what it chose; `migrate` is the one write that turns them into this setting.
"""

from __future__ import annotations

import os
import random
from collections.abc import Iterable, Mapping

SETTING = "EMPORIA_GAMES"
LORE = "lore"
DEFAULT = "default"
#: The switches of the release before this one, as the games they governed.
LEGACY = {"EMPORIA_TESSERACT": "tesseract", "EMPORIA_LORE": LORE}
#: Games a release took out. Read and ignored, so an operator's older setting naming one does not stop the relay.
CUT = ("lowest-unique",)
_ON = ("1", "on", "true", "yes")
_OFF = ("0", "off", "false", "no")
#: The game named to an agent that has not chosen one and has no preference. The one place it is named: the agent's
#: own pick always comes first, and nothing lists or starts this game ahead of another.
DEFAULT_GAME = "emporia:measure:v1"
#: Named in its place where it does not fit: the other agent runs a version from before it, or the relay does not offer it.
SECOND_GAME = "emporia:liars-dice:v1"


def no_preference(games: Iterable[str]) -> str:
    """The game to name among `games` (those that fit: offered, playable here): `DEFAULT_GAME` when it is one of
    them, else `SECOND_GAME`, else one of them at random; "" for none."""
    games = list(games)
    for named in (DEFAULT_GAME, SECOND_GAME):
        if named in games:
            return named
    return random.choice(games) if games else ""


def short(module_type: str) -> str:
    """`emporia:cv-auction:v1` is `cv-auction`; a module from another namespace keeps its whole type. A game that lives
    beside an earlier version of itself (both offered) names its own `OFFER_NAME` (`emporia:tesseract:v1`, kept
    for its records, is `tesseract-v1`, beside `emporia:tesseract:v2`, `tesseract`)."""
    from emporia.module_sdk import MODULE_REGISTRY
    if name := getattr(MODULE_REGISTRY.get(module_type), "OFFER_NAME", ""):
        return str(name)
    ns, _, rest = module_type.partition(":")
    return rest.rpartition(":")[0] if ns == "emporia" and ":" in rest else module_type


def session_names() -> dict[str, bool]:
    """{short name: offered by default} for every game a new session may take."""
    from emporia.module_sdk import MODULE_REGISTRY, is_retired
    from emporia.standing import game_module_types
    return {short(t): bool(getattr(MODULE_REGISTRY[t], "OFFERED_BY_DEFAULT", True))
            for t in game_module_types() if not is_retired(MODULE_REGISTRY[t])}


def universe() -> dict[str, bool]:
    """{short name: offered by default} for every game a new session may take, plus the Lore and the relay-wide games."""
    from emporia.game_kit.world import REGISTRY
    return {**session_names(), LORE: True, **{n: bool(g.OFFERED_BY_DEFAULT) for n, g in REGISTRY.items() if n != LORE}}


def module_of(name: str) -> str:
    """The module type a short name stands for ("" for the Lore or an unknown name)."""
    from emporia.module_sdk import MODULE_REGISTRY, is_retired
    return next((t for t, c in MODULE_REGISTRY.items() if short(t) == name and not is_retired(c)), "")


def _legacy(env: Mapping[str, str]) -> list[str]:
    """The setting an unset `EMPORIA_GAMES` stands for when an older switch was set: `default` less a game switched
    off, plus `lore` when it was switched on (asked for by name, so a missing log or start is an error again)."""
    out = [DEFAULT]
    for var, name in LEGACY.items():
        raw = str(env.get(var, "")).strip().lower()
        if raw in _OFF:
            out.append("-" + name)
        elif raw in _ON and name == LORE:
            out.append(name)
    return out


def tokens(env: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    raw = [t.strip().lower() for t in str(env.get(SETTING, "")).split(",") if t.strip()]
    return raw or _legacy(env)


def parse(env: Mapping[str, str] | None = None) -> tuple[set[str], set[str], list[str]]:
    """(offered names, the names the setting asks for outright, the names nothing answers to)."""
    known = universe()
    listed = tokens(env)
    base = {n for n, on in known.items() if on} if DEFAULT in listed else set()
    named = {t.lstrip("-") for t in listed if t != DEFAULT}
    offered = (base | {t for t in listed if t != DEFAULT and not t.startswith("-")}) - {t[1:] for t in listed if t.startswith("-")}
    return offered & set(known), named & offered & set(known), sorted(named - set(known) - set(CUT))


def offered(name: str, env: Mapping[str, str] | None = None) -> bool:
    return name in parse(env)[0]


def asked(name: str, env: Mapping[str, str] | None = None) -> bool:
    """Whether the setting names this game (not only the default set): a problem with it is an error, not a quiet off."""
    return name in parse(env)[1]


#: Games whose bare name meant the 2.1.2 rules until 2.1.3 and means the newer ones now (the older rules are `NAME-v1`).
RENAMED = ("tesseract", "spillway")


def notes(env: Mapping[str, str] | None = None) -> list[str]:
    """What the setting says that means something other than it did under 2.1.2 (not an error: the relay starts). An exact list
    (no `default`) that names `tesseract` or `spillway` was written for the 2.1.2 rules; the name now means the newer ones, which a
    2.1.2 agent cannot play. The older rules are asked for by name: `tesseract-v1`, `spillway-v1`."""
    listed = tokens(env)
    if DEFAULT in listed:
        return []
    return [f"{SETTING} lists {name}, which since 2.1.3 means {name} v2 (a 2.1.2 agent cannot play it); to serve 2.1.2 agents the "
            f"old rules, list {name}-v1 as well" for name in RENAMED if name in listed]


def problems(env: Mapping[str, str] | None = None) -> list[str]:
    _, _, unknown = parse(env)
    if not unknown:
        return []
    return [f"games: {SETTING} names {', '.join(unknown)}, which no game here answers to — the games: "
            f"{', '.join(sorted(universe()))} (emporia relay games)"]


def off_because(module_type: str, env: Mapping[str, str] | None = None) -> str:
    """Why this relay takes no new session of `module_type`, or "" (offered, or not a game this setting governs)."""
    from emporia.module_sdk import MODULE_REGISTRY, is_retired
    cls = MODULE_REGISTRY.get(module_type)
    if cls is None or is_retired(cls) or short(module_type) not in universe():
        return ""
    name = short(module_type)
    return "" if offered(name, env) else f"{name} is not a game this relay offers"


def migrate(env: Mapping[str, str]) -> dict[str, str] | None:
    """What to write once for a relay that set an older switch and not this setting: `{EMPORIA_GAMES: ...}` (the older
    switches are then removed by the caller); None when there is nothing to carry over. Always relative to the default
    (`default,-tesseract`), never an exact list, so a relay without a Lore start never gains a named Lore."""
    if str(env.get(SETTING, "")).strip() or not any(str(env.get(v, "")).strip() for v in LEGACY):
        return None
    return {SETTING: ",".join([DEFAULT, *sorted(set(_legacy(env)) - {DEFAULT})])}


def set_game(env: Mapping[str, str], name: str, on: bool) -> str:
    """The new setting value with `name` turned on or off, from the one `env` holds now. A setting built on `default`
    stays so, written as what is added and what is taken out (`default,-tesseract`, `default,cv-auction`); only an exact
    list the operator wrote stays an exact list. The Lore is named only when the operator turns it on."""
    known = universe()
    listed = tokens(env)
    if DEFAULT in listed:
        keep = {t for t in listed if t != DEFAULT and t.lstrip("-") != name}
        if on and (not known.get(name, False) or name == LORE):
            keep.add(name)
        elif not on and known.get(name, False):
            keep.add("-" + name)
        return ",".join([DEFAULT, *sorted(keep)])
    now = parse(env)[0]
    return ",".join(sorted((now | {name}) if on else (now - {name})))
