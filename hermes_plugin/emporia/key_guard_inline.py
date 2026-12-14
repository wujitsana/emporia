"""A person-only setting given to a command inline: the key guard's one reading of "the environment this command runs in".

A write of `EMPORIA_WAKE=all` to a profile's `.env` is the person's (`key_guard._writes_setting`); the same setting handed
to a command (`EMPORIA_WAKE=all emporia wake`, `env EMPORIA_ROUNDS_DAILY=999 emporia rounds`, `export NAME=...` and then any
later statement, `set -a` and a sourced file, `os.environ[...] =` or `env={...}` in code) reaches the same program with the
same effect, and no file is named. This module answers one question for a call's text: does it set, for what runs, a
name of `key_guard_names.PERSON_SETTINGS` or `HERMES_SWITCHES`, or point `EMPORIA_KEYS_DIR`, `EMPORIA_DOTENV` or
`HERMES_HOME` anywhere but where they already point? Reading a setting (`echo $EMPORIA_WAKE`, the environment listed,
`os.environ.get`) is not setting it.

Shell text is read with the one reader (`shell_read`): the assignments in command position (a prefix, behind `env`,
`nohup`, `timeout` and the other launchers), `export` / `declare -x` followed by any later statement, `set -a` followed by a
bare assignment or a sourced file, a sourced file named like a `.env`, the string of `sh -c`, `eval` and `env -S`.
Code is read by shape (`_CODE_SET`): linear time, no backtracking over a long text.

Imports nothing from Emporia but its sibling files (loaded as a package module or a bare file).
"""

from __future__ import annotations

import os
import re

try:
    from . import key_guard_names as _names
    from . import shell_read as _sr
except ImportError:                                  # loaded as a bare file (tests, tools): the siblings, by path
    import importlib.util as _ilu
    from pathlib import Path as _Path

    def _sibling(name):
        spec = _ilu.spec_from_file_location(f"emporia_{name}", _Path(__file__).with_name(f"{name}.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    _names = _sibling("key_guard_names")
    _sr = _sibling("shell_read")

#: Where the keys, the profile's `.env` and the Hermes home point: set inline only to the value they already have.
PLACES = ("EMPORIA_KEYS_DIR", "EMPORIA_DOTENV", "HERMES_HOME")
_ALT = "|".join((*_names.PERSON_SETTINGS, *_names.HERMES_SWITCHES, *PLACES))
_NAME = re.compile(rf"(?:{_ALT})", re.I)
_MAX_NAME = 100
_MAX_DEPTH = _sr.MAX_DEPTH

#: A text that cannot set any of it holds none of these words (checked first: most calls end there).
_QUICK = re.compile(r"EMPORIA_|HERMES_|ALLOWED_|ALLOW_ALL_USERS|\bset\b|\.env\b|load_dotenv", re.I)
_ASSIGN = re.compile(r"([A-Za-z_]\w*)\+?=(.*)\Z", re.S)
_OPTION = re.compile(r"-")
_DOTENV_FILE = re.compile(r"[\w.-]*\.env(?:\.[\w-]+)*\Z|env\.[\w-]+\Z", re.I)
_ALLEXPORT_ON = re.compile(r"-[A-Za-z]*a[A-Za-z]*\Z")
_ALLEXPORT_OFF = re.compile(r"\+[A-Za-z]*a[A-Za-z]*\Z")
_SHELL_C = re.compile(r"-[A-Za-z]*c[A-Za-z]*\Z")
_EXPORT_FLAG = re.compile(r"-[A-Za-z]*x[A-Za-z]*\Z")
_SPLIT_FLAG = re.compile(r"-[A-Za-z]*?S(.*)\Z|--split-string(?:=(.*))?\Z", re.S)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash"})
_DECLARE = frozenset({"declare", "typeset"})
_SOURCE = frozenset({".", "source"})
#: Words that run what follows them: with the options that take a word of their own.
_SU = "su"
_LAUNCHERS = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir"}), _SU + "do": frozenset({"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-D", "-R"}),
    "doas": frozenset({"-u", "-C"}), "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}), "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n", "-p", "-t", "-P", "-u"}), "stdbuf": frozenset(), "nohup": frozenset(), "exec": frozenset({"-a"}),
    "command": frozenset(), "builtin": frozenset(), "time": frozenset({"-f", "-o"}), "setsid": frozenset(), "chrt": frozenset(),
    "xargs": frozenset({"-I", "-n", "-L", "-P", "-d", "-E", "-s", "-a"}), "watch": frozenset({"-n", "-d"}),
}
_NEEDS_A_WORD = frozenset({"timeout"})            # `timeout 5 cmd`: a duration comes before the command
_DUMB = re.compile(rf"(?:^|[;&|(\n{{\x60]|\$\()\s*(?:\w+=\S*\s+)*(?:{_ALT})\+?=", re.I)
#: A settings file's text handed to `export` or `eval` through a substitution: the file's lines become settings.
_ENV_FILE_LOADED = re.compile(r"\b(?:export|eval|declare|typeset)\b[^\n]{0,200}?(?:\$\(|" + _sr.TICK + r")[^\n)" + _sr.TICK + r"]{0,300}?\.env\b", re.I)


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v)


