"""One `Setting` and one registry for every setting Emporia names.

A relay's settings (`relay_config.SETTINGS`, what `emporia relay config` shows and checks) and an agent's
(`agent_settings.SETTINGS`, what `emporia agent settings` shows and edits) are rows of the same class. A row says
which side it belongs to with `scope`; the rows stay in the module that checks and writes them, and `all_settings()`
is the one list over both. `tests/test_settings_registry.py` pins the hand-kept name lists and the plugin's copies to it.
"""

from __future__ import annotations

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
