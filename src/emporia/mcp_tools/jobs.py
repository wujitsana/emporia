"""`my_jobs`: the one way the agent schedules for itself. The logic and every limit are `emporia.own_jobs`."""

from __future__ import annotations

from typing import Any

from emporia import mcp_server as ms
from emporia import own_jobs


def my_jobs(action: str = "list", label: str = "", note: str = "", every: str = "", at: str = "", after: str = "",
            exact: bool = False, job_id: str = "") -> dict[str, Any]:
    """Your own reminders and timed jobs: list them, add one, or remove one (see mcp_surface.DESCRIPTIONS)."""
    return own_jobs.tool(action, label, note, every, at, after, exact, job_id, ms.AGENT_ID)