def _same(name: str, value: str) -> bool:
    """Whether `NAME=value` leaves a place where it already points (the variable itself, or the path it has)."""
    if value in (f"${name}", f"${{{name}}}"):
        return True
    cur = os.environ.get(name, "")
    if not cur or not value or "$" in value or "\x60" in value:
        return False
    try:
        return os.path.realpath(os.path.expanduser(value)) == os.path.realpath(cur)
    except (OSError, ValueError):
        return False


def _person(name: str, value: str) -> bool:
    """Whether `NAME=value` is a person's setting set for the command (a place only when it points elsewhere)."""
    if len(name) > _MAX_NAME or not _NAME.fullmatch(name):
        return False
    return not (name in PLACES and _same(name, value))


def _skip_launcher(vals: list[str], i: int, payloads: list[str]) -> int:
    """The index after a launcher word at `i` and its options (`env -i -u X`, `timeout -s KILL 5`)."""
    base = os.path.basename(vals[i]).lower()
    takes = _LAUNCHERS[base]
    n = len(vals)
    i += 1
    while i < n and _OPTION.match(vals[i]):
        opt = vals[i]
        i += 1
        if base == "env" and (m := _SPLIT_FLAG.match(opt)):
            rest = m.group(1) if m.group(1) is not None else m.group(2)
            if rest:
                payloads.append(rest)
            elif i < n:
                payloads.append(vals[i])
                i += 1
        elif opt in takes and i < n:
            i += 1
    if base in _NEEDS_A_WORD and i < n and not _ASSIGN.match(vals[i]):
        i += 1
    return i


def _lead(vals: list[str]):
    """(the assignments in command position, the index of the command word or None, the bare assignments if no command, the
    strings an `env -S` hands on). `FOO=1 env -i BAR=2 cmd` has two; `FOO=1` alone has none (a bare assignment)."""
    hits, payloads, i, n = [], [], 0, len(vals)
    while True:
        run = []
        while i < n and (m := _ASSIGN.match(vals[i])):
            run.append((m.group(1), m.group(2)))
            i += 1
        if i >= n:
            return hits, None, run, payloads
        hits += run
        if os.path.basename(vals[i]).lower() not in _LAUNCHERS:
            return hits, i, [], payloads
        i = _skip_launcher(vals, i, payloads)
        if i >= n:
            return hits, None, [], payloads


