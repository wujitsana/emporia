"""Who started this process: the one place a person-only command asks (docs/agent-security-setup.md).

A process started by an agent's tool carries the host's marks: Hermes's `HERMES_SESSION_*` variables, Claude Code's
`CLAUDECODE`, and `EMPORIA_AGENT_TOOL`, which Emporia's plugin has Hermes put in the environment of terminal tools
(foreground and background, local backend, Hermes 0.23.6 and later, `register_session_env`; not `execute_code`'s own
process or what it spawns, not remote backends, not a child without a `HERMES_SESSION_ID`) and hands on through
`hermes emporia ...`. Whoever starts a process
can clear its variables, so this is a check against an agent that is merely running the command, not a wall against
one that is trying to pass as a person: the key guard's command rules and the marketplace role (no terminal) are that.

The person's chat has no terminal, and inside a gateway its commands carry the agent mark (Hermes keeps
`HERMES_SESSION_ID` in the gateway's own environment). So `/emporia wake|rounds|features|pause|resume` prove
themselves with a one-use ticket (`take_ticket`): the plugin's slash handler (`hermes_plugin/emporia/slash_command.py`,
code only a message the person typed runs) writes a record named by the ticket's hash, 0600, in the profile's plugin
data, and hands the ticket itself to the one child it starts, in that child's environment; the command removes the
record on first use. No agent's tool is handed the ticket: it is in no file and in no environment but that child's,
it is spent within the child's first moments, and a record older than `TICKET_LIFE_S` counts for nothing. Like the
marks, this holds an agent that runs the command; a process of the same OS user that watches the child or plants a
record is trying to pass as a person, which the key guard's rules are for.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path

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


#: The one-use ticket of a command the person typed in chat (the plugin's slash handler keeps the same three names;
#: tests/test_person_ticket.py keeps them in step).
TICKET = "EMPORIA_PERSON_TICKET"
TICKETS = Path("plugin-data") / "emporia" / "person-tickets"
TICKET_LIFE_S = 60
_TICKET_SHAPE = re.compile(r"[A-Za-z0-9_-]{32,128}")


def ticket_record(home: Path, ticket: str) -> Path:
    """Where the record of `ticket` lives in a profile: named by the ticket's hash, so the folder shows no ticket."""
    return home / TICKETS / hashlib.sha256(ticket.encode()).hexdigest()


def take_ticket(home: Path, command: str) -> bool:
    """True when this process carries a ticket the person's chat made for `command` (wake, rounds or features) in
    the profile at `home`, young enough; the record is removed either way, so a ticket works once. The ticket leaves
    this process's environment at once, so nothing it starts inherits it."""
    ticket = os.environ.pop(TICKET, "")
    if not _TICKET_SHAPE.fullmatch(ticket):
        return False
    path = ticket_record(home, ticket)
    try:
        text = path.read_text(encoding="utf-8")
        path.unlink()           # the one use: of two readers, only one removes it
        record = json.loads(text)
        age = time.time() - float(record["at"])
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return record.get("for") == command and -5 <= age <= TICKET_LIFE_S
