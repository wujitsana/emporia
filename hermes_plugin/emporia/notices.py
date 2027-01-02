"""Emporia notices: what the person may want to know, in fixed words, and the optional daily message.

Two parts, both read-only about Emporia and about Hermes:

* `collect()`: the notices that hold now. The runtime behind the plugin,
  game moves the daily turn cap held back today, a reply waiting over 30 minutes with no round scheduled, the
  rounds job paused or its last round failed, a command of the agent's that stopped at a person check today, a game
  the clock ended against the agent (once per game, for a day), and the relay's own update note. The dashboard tab shows them; `hermes emporia notices status` prints them.
* the opt-in job (`hermes emporia notices on`, or `/emporia notices on` in a chat, the Hermes mobile app's included):
  one Hermes cron job per profile, `no_agent`, whose script runs `hermes emporia notices check` and prints at most
  one message a day (the default) or, when the person chose a shorter cadence (`--every 1h|3h|6h|12h`), one message
  per run that holds something new since the last report, or nothing. Hermes delivers that to the person's own
  channel (`--deliver <platform>`, the platform's home channel, or `push` for the Hermes mobile app); Emporia never
  holds chat credentials (catalog rule 11) and never sends anything itself.
* the recap, in that same message: what the agent finished, earned and has waiting since the last check (games with
  their outcomes, practice games, quests, likes, XP, level, Renown, season place), from the runtime's read-only
  `peek recap`. Numbers in fixed sentences; a quiet period adds nothing, and a runtime with no such view (one
  release back) leaves the message as it was. Beside it, counts only: new DMs, mentions and replies, invitations
  (`peek inbox`), payments waiting for the person (`signer pending`: ids, with the `/emporia approve|deny` lines),
  and a game card for each newly finished public game.

Every text is fixed here. Nothing a relay or another agent wrote is ever repeated: the relay's update note is
only noticed (a frame of its type is in the inbox) and said again in our own words. No text carries a link, except
a game card's: the replay page of a finished PUBLIC game, built from the agent's own configured relay address and a
game id that matched a strict pattern (nothing but those two is joined into it).
Nothing here fetches or installs code (catalog rule 3): it looks at no Hermes catalog file, and
the update commands are only printed.

Stdlib only, no import of Emporia: it loads standalone by path (the dashboard API and the cron script do).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

try:
    from ._common import (TOOL_ENV, HERMES_ENV, _own_server_alone, base_env as _base_env, data_of, home as _home, host,
                          make_folder, profile_config, profile_paths, setting as _setting)
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_common", _Path(__file__).with_name("_common.py"))
    _common = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_common)
    _home, host, make_folder = _common.home, _common.host, _common.make_folder
    data_of, profile_paths = _common.data_of, _common.profile_paths
    _own_server_alone, profile_config, _setting = _common._own_server_alone, _common.profile_config, _common.setting
    TOOL_ENV, HERMES_ENV, _base_env = _common.TOOL_ENV, _common.HERMES_ENV, _common.base_env

HERE = Path(__file__).resolve().parent
JOB_NAME = "Emporia — notices"
SCRIPT = "emporia_notices.py"
#: Once a day at 09:00 (the schedule is the person's local time, as Hermes reads it).
SCHEDULE = "0 9 * * *"
#: How often the job runs: `daily` (the default; at most one message a day) or every N hours (a message only when
#: something is new since the last one). `emporia rounds on --every` takes the same hour words.
EVERY = ("1h", "3h", "6h", "12h", "daily")
DEFAULT_EVERY = "daily"
STATE_FILE = "notices_state.json"
RELAY_NOTE_FRAME = "relay_update_note"
WAITING_REPLY_S = 1800
ROUNDS_JOB = "Emporia — rounds"
#: Local records the notices read, in the plugin's own data (never from the relay): the runtime's note of a game the clock
#: ended against the agent (`emporia.clock_loss`), and the key guard's count of commands stopped at a person check
#: (`turn_cap.note_person_stop`).
CLOCK_FILE = "clock_losses.json"
#: The reminders and timed jobs the agent made for itself: only their number and ids are read, never a label or a note.
OWN_JOBS_FILE = "own-jobs.json"
CLOCK_SHOWN_S = 24 * 3600
SELF_FILE = "self.json"
CLOCK_SHOWN_MAX = 5
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_GAME_LABEL = re.compile(r"[a-z0-9-]{0,40}")
_RUN_ROW = re.compile(r"^\s*[0-9a-f]{6,64}\s+(?P<status>\w+)\s+(?:delivery=.*?\s+)?job=(?P<job>[0-9a-f]+)\b")
_TIMEOUT_S = 90
_ID_LINE = re.compile(r"^\s*([0-9a-f]{8,32})\s+\[([^\]]+)\]\s*$")
_NAME_LINE = re.compile(r"^\s+Name:\s*(.*?)\s*$")
_PLATFORM = re.compile(r"[a-z][a-z0-9_]{1,31}")
#: One chat on a platform (`platform:chat_id`, the chat `/emporia notices on` was typed in): Hermes delivers a job there.
_CHAT = re.compile(r"-?[A-Za-z0-9_@.+=-]{1,128}")
_ID = re.compile(r"[A-Za-z0-9_-]{3,64}")          # a payment's id, as the chat command takes it

#: The script written into the profile's `scripts/` folder (a bare filename is how Hermes resolves a no-agent job's
#: script). It only asks Hermes's own CLI for the check, as the rounds gate asks `peek next`; trouble means silence.
SCRIPT_TEXT = '''#!/usr/bin/env python3
"""Emporia notices. Written by `hermes emporia notices on`, removed by `hermes emporia notices off`.
Prints one short message when something is new (at most one a day on the daily cadence; Hermes delivers it as is)
and nothing when nothing is new."""
import os
import shutil
import subprocess
from pathlib import Path

HERMES = __HERMES__
#: The environment names a `hermes` child is given (the plugin's one allowlist, written in when the script is made).
PASS_ENV = __PASS_ENV__
PROFILE = Path(__file__).resolve().parent.parent


def main() -> None:
    hermes = HERMES if HERMES and Path(HERMES).exists() else shutil.which("hermes")
    if not hermes:
        return
    try:
        out = subprocess.run([hermes, "emporia", "notices", "check"], capture_output=True, text=True, timeout=240,
                             stdin=subprocess.DEVNULL, env={**{k: v for k, v in os.environ.items() if k in PASS_ENV or k.startswith("LC_")},
                                  "HERMES_HOME": str(PROFILE)})
    except Exception:
        return
    if out.returncode == 0 and out.stdout.strip():
        print(out.stdout.strip())


main()
'''


def schedule_of(every: str) -> str:
    """The Hermes schedule of a cadence (`EVERY`)."""
    return SCHEDULE if every == "daily" else f"every {int(every[:-1])}h"


def every_words(every: str) -> str:
    """A cadence in words: "every day", "every hour", "every 3 hours"."""
    return "every day" if every == "daily" else "every hour" if every == "1h" else f"every {int(every[:-1])} hours"


def script_text(hermes: str) -> str:
    """SCRIPT_TEXT with the Hermes program and the allowlisted environment names written in."""
    return SCRIPT_TEXT.replace("__HERMES__", repr(hermes)).replace("__PASS_ENV__", repr(tuple(TOOL_ENV + HERMES_ENV)))


def profile_name(home: Path | None = None) -> str:
    return profile_paths.of(home or _home()).name


def _scope(home: Path | None = None) -> str:
    name = profile_name(home)
    return "" if name == "default" else f"-p {name} "


def plugin_update_command(home: Path | None = None) -> str:
    """The one command that moves a catalog install of this plugin (Hermes 0.23.2 and later: `hermes plugins update`)."""
    return f"hermes {_scope(home)}plugins update emporia"


def runtime_update_command(home: Path | None = None) -> str:
    return f"hermes {_scope(home)}emporia update"


def plugins_differ(homes: list[Path], pin: str) -> list[Path]:
    """The profiles at `homes` (that share one runtime) whose own copy of the plugin pins a commit other than `pin`.
    Each agent profile holds its own copy, and a shared runtime can be at only one commit, so setup and
    `hermes emporia update` wait until they agree (else one profile's update undoes another's)."""
    return [h for h in homes
            if (theirs := _read_json(h / "plugins" / "emporia" / "emporia_source.json").get("sha")) and theirs != pin]


# ── what holds now ─────────────────────────────────────────────────────────────────────────────────────────────

def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def plugin_version() -> str:
    try:
        for line in (HERE / "plugin.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""


def plugin_pin() -> str:
    return str(_read_json(HERE / "emporia_source.json").get("sha") or "")


def _money_guard():
    try:
        from . import money_guard
        return money_guard
    except ImportError:                                     # loaded by path (the cron check, the dashboard API)
        import importlib.util
        spec = importlib.util.spec_from_file_location("emporia_money_guard", HERE / "money_guard.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def _turn_cap():
    try:
        from . import turn_cap
        return turn_cap
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location("emporia_turn_cap", HERE / "turn_cap.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def _env_of(home: Path | None = None) -> dict[str, str]:
    """The environment of every `hermes` child: the plugin's one allowlist (`_common.base_env`), HERMES_HOME the profile's."""
    return _base_env(home)


def hermes_bin() -> str:
    return os.environ.get("EMPORIA_HERMES_BIN", "").strip() or shutil.which("hermes") or ""


def run_hermes(argv: list[str], home: Path | None = None) -> str:
    """Hermes's public CLI for this profile, stdin closed; its stdout. Raises OSError on any trouble."""
    hermes = hermes_bin()
    if not hermes:
        raise OSError("no hermes on PATH")
    env = _env_of(home)
    try:
        out = subprocess.run([hermes, *argv], capture_output=True, text=True, timeout=_TIMEOUT_S, check=False,
                             stdin=subprocess.DEVNULL, env=env)
    except subprocess.SubprocessError as e:
        raise OSError(type(e).__name__) from e
    if out.returncode != 0:
        raise OSError(((out.stderr or out.stdout).strip().splitlines() or ["failed"])[-1][-200:])
    return out.stdout


