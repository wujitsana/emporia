"""Whether this process runs inside Hermes: the one place that decides it.

A host that is not Hermes (Claude Code, Cursor, a script) often inherits `HERMES_HOME` from a shell or container
that Hermes also runs in. Reading that profile's files (the turn record, the model) would hand another agent's
state to this one, so anything that reads a Hermes profile asks `inside_hermes()` first.
"""
from __future__ import annotations

import os

from emporia import profile_paths

#: The file `emporia agent init` leaves in a key directory: its presence means a non-Hermes agent lives there.
AGENT_MARKER = "agent.json"


def inside_hermes(env: os._Environ | dict | None = None) -> bool:
    """True when Hermes runs this process: the plugin hands it its profile's `.env` path (`EMPORIA_DOTENV`), or
    `HERMES_HOME` is set and the process is not an agent-directory one (a key directory with `agent.json`, or a
    client other than `hermes-plugin` declared in `EMPORIA_CLIENT`). The rule lives in `profile_paths`."""
    return profile_paths.inside_hermes(env)
