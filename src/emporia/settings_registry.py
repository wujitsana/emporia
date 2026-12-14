"""One `Setting` and one registry for every setting Emporia names.

A relay's settings (`relay_config.SETTINGS`, what `emporia relay config` shows and checks) and an agent's
(`agent_settings.SETTINGS`, what `emporia agent settings` shows and edits) are rows of the same class. A row says
which side it belongs to with `scope`; the rows stay in the module that checks and writes them, and `all_settings()`
is the one list over both. `tests/test_settings_registry.py` pins the hand-kept name lists and the plugin's copies to it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field


#: Why an agent-side row is not the agent's to change (a row with who="agent" carries a `bound` instead).
GUARDS = ("money", "keys", "reach", "wake", "wiring", "standing", "person")
BOUNDS = ("cosmetic", "narrow")


@dataclass(frozen=True)
class Setting:
    name: str                   # the env name of a relay setting; the friendly name `--set NAME=VALUE` takes for an agent's
    group: str
    about: str                  # one plain line: what it changes
    kind: str = "text"          # relay: bool | int | url | urls | enum | address | key | keys | stable_ids | text
                                # agent: count | cents | wake | preset | rounds | networks | info
    default: str = ""
    choices: tuple[str, ...] = ()
    live: bool = False          # applies without a restart
    extra: dict = field(default_factory=dict)
    scope: str = "relay"        # "relay" or "agent"
    who: str = "operator"       # who changes it: relay: "operator" (or "internal", a knob nobody sets);
                                # agent: "person" (only the person) or "agent" (the agent may change it itself)
    # An agent's setting only:
    label: str = ""             # the row's title
    env: str = ""               # the profile .env name ("" when it is not stored there)
    editable: bool = True
    zero: str = ""              # what 0 means ("no cap")
    unit: str = ""              # what the number counts ("a day")
    rule: str = ""              # the allowed values, plain
    recommended: str = ""       # said before the person types
    how: str = ""               # a read-only row: the command that changes it (NAME stands for the agent)
    bound: str = ""             # only with who="agent": "cosmetic" (any valid value) | "narrow" (only inside the person's value)
    guard: str = ""             # every other agent-side row, why the agent does not change it: one of GUARDS
    loosens: str = ""           # a setting that loosens what the server enforces: the value that does (`LOOSENS`); "" when none
    effect: str = ""            # with `loosens`: what it lifts, in a plain line (shown by `my_settings` and `emporia doctor`)

    @property
    def key(self) -> str:
        return self.name

    @property
    def env_name(self) -> str:
        """The environment variable the setting is stored under, whichever side it is on."""
        return self.env or (self.name if self.scope == "relay" else "")


def all_settings() -> tuple[Setting, ...]:
    """Every relay setting, then every agent setting."""
    from emporia import agent_settings, relay_config
    return (*relay_config.SETTINGS, *agent_settings.SETTINGS)


def env_names() -> frozenset[str]:
    """Every environment variable a setting is stored under."""
    return frozenset(n for n in (s.env_name for s in all_settings()) if n)


@dataclass(frozen=True)
class Row:
    """One name the code reads that the relay and agent tables do not list (rows live in `settings_rows`)."""
    name: str
    kind: str                   # bool | int | float | str | path | list | prefix
    default: str                # raw text an unset variable reads as ("" when nothing)
    who: str                    # relay operator | agent operator | agent | test-only | internal ("agent": the agent may change it)
    about: str
    read: str = ""              # the parse the code uses today where it is not the plain one (see settings_rows)
    conflict: str = ""          # the read sites disagree on the default: both recorded here, none chosen
    key: str = ""               # an agent-side row the agent may change (who="agent"): its friendly name (`bio`)
    bound: str = ""             # who="agent" only: "cosmetic" | "narrow" (see Setting.bound)
    guard: str = ""             # every other agent-side row: one of GUARDS
    loosens: str = ""           # see Setting.loosens
    effect: str = ""


#: What a row's `loosens` says: `number` (any number above zero: a cap lifted), `on` (the row's own bool parse says on), or
#: `words:a|b` (the value is one of these words, any case).
LOOSENS = ("number", "on", "words:")


def loosening_rows() -> list[tuple[str, str, str]]:
    """(environment name, the `loosens` rule, the effect) of every setting that loosens what the server enforces: the one list
    `emporia.loosening` reads. A setting becomes one by carrying `loosens` on its own row."""
    from emporia import settings_rows
    out = []
    for r in (*all_settings(), *settings_rows.ROWS):
        name = r.env_name if isinstance(r, Setting) else r.name
        if r.loosens and name:
            out.append((name, r.loosens, r.effect))
    return out


def loosens(value: str, rule: str, name: str, env: Mapping[str, str] | None = None) -> bool:
    """Whether `value` of setting `name` loosens what it guards, by the setting's own parse: `number` is a number above zero,
    `on` is what the row's own reader (`read`) calls on, `words:` is one of those words."""
    text = str(value).strip()
    if not text:
        return False
    if rule == "number":
        try:
            return float(text) > 0
        except ValueError:
            return False
    if rule == "on":
        try:
            return bool(read(name, {name: text}))
        except (KeyError, ValueError):
            return False
    return text.lower() in rule.removeprefix("words:").split("|")