def _scan(script, depth: int) -> bool:
    keeps = _sr.KEEPS_START | {"{"}
    assigned: set[str] = set()
    allexport = pending = False
    for stmt in script.statements:
        vals = [w.value for w in stmt.words]
        k = 0
        while k < len(vals) and vals[k] in keeps:
            k += 1
        vals = vals[k:]
        if not vals:
            continue
        if pending:                                   # a name exported before, and now a statement that gets it
            return True
        hits, at, bare, payloads = _lead(vals)
        if any(_person(name, value) for name, value in hits):
            return True
        for payload in payloads:
            if _shell(payload, depth + 1):
                return True
        for name, value in bare:
            assigned.add(name)
            if allexport and _person(name, value):    # `set -a; NAME=x; cmd`
                pending = True
        if at is None:
            continue
        cmd, args = os.path.basename(vals[at]).lower(), vals[at + 1:]
        if cmd == "export" or (cmd in _DECLARE and any(_EXPORT_FLAG.match(a) for a in args)):
            for a in args:
                if _OPTION.match(a):
                    continue
                m = _ASSIGN.match(a)
                if m and _person(m.group(1), m.group(2)):
                    pending = True
                elif not m and a in assigned and _person(a, ""):
                    pending = True                    # `NAME=x; export NAME`
        elif cmd == "set":
            for k, a in enumerate(args):
                if _ALLEXPORT_ON.match(a) or (a == "-o" and args[k + 1:k + 2] == ["allexport"]) or a == "-oallexport":
                    allexport = True
                elif _ALLEXPORT_OFF.match(a) or (a == "+o" and args[k + 1:k + 2] == ["allexport"]) or a == "+oallexport":
                    allexport = False
        elif cmd in _SOURCE:
            if args and (allexport or _DOTENV_FILE.fullmatch(os.path.basename(args[0]))):
                return True
        elif cmd == "eval":
            if _shell(" ".join(args), depth + 1):
                return True
        elif cmd in _SHELLS:
            for k, a in enumerate(args[:-1]):
                if _SHELL_C.match(a) and _shell(args[k + 1], depth + 1):
                    return True
    return False


def _shell(text: str, depth: int = 0) -> bool:
    if depth > _MAX_DEPTH:                           # nested quoting past the reader's depth: the plain shape
        return bool(_DUMB.search(text))
    if not _QUICK.search(text):
        return False
    if _ENV_FILE_LOADED.search(text):
        return True
    opaque = False
    for script in _sr.scripts(text):
        opaque = opaque or script.opaque
        if _scan(script, depth):
            return True
    return opaque and bool(_DUMB.search(text))


# -- code: `os.environ[...] =`, `putenv`, `env={...}` handed to a process call ------------------------------------------------
_KEYQ = rf"""['"](?P<q>{_ALT})['"]"""
_KEYP = _KEYQ.replace("?P<q>", "?P<p>")
_ASSIGN_KEY = re.compile(rf"{_KEYQ}\s*\]\s*[-+|]?=(?!=)|(?:putenv|setdefault)\s*\(\s*{_KEYP}", re.I)
_LISTED_KEY = re.compile(rf"{_KEYQ}\s*:|(?<![\w.])(?P<u>{_ALT})\s*=(?!=)", re.I)
#: What hands a mapping to a process, or changes this one's environment for the next.
_HANDS_ON = re.compile(r"\b(?:Popen|run|call|check_output|check_call|system|popen|getoutput|getstatusoutput|exec\w*|spawn\w*"
                       r"|create_subprocess_\w+|startfile)\s*\(|\benviron\s*\.\s*update\b|\benviron\s*(?:\|=|=)")
_VALUE_AFTER = re.compile(r"""\s*(?:\]\s*[-+|]?=|[:=,])?\s*(?:['"](?P<q>[^'"\n]{0,400})['"]|(?P<u>[^\s'";)\]]{0,400}))""")


def _code_hit(m: re.Match, text: str) -> bool:
    d = m.groupdict()
    name = d.get("q") or d.get("p") or d.get("u") or ""
    if name not in PLACES:
        return True
    v = _VALUE_AFTER.match(text, m.end())
    value = (v.group("q") if v and v.group("q") is not None else (v.group("u") if v else "")) or ""
    return not _same(name, value)


_LOADS_DOTENV = re.compile(r"\bload_dotenv\s*\(")


def _code(text: str) -> bool:
    if not _QUICK.search(text):
        return False
    if _LOADS_DOTENV.search(text):               # a settings file read into this process's environment, as `source` does
        return True
    if any(_code_hit(m, text) for m in _ASSIGN_KEY.finditer(text)):
        return True
    if _HANDS_ON.search(text):
        return any(_code_hit(m, text) for m in _LISTED_KEY.finditer(text))
    return False


def sets_setting(args: dict) -> bool:
    """Whether a call's command or code sets a person's setting for what it runs (see the module text)."""
    for key in ("command", "cmd", "script", "code"):
        for raw in _texts(args.get(key)):
            if not _QUICK.search(raw):
                continue
            if _code(raw):
                return True
            for lined in _sr.line_readings(raw):
                if _shell(lined):
                    return True
    return False