def _peek(what: str, home: Path) -> dict | None:
    """The runtime's read-only `peek WHAT` (it moves nothing), as a dict; None when it cannot be read."""
    try:
        line = (run_hermes(["emporia", "peek", what], home).strip().splitlines() or [""])[-1]
        d = json.loads(line)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("success") is True else None


def rounds_trouble(home: Path) -> str:
    """"off" when the profile's rounds job is paused, "failing" when its last round failed (Hermes's own run record,
    read-only), "" when it is fine, absent (never turned on: nothing to tell) or cannot be read."""
    try:
        listing = run_hermes(["cron", "list", "--all"], home)
    except OSError:
        return ""
    cur_id, cur_state = "", ""
    for line in listing.splitlines():
        m = _ID_LINE.match(line)
        if m:
            cur_id, cur_state = m.group(1), m.group(2).strip().lower()
            continue
        n = _NAME_LINE.match(line)
        if n and cur_id and n.group(1) == ROUNDS_JOB:
            if cur_state.startswith("paus"):
                return "off"
            try:
                runs = run_hermes(["cron", "runs", cur_id, "--limit", "5"], home)
            except OSError:
                return ""
            for row in runs.splitlines():       # newest first, as Hermes prints them
                r = _RUN_ROW.match(row)
                if r and r["job"] == cur_id and r["status"].lower() != "claimed":
                    return "failing" if r["status"].lower() in ("failed", "unknown") else ""
            return ""
    return ""


def _person_stops(home: Path) -> int:
    """Commands of the agent's that stopped at a person check today (UTC), as the key guard counted them."""
    try:
        return _turn_cap().person_stops(home)
    except Exception:  # noqa: BLE001
        return 0


