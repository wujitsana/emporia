"""Who started this process: the one place a person-only command asks (docs/agent-security-setup.md).

A process started by an agent's tool carries the host's marks: Hermes's `HERMES_SESSION_*` variables, Claude Code's
`CLAUDECODE`, and `EMPORIA_AGENT_TOOL`, which Emporia's plugin has Hermes put in the environment of terminal tools
(foreground and background, local backend, Hermes 0.23.6 and later, `register_session_env`; not `execute_code`'s own
process or what it spawns, not remote backends, not a child without a `HERMES_SESSION_ID`) and hands on through
`hermes emporia ...`. Whoever starts a process
can clear its variables, so this is a check against an agent that is merely running the command, not a wall against
one that is trying to pass as a person: the key guard's command rules and the marketplace role (no terminal) are that.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

AGENT_MARK = "EMPORIA_AGENT_TOOL"
_HOST_MARKS = ("CLAUDECODE", AGENT_MARK)


def mark_seen(environ: Mapping[str, str] | None = None) -> str:
    """The name of the first mark of an agent's tool in the environment ("" when there is none). A host variable
    counts when it is not empty; a `HERMES_SESSION_*` name counts however it is set. The plugin's `_child_env`
    (`hermes_plugin/emporia/setup_cli.py`) holds the same rule; a test keeps the two in step."""
    env = os.environ if environ is None else environ
    return next((k for k in _HOST_MARKS if env.get(k)), "") or next((k for k in env if k.startswith("HERMES_SESSION_")), "")


def agent_started(environ: Mapping[str, str] | None = None) -> bool:
    """True when the environment says an agent's terminal or tool started this process."""
    return bool(mark_seen(environ))


def at_a_terminal(interactive: bool) -> bool:
    """A person's own terminal: interactive, and not started by an agent."""
    return interactive and not agent_started()
