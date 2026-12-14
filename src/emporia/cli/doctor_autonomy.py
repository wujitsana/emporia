"""`emporia doctor`: the states where the autonomy guards refuse everything and say nothing, one plain line each, and only
when the state holds. Each reads through the module that owns the file or the setting (`self_settings`, `own_jobs`,
`hermes_cron`, `desktop_control`); nothing is parsed twice. The jobs that Hermes no longer holds, ones it holds that no
record names, and records it has not confirmed are `doctor_profile.doctor_own_jobs`'s."""

from __future__ import annotations

import re
from pathlib import Path

from emporia import profile_paths
from emporia.cli.common import Report

#: What the profile's chat platforms are, from the config and the allowed-user settings (the platform names Emporia itself
#: runs on are not messaging platforms).
_ALLOWED = re.compile(r"([A-Z][A-Z0-9_]*?)_ALLOWED_USERS")


def chat_platforms(cfg: dict, dotenv: dict[str, str]) -> list[str]:
    """The messaging platforms this profile's gateway serves: enabled in its config, or with an allowed-user list."""
    from emporia import desktop_control
    names = [p for p in desktop_control._platforms(cfg) if p not in desktop_control.PLATFORMS_IN_USE and p != "api_server"]
    for key in dotenv:
        m = _ALLOWED.fullmatch(key)
        if m and m.group(1) != "GATEWAY" and dotenv.get(key):
            names.append(m.group(1).lower())
    return sorted(dict.fromkeys(names))


def busy_mode(cfg: dict, dotenv: dict[str, str]) -> str:
    """The busy-input mode Hermes will use (the setting wins over the config file), lowercase; "" when none is named."""
    named = str(dotenv.get("HERMES_GATEWAY_BUSY_INPUT_MODE") or "").strip().lower()
    if named:
        return named
    display = cfg.get("display") if isinstance(cfg.get("display"), dict) else {}
    return str(display.get("busy_input_mode") or "").strip().lower()


def doctor_autonomy(rep: Report, profile: Path, cfg: dict, dotenv: dict[str, str]) -> None:
    from emporia import hermes_cron, own_jobs, self_settings
    name = profile.name
    scope = f"-p {name} " if name != "default" else ""
    folder = profile_paths.of(profile).data

    chats = chat_platforms(cfg, dotenv)
    if chats and busy_mode(cfg, dotenv) != "queue":
        rep.warn(f"{', '.join(chats)} is on and display.busy_input_mode is not queue: Emporia's approval questions are "
                 "refused in those chats, so a command that needs your yes is blocked there and you run it yourself",
                 f"hermes {scope}config set display.busy_input_mode queue")

    if self_settings.read(folder).get("broken"):
        rep.warn("the agent's settings record (self.json) cannot be read, so its lock reads as none: it changes none of "
                 "its own settings, and none it chose applies",
                 f"repair it, or remove {folder / self_settings.FILE} (its choices go back to yours)")

    unreadable = own_jobs.unreadable(folder)
    if unreadable:
        rep.warn("the agent's jobs record (own-jobs.json) cannot be read, so it reads as empty and the next job the agent "
                 "makes writes over it; a timed job Hermes still holds then runs with no record",
                 f"hermes {scope}cron list shows every job named Emporia — own:; repair or remove "
                 f"{folder / own_jobs.FILE}")

    rows = [] if unreadable else own_jobs.jobs(folder)
    timed = [r for r in rows if r.get("carrier") == own_jobs.TIMED]
    if timed and own_jobs.budget(dotenv) == 0:
        rep.warn(f"own_job_turns is 0 but the agent holds {len(timed)} timed job(s): every time one fires its turn is "
                 "skipped, and it still counts toward the job's 30 fires",
                 f"emporia agent settings {name} --set own_job_turns=4   (or drop them: emporia agent access {name} "
                 "--drop-job all)")

    if (profile / "plugins" / "emporia").is_dir() and not hermes_cron.plugin_knows_own(profile):
        rep.warn("the Emporia plugin in this profile is older than the runtime: it does not know the turns of the agent's "
                 "own jobs, so timed jobs are refused (a reminder still works)",
                 f"hermes {scope}plugins update emporia, then restart the gateway")

    cron = cfg.get("cron") if isinstance(cfg.get("cron"), dict) else {}
    from_rounds = [r for r in timed if r.get("made_in") == "rounds"]
    if from_rounds and cron.get("allow_agent_scheduling") is not True:
        rep.warn(f"the agent holds {len(from_rounds)} timed job(s) it made from its rounds, and Hermes's "
                 "cron.allow_agent_scheduling is off: it cannot make or renew one from a round, so they end at their 30 "
                 "fires",
                 f"hermes {scope}config set cron.allow_agent_scheduling true   (your choice: it lets any scheduled run of "
                 "this profile make jobs)")


def doctor_signer_note(rep: Report, profile: Path, dotenv: dict[str, str], wake_mode: str, rounds_state: str) -> None:
    """One informational line, never a warning and never a question: an agent that runs with no one at the keyboard and
    has no signer keeps its keys in this profile's folder, where its own code can reach them. Silent when a signer is
    set, or when nothing runs unattended. The default is unchanged: no signer on a testnet."""
    if dotenv.get("EMPORIA_SIGNER_URL"):
        return
    from emporia import own_jobs
    ways = []
    if wake_mode in ("direct", "open"):
        ways.append(f"wake {wake_mode}")
    if rounds_state and not rounds_state.startswith(("off", "unknown", "paused")):
        ways.append("rounds")
    folder = profile_paths.of(profile).data
    if (own_jobs.budget(dotenv) > 0 and not own_jobs.unreadable(folder)
            and any(r.get("carrier") == own_jobs.TIMED for r in own_jobs.jobs(folder))):
        ways.append("its own timed jobs")
    if ways:
        rep.note(f"it runs with no one at the keyboard ({', '.join(ways)}) and its keys are in this profile's folder; a "
                 "separate signer keeps them out of reach of the agent's own code. Optional on testnet "
                 "(docs/agent-security-setup.md, The signer)")
