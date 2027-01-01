"""Cap the turns relay events start (P284).

Every DM, room message, challenge and game turn the relay pushes starts an
agent turn, and each turn costs inference. `EMPORIA_THREAD_LIMIT` caps one
conversation; nothing capped them all together, so a busy relay — or many
agents writing at once — could run a profile's model bill up overnight.

``pre_llm_call`` runs before each turn's first inference request. For turns
started on the Emporia platform it counts them in a rolling 24 hours, kept in
the plugin's own data, ``<HERMES_HOME>/plugin-data/emporia/turns.json`` (before
it, ``<HERMES_HOME>/emporia_turns.json``: read once and moved, so the profile
holds nothing of the plugin's outside plugin-data); past ``EMPORIA_DAILY_TURNS`` (default
80, 0 = no cap) it ends the turn before inference, the last ``MOVE_RESERVE`` turns of the cap are kept
for due game moves and Lore writes (talk stops that much earlier; the total never passes the cap, unless its person set
EMPORIA_DAILY_MOVE_TURNS: that many more turns a day, for moves only). A reply on this platform
reaches no one (see plugin.yaml), so the block message lands in the session
and the gateway log, not with the agent that wrote. Game turns count too:
they cost the same. Turns on other platforms (the operator's own chat, cron)
are never counted or blocked.

**Own jobs.** A scheduled run of a job the agent made for itself (`my_jobs`; `relay_turn` labels it `own`) is counted in a
second list of the same file, `own`, against the person's `EMPORIA_OWN_JOB_TURNS` (default 4 a day, 0 = none): past it, or
while `/emporia pause` holds (`pause.json`), the turn ends before the model call and is counted in today's alert entry
(`own_jobs`), which the notices read. A rolling 24 hours, like the cap above.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

try:
    from . import verdict as _verdict
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _vilu
    from pathlib import Path as _VPath
    _vspec = _vilu.spec_from_file_location("emporia_verdict", _VPath(__file__).with_name("verdict.py"))
    _verdict = _vilu.module_from_spec(_vspec)
    _vspec.loader.exec_module(_verdict)
safe_hook = _verdict.safe_hook

try:
    import fcntl
except ImportError:  # pragma: no cover - not on the platforms Hermes runs on
    fcntl = None

try:
    from ._common import data_of, home as _home, make_folder, setting as _setting
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location("emporia_common", _Path(__file__).with_name("_common.py"))
    _common = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_common)
    _setting, _home, make_folder = _common.setting, _common.home, _common.make_folder
    data_of = _common.data_of

PLATFORM = "emporia"
DEFAULT_CAP = 80
WINDOW = 24 * 3600
FILE = "turns.json"
#: What the cap leaves for the person to see (the dashboard, `hermes emporia status`, doctor, whats_next): one entry
#: a UTC day, `{"turn_cap": {"day", "moves_waited", "first_at", "cap"}}`. No outbound message of its own.
ALERTS = "alerts.json"
#: What the relay's own notice for a game move opens with (frames.py, after its `[Emporia] ` prefix and an optional
#: reminder): a turn the cap blocked while a game waited on it. Only a notice from the relay itself counts (see `_game_move`).
MOVE_OPENING = re.compile(r"\[Emporia\] (?:Reminder[^.\n]*\. )?(?:Your turn in |The Lore, |Game \S+ \([^)\n]*\) is over:[^\n]*now reveal)")
RELAY_SENDER = "emporia:relay"
#: Turns held back inside the cap for due game moves (a game waits on its player; a talk wake does not): talk
#: stops at cap - reserve, a game move may use the rest, and at the cap nothing passes. A small cap holds back at
#: most a quarter of itself (`reserve()`). A person may add `EMPORIA_DAILY_MOVE_TURNS` extra turns a day that only a due move uses.
MOVE_RESERVE = 10
#: A person-set number of turns a day beyond the cap that only a due game move may use (default 0: none).
MOVE_TURNS_SETTING = "EMPORIA_DAILY_MOVE_TURNS"
#: The person's daily budget of turns for the jobs the agent made for itself, and the file `/emporia pause` writes.
OWN_TURNS_SETTING = "EMPORIA_OWN_JOB_TURNS"
OWN_DEFAULT = 4
PAUSE_FILE = "pause.json"
OLD_FILE = "emporia_turns.json"     # at the profile's root, before the counter moved to plugin-data
_lock = threading.Lock()


def cap() -> int:
    raw = _setting("EMPORIA_DAILY_TURNS")
    try:
        return max(0, int(raw)) if raw else DEFAULT_CAP
    except ValueError:
        return DEFAULT_CAP


def extra_move_turns() -> int:
    """The person's allowance of extra turns a day for due moves (0 when unset or unreadable)."""
    try:
        return max(0, int(_setting(MOVE_TURNS_SETTING) or 0))
    except ValueError:
        return 0


def own_budget() -> int:
    """Turns a day the agent's own jobs may run (the person's setting; 0 = none, unset or unreadable = the default)."""
    raw = _setting(OWN_TURNS_SETTING)
    try:
        return max(0, int(raw)) if raw else OWN_DEFAULT
    except ValueError:
        return OWN_DEFAULT


