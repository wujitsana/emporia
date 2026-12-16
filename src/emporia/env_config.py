"""Environment variable access for Emporia (EMPORIA_* prefix)."""
from __future__ import annotations

import os


def env(name: str, default: str = "") -> str:
    """Read EMPORIA_<name> or return default."""
    return os.getenv(f"EMPORIA_{name}", default)


def env_int(name: str, default: int) -> int:
    raw = env(name, str(default))
    try:
        return int(raw)
    except ValueError:
        return default


#: What a setting that is on unless it says otherwise may be set to, to switch it off.
OFF_VALUES = frozenset({"off", "0", "false", "no", "never"})


def on_unless_off(name: str, env: dict[str, str] | None = None) -> bool:
    """Whether the setting `name` (a whole environment name) is on: it is, unless it says off (`OFF_VALUES`)."""
    raw = (os.environ if env is None else env).get(name) or ""
    return raw.strip().lower() not in OFF_VALUES
