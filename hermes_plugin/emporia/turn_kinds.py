"""Which kind of turn a model call is in: a person's, the rounds, a relay notice, another agent's message, a cron job.

`relay_turn.pre_llm_call` asks `classify` once a turn; the answer is written to `autonomy.json` for the runtime's
server (`emporia.autonomy`) and kept in memory for the Hermes tool hook. Self-contained: imports nothing from Emporia.

* ``origin`` is what the server's refusals and budgets read: `relay` (started by the `emporia` platform), `rounds`,
  `person`, and `guest`: a turn on a messaging platform whose sender is not the person. Hermes admits more than its
  owner there (every id in an allowlist, every member of an allowed group chat, other bots, a webhook's payload), so
  a turn is the person's only on a local surface (the CLI, the TUI, the Desktop, the Webapp and the Hermes mobile app: the machine owner), or
  from a sender the person named: `EMPORIA_PERSON_SENDERS` (`platform:id`, comma list), else the platform's allowed
  users when that list holds exactly one id. A guest's turn has Hermes's own tools as set, and none of Emporia's money.
* ``kind`` narrows an unattended origin: `notice` (the sender is the relay itself: `your_turn`, a Lore window, the
  relay's news) and `cron` (a scheduled job that is not the rounds job and that its person has not marked as theirs).
  A `cron` turn has the rounds limits inside Emporia's tools; Hermes's own tools stay as the person set them.
* ``own`` narrows `rounds` for a scheduled job the agent made for itself (`my_jobs`, `own-jobs.json`): a run whose job id
  the own ledger holds. It has Emporia's tools only and the rounds limits, never a person's standing: the ledger is asked
  before the rounds marker and before `person-jobs.json`, so a note that spells the marker, or an id someone marked, changes
  nothing. A run whose job the scheduler names `Emporia — own: <label>` is `own` too, ledger row or not (a row lost
  or withheld leaves the job running under the same limits and budget). Its sender label is `own:<job id>` (the runtime lets such a turn remove that job and no other).
* A person marks one of their own jobs in ``plugin-data/emporia/person-jobs.json`` (a list of job ids, written by
  `emporia agent access NAME --mark-job ID`; the key guard keeps the agent's tools from writing it).
* Where Hermes says which scheduled run a turn is (``ctx.current_cron_execution()``, passed in as `cron`), that
  answer comes first: the scheduler sets it and no prompt can. A turn Hermes says is no scheduled run is never a
  rounds turn, whatever its text starts with, and a run's job id is the scheduler's. Without the call (an older
  Hermes), the marker line and the job id in the session id decide.
"""

from __future__ import annotations

import json
import re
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
OWN_JOBS = "own-jobs.json"
#: The name Hermes holds an own job under (`emporia.own_jobs.JOB_PREFIX`): the scheduler's own word for the run, so a job
#: whose ledger row was lost still runs as `own`, never as a plain cron job with no budget.
OWN_JOB_PREFIX = "Emporia — own: "
#: The rounds job's one name (`emporia.rounds.JOB_NAME`; twinned in tests/test_turn_kinds_rounds_name.py). When the scheduler
#: names the job, only this one may carry the rounds marker: a skill or `context_from` output Hermes puts ahead of
#: another job's prompt cannot make its runs rounds turns.
ROUNDS_JOB_NAME = "Emporia — rounds"
#: The surfaces of this machine's owner (Hermes: `gateway/owner_identity.py`): never a sender to check. An empty platform
#: is unknown, not local (Hermes's CLI and TUI pass "cli", so does `hermes -z`; only a library call passes none, see
#: `LIBRARY_PLATFORM` for the one case that is read as local): fail closed.
LOCAL_PLATFORMS = frozenset({"cli", "tui", "local", "desktop", "webapp", "web", "dashboard", "acp"})
#: What a top-level turn with no platform at all is recorded as (`relay_turn.pre_llm_call`; Hermes 1.0.0 passes none only
#: for an `AIAgent` built with no platform: its own `main`, `batch_runner`, the evals, a program that embeds Hermes). Done
#: only with no sender id, no parent and no scheduled run, so `""` itself stays out of `LOCAL_PLATFORMS`: a child, a cron
#: job, a relay turn or a guest never reads as local, and a lost origin entry (`person_turn` reads `""` then) is no local one.
LIBRARY_PLATFORM = "local"
#: A sender id that is no other person's: none at all, or the machine owner's own (`uid:N`, `sid:ID`: what Hermes mints
#: for its own Desktop, TUI and CLI peers, `gateway/owner_identity.py`). Any other sender id on a platform-less turn is
#: somebody the embedding program speaks for, and stays a guest's.
_OWNER_SENDER = re.compile(r"(?:uid|sid):[\w.-]+")