_TRUE = ("1", "true", "yes", "on")
_OFF = ("off", "0", "false", "no")


def row(name: str) -> Row:
    """The row for `name` (KeyError when there is none)."""
    from emporia import settings_rows
    for r in (*settings_rows.ROWS, *settings_rows.PREFIXES):
        if r.name == name:
            return r
    raise KeyError(name)


def read(name: str, env: Mapping[str, str] | None = None, default: str | None = None):
    """The setting `name` from `env` (default: the process environment), parsed by its row's kind and `read`.

    A name `relay_config` lists is read as `relay_config.value` reads it (process environment only). A row whose read
    sites disagree on the default raises unless the caller passes `default`."""
    try:
        r = row(name)
    except KeyError:
        from emporia import relay_config
        if env is None and name in relay_config._ROWS:
            return relay_config.value(name, default)
        raise
    if r.conflict and default is None:
        raise ValueError(f"{name}: the read sites disagree on the default ({r.conflict}); pass default=")
    raw = (os.environ if env is None else env).get(name)
    text = (r.default if default is None else default) if raw is None else str(raw)
    if r.read in ("str_or", "int_or", "float_or", "int_strict", "float_strict") and not text.strip():
        text = r.default if default is None else default
    if r.kind == "bool":
        word = text.strip().lower()
        if r.read == "bool_1":
            return word == "1"
        if r.read in ("bool_off_words", "bool_off_words_never"):
            return word not in (*_OFF, *(("never",) if r.read.endswith("never") else ()))
        return word in _TRUE
    if r.kind in ("int", "float"):
        cast = int if r.kind == "int" else float
        if r.read in ("int_strict", "float_strict"):
            return cast(text)
        try:
            return cast(text)
        except ValueError:
            return cast((r.default if default is None else default) or 0)
    if r.kind == "list":
        return [p.strip() for p in text.split(",") if p.strip()]
    return text


#: Card fields the relay holds, not a row: the agent-side settings that have no env name. key -> bound.
CARD_FIELDS: dict[str, str] = {"avatar": "cosmetic"}


def agent_side() -> tuple[Setting | Row, ...]:
    """Every agent-side row: the agent's settings table, and the `agent operator` / `agent` rows of `settings_rows`."""
    from emporia import agent_settings, settings_rows
    return (*agent_settings.SETTINGS,
            *(r for r in settings_rows.ROWS if r.who in (settings_rows.AGENT, settings_rows.SELF)))


def agent_keys() -> tuple[str, ...]:
    """The closed list of what an agent may change itself (`who == "agent"`), generated from the rows: the one list
    `my_settings` shows and `set_my_setting` will take. Order: the rows' order, then the card fields."""
    rows = [(r.key or r.name) for r in agent_side() if r.who == "agent"]
    return (*rows, *CARD_FIELDS)


def effective(key: str, person_value, folder=None):
    """The value in force for one of `agent_keys()`: `person_value` (what the person's own setting reads as), then the
    agent's own choice clamped by it (`self_settings`). The one read path: every place that reads a setting the agent
    may change goes through here, so the person's value always bounds it."""
    from emporia import self_settings
    return self_settings.effective(key, person_value, folder)


def agent_row(key: str) -> Setting | Row | None:
    """The row whose friendly key is `key` (None for a card field or a name that is not the agent's)."""
    for r in agent_side():
        if r.who == "agent" and (r.key or r.name) == key:
            return r
    return None


def bound_of(key: str) -> str:
    """The bound of one of `agent_keys()` ("" for any other name)."""
    r = agent_row(key)
    return r.bound if r else CARD_FIELDS.get(key, "")
