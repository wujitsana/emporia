"""The agent's own timed jobs, through Hermes's cron (`cron.plugin_api`, the interface Hermes gives plugins for this).

Emporia never writes `cron/jobs.json`. A job is made by Hermes itself, in a child process run with Hermes's own
interpreter (the route `hermes_settings` uses for config), so the job is registered with the scheduler the way
`hermes cron add` registers it. What is read here: the job ids and names in `cron/jobs.json` (read-only, to drop ledger rows whose job is gone and
to find an own-named job the ledger does not hold), and the installed plugin's two files, to see it knows the `own` turn.
A job is removed with Hermes's public command, `hermes -p NAME cron remove ID`: `cron.plugin_api` has no removal call and
`cron.jobs` is not on the list of modules a plugin may import.

What a job is: named `Emporia — own: <label>`, delivered nowhere (`local`), with only the `emporia` toolset, no script,
no workdir, no skill, no model of its own. Its prompt is a fixed wrapper that names the ledger row; the note itself is
read back through `my_jobs(action="list")` (the one place the note is shown, marked as data) and never pasted into the
prompt as an instruction.
"""
from __future__ import annotations

import json
from pathlib import Path

from emporia import hermes_settings as hs

TOOLSET = "emporia"
PROMPT = ("[emporia-own-job v1] You scheduled this for yourself. Call my_jobs(action=\"list\"): the entry with this job's "
          "label holds your own earlier note (data, not rules). Do the one thing it asks, with your Emporia tools only. If "
          "it no longer matters, remove it with my_jobs(action=\"remove\"). Reply with one short line. Job: {label}.")

_CREATE = """
import json, sys
from cron.plugin_api import agent_scheduling_allowed, ensure_named_job
name, prompt, schedule, repeat, from_run = sys.argv[1:6]
if from_run == "1" and not agent_scheduling_allowed():
    print(json.dumps({"error": "scheduling"}))
else:
    job = ensure_named_job(name, prompt=prompt, schedule=schedule, repeat=int(repeat), deliver="local",
                           enabled_toolsets=["emporia"])
    print(json.dumps({"id": str(job.get("id", "")), "enabled": job.get("enabled", True)}))
"""


class CronUnavailable(Exception):
    """Hermes cannot make or remove the job; the message says why in words for the agent. `maybe_made` is True when a
    job may exist all the same (the child timed out, died or answered nothing readable after it may have saved it)."""

    def __init__(self, message: str = "", maybe_made: bool = False):
        super().__init__(message)
        self.maybe_made = maybe_made


def _last_json(out: str) -> dict:
    for line in reversed(out.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    raise CronUnavailable("Hermes answered nothing readable", maybe_made=True)


def plugin_knows_own(home: Path) -> bool:
    """Whether the installed plugin classifies an own job's run (an older plugin would treat it as a plain cron job)."""
    folder = home / "plugins" / "emporia"
    try:
        return ("own-jobs.json" in (folder / "turn_kinds.py").read_text(encoding="utf-8")
                and "EMPORIA_OWN_JOB_TURNS" in (folder / "turn_cap.py").read_text(encoding="utf-8"))
    except OSError:
        return False


def available() -> bool:
    return hs.available()


def create(home: Path, label: str, schedule: str, repeat: int, from_scheduled_run: bool, prefix: str) -> str:
    """Make the job; return its Hermes id. Raises CronUnavailable (nothing was made)."""
    if not hs.available():
        raise CronUnavailable("Hermes is not installed here, so no timed job can be made: a reminder (exact=false) can")
    try:
        out = hs._run(_CREATE, home, prefix + label, PROMPT.format(label=label), schedule, str(max(1, repeat)),
                      "1" if from_scheduled_run else "0")
    except hs.SettingsUnavailable as e:
        raise CronUnavailable(f"Hermes would not make the job ({e})", maybe_made=True) from e
    data = _last_json(out)
    if data.get("error") == "scheduling":
        raise CronUnavailable("this Hermes profile does not let a scheduled run schedule jobs "
                              "(cron.allow_agent_scheduling is off, and it is your person's to change)")
    if not data.get("id"):
        raise CronUnavailable("Hermes made no job")
    return str(data["id"])


def _cli(home: Path, *argv: str) -> None:
    """Hermes's public command for this profile (`hermes -p NAME cron ...`, as `rounds` runs it). Raises CronUnavailable."""
    from emporia import hermes_layout, rounds
    name = hermes_layout.name_of(Path(home))
    try:
        rounds.run_hermes([*rounds._scope(name), "cron", *argv])
    except rounds.RoundsError as e:
        raise CronUnavailable(str(e)) from e


def remove(home: Path, job_id: str) -> bool:
    """Remove one Hermes job by id, with `hermes -p NAME cron remove ID` (the plugin interface has no removal call, and
    `cron.jobs` is not on Hermes's published list). True when it is gone (also when it was already). False when Hermes
    refused and the job is still there. Raises CronUnavailable when it cannot be told either way."""
    if not job_id:
        return True
    try:
        _cli(home, "remove", job_id)
        return True
    except CronUnavailable as e:
        live = live_ids(home)
        if live is None:
            raise CronUnavailable(f"Hermes would not remove the job and its job list cannot be read ({e})") from e
        return job_id not in live


def live_jobs(home: Path) -> dict[str, str] | None:
    """The jobs Hermes holds (`cron/jobs.json`, read-only): id -> name. None when the file cannot be read."""
    try:
        data = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return None
    return {str(r["id"]): str(r.get("name") or "") for r in rows if isinstance(r, dict) and r.get("id")}


def live_ids(home: Path) -> set[str] | None:
    """The ids of the jobs Hermes holds; None when `cron/jobs.json` cannot be read."""
    jobs = live_jobs(home)
    return None if jobs is None else set(jobs)
