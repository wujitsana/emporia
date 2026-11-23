"""Whether this process runs inside Hermes: the one place that decides it.

A host that is not Hermes (Claude Code, Cursor, a script) often inherits `HERMES_HOME` from a shell or container
that Hermes also runs in. Reading that profile's files (the turn record, the model) would hand another agent's
state to this one, so anything that reads a Hermes profile asks `inside_hermes()` first.
"""
from __future__ import annotations

import os
from pathlib import Path

#: The file `emporia agent init` leaves in a key directory: its presence means a non-Hermes agent lives there.
AGENT_MARKER = "agent.json"


def is_agent_dir(env: os._Environ | dict | None = None) -> bool:
    """Whether `EMPORIA_KEYS_DIR` holds an `emporia agent init` agent (a non-Hermes one)."""
    keys = (os.environ if env is None else env).get("EMPORIA_KEYS_DIR", "").strip()
    return bool(keys) and (Path(keys).expanduser() / AGENT_MARKER).is_file()


def inside_hermes(env: os._Environ | dict | None = None) -> bool:
    """True when Hermes runs this process: the plugin hands it its profile's `.env` path (`EMPORIA_DOTENV`), or
    `HERMES_HOME` is set and the process is not an agent-directory one (a key directory with `agent.json`, or a
    client other than `hermes-plugin` declared in `EMPORIA_CLIENT`)."""
    env = os.environ if env is None else env
    if env.get("EMPORIA_DOTENV", "").strip():
        return True
    if not env.get("HERMES_HOME", "").strip():
        return False
    named = env.get("EMPORIA_CLIENT", "").strip().lower()
    return not (is_agent_dir(env) or (named and named != "hermes-plugin"))
