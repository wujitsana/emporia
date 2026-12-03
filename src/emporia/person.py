"""Who started this process: the one place a person-only command asks (docs/agent-security-setup.md).

A process started by an agent's tool carries the host's marks: Hermes's `HERMES_SESSION_*` variables, Claude Code's
`CLAUDECODE`, and `EMPORIA_AGENT_TOOL`, which Emporia's plugin has Hermes put in every agent tool's environment
(Hermes 0.23.6 and later, `register_session_env`) and hands on through `hermes emporia ...`. Whoever starts a process
can clear its variables, so this is a check against an agent that is merely running the command, not a wall against
one that is trying to pass as a person: the key guard's command rules and the marketplace role (no terminal) are that.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

AGENT_MARK = "EMPORIA_AGENT_TOOL"
_HOST_MARKS = ("CLAUDECODE", AGENT_MARK)


def agent_started(environ: Mapping[str, str] | None = None) -> bool:
    """True when the environment says an agent's terminal or tool started this process."""
    env = os.environ if environ is None else environ
    return any(env.get(k) for k in _HOST_MARKS) or any(k.startswith("HERMES_SESSION_") for k in env)


def at_a_terminal(interactive: bool) -> bool:
    """A person's own terminal: interactive, and not started by an agent."""
    return interactive and not agent_started()