def owner_or_nobody(sender_id: Any) -> bool:
    text = str(sender_id or "").strip()
    return not text or bool(_OWNER_SENDER.fullmatch(text))
#: Platforms whose turns are a payload or a post, never a person typing: not the person even with an id. `bot_room` is
#: a member's seat in a Hermes group chat: every member bot, on this machine or another, writes there.
NEVER_PERSON = frozenset({"webhook", "api_server", "email", "msgraph_webhook", "relay", "bot_room"})
#: `classify(cron=NO_FACT)`: this Hermes does not say which scheduled run a turn is (no such call, or it failed).
NO_FACT = object()
PERSON_SENDERS = "EMPORIA_PERSON_SENDERS"
#: The platforms Hermes ships whose one allowed user is taken as the person: the plugin reads each list (`plugin.yaml`).
#: Left out, so the person names themselves in `EMPORIA_PERSON_SENDERS`: email and webhooks (never the person by a list);
#: ntfy (anyone who knows the topic sends as it); A2A (other agents); LINE, BlueBubbles and Photon (a chat's id stands in
#: for a sender that has none, so a listed group makes every such member that id); IRC and SMS (a nick or a number can be
#: claimed by someone else).
USER_LISTS = (
    "BUZZ_ALLOWED_USERS", "DISCORD_ALLOWED_USERS", "GOOGLE_CHAT_ALLOWED_USERS", "MATRIX_ALLOWED_USERS",
    "MATTERMOST_ALLOWED_USERS", "SIGNAL_ALLOWED_USERS", "SIMPLEX_ALLOWED_USERS", "SLACK_ALLOWED_USERS",
    "TEAMS_ALLOWED_USERS", "TELEGRAM_ALLOWED_USERS", "WHATSAPP_ALLOWED_USERS", "WHATSAPP_CLOUD_ALLOWED_USERS",
)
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


def own_jobs(data_dir: Path) -> set[str]:
    """The Hermes job ids of the timed jobs the agent scheduled for itself (a row names its job in `hermes_id`)."""
    try:
        data = json.loads((data_dir / OWN_JOBS).read_text())
    except (OSError, ValueError):
        return set()
    rows = data.get("jobs") if isinstance(data, dict) else None
    return {r["hermes_id"] for r in rows if isinstance(r, dict) and isinstance(r.get("hermes_id"), str) and r["hermes_id"]} \
        if isinstance(rows, list) else set()


def _job_of(session_id: str) -> str:
    """The job id in Hermes's cron session id (`cron_<job id>_<YYYYmmdd>_<HHMMSS>`)."""
    parts = session_id.split("_")
    return "_".join(parts[1:-2]) if parts[0] == CRON_PLATFORM and len(parts) >= 4 else ""


def _ids(raw: str) -> list[str]:
    return [p.strip() for p in str(raw or "").split(",") if p.strip()]


def person_senders(platform: str, setting: Any) -> set[str]:
    """The sender ids that are the person on this messaging platform: those `EMPORIA_PERSON_SENDERS` lists for it
    (`platform:id`); when the setting is unset, the platform's allowed users if that list holds exactly one id. A setting
    that is set but names none for this platform names nobody."""
    listed = str(setting(PERSON_SENDERS) or "").strip()
    if listed:
        return {i.split(":", 1)[1].strip().lower() for i in _ids(listed)
                if ":" in i and i.split(":", 1)[0].strip().lower() == platform}
    allowed = _ids(setting(f"{platform.upper()}_ALLOWED_USERS") or setting("GATEWAY_ALLOWED_USERS"))
    return {allowed[0].lower()} if len(allowed) == 1 else set()