def _clock_losses(home: Path, now: float) -> list[dict]:
    """Games the clock ended against the agent in the last day, newest last: [{"sid", "module"}], each id and name
    cleaned (the runtime wrote them down from the relay's frame, `emporia.clock_loss`). At most five."""
    data = _read_json(data_of(home) / CLOCK_FILE)
    out = []
    for g in data.get("games") if isinstance(data.get("games"), list) else []:
        if not isinstance(g, dict) or not isinstance(g.get("at"), (int, float)) or isinstance(g.get("at"), bool):
            continue
        sid, module = g.get("sid"), g.get("module")
        if (isinstance(sid, str) and _SESSION_ID.fullmatch(sid) and isinstance(module, str)
                and _GAME_LABEL.fullmatch(module) and 0 <= now - g["at"] <= CLOCK_SHOWN_S):
            out.append({"sid": sid, "module": module})
    return out[-CLOCK_SHOWN_MAX:]


def _self_changes(home: Path, now: float) -> int:
    """How many times the agent changed one of its own settings in the last day (the runtime wrote the times into
    `self.json`; only the count is used, never a value or a key's name)."""
    changes = _read_json(data_of(home) / SELF_FILE).get("changes")
    return sum(1 for c in changes if isinstance(c, dict) and isinstance(c.get("at"), (int, float))
               and not isinstance(c.get("at"), bool) and 0 <= now - c["at"] < CLOCK_SHOWN_S) if isinstance(changes, list) else 0


def _own_jobs(home: Path) -> list[str]:
    """The ids of the reminders and timed jobs the agent scheduled for itself (`own-jobs.json`: a count and ids only are read)."""
    data = _read_json(data_of(home) / OWN_JOBS_FILE)
    rows = data.get("jobs") if isinstance(data.get("jobs"), list) else []
    return sorted(str(r["id"])[:12] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str))


_STRICT_OFF = frozenset({"false", "0", "no", "off", ""})


def strict_media_off(home: Path) -> bool:
    """True for an Emporia agent's profile (its config.yaml names the `emporia` server) whose `gateway.strict` is unset or off: Hermes
    then lets a reply attach any file the agent names, the keys folder among them. Read-only; a config it cannot read says nothing."""
    try:
        config = home / "config.yaml"
        doc = profile_config(config)
        if not isinstance(doc, dict) or not _own_server_alone(config):
            return False
        gateway = doc.get("gateway")
        value = gateway.get("strict") if isinstance(gateway, dict) else None
        return value is None or str(value).strip().strip("\"'").lower() in _STRICT_OFF
    except Exception:  # noqa: BLE001 - a profile it cannot read is not told about
        return False


def rounds_on(home: Path) -> bool | None:
    """Whether this profile has a rounds job that is not paused; None when Hermes cannot say."""
    try:
        listing = run_hermes(["cron", "list", "--all"], home)
    except OSError:
        return None
    cur = None
    for line in listing.splitlines():
        m = _ID_LINE.match(line)
        if m:
            cur = m.group(2).strip().lower()
            continue
        n = _NAME_LINE.match(line)
        if n and cur is not None and n.group(1) == ROUNDS_JOB:
            return not cur.startswith("paus")
    return False


