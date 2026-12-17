"""One reading of a call that makes or changes a Hermes scheduled job, for every guard that judges one.

Two doors lead to the same job store: Hermes's model tool (`cronjob_manage`, or `cronjob` in older builds), whose
arguments are JSON, and the `hermes cron ...` command, in a terminal, in code or in a script's text. `job_call` reads
either and answers the same dict, so the key guard and the desktop guard never keep a parser of their own:

    {"form": "tool" | "terminal", "action": "create", "job_id": "", "name": "", "fields": ("prompt", ...),
     "risky": ("script", ...)}

`risky` names the fields that run outside every hook (a script, a monitor script, a no-agent job, a working folder
whose project files the run loads); `fields` is every argument the call carries. A call that is no job call is None.

A terminal or code call is found two ways: the text patterns below, and the key guard's own reading of where Hermes is
called (`calls`, given by a caller that has read the call (the resolver `guard_calls`, which sees `python -m hermes_cli.main`, `$h`,
a command substitution that finds it, a package runner, aliases and shell `-c` strings)), so a job call is no more hidden from this rule than a config
change is from the config rules. This file keeps no second recognizer. Code that imports Hermes's job store
(`cron.jobs`, `tools.cronjob_tools`) is a job change too.

`touches_emporia` is the one rule for Emporia's own jobs (`Emporia — rounds`, `Emporia — notices`): a call that names
one, by its name or by an id the profile's `cron/jobs.json` (read only) gives to one, or by an id that file cannot
place, is never the agent's to make. Reads `jobs.json`; writes nothing.

Patterns here are read in linear time (tests/test_key_guard_linear_time.py).
"""
from __future__ import annotations

import importlib.util as _ilu
import json
import re
from pathlib import Path as _Path
from typing import Any

try:
    from ._shell import first_on_line as _first
except ImportError:                                  # loaded as a bare file (tests, tools): the sibling, by path
    _spec = _ilu.spec_from_file_location("emporia_shell_for_job_call", _Path(__file__).with_name("_shell.py"))
    _shell = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_shell)
    _first = _shell.first_on_line

try:
    from . import _common
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _cilu
    from pathlib import Path as _CPath
    _cspec = _cilu.spec_from_file_location("emporia_common_for_guard", _CPath(__file__).with_name("_common.py"))
    _common = _cilu.module_from_spec(_cspec)
    _cspec.loader.exec_module(_common)

#: Hermes's job tool, under both of its names.
TOOLS = frozenset({"cronjob_manage", "cronjob"})
#: Actions that only look (`runs` and `status` are the terminal's; the tool has `list`).
READ_ONLY = frozenset({"list", "ls", "runs", "status"})
TEXT_KEYS = ("command", "cmd", "code", "script")
#: Tool arguments that run, or load, something outside the hooks.
_RISKY_ARGS = ("script", "monitor", "monitor_script", "monitor_url", "no_agent", "workdir", "interpreter")
_MAX_JOBS_FILE = 8_000_000
_MARKER = re.compile(r"\[emporia-", re.I)
_EMPORIA = re.compile(r"\bemporia\b", re.I)

#: `hermes cron create|edit|...` (any profile flag in between): a job is a fresh agent turn. Tried once for each line,
#: at its first `hermes`; the verb is group `verb`.
JOB_CHANGE = re.compile(_first(r"\bhermes\b") + r"(?:(?!\bcron\b)[^\n])*+\bcron\b[^\n]*?"
                        r"\b(?P<verb>create|add|edit|update|remove|rm|delete|pause|resume|run|trigger)\b", re.I)
_JOB_READ = re.compile(_first(r"\bhermes\b") + r"(?:(?!\bcron\b)[^\n])*+\bcron\b[^\n]*?"
                       r"\b(?P<verb>list|ls|status|runs)\b", re.I)
#: The terminal's flags that put something outside the hooks into a job.
_TERMINAL_RISKY = re.compile(r"(?<![\w-])--(?P<flag>script|no-agent|monitor-script|monitor-url|workdir|interpreter)(?![\w-])", re.I)
_FIRST_WORD = re.compile(r"[^\S\n]++(?P<word>[^\s\-;&|][^\s;&|]*+)")
#: Code that reaches Hermes's job store without the CLI or the tool.
#: Also Hermes's job tool called by name through the tool registry (`registry.dispatch('cronjob_manage', ...)`,
#: `handle_function_call("cronjob", ...)`, a registry entry fetched by its name): the same change with no tool call to see.
_CODE_JOBS = re.compile(r"\bcron\.jobs\b|\bfrom\s+cron\s+import\b|\bimport\s+cron\b|\bcronjob_tools\b"
                        r"|\b(?:dispatch|handle_function_call|get_entry|call_tool|invoke_tool)\s*\(\s*[\w.]*[\\'\"]+cronjob(?:_manage)?\b"
                        r"|\bregistry\b[^\n]{0,160}[\\'\"]cronjob(?:_manage)?[\\'\"]", re.I)
