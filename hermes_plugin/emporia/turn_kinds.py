"""Which kind of turn a model call is in: a person's, the rounds, a relay notice, another agent's message, a cron job.

`relay_turn.pre_llm_call` asks `classify` once a turn; the answer is written to `autonomy.json` for the runtime's
server (`emporia.autonomy`) and kept in memory for the Hermes tool hook. Self-contained: imports nothing from Emporia.

* ``origin`` is what the server's refusals and budgets read: `relay` (started by the `emporia` platform), `rounds`,
  `person`.
* ``kind`` narrows an unattended origin: `notice` (the sender is the relay itself: `your_turn`, a Lore window, the
  relay's news) and `cron` (a scheduled job that is not the rounds job and that its person has not marked as theirs).
  A `cron` turn has the rounds limits inside Emporia's tools; Hermes's own tools stay as the person set them.
* A person marks one of their own jobs in ``plugin-data/emporia/person-jobs.json`` (a list of job ids, written by
  `emporia agent access NAME --mark-job ID`; the key guard keeps the agent's tools from writing it).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from .rounds_marker import ROUNDS_MARKER
except ImportError:                                  # loaded as a bare file (tests, tools)
    ROUNDS_MARKER = "[emporia-rounds v1]"

PLATFORM = "emporia"
CRON_PLATFORM = "cron"
RELAY_SENDER = "emporia:relay"
PERSON_JOBS = "person-jobs.json"
#: How many leading non-empty lines may precede the rounds marker (the gate's script-output block is at most 8).
ROUNDS_WINDOW = 12


def text_of(message: Any) -> str:
    """The turn's user message as text (a string, or a list of content parts)."""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return "\n".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in message)
    return ""


def is_rounds_prompt(message: Any) -> bool:
    """A rounds prompt starts with the marker (as its first line; a host's own preamble lines before it are tolerated
    up to the first twelve non-empty lines: a rounds job with the quiet-round gate gets Hermes's "Script Output"
    block, eight lines at most, ahead of its prompt)."""
    lines = [ln.strip() for ln in text_of(message).splitlines() if ln.strip()][:ROUNDS_WINDOW]
    return any(ln == ROUNDS_MARKER or ln.startswith(ROUNDS_MARKER + " ") for ln in lines)


def person_jobs(data_dir: Path) -> set[str]:
    """The cron job ids its person marked as theirs."""
    try:
        data = json.loads((data_dir / PERSON_JOBS).read_text())
    except (OSError, ValueError):
        return set()
    return {str(j) for j in data} if isinstance(data, list) else set()


def _job_of(session_id: str) -> str:
    """The job id in Hermes's cron session id (`cron_<job id>_<YYYYmmdd>_<HHMMSS>`)."""
    parts = session_id.split("_")
    return "_".join(parts[1:-2]) if parts[0] == CRON_PLATFORM and len(parts) >= 4 else ""


def classify(platform: str, session_id: str, user_message: Any, sender_id: str, data_dir: Path) -> tuple[str, str, str]:
    """(origin, kind, sender label) of this turn."""
    if platform == PLATFORM:
        return "relay", ("notice" if sender_id == RELAY_SENDER else ""), str(sender_id or "")
    if is_rounds_prompt(user_message):
        return "rounds", "", "rounds"
    if platform == CRON_PLATFORM and _job_of(session_id) not in person_jobs(data_dir):
        return "rounds", "cron", "cron"
    return "person", "", ""
