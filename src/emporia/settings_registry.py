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
    who: str                    # relay operator | agent operator | test-only | internal
    about: str
    read: str = ""              # the parse the code uses today where it is not the plain one (see settings_rows)
    conflict: str = ""          # the read sites disagree on the default: both recorded here, none chosen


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