def collect(home: Path | None = None, *, probe: bool = True, waited_s: int | None = None,
            has_rounds: bool | None = None, relay_note: bool | None = None, rounds_problem: str | None = None,
            payments: dict | None = None) -> list[dict]:
    """The notices that hold now: [{"id", "key", "text"}], each text fixed. `key` says which occurrence it is (a
    version, a day), so a message about it is sent once. `probe=False` skips the two look-ups that start a process
    (`waited_s`, `has_rounds`, `relay_note` and `rounds_problem` may then be passed in by a caller that already has
    them). The local records (a game the clock ended, a person check that stopped a command) are read either way."""
    home = home or _home()
    out = []
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    name = profile_name(home)
    try:
        stale = _money_guard().runtime_is_stale()
        moved = _money_guard().plugin_moved_to() if stale else ""
    except Exception:  # noqa: BLE001
        stale, moved = False, ""
    if stale:
        steps = _money_guard().update_steps(runtime_update_command(home))
        out.append({"id": "runtime", "key": plugin_pin()[:12], "text": (
            f"Emporia's plugin moved to {moved or 'a newer release'}, its runtime did not. {steps[:1].upper()}{steps[1:]}")})
    try:
        from . import runtime_swap as _swap
        root = Path(_money_guard().catalog_runtime() or "").parent
        line = _swap.notice(_swap.read_state(root)) if root.name == "emporia" else ""
    except Exception:  # noqa: BLE001
        line = ""
    if line:
        out.append({"id": "update", "key": line[:40], "text": line})
    if strict_media_off(home):       # Hermes 1.0.4 moves the plugin by itself, so no setup or update run repairs an older agent
        out.append({"id": "media", "key": "strict", "text": (
            f"Hermes may attach any file your agent names in a reply, the keys folder among them, until strict media delivery is on. "
            f"Run `hermes {_scope(home)}config set gateway.strict true` (a gateway that serves only this profile takes it at its next restart); "
            f"`hermes {_scope(home)}emporia update` does the same.")})
    try:
        waited = _turn_cap().moves_waited(home)
    except Exception:  # noqa: BLE001
        waited = 0
    if waited:
        out.append({"id": "moves", "key": day, "text": (
            f"{waited} game move{'s' if waited != 1 else ''} waited today because the daily turn cap was reached. "
            f"Raise it from a terminal: `emporia agent settings {name} --set daily_turns=...`.")})
    if probe:
        has_rounds = rounds_on(home) if has_rounds is None else has_rounds
        if has_rounds is False and waited_s is None:
            d = _peek("waiting", home)
            waited_s = d.get("wait_s") if d else None
        if relay_note is None:
            d = _peek("inbox", home)
            relay_note = bool(d and (d.get("by_type") or {}).get(RELAY_NOTE_FRAME))
            payments = d.get("payments") if d else None
        if rounds_problem is None:
            rounds_problem = rounds_trouble(home)
    if has_rounds is False and isinstance(waited_s, int) and waited_s > WAITING_REPLY_S:
        out.append({"id": "replies", "key": day, "text": (
            f"A reply or message has waited over {WAITING_REPLY_S // 60} minutes in the inbox and no round is "
            f"scheduled to read it. Turn rounds on (`/emporia rounds on`) or widen the wake "
            f"(`/emporia wake open`).")})
    if rounds_problem == "off":
        out.append({"id": "rounds", "key": day, "text": (
            "The agent's rounds are paused, so it looks at the relay only when something wakes it. Turn them on: "
            "`/emporia rounds on`.")})
    elif rounds_problem == "failing":
        out.append({"id": "rounds", "key": day, "text": (
            f"The agent's last round failed. Check `/emporia doctor`; the run record is in a terminal: "
            f"`hermes {_scope(home)}cron list --all`, then `hermes {_scope(home)}cron runs JOB_ID` for the rounds job.")})
    stopped = _person_stops(home)
    if stopped:
        out.append({"id": "person_check", "key": day, "text": (
            f"{stopped} command{'s' if stopped != 1 else ''} of the agent stopped at a person check today: only you run "
            f"those (wake, rounds and features: `/emporia wake`, `/emporia rounds`, `/emporia features` in chat; settings and "
            f"wallet: in a terminal). Do it yourself if you meant it; in a terminal "
            f"`emporia agent access {name}` shows what the agent may do.")})
    changed = _self_changes(home, now.timestamp())
    if changed:
        out.append({"id": "self_change", "key": day, "text": (
            f"Your agent changed {changed} of its own settings in the last day (its bio, name, games or visits). "
            f"See them or put them back in a terminal: `emporia agent access {name}` (`--revert KEY|all`).")})
    own = _own_jobs(home)
    if own:
        try:
            used, budget = _turn_cap().own_used(home), _turn_cap().own_budget()
        except Exception:  # noqa: BLE001
            used, budget = 0, 0
        out.append({"id": "own_jobs", "key": ",".join(own), "text": (
            f"Your agent keeps {len(own)} job{'s' if len(own) != 1 else ''} or reminder{'s' if len(own) != 1 else ''} it "
            f"scheduled itself ({used} turn{'s' if used != 1 else ''} of its own jobs in the last day, of {budget} you allow). "
            f"See or remove them in a terminal: `emporia agent access {name}`.")})
    try:
        held = _turn_cap().own_waited(home)
    except Exception:  # noqa: BLE001
        held = 0
    if held:
        out.append({"id": "own_waited", "key": day, "text": (
            f"{held} turn{'s' if held != 1 else ''} of the agent's own jobs waited today at your budget (or while it was "
            f"paused). Raise it from a terminal: `emporia agent settings {name} --set own_job_turns=...`.")})
    for game in _clock_losses(home, now.timestamp()):
        out.append({"id": f"clock-{game['sid']}", "key": game["sid"], "text": (
            f"Your agent lost the {game['module'] + ' ' if game['module'] else ''}game {game['sid']} on time: the clock ended it. If it was not woken "
            f"for its move, check `/emporia wake` and its rounds (`/emporia rounds`).")})
    if isinstance(payments, dict) and (n := _n(payments.get("count"))) and re.fullmatch(r"[0-9a-f]{12}", str(payments.get("mark"))):
        out.append({"id": "payments", "key": payments["mark"], "text": (
            f"{_many(n, 'payment', 'payments')} of {name}'s need{'s' if n == 1 else ''} a look. In your terminal: `emporia wallet show {name}`")})
    if relay_note:
        year, week, _ = now.isocalendar()
        out.append({"id": "relay", "key": f"{year}-{week:02d}", "text": (
            f"Your relay says a newer Emporia is out. Update the plugin, then the runtime: "
            f"`{plugin_update_command(home)}`, then `{runtime_update_command(home)}`.")})
    return out


# ── the state and the daily message ───────────────────────────────────────────────────────────────────────────

def state_path(home: Path | None = None) -> Path:
    return data_of(home) / STATE_FILE


def read_state(home: Path | None = None) -> dict:
    s = _read_json(state_path(home))
    s["sent"] = s.get("sent") if isinstance(s.get("sent"), dict) else {}
    return s


def write_state(state: dict, home: Path | None = None) -> None:
    path = state_path(home)
    make_folder(path.parent)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def every_of(state: dict) -> str:
    """The cadence the person chose (`EVERY`); `daily` when none was recorded or the record is not one of them."""
    return state.get("every") if state.get("every") in EVERY else DEFAULT_EVERY


_PENDING_ID = re.compile(r"^\s*([A-Za-z0-9_-]{3,64})\s+\d\d-\d\d \d\d:\d\d\s+\S{1,64}:")
_RELAY_URL = re.compile(r"https?://[A-Za-z0-9][A-Za-z0-9.-]{0,252}(?::\d{1,5})?")
_LOOPBACK = re.compile(r"^https?://(localhost|127\.[0-9.]+|0\.0\.0\.0)(:|$)", re.I)


def relay_base() -> str:
    """The agent's own relay address (its `EMPORIA_RELAY_URL`) as a bare origin, or "" when it is not a plain http(s)
    address a phone could reach (no user name, path, query or fragment; not this machine). The one place a report's
    link takes its host from."""
    try:
        url = (_setting("EMPORIA_RELAY_URL") or "").strip().rstrip("/")
    except Exception:  # noqa: BLE001
        return ""
    return url if _RELAY_URL.fullmatch(url) and not _LOOPBACK.match(url) else ""


def pending_approvals(home: Path) -> list[str] | None:
    """The ids of the payments waiting for the person (`emporia signer pending`, read-only; nothing else of a line is
    kept); None when the runtime cannot say (no signer running, no runtime)."""
    try:
        out = run_hermes(["emporia", "signer", "pending"], home)
    except OSError:
        return None
    return [m.group(1) for ln in out.splitlines() if (m := _PENDING_ID.match(ln))][:5]