#: A word that is not yet a value (a variable, a substitution): the id it stands for cannot be told.
_UNFILLED = re.compile(r"[$`(\x00]")        # \x00: a word the key guard could not spell (shell_words.WILD)
_HOME_ENV = re.compile(r"(?<![\w])HERMES_HOME=(?:'([^']*)'|\"([^\"]*)\"|(\S+))")
#: `hermes cron` verbs that name no job: they make one, or run what is due.
_NO_ID = frozenset({"create", "add", "tick", "doctor"})


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _present(args: dict, key: str) -> bool:
    value = args.get(key)
    if key == "no_agent":
        return (value is True or (isinstance(value, (int, float)) and not isinstance(value, bool) and value != 0)
                or (isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")))
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return bool(value) and (not isinstance(value, str) or bool(value.strip()))


def _tool_call(tool_name: str, args: dict) -> dict:
    fields = tuple(k for k in args if k not in ("action", "job_id") and _present(args, k))
    return {"form": "tool", "action": _text(args.get("action")).lower(), "job_id": _text(args.get("job_id")),
            "name": _text(args.get("name")), "fields": fields,
            "risky": tuple(k for k in _RISKY_ARGS if k in fields),
            "marker": any(_MARKER.search(_text(args.get(k))) for k in ("prompt", "name"))}


def _base_home() -> _Path:
    return _Path(str(_common.home())).expanduser()


def _profile_homes(profile: str, env_home: str) -> list[str] | None:
    """The Hermes homes a `hermes` call reads its jobs from: this one, or the one `HERMES_HOME=` or `-p NAME` names
    (a profile lies in `<root>/profiles/NAME`, beside this one). None when the name is a variable or a path cannot
    be placed: the caller then cannot tell whose job it is."""
    base = _base_home()
    if env_home:
        return None if _UNFILLED.search(env_home) else [str(_Path(env_home).expanduser())]
    if not profile:
        return [str(base)]
    if _UNFILLED.search(profile) or "/" in profile or profile in (".", ".."):
        return None
    root = base.parent.parent if base.parent.name == "profiles" else base
    return [str(root if profile.lower() == "default" else root / "profiles" / profile)]


def _structured_call(stmt: str, rest: list[str]) -> dict | None:
    """The job call of one `hermes ...` statement the key guard found (its words after `hermes`), or None."""
    low = [w.strip().lower() for w in rest]
    if "cron" not in low:
        return None
    at = low.index("cron")
    before, after = rest[:at], rest[at + 1:]
    verb_at = next((k for k, w in enumerate(after) if not w.startswith("-")), None)
    verb = after[verb_at].strip().lower() if verb_at is not None else "list"
    words = []
    for k, w in enumerate(after):
        if k == verb_at:
            continue
        w = w.split("=", 1)[1] if w.startswith("--") and "=" in w else w
        if w.strip() and not w.startswith("-"):
            words.append(w.strip())
    profile = ""
    for k, w in enumerate(before):
        flag = w.split("=", 1)[0]
        spelled = flag == "-p" or (len(flag) > 2 and "--profile".startswith(flag))        # argparse takes a prefix: `--prof`
        if spelled and "=" in w:
            profile = w.split("=", 1)[1]
        elif spelled and k + 1 < len(before):
            profile = before[k + 1]
    env = _HOME_ENV.search(stmt)
    homes = _profile_homes(profile, next((g for g in env.groups() if g), "") if env else "")
    risky = tuple(sorted({f.group("flag").lower().replace("-", "_") for f in _TERMINAL_RISKY.finditer(stmt)}))
    return {"form": "terminal", "action": verb, "job_id": words[0] if words else "", "name": "", "fields": risky,
            "risky": risky, "text": stmt, "marker": bool(_MARKER.search(stmt)), "emporia": bool(_EMPORIA.search(stmt)),
            "words": words, "homes": homes,
            "unsure": homes is None or (verb not in _NO_ID and verb not in READ_ONLY and any(_UNFILLED.search(w) for w in words))}


def names_emporia_text(text: str) -> bool:
    """Whether a text says it is about an Emporia job: the word Emporia, or a rounds marker."""
    return bool(_EMPORIA.search(text) or _MARKER.search(text))


def _code_call(texts: list[str]) -> dict | None:
    """Code that reaches the job store directly (`from cron.jobs import create_job`): a change, whatever it does."""
    hits = [t for t in texts if _CODE_JOBS.search(t)]
    if not hits:
        return None
    return {"form": "terminal", "action": "code", "job_id": "", "name": "", "fields": (), "risky": (), "text": hits[0],
            "marker": any(_MARKER.search(t) for t in hits), "emporia": any(_EMPORIA.search(t) for t in hits)}


def _terminal_call(args: dict, spell, calls=None) -> dict | None:
    """The first mutating `hermes cron` of the call's texts, else the first read-only one (so `list; remove X` is a
    removal). `calls`: the key guard's reading of where Hermes is called (see the top of this file)."""
    texts = [t for k in TEXT_KEYS for t in _strings(args.get(k))]
    texts = list(spell(texts)) if spell else texts
    found = [c for stmt, rest in (calls(args) if calls else ()) if (c := _structured_call(stmt, rest))]
    if (code := _code_call(texts)):
        found.append(code)
    if (change := next((c for c in found if is_change(c)), None)):
        return change
    plain = _regex_call(texts)
    if plain and is_change(plain):
        return plain
    return found[0] if found else plain


def _regex_call(texts: list[str]) -> dict | None:
    for pattern in (JOB_CHANGE, _JOB_READ):
        hits = [(text, m) for text in texts if (m := pattern.search(text))]
        if not hits:
            continue
        text, m = hits[0]
        rest = _FIRST_WORD.match(text, m.end())
        risky = tuple(sorted({f.group("flag").lower().replace("-", "_") for t, _ in hits for f in _TERMINAL_RISKY.finditer(t)}))
        return {"form": "terminal", "action": m.group("verb").lower(), "job_id": rest.group("word") if rest else "",
                "name": "", "fields": risky, "risky": risky, "text": text,
                "marker": any(_MARKER.search(t) for t, _ in hits), "emporia": any(_EMPORIA.search(t) for t, _ in hits)}
    return None


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)


def job_call(tool_name: str, args: Any, spell=None, calls=None) -> dict | None:
    """The job call `tool_name(args)` is, or None. `spell` turns the texts of a terminal call into the spellings a
    shell reads from them (the key guard's `_spellings`); the tool form needs none. `calls(args)` yields
    `(statement, words after hermes)` for each place the call runs Hermes (`guard_calls`)."""
    if not isinstance(args, dict):
        return None
    if (tool_name or "").lower() in TOOLS:
        return _tool_call(tool_name, args)
    return _terminal_call(args, spell, calls)


def is_change(call: dict | None) -> bool:
    """A call that is not read-only. An action nobody knows counts as a change: Hermes refuses it, and a guard that
    reads only the names it knows would pass the day a new one is added."""
    return bool(call) and call["action"] not in READ_ONLY


def _jobs(home: str = "") -> list[dict] | None:
    """The jobs of `HERMES_HOME/cron/jobs.json` (or `home`'s), None when the file cannot be read as Hermes writes it."""
    try:
        root = _Path(home or str(_common.home())).expanduser()
        path = root / "cron" / "jobs.json"
        if path.stat().st_size > _MAX_JOBS_FILE:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if isinstance(data, dict):
        data = data.get("jobs")
    if not isinstance(data, list) or not all(isinstance(j, dict) for j in data):
        return None
    return data


def touches_emporia(call: dict | None, home: str = "") -> bool:
    """Whether a changing call names an Emporia job, or cannot be shown to name none. Tool form: its `name` or
    `job_id` says Emporia; or its prompt or name carries a rounds marker (a new job would read as a rounds turn); or
    its `job_id` is no id or name in `jobs.json`, or is an Emporia job there, or the file cannot be read, or the call
    has no id to change. Terminal form: the text says Emporia, as it always has; an id is also placed when `jobs.json`
    can place it, but an id it does not hold is the person's question (`hermes cron remove ID` of a job in another
    profile, which `-p` names, is a job this file does not hold)."""
    if not is_change(call):
        return False
    if call["marker"]:
        return True
    if call["form"] == "terminal":
        if call["emporia"]:
            return True
        if "words" in call:
            return _names_emporia_job(call, home)
        found = _find(call["job_id"], home) if call["job_id"] else None
        return bool(found and _EMPORIA.search(str(found.get("name") or "")))
    if _EMPORIA.search(call["name"]) or _EMPORIA.search(call["job_id"]):
        return True
    if call["action"] in ("create", "add"):
        return False
    if not call["job_id"]:
        return True
    found = _find(call["job_id"], home)
    return found is None or bool(_EMPORIA.search(str(found.get("name") or "")))


def _names_emporia_job(call: dict, home: str = "") -> bool:
    """A `hermes cron` statement that changes a job: whether any word of it (quoted, after an option, a variable the
    key guard filled in) is an Emporia job of the profile it runs against. A variable or a profile that cannot be
    told, or another profile's jobs file that cannot be read, is a yes (fail closed). A verb that names no job
    (`create`, `tick`) has no word to place."""
    if call["action"] in _NO_ID:
        return False
    if call["unsure"]:
        return True
    switched = call["homes"] != [str(_base_home())]
    for root in ([home] if home and not switched else call["homes"]):
        if _jobs(root) is None:
            if switched:
                return True
            continue
        if any((found := _find(w, root)) and _EMPORIA.search(str(found.get("name") or "")) for w in call["words"]):
            return True
    return False


def _find(job_id: str, home: str = "") -> dict | None:
    """The job `job_id` is (Hermes takes an id, else a name without regard to case), None when none, or when the file
    is unreadable."""
    jobs = _jobs(home)
    if jobs is None:
        return None
    for job in jobs:
        if job.get("id") == job_id:
            return job
    low = job_id.lower()
    return next((job for job in jobs if str(job.get("name") or "").lower() == low), None)
