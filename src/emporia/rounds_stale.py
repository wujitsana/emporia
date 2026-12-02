"""Is the rounds job's stored prompt the one `emporia rounds on` would write now?

The marker line (`[emporia-rounds v1]`) never changes, so it cannot show a prompt that names a tool this release
removed. Doctor compares a hash of the prompt it would write now with the stored job's prompt instead. Hermes's CLI
does not print a job's prompt, so it is read (read-only) from the profile's `cron/jobs.json`; nothing is written.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from emporia import rounds


def prompt_hash(text: str) -> str:
    """A short hash of a prompt, line endings and surrounding blank space ignored."""
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()[:12]


def stored_prompt(profile_dir: Path, job_id: str) -> str | None:
    """The prompt of job `job_id` in this profile's `cron/jobs.json`; None when it cannot be read."""
    try:
        data = json.loads((Path(profile_dir) / "cron" / "jobs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = data.get("jobs") if isinstance(data, dict) else data
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("id") == job_id and isinstance(row.get("prompt"), str):
            return row["prompt"]
    return None


def expected_prompt(profile_dir: Path) -> str | None:
    """What `rounds on` would write now for this profile (its chosen template's variant); None when unknown."""
    from emporia import templates
    try:
        return rounds.prompt_text(template=templates.current(profile_dir), profile_dir=profile_dir)
    except Exception:  # noqa: BLE001 — a template that cannot be read is "unknown", not a doctor crash
        return None


def check(profile_dir: Path, job_id: str) -> tuple[str, str]:
    """("current" | "stale" | "unknown", a note naming both hashes for a stale one)."""
    stored = stored_prompt(profile_dir, job_id)
    want = expected_prompt(profile_dir)
    if stored is None or want is None:
        return "unknown", ""
    a, b = prompt_hash(stored), prompt_hash(want)
    if a == b:
        return "current", ""
    return "stale", f"the stored prompt is {a}; the one this release writes is {b}"