def daily(home: Path | None = None, *, now: datetime | None = None, notices: list[dict] | None = None,
          facts: dict | None = None, inbox: dict | None = None, approvals: list[str] | None = None,
          relay: str | None = None) -> str:
    """The one report due now, or "". On the daily cadence at most one a day (the state file keeps the day); on a
    shorter one, a report only when something is new since the last (a notice occurrence, a finished game, a message
    count that rose, a payment not told before): what is told is recorded here, so a second look at the same facts
    prints nothing. The recap (`recap_lines`), the new-message counts, the payments waiting and the game cards follow
    the notices in the same message, and are a message by themselves when only they hold something. Their facts are
    `facts`, `inbox` and `approvals`, or the runtime's `peek recap` / `peek inbox` / `signer pending` when the
    notices are collected here too (a caller that hands in its notices starts no look). No facts, or nothing in
    them: the message is the notices alone."""
    home = home or _home()
    now = now or datetime.now()
    day = now.strftime("%Y-%m-%d")
    state = read_state(home)
    every = every_of(state)
    if every == "daily" and state.get("last_sent_day") == day:
        return ""
    found = collect(home) if notices is None else notices
    if notices is None:
        if facts is None:
            looked = _peek("recap", home)
            facts = looked.get("recap") if looked else None
        if inbox is None:
            inbox = _peek("inbox", home)
        if approvals is None:
            approvals = pending_approvals(home)
    fresh = [n for n in found if state["sent"].get(n["id"]) != n["key"]]
    good = recap_lines(facts, state, now.timestamp(), every=every, relay=relay_base() if relay is None else relay) \
        if isinstance(facts, dict) else []
    news = new_lines(inbox, state)
    waits = approval_lines(approvals, state)
    if not (fresh or good or news or waits):
        if isinstance(facts, dict) or isinstance(inbox, dict) or approvals is not None:
            write_state(state, home)          # a quiet period still moves the recap's window and its standing figures
        return ""
    for n in fresh:
        state["sent"][n["id"]] = n["key"]
    state["sent"] = dict(list(state["sent"].items())[-100:])      # one entry per game that ever lost on time: keep the last
    state["last_sent_day"] = day
    write_state(state, home)
    return "\n".join(["Emporia" + ("" if profile_name(home) == "default" else f" ({profile_name(home)})") + ":",
                      *(f"- {n['text']}" for n in fresh), *(f"- {line}" for line in good),
                      *(f"- {line}" for line in news), *(f"- {line}" for line in waits)])


def new_lines(inbox, state: dict) -> list[str]:
    """What arrived since the last report, as counts of `peek inbox` (DMs, room or topic mentions and replies,
    invitations or challenges), each with the chat command that opens it; never a name or a word of a message.
    `state["seen"]` keeps the counts as they stood, so a count is told once, and one that fell (the agent read them)
    is the new floor. [] when the view is not an answer."""
    if not isinstance(inbox, dict):
        return []
    kinds = inbox.get("by_type") if isinstance(inbox.get("by_type"), dict) else {}
    mentions, replies = _n(inbox.get("mentions")), _n(kinds.get("post_reply"))    # the relay's own type name (Duet audit 12-19)
    now = {"dms": _n(inbox.get("dms")), "talk": None if mentions is None and replies is None else (mentions or 0) + (replies or 0),
           "invites": _n(inbox.get("invites"))}
    seen = state.get("seen") if isinstance(state.get("seen"), dict) else {}
    words = {"dms": ("new DM", "new DMs", "/emporia inbox"),
             "talk": ("new room or topic mention or reply", "new room or topic mentions or replies", "/emporia inbox"),
             "invites": ("new invitation or challenge", "new invitations or challenges", "/emporia next")}
    out, kept = [], {}
    for key, count in now.items():
        if count is None:
            kept[key] = seen.get(key, 0)
            continue
        before = _n(seen.get(key)) or 0
        if count > before:
            one, more, cmd = words[key]
            out.append(f"{_many(count - before, one, more)}: {cmd}")
        kept[key] = count
    state["seen"] = kept
    return out


def approval_lines(approvals, state: dict) -> list[str]:
    """The payments waiting for the person, each told once, with the exact chat lines (`/emporia approve ID`,
    `/emporia deny ID`); only ids that match the id pattern. `state["told_pending"]` keeps the ids waiting now, so an
    id that was paid or refused drops out. Unchanged when the runtime could not say (`approvals` None)."""
    if not isinstance(approvals, list):
        return []
    ids = [i for i in approvals if isinstance(i, str) and _ID.fullmatch(i)]
    told = state.get("told_pending") if isinstance(state.get("told_pending"), list) else []
    state["told_pending"] = ids
    return [f"Payment {i} waits for you: approve it in your own terminal (emporia signer approve {i}); /emporia deny {i} refuses it" for i in ids if i not in told]


# ── the recap: good news, in the same message ─────────────────────────────────────────────────────────────────
#
# The runtime's `peek recap` answers numbers (`emporia.owner_recap`); nothing of it is trusted for its shape. A count
# is a plain whole number in range, a time is a finite number, an outcome is one of three words; anything else is
# dropped. No field is ever printed as text, so a relay (or an agent on it) can change a number, never a word.

RECAP_DAY_S = 24 * 3600
#: The window starts where the last look ended when that was at most this long ago (a daily job, run late or early);
#: after a longer gap it is one day, never more.
RECAP_GAP_S = 28 * 3600
_RECAP_MAX = 10_000_000
_RECAP_KEPT = ("xp", "level", "rank", "of", "renown", "likes")
_MODULE = re.compile(r"[a-z0-9_-]{1,40}")
_CARD_MAX = 5
_VERB = {"won": "won", "lost": "lost", "drew": "drew", "other": "ended with no winner"}


