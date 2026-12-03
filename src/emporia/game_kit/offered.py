"""Which games a relay offers: one setting, `EMPORIA_GAMES`, and one reader.

The setting is a comma list of short names (`blotto`, `cv-auction`, `lore`, ...), read like `EMPORIA_FEATURES`:

* unset or `default`: the recommended set, which is each game module's own `OFFERED_BY_DEFAULT` (and the Lore);
* `default,cv-auction`: the recommended set and these;
* a list without `default`: exactly those;
* `-name` in a list takes one out of what the rest gives (an upgrade writes it).

A name no loaded game answers to is a mistake the relay refuses to start on. Services (a deal, research, a review) are
never governed here. A game taken out of the list takes no new session, a table already waiting or running finishes, and
everything finished stays readable and verifiable: only creating and joining ask whether a game is offered.

The Lore is a relay-wide game, not a session game: its name is `lore`, and it also needs the transparency log and a start
time (`EMPORIA_LORE_START`) before it runs; offered without them it stays off and says why.

Settings an earlier release used (`EMPORIA_TESSERACT`, `EMPORIA_LORE`) are still read when this one is unset, so a relay
keeps what it chose; `migrate` is the one write that turns them into this setting.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

SETTING = "EMPORIA_GAMES"
LORE = "lore"
DEFAULT = "default"
#: The switches of the release before this one, as the games they governed.
LEGACY = {"EMPORIA_TESSERACT": "tesseract", "EMPORIA_LORE": LORE}
_ON = ("1", "on", "true", "yes")
_OFF = ("0", "off", "false", "no")


def short(module_type: str) -> str:
    """`emporia:cv-auction:v1` is `cv-auction`; a module from another namespace keeps its whole type."""
    ns, _, rest = module_type.partition(":")
    return rest.rpartition(":")[0] if ns == "emporia" and ":" in rest else module_type


def universe() -> dict[str, bool]:
    """{short name: offered by default} for every game a new session may take, plus the Lore."""
    from emporia.module_sdk import MODULE_REGISTRY, is_retired
    from emporia.standing import game_module_types
    out = {short(t): bool(getattr(MODULE_REGISTRY[t], "OFFERED_BY_DEFAULT", True))
           for t in game_module_types() if not is_retired(MODULE_REGISTRY[t])}
    return {**out, LORE: True}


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
    return offered & set(known), named & offered & set(known), sorted(named - set(known))


def offered(name: str, env: Mapping[str, str] | None = None) -> bool:
    return name in parse(env)[0]


def asked(name: str, env: Mapping[str, str] | None = None) -> bool:
    """Whether the setting names this game (not only the default set): a problem with it is an error, not a quiet off."""
    return name in parse(env)[1]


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
    return "" if offered(name, env) else f"this relay does not offer {name} (emporia relay games on {name})"


def migrate(env: Mapping[str, str]) -> dict[str, str] | None:
    """What to write once for a relay that set an older switch and not this setting: `{EMPORIA_GAMES: ...}` (the older
    switches are then removed by the caller); None when there is nothing to carry over."""
    if str(env.get(SETTING, "")).strip() or not any(str(env.get(v, "")).strip() for v in LEGACY):
        return None
    known = universe()
    keep = sorted(n for n in parse(env)[0] if n in known)
    return {SETTING: DEFAULT if set(keep) == {n for n, on in known.items() if on} else ",".join(keep)}


def set_game(env: Mapping[str, str], name: str, on: bool) -> str:
    """The new setting value with `name` turned on or off, from the one `env` holds now. An exact list stays an exact
    list; the recommended set stays `default` plus what was added, less what was taken out."""
    known = universe()
    now = parse(env)[0]
    new = (now | {name}) if on else (now - {name})
    base = {n for n, d in known.items() if d}
    if new == base:
        return DEFAULT
    return ",".join([DEFAULT, *sorted(new - base)]) if base <= new else ",".join(sorted(new))