def is_person(platform: str, sender_id: str, setting: Any) -> bool:
    """Whether a turn on `platform` from `sender_id` is the person's: a local surface, or a sender the person named."""
    if platform in NEVER_PERSON:
        return False
    if platform in LOCAL_PLATFORMS:
        return True
    return bool(sender_id) and str(sender_id).strip().lower() in person_senders(platform, setting)


def describe(setting: Any) -> str:
    """For `emporia doctor`: which platforms count as the person, in one line."""
    import re
    names = {n[:-len("_ALLOWED_USERS")].lower() for n in USER_LISTS if setting(n)}
    names = sorted(names | ({"gateway"} if setting("GATEWAY_ALLOWED_USERS") else set()))
    listed = [i for i in _ids(setting(PERSON_SENDERS)) if re.fullmatch(r"[A-Za-z0-9_.-]+:\S+", i)]
    local = "the CLI, the TUI, the Desktop, the Webapp and the Hermes mobile app (this machine's owner)"
    if listed:
        return f"{local}; and from {', '.join(listed)} ({PERSON_SENDERS})"
    single = [p for p in names if p != "gateway" and len(_ids(setting(f"{p.upper()}_ALLOWED_USERS"))) == 1]
    return (f"{local}" + (f"; and, each with its one allowed user: {', '.join(single)}" if single else "")
            + f". Any other messaging sender is a guest: nothing is paid in its turns. Name yours: {PERSON_SENDERS}=platform:id")


def is_scheduled(platform: str, cron: Any = NO_FACT) -> bool:
    """Whether this turn is a scheduled run: Hermes says so (`cron` is the run), or it is on the cron platform. The runtime
    asks it of a person's marked job too, whose turn is the person's in every other way (Hermes's own switch for agents
    scheduling jobs, `cron.allow_agent_scheduling`, applies to any scheduled run)."""
    return platform == CRON_PLATFORM or (cron is not NO_FACT and cron is not None)


def classify(platform: str, session_id: str, user_message: Any, sender_id: str, data_dir: Path,
             setting: Any = None, cron: Any = NO_FACT) -> tuple[str, str, str]:
    """(origin, kind, sender label) of this turn. `setting` reads a profile setting by name (default: the environment).
    `cron` is Hermes's answer to "which scheduled run is this" (`ctx.current_cron_execution()`): the run (it has a
    `job_id`), None (no scheduled run), or `NO_FACT` when this Hermes cannot say."""
    if setting is None:
        import os
        setting = lambda name: os.environ.get(name, "")
    if platform == PLATFORM:
        return "relay", ("notice" if sender_id == RELAY_SENDER else ""), str(sender_id or "")
    scheduled, job, marker = platform == CRON_PLATFORM, _job_of(session_id), True
    if cron is not NO_FACT and cron is not None:
        scheduled, job = True, str(getattr(cron, "job_id", "") or "")     # the scheduler's own word for run and job
    elif cron is None and not (scheduled and job):
        # Hermes says this is no scheduled run, and the session is not the scheduler's either (a cron label on another
        # session id is a job's delegated child): no text makes it a rounds turn or a person's marked job.
        marker, job = False, ""
    if not scheduled and not is_person(platform, sender_id, setting):
        return "guest", "", str(sender_id or "")[:80]     # first: a guest who types the rounds marker stays a guest
    named = str(getattr(cron, "job_name", "") or "") if cron is not NO_FACT and cron is not None else ""
    if scheduled and job and (job in own_jobs(data_dir) or named.startswith(OWN_JOB_PREFIX)):
        return "rounds", "own", f"own:{job}"      # before the marker and the person's marks: the ledger and the name decide
    if marker and is_rounds_prompt(user_message) and (not named or named == ROUNDS_JOB_NAME):
        return "rounds", "", "rounds"
    if scheduled:                       # a scheduled job: its person's when they marked it, else the rounds' limits
        return ("person", "", "") if job and job in person_jobs(data_dir) else ("rounds", "cron", "cron")
    return "person", "", ""