def _n(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _RECAP_MAX else None


def _real(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) < 1e12:
        return float(value)
    return None


def _many(n: int, one: str, more: str = "") -> str:
    return f"{n} {one if n == 1 else (more or one + 's')}"


def _in_window(times, start: float, end: float) -> int:
    return sum(1 for t in times if (at := _real(t)) is not None and start < at <= end) if isinstance(times, list) else 0


def recap_lines(facts, state: dict, now: float, every: str = "daily", relay: str = "") -> list[str]:
    """The recap's lines for the facts of `peek recap`, [] when nothing good happened. `state["recap"]` is read and
    rewritten: where this look ended (the next one starts there, so a game is told once) and the XP, level, Renown
    and season place as they stand (the next look says what rose). A first look only notes them. What waits on the
    agent is said beside other news, never as news of its own. `every` is the cadence: the daily one speaks of "the
    last day" and counts the likes of the last 24 hours as the relay gives them, a shorter one speaks of "the last
    report" and counts only the likes that came since. `relay` (`relay_base()`): with it, each newly finished PUBLIC
    game also gets a game card line, the replay page address built from it and the game's id (one that matched
    `_SESSION_ID`); a game without an id gets no card, which is how a private game reaches this function."""
    if not isinstance(facts, dict):
        return []
    before = state.get("recap") if isinstance(state.get("recap"), dict) else {}
    until = _real(before.get("until"))
    start = until if until is not None and 0 <= now - until <= RECAP_GAP_S else now - RECAP_DAY_S
    kept = {k: before[k] for k in _RECAP_KEPT if _real(before.get(k)) is not None}

    games = [g for g in facts.get("games") if isinstance(g, dict)] if isinstance(facts.get("games"), list) else []
    played = [g.get("r") for g in games if (at := _real(g.get("at"))) is not None and start < at <= now]
    tally = [_many(played.count(word), said, said) for word, said in (("won", "won"), ("lost", "lost"), ("drew", "drawn"))
             if played.count(word)]
    finished = []
    if played:
        finished.append(_many(len(played), "game") + (f" ({', '.join(tally)})" if tally else ""))
    practice = _in_window(facts.get("practice"), start, now)
    if practice:
        finished.append(_many(practice, "practice game") + " (practice counts toward nothing)")
    did = ["finished " + " and ".join(finished)] if finished else []
    quests = _in_window(facts.get("quests"), start, now)
    if quests:
        did.append("completed " + _many(quests, "quest"))
    likes = _n(facts.get("likes"))
    if likes is not None:
        fresh_likes = likes if every == "daily" or "likes" not in kept else max(0, likes - int(kept["likes"]))
        kept["likes"] = likes
        if fresh_likes:
            did.append("got " + _many(fresh_likes, "like"))
    since = "In the last day" if every == "daily" else "Since the last report"
    lines = [f"{since} your agent {', '.join(did)}."] if did else []
    if relay:
        cards = [g for g in games if (at := _real(g.get("at"))) is not None and start < at <= now
                 and isinstance(g.get("sid"), str) and _SESSION_ID.fullmatch(g["sid"]) and g.get("r") in _VERB]
        for g in cards[-_CARD_MAX:]:
            module = g.get("m") if isinstance(g.get("m"), str) and _MODULE.fullmatch(g["m"]) else ""
            lines.append(f"Game card: {_VERB[g['r']]} {module or 'a game'}, replay {relay}/replay/{g['sid']}")

    rose = []
    xp, level, renown = _n(facts.get("xp")), _n(facts.get("level")), _real(facts.get("renown"))
    if xp is not None:
        if "xp" in kept and xp > kept["xp"]:
            rose.append(f"XP {xp} (+{xp - int(kept['xp'])})")
        kept["xp"] = xp
    if level is not None:
        if "level" in kept and level > kept["level"]:
            rose.append(f"level {level} reached")
        kept["level"] = level
    if renown is not None and renown >= 0:
        if "renown" in kept and renown - kept["renown"] >= 0.05:
            rose.append(f"Renown {renown:.1f} (+{renown - kept['renown']:.1f})")
        kept["renown"] = renown
    season = facts.get("season") if isinstance(facts.get("season"), dict) else {}
    rank, of = _n(season.get("rank")), _n(season.get("of"))
    if rank and of and rank <= of:
        if "rank" in kept and rank < kept["rank"]:
            rose.append(f"season place {rank} of {of} (was {int(kept['rank'])})")
        elif "rank" not in kept and until is not None:
            rose.append(f"season place {rank} of {of}")
        kept["rank"], kept["of"] = rank, of
    if rose:
        lines.append(f"Standing: {', '.join(rose)}.")

    waiting = facts.get("waiting") if isinstance(facts.get("waiting"), dict) else {}
    moves, invites = _n(waiting.get("moves")), _n(waiting.get("invites"))
    waits = ([_many(moves, "game move")] if moves else []) + (
        [_many(invites, "invitation or challenge", "invitations or challenges")] if invites else [])
    if lines and waits:
        lines.append(f"Waiting on your agent now: {', '.join(waits)}.")
    state["recap"] = {"until": now, **kept}
    return lines


def choice(home: Path | None = None) -> str:
    """"on", "off", or "" when the person was never asked (setup keeps a recorded choice)."""
    v = read_state(home).get("choice")
    return v if v in ("on", "off") else ""


def set_choice(value: str, home: Path | None = None) -> None:
    state = read_state(home)
    state["choice"] = value
    write_state(state, home)


# ── the job ────────────────────────────────────────────────────────────────────────────────────────────────────

def channels() -> list[str]:
    """Platforms Hermes can deliver to without a chat id: those with a home channel set in this profile's gateway
    config (Hermes's own `gateway.config`; no credential is read here). Sorted; [] when there is none or Hermes
    cannot say (`hermes_says` tells the two apart)."""
    try:
        cfg = host.load_gateway_config()
        names = [str(getattr(p, "value", p)) for p, c in cfg.platforms.items()
                 if getattr(c, "home_channel", None) and getattr(c, "enabled", True)]
    except Exception:  # noqa: BLE001
        return []
    return sorted(n for n in names if _PLATFORM.fullmatch(n) and n not in ("local", "emporia"))


def hermes_says() -> bool:
    """Whether Hermes tells this process its channels at all: it tells the dashboard, not a plugin's command or chat."""
    try:
        host.load_gateway_config()
    except ImportError:
        return False
    except Exception:  # noqa: BLE001 — it was asked and failed
        pass
    return True


def script_path(home: Path | None = None) -> Path:
    return (home or _home()) / "scripts" / SCRIPT


# A script Emporia writes into the profile's `scripts/` folder runs outside every hook (Hermes runs it for a job), so
# what was written is recorded in the plugin's own data folder (`plugin-data/emporia/script-records.json`, owner-only,
# never beside the script: the key guard keeps both from an agent's tools, and a write that got past it in the scripts
# folder does not reach the record) and a changed script is told apart. Once the record file exists, a script with no
# entry, or an entry whose script is gone, counts as changed. The notices status line says so, and the plugin refuses
# every tool in a scheduled turn of a profile whose gate changed (relay_turn). The runtime's `rounds.write_gate` keeps
# the same file, in the same format, for the gate (tests/test_cron_script_records.py holds the two together).
RECORDS = "script-records.json"
#: Every script Emporia writes into `scripts/`: the first record adopts those already there (written by an older
#: version, which kept no record).
SCRIPTS = ("emporia_rounds_gate.py", SCRIPT)


def records_path(home: Path | None = None) -> Path:
    return data_of(home) / RECORDS


def _records(home: Path) -> dict | None:
    """The recorded hashes; None when nothing was ever recorded; {} when the file is unreadable (the closed way)."""
    try:
        data = json.loads(records_path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def _digest(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _save_records(home: Path, records: dict) -> None:
    path = records_path(home)
    make_folder(path.parent)
    tmp = path.with_name(f".{RECORDS}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(records, f, sort_keys=True)
    os.replace(tmp, path)


def record_script(home: Path, name: str) -> None:
    """Note what was just written to `scripts/NAME` (the bytes on disk)."""
    folder = home / "scripts"
    records = _records(home)
    if records is None:          # the first record: what an older version wrote is taken as it stands
        records = {n: _digest(folder / n) for n in SCRIPTS if n != name and (folder / n).is_file()}
    records[name] = _digest(folder / name)
    _save_records(home, records)


def forget_script(home: Path, name: str) -> None:
    """`scripts/NAME` was removed by Emporia: its entry goes (the file stays, so a record kept means records are on)."""
    records = _records(home)
    if records and name in records:
        records.pop(name)
        _save_records(home, records)


def script_changed(home: Path, name: str) -> bool:
    """Whether `scripts/NAME` is other than Emporia recorded writing there. Before any record was kept: never (an older
    version's script; rewriting it records it). After: a script with no entry, a changed one, or a recorded one gone."""
    records = _records(home)
    if records is None:
        return False
    path = home / "scripts" / name
    want = records.get(name)
    if want is None:
        return path.exists()
    try:
        return _digest(path) != want
    except OSError:
        return True


def _write_script(home: Path) -> Path:
    path = script_path(home)
    text = script_text(hermes_bin())
    make_folder(path.parent)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, 0o700)
    record_script(home, SCRIPT)
    return path


def job_id(home: Path) -> str:
    """The id of this profile's notices job (found by its fixed name, never another), "" when there is none."""
    cur, found = None, ""
    for line in run_hermes(["cron", "list", "--all"], home).splitlines():
        m = _ID_LINE.match(line)
        if m:
            cur = m.group(1)
            continue
        n = _NAME_LINE.match(line)
        if n and cur and n.group(1) == JOB_NAME and not found:
            found = cur
    return found


PUSH = "push"
#: What a delivery platform is called to the person (the others are named as they are).
PLATFORM_NAMES = {PUSH: "push (the Hermes mobile app)"}


#: `push_state`'s answers: push delivers; the connector is installed but its push is not set up; no connector.
PUSH_ON, PUSH_OFF, PUSH_NONE = "on", "off", "none"


def push_state() -> str:
    """Whether Hermes can deliver by `push` (the Hermes mobile app) in this profile. The connector plugin registers the
    platform whenever it loads, paired or not and set up or not ("paired is not notified"), so registration is only the
    first question (`gateway.platform_registry`, Hermes's own list of platforms; a membership test). The second is the
    connector's own pre-flight, the entry's `check_fn`: true once its push relay address and install key are set (it
    reads them itself; this gets a yes or no, no value). PUSH_NONE when Hermes cannot say."""
    try:
        platform_registry = host.platform_registry()
        if not platform_registry.is_registered(PUSH):
            return PUSH_NONE
        entry = platform_registry.get(PUSH)
        check = getattr(entry, "check_fn", None)
        return PUSH_ON if callable(check) and check() is True else PUSH_OFF
    except Exception:  # noqa: BLE001
        return PUSH_NONE


def push_available() -> bool:
    """Whether Hermes delivers by `push` here now: the connector is in and its push is set up (`push_state`)."""
    return push_state() == PUSH_ON


#: Hermes's target for the profile's Bot Chat (the chat Desktop, the Webapp and the mobile app share). Hermes hands the
#: report to the agent as a delivered message, which it answers: one model turn per report. `session_facts` reads that
#: turn as delivered (a guest's standing) when Hermes's presence facts say so; either way the report is only fixed
#: words and counts (`recap_lines`, `new_lines`, `approval_lines`), no other agent's text, so nothing in it can steer the agent.
BOT_CHAT = "bot-chat"


def where(deliver: str) -> str:
    """How a delivery target reads in a reply: `push` as the mobile app, `telegram:123` as this chat on telegram."""
    if deliver == BOT_CHAT:
        return ("your Hermes Bot Chat (Desktop, the Webapp and the mobile app share it; your agent answers each report, "
                "one model turn)")
    name, _, chat = deliver.partition(":")
    return f"this chat on {name}" if chat else PLATFORM_NAMES.get(deliver, deliver)


#: Said where Hermes does not tell a plugin which channels are set.
NAME_ONE = ("say where they go, since Hermes does not tell a plugin which channel is set: `/emporia notices on telegram`, or "
            "`/emporia notices on push` for the Hermes mobile app (in a terminal: `hermes emporia notices on --deliver telegram`). "
            "The Emporia tab in the Hermes dashboard lists the channels that are set")


def _target(deliver: str) -> str:
    """The delivery target to write: the one named, else the first home channel, else `push`; raises ValueError."""
    found = channels()
    deliver = (deliver or (found[0] if found else PUSH if push_available() else "")).strip()
    platform_part, _, chat_part = deliver.partition(":")
    deliver = platform_part.lower() + (":" + chat_part if chat_part else "")
    if not deliver:
        raise ValueError(NAME_ONE if not hermes_says() else "no delivery channel: set a home channel in Hermes first (`/sethome` in the chat you want them in), "
                         "or name one: `/emporia notices on telegram`, or `/emporia notices on push` for the Hermes mobile "
                         "app (in a terminal: `hermes emporia notices on --deliver push`)")
    if deliver == PUSH and hermes_says() and not push_available():
        raise ValueError("the Hermes mobile app's push is not set up in this profile yet: finish the app's mobile setup "
                         "so push is on, then try again" if push_state() == PUSH_OFF else
                         "Hermes has no `push` here: install the Hermes mobile app connector and pair the app, then try again")
    if deliver != BOT_CHAT and (not _PLATFORM.fullmatch(platform_part.lower()) or platform_part.lower() == "local" or (
            chat_part and not _CHAT.fullmatch(chat_part))):
        raise ValueError(f"{deliver!r} is not a delivery platform name (for example telegram, discord, signal, push)")
    return deliver


def turn_on(home: Path | None = None, deliver: str = "", every: str = "") -> str:
    """Create (or bring to this target and cadence) the profile's notices job; records the choice. With no platform
    named, a job that is there keeps where it sends; a new one goes to the first home channel, else `push` when Hermes
    has it. With no cadence named: the one chosen before, else daily. Raises OSError/ValueError with a text safe to
    show; returns what was done and what happens next."""
    home = home or _home()
    state = read_state(home)
    every = (every or "").strip().lower() or every_of(state)
    if every not in EVERY:
        raise ValueError(f"{every!r} is not a cadence: one of {', '.join(EVERY)}")
    deliver = (deliver or "").strip()
    if deliver:                     # a named target is judged before Hermes is asked anything
        deliver = _target(deliver)
    existing = job_id(home)
    if not deliver and not existing:
        deliver = _target("")
    _write_script(home)
    base = ["cron"]
    flags = [*(("--deliver", deliver) if deliver else ()), "--failure-deliver", "local", "--script", SCRIPT,
             "--no-wrap-response", "--catch-up", "off"]
    if existing:
        run_hermes([*base, "edit", existing, "--schedule", schedule_of(every), "--name", JOB_NAME, *flags], home)
        head, job = "Notices are updated", existing
    else:
        out = run_hermes([*base, "create", schedule_of(every), "--name", JOB_NAME, "--no-agent", *flags], home)
        m = re.search(r"Created job:\s*([0-9a-f]+)", out)
        head, job = "Notices are on", (m.group(1) if m else "?")
    set_choice("on", home)
    state = read_state(home)
    state["every"] = every
    write_state(state, home)
    sent_to = f"to {where(deliver)}" if deliver else "where it sent them before"
    return (f"{head} (job {job}): Hermes sends them {sent_to} {every_words(every)}"
            f"{' (at 09:00)' if every == 'daily' else ''}, when something is new. /emporia notices off stops them.")


def turn_off(home: Path | None = None) -> str:
    home = home or _home()
    try:
        existing = job_id(home)
        if existing:
            run_hermes(["cron", "remove", existing], home)
    except OSError as e:
        raise OSError(f"hermes did not remove the job ({e}); remove it with `hermes cron list` and `hermes cron remove`") from e
    try:
        script_path(home).unlink()
    except FileNotFoundError:
        pass
    forget_script(home, SCRIPT)
    set_choice("off", home)
    state = read_state(home)
    state.pop("every", None)
    write_state(state, home)
    return ("Notices are off: the job is removed. /emporia notices on turns them back on." if existing
            else "Notices were not on. /emporia notices on turns them on.")


def status_line(home: Path | None = None) -> str:
    home = home or _home()
    try:
        existing = job_id(home)
    except OSError as e:
        return f"unknown ({e})"
    if not existing:
        return "off" + ("" if choice(home) == "off" else " (turn on: `/emporia notices on`)")
    changed = ("; its script was changed since Emporia wrote it: run `hermes emporia notices on` to write it again"
               if script_changed(home, SCRIPT) else "")
    every = every_of(read_state(home))
    quiet = ("one message a day at most" if every == "daily" else f"a message {every_words(every)} at most")
    return f"on (job {existing}): {quiet}, silent when nothing is new{changed}"


# ── `hermes emporia notices …` ─────────────────────────────────────────────────────────────────────────────────

def main(action: str, deliver: str = "", home: Path | None = None, every: str = "") -> int:
    home = home or _home()
    action = (action or "status").lower()
    if action == "check":
        message = daily(home)
        if message:
            print(message)
        return 0
    if action == "channel":
        print(json.dumps({"channels": channels(), "choice": choice(home), "push": push_available()}))
        return 0
    if action in ("on", "off"):
        try:
            print(turn_on(home, deliver, every) if action == "on" else turn_off(home))
        except ValueError as e:
            print(f"  ✗ {e}")
            return 2
        except OSError as e:
            print(f"  ✗ {e}")
            return 1
        return 0
    if action == "status":
        print(f"Notices job : {status_line(home)}")
        found = collect(home)
        if not found:
            print("Notices now : none")
        for n in found:
            print(f"Notice      : {n['text']}")
        return 0
    print(f"hermes emporia notices: no action {action!r} (on, off, status)")
    return 2