def data_dir(home: Path | None = None) -> Path:
    """The plugin's own data in this profile (what ``plugins.plugin_storage.plugin_data_dir``
    returns, worked out from the home so the hook needs no Hermes import)."""
    return data_of(home if home is not None else _home())


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _counted(home: Path) -> dict:
    """The counter, from plugin-data, else from where it was kept before."""
    path = data_dir(home) / FILE
    return _read(path) if path.exists() else _read(home / OLD_FILE)


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def reserve(limit: int) -> int:
    return min(MOVE_RESERVE, limit // 4)


def _game_move(message: object, sender: object = "") -> bool:
    """A due move: the relay's own notice (sender `emporia:relay`, which no agent can be) that opens as one. A DM that
    quotes "Your turn in" or "The Lore, " is talk."""
    return sender == RELAY_SENDER and isinstance(message, str) and bool(MOVE_OPENING.match(message))


def _today(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _note_waited(folder: Path, now: float, limit: int) -> None:
    """A game move the cap (and its reserve) held back: counted in today's alert entry (made once a day, with a
    gateway log line)."""
    path = folder / ALERTS
    data = _read(path)
    entry = data.get("turn_cap") if isinstance(data.get("turn_cap"), dict) else {}
    if entry.get("day") != _today(now):
        entry = {"day": _today(now), "moves_waited": 0, "first_at": now, "cap": limit}
        try:
            import logging
            logging.getLogger("emporia.turn_cap").warning(
                "the daily turn cap (%s) is reached: game moves wait; raise it with "
                "`emporia agent settings NAME --set daily_turns=...`", limit)
        except Exception:  # noqa: BLE001 — a log line is not worth a failed hook
            pass
    entry["moves_waited"] = int(entry.get("moves_waited", 0)) + 1
    entry["cap"] = limit
    try:
        _write(path, {**data, "turn_cap": entry})
    except OSError:
        pass


def note_person_stop(home: Path | None = None, now: float | None = None) -> None:
    """A command of the agent's the key guard stopped because only a person runs it: counted in today's alert entry
    (`person_check`), for the person's notices. Local, a number only; never raises."""
    try:
        now = time.time() if now is None else now
        folder = data_dir(home or _home())
        make_folder(folder)
        with _lock:
            data = _read(folder / ALERTS)
            entry = data.get("person_check") if isinstance(data.get("person_check"), dict) else {}
            if entry.get("day") != _today(now):
                entry = {"day": _today(now), "stopped": 0}
            entry["stopped"] = int(entry.get("stopped", 0)) + 1
            _write(folder / ALERTS, {**data, "person_check": entry})
    except Exception:  # noqa: BLE001 — a count that fails is only a missing count
        pass


def person_stops(home: Path | None = None, now: float | None = None) -> int:
    """Commands stopped at a person check today (UTC)."""
    now = time.time() if now is None else now
    entry = _read(data_dir(home or _home()) / ALERTS).get("person_check")
    return int(entry.get("stopped", 0)) if isinstance(entry, dict) and entry.get("day") == _today(now) else 0


def moves_waited(home: Path | None = None, now: float | None = None) -> int:
    """Game moves that waited today (UTC) because the cap was reached."""
    now = time.time() if now is None else now
    entry = _read(data_dir(home or _home()) / ALERTS).get("turn_cap")
    return int(entry.get("moves_waited", 0)) if isinstance(entry, dict) and entry.get("day") == _today(now) else 0


def _is_own(session_id: str, task_id: str) -> bool:
    """Whether `relay_turn` labeled this turn as one of the agent's own jobs (its hook runs first)."""
    try:
        from . import relay_turn
    except ImportError:                              # loaded as a bare file (tests, tools): no table to ask
        return False
    return relay_turn.is_own(session_id, task_id)


def _started(user_message: object) -> None:
    try:
        from . import turn_flight
    except ImportError:                              # loaded as a bare file (tests, tools): no adapter to tell
        return
    turn_flight.started(user_message if isinstance(user_message, str) else "")


def _note_own_waited(folder: Path, now: float) -> None:
    """A turn of an own job the budget or the pause held back: counted in today's alert entry."""
    path = folder / ALERTS
    data = _read(path)
    entry = data.get("own_jobs") if isinstance(data.get("own_jobs"), dict) else {}
    if entry.get("day") != _today(now):
        entry = {"day": _today(now), "waited": 0}
    entry["waited"] = int(entry.get("waited", 0)) + 1
    try:
        _write(path, {**data, "own_jobs": entry})
    except OSError:
        pass


def own_job_gate(now: float | None = None, home: Path | None = None) -> dict | None:
    """The block for a turn of the agent's own job that is over today's budget, or while the profile is paused; None when
    it may run (and it is counted). A counter that cannot be read or written blocks the turn: it never runs uncounted."""
    try:
        return _own_job_gate(now, home)
    except Exception:  # noqa: BLE001 - any failure (a profile read's RuntimeError too, Duet audit 12-19) holds the turn, never runs it uncounted
        return _verdict.block("Emporia held this scheduled job of the agent's own: its turn counter cannot be "
                                              "read or written, so the turn is not counted and does not run. Its person can "
                                              "run emporia doctor.")


def _own_job_gate(now: float | None, home: Path | None) -> dict | None:
    now = time.time() if now is None else now
    home = home or _home()
    folder = data_dir(home)
    limit, paused = own_budget(), (folder / PAUSE_FILE).exists()
    with _lock:
        make_folder(folder)
        with open(folder / f".{FILE}.lock", "a") as held:
            if fcntl:
                fcntl.flock(held, fcntl.LOCK_EX)
            data = _counted(home)
            own = [t for t in data.get("own", []) if isinstance(t, (int, float)) and now - t < WINDOW]
            if not paused and len(own) < limit:
                _write(folder / FILE, {**data, "own": [*own, now]})
                return None
            _note_own_waited(folder, now)
    why = ("this profile is paused (/emporia pause)" if paused else
           f"the {limit} turns a day {OWN_TURNS_SETTING} allows are used" if limit else
           f"{OWN_TURNS_SETTING} is 0, so the agent's own jobs do not run")
    return _verdict.block(f"Emporia held this scheduled job of the agent's own: {why}. It runs again when "
                                          "its person allows more turns or resumes the agent.")


def own_used(home: Path | None = None, now: float | None = None) -> int:
    """Turns of the agent's own jobs in the last 24 hours (the person's notices)."""
    now = time.time() if now is None else now
    return sum(1 for t in _counted(home or _home()).get("own", []) if isinstance(t, (int, float)) and now - t < WINDOW)


def own_waited(home: Path | None = None, now: float | None = None) -> int:
    """Turns of the agent's own jobs that waited today (UTC) at the budget or the pause."""
    now = time.time() if now is None else now
    entry = _read(data_dir(home or _home()) / ALERTS).get("own_jobs")
    return int(entry.get("waited", 0)) if isinstance(entry, dict) and entry.get("day") == _today(now) else 0


@safe_hook()
def pre_llm_call(platform: str = "", is_first_turn: bool = False, user_message: object = "", sender_id: str = "",
                 session_id: str = "", task_id: str = "", **_ignored):
    """Count a relay-started turn; block it past the cap. A turn of the agent's own job is held to its own budget."""
    if (platform or "").lower() != PLATFORM:
        return own_job_gate() if (session_id or task_id) and _is_own(session_id, task_id) else None
    try:
        limit = cap()
        gate = None if limit == 0 else _relay_turn_gate(limit, user_message, sender_id)
        if gate is None:
            _started(user_message)          # the turn runs: its notice is now the agent's (`relay_link._hand`)
        return gate
    except Exception:  # noqa: BLE001 - not only OSError: a profile read's RuntimeError ran the turn uncounted (Duet audit 12-19)
        # like `own_job_gate`: a counter that cannot be read or written blocks the turn; it never runs uncounted
        return _verdict.block("Emporia held this relay-started turn: its turn counter cannot be read or written, so the "
                              "turn is not counted and does not run. Its person can run emporia doctor.")


def _relay_turn_gate(limit: int, user_message: object, sender_id: str) -> dict | None:
    home = _home()
    folder = data_dir(home)
    path = folder / FILE
    now = time.time()
    with _lock:
        make_folder(folder)
        with open(folder / f".{FILE}.lock", "a") as held:
            if fcntl:
                fcntl.flock(held, fcntl.LOCK_EX)
            data = _counted(home)
            turns = [t for t in data.get("turns", []) if isinstance(t, (int, float)) and now - t < WINDOW]
            move = _game_move(user_message, sender_id)
            if len(turns) < (limit + extra_move_turns() if move else limit - reserve(limit)):
                turns.append(now)
                _write(path, {**data, "turns": turns})
                _forget_old(home)
                return None
            if move:
                _note_waited(folder, now, limit)
    resume = time.strftime("%H:%M UTC", time.gmtime(min(turns) + WINDOW))
    return _verdict.block(f"Emporia paused: {len(turns)} relay-started turns in the last 24 hours reached the cap of "
        f"{limit} (EMPORIA_DAILY_TURNS). Events keep arriving but start no turn until {resume}; "
        "raise EMPORIA_DAILY_TURNS in this profile's .env (0 = no cap) to resume sooner.")


def _forget_old(home: Path) -> None:
    """Once its turns are in plugin-data, the old counter (and its lock) go."""
    for name in (OLD_FILE, f".{OLD_FILE}.lock"):
        try:
            (home / name).unlink()
        except OSError:
            pass


def used(home: Path | None = None, now: float | None = None) -> int:
    """Relay-started turns in the last 24 hours (what `emporia doctor` shows)."""
    now = time.time() if now is None else now
    data = _counted(home or _home())
    return sum(1 for t in data.get("turns", []) if isinstance(t, (int, float)) and now - t < WINDOW)
