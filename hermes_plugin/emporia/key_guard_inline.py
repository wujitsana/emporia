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

import bisect
import os
import re
from pathlib import Path as _P

try:
    from . import key_guard_names as _names
    from . import profile_paths as _paths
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
    _paths = _sibling("profile_paths")
    _sr = _sibling("shell_read")

#: Where the keys, the profile's `.env` and the Hermes home point: set inline only to the value they already have.
PLACES = ("EMPORIA_KEYS_DIR", "EMPORIA_DOTENV", "HERMES_HOME")
#: The names are the `.env` write's own (`key_guard_names`): the person's named settings, Hermes's switches, the limits and the
#: mainnet switch, and every other `EMPORIA_` name (`ANY_SETTING`, bar `AGENT_WRITABLE`), with the three places.
_ALT = "|".join((*_names.PERSON_SETTINGS, *_names.HERMES_SWITCHES, *_names.LIMIT_SETTINGS, *_names.MAINNET_SETTING,
                 _names.ANY_SETTING, *PLACES))
#: Two classes. The named ones (the person's settings, Hermes's switches, the limits, mainnet, the places) are the person's
#: given to any command. The generic `EMPORIA_` names are the person's only handed to the CLI itself (`EMPORIA_NO_DOTENV=1
#: pytest -q` is a test run, not a setting of the agent).
_NAMED = re.compile("(?:" + "|".join((*_names.PERSON_SETTINGS, *_names.HERMES_SWITCHES, *_names.LIMIT_SETTINGS,
                                      *_names.MAINNET_SETTING, *PLACES)) + ")", re.I)
_GENERIC = re.compile(_names.ANY_SETTING, re.I)
_MAX_NAME = 100
_MAX_DEPTH = _sr.MAX_DEPTH

#: A text that cannot set any of it holds none of these words (checked first: most calls end there).
_QUICK = re.compile(r"EMPORIA_|HERMES_|ALLOWED_|ALLOW_ALL_USERS|\bset\b|\.env\b|load_dotenv|environ|putenv|\benv\s*=", re.I)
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
_NAMED_ALT = "|".join((*_names.PERSON_SETTINGS, *_names.HERMES_SWITCHES, *_names.LIMIT_SETTINGS, *_names.MAINNET_SETTING, *PLACES))
_DUMB = re.compile(rf"(?:^|[;&|(\n{{\x60]|\$\()\s*(?:\w+=\S*\s+)*(?:{_NAMED_ALT})\+?=", re.I)
#: A settings file's text handed to `export` or `eval` through a substitution: the file's lines become settings.
_ENV_TOKEN = re.compile(r"[^\s'\")(" + _sr.TICK + r"|;&<>]*\.env\b|\.hermes\S*|HERMES_HOME\S*")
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


def _hermes_home() -> str:
    """The Hermes home this call is for: the profile Hermes scopes to the request (`profile_paths.active`, as `_common.home`),
    else the process's `HERMES_HOME`. (A gateway that serves several profiles has one process environment.)"""
    try:
        from . import _common
        if _common.HOME is not None:          # the neutral guard entry's home (a host that is not Hermes)
            return str(_common.home())
    except ImportError:
        pass
    try:
        found = _paths.active()
    except Exception:  # noqa: BLE001 — no readable profile: the process's own setting
        found = None
    return str(found.path) if found is not None else os.environ.get("HERMES_HOME", "")


def _current(name: str) -> str:
    return _hermes_home() if name == "HERMES_HOME" else os.environ.get(name, "")


def _same(name: str, value: str) -> bool:
    """Whether `NAME=value` leaves a place where it already points (the variable itself, or the path it has)."""
    if value in (f"${name}", f"${{{name}}}"):
        return True
    cur = _current(name)
    if not cur or not value or "$" in value or "\x60" in value:
        return False
    try:
        return os.path.realpath(os.path.expanduser(value)) == os.path.realpath(cur)
    except (OSError, ValueError):
        return False


# -- a test home ------------------------------------------------------------------------------------------------------------
_SECRETS = ("auth.json", ".env")
_LAYOUT = (("home", ".hermes", "keys"), ("keys",), ("plugin-data", "emporia", "made-by-setup"), ("plugin-data", "emporia", "emporia.json"))


def _active_home() -> _P | None:
    home = _hermes_home()
    return _P(home) if home else None


def _inside(path: _P, other: _P) -> bool:
    return path == other or other in path.parents


#: One call's answers (cleared at the start of each call's read: a folder is looked at once per call, never kept between calls).
_HOME_MEMO: dict[str, bool] = {}


def test_home(value: str) -> bool:
    """The answer of `_test_home`, once per value in a call (a text that repeats one assignment looks at its folder once)."""
    if value not in _HOME_MEMO:
        if len(_HOME_MEMO) > 256:
            _HOME_MEMO.clear()
        _HOME_MEMO[value] = _test_home(value)
    return _HOME_MEMO[value]


def _test_home(value: str) -> bool:
    """Whether `HERMES_HOME=value` for one command is a throwaway folder and no one's profile: an absolute path (or `~`),
    resolved through its links, that is not the active home, the Hermes root, anything inside or around them (so no other
    agent's `profiles/NAME`), and has no profile's secrets or keys (`auth.json`, `.env`, a keys folder, Emporia's setup mark,
    a `profiles` folder with a config). A folder that is only a Hermes config and a state (what a probe run leaves behind) is
    still a test home. A path the guard cannot resolve (`$VAR`, a glob, a relative path) is not one."""
    if not value or any(c in value for c in "$*?[{" + _sr.TICK) or "\n" in value:
        return False
    value = os.path.expanduser(value)
    if not os.path.isabs(value):
        return False
    try:
        path = _P(os.path.realpath(value))
        home = _active_home()
        if home is not None:
            root = _P(os.path.realpath(_paths.of(home).root))
            real = _P(os.path.realpath(home))
            for known in (real, root):
                if _inside(path, known) or _inside(known, path):
                    return False
        if path == _P(path.anchor):
            return False
        for name in _SECRETS:
            if (path / name).exists():
                return False
        for parts in _LAYOUT:
            if path.joinpath(*parts).exists():
                return False
        profiles = path / "profiles"
        if profiles.is_dir() and any(p.joinpath("config.yaml").exists() for p in profiles.iterdir()):
            return False
        return not _paths.of(path).is_agent()
    except (OSError, ValueError, RuntimeError):
        return False


def _person(name: str, value: str, cli: bool = False) -> bool:
    """Whether `NAME=value` is a person's setting set for a command (a place only when it points elsewhere; a generic
    `EMPORIA_` name only when `cli`: the command is the CLI)."""
    if len(name) > _MAX_NAME:
        return False
    if _NAMED.fullmatch(name):
        return not (name in PLACES and (_same(name, value) or (name == "HERMES_HOME" and test_home(value))))
    return cli and bool(_GENERIC.fullmatch(name))


def _is_cli(vals: list[str], at) -> bool:
    """Whether the command word at `at` is the CLI: `emporia`, `hermes`, a path ending in one, an entry point named for
    one (`emporia-mcp`), or `python -m emporia...` / `python -m hermes_cli...`."""
    if at is None:
        return False
    base = os.path.basename(vals[at]).lower()
    if base.startswith(("emporia", "hermes")):
        return True
    rest = vals[at + 1:]
    if base in _RUNNERS and any(os.path.basename(a).lower().startswith(("emporia", "hermes")) for a in rest):
        return True                                # a runner in front of the CLI
    return any(a == "-m" and k + 1 < len(rest) and rest[k + 1].lower().startswith(("emporia", "hermes")) for k, a in enumerate(rest))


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


_CLIS = frozenset({"emporia", "hermes"})
_RUNNERS = frozenset({"uv", "uvx", "poetry", "pipx", "pdm", "rye", "npx"})
_CONTAINER_ENV = re.compile(r"(?:-[A-Za-z]*e|--env)(?:=(.*))?\Z", re.S)
#: A profile's own files: anything under a `.hermes` folder, and what sits directly in a profile's home (`profiles/NAME/.env`,
#: the active `HERMES_HOME`) or is the active `.env`. (A project that lives inside a profile's folder is not the profile's.)
_HERMES_PART = re.compile(r"(?:^|/)\.hermes(?:/|$)")
_PROFILE_DIR = re.compile(r"(?:^|/)profiles/[^/]+\Z")
_HOME_VARS = re.compile(r"\$(?:HERMES_HOME\b|\{HERMES_HOME\})")


def _profile_file(path: str) -> bool:
    """Whether a path (as typed) is a profile's: under a Hermes home or a `profiles/NAME` folder, or the active `.env`."""
    home = _hermes_home()
    path = _HOME_VARS.sub(home, path) if home else path
    if "$" in path or _sr.TICK in path:
        return False
    try:
        real = os.path.realpath(os.path.expanduser(path))
        if _HERMES_PART.search(real) or _HERMES_PART.search(path):
            return True
        dotenv = os.environ.get("EMPORIA_DOTENV", "")
        if dotenv and real == os.path.realpath(dotenv):
            return True
        parent = os.path.dirname(real)
        return bool(_PROFILE_DIR.search(parent)) or (bool(home) and parent == os.path.realpath(home))
    except (OSError, ValueError):
        return False


def _runs_cli(vals: list[str]) -> bool:
    """Whether a statement runs `emporia` or `hermes` (a word of it is one, or `python -m emporia`)."""
    return any(os.path.basename(v).lower() in _CLIS or v.lower() in ("emporia.cli", "hermes_cli.main") for v in vals)


def _container_env(vals: list[str], at) -> bool:
    """`docker run -e NAME=x emporia ...`, `ssh host NAME=x emporia ...`: a person's setting named in the words of a command
    that runs the CLI (the name literal; the command is the CLI)."""
    if at is None or os.path.basename(vals[at]).lower() not in ("docker", "podman", "ssh") or not _runs_cli(vals[at + 1:]):
        return False
    args, ssh = vals[at + 1:], os.path.basename(vals[at]).lower() == "ssh"
    for k, a in enumerate(args):
        if ssh:
            m = _ASSIGN.match(a)
        else:
            e = _CONTAINER_ENV.match(a)
            m = _ASSIGN.match(e.group(1) if e and e.group(1) else args[k + 1] if e and k + 1 < len(args) else "")
        if m and _person(m.group(1), m.group(2), True):
            return True
    return False


_ENV_FILE_OPTION = re.compile(r"--env-file(?:=.*)?\Z|--dotenv(?:=.*)?\Z")
_DOTENV_RUNNERS = frozenset({"dotenv", "dotenvx", "env-cmd", "envdir"})


def _env_file_option(vals: list[str], at) -> bool:
    """`uv` with `--env-file x.env` and then the CLI, `dotenv -f x.env emporia ...`: a settings file handed to a command that runs the
    CLI (the file is read by the launcher, so its lines are never in the text)."""
    if at is None or not _runs_cli(vals[at:]):
        return False
    if os.path.basename(vals[at]).lower() in _DOTENV_RUNNERS:
        return True
    return any(_ENV_FILE_OPTION.match(a) for a in vals[at + 1:])


def _piped_assignment(vals: list[str], at, nxt: list[str]) -> bool:
    """`echo NAME=x | xargs env emporia ...`: a person's setting echoed into a pipe that ends in `xargs` running the CLI."""
    if at is None or os.path.basename(vals[at]).lower() not in ("echo", "printf") or not nxt:
        return False
    if os.path.basename(nxt[0]).lower() != "xargs" or not _runs_cli(nxt):
        return False
    return any((m := _ASSIGN.match(a)) and _person(m.group(1), m.group(2), True) for a in vals[at + 1:])


def _stmt_vals(stmt, keeps) -> list[str]:
    vals = [w.value for w in stmt.words]
    k = 0
    while k < len(vals) and vals[k] in keeps:
        k += 1
    return vals[k:]


def _data_spans(script, keeps) -> list[tuple[int, int]]:
    """The text spans of here-document bodies that are data: fed to anything but a shell (`cat <<EOF > file`, `python -`),
    a document, not statements. A body fed to `sh`/`bash`/`source`/`eval`, or by `cat` piped to one, is code."""
    text, spans, stmts = script.text, [], script.statements
    for i, stmt in enumerate(stmts):
        for red in stmt.redirects:
            if red.op not in ("<<", "<<-") or red.target is None:
                continue
            vals = _stmt_vals(stmt, keeps)
            _, at, _, _ = _lead(vals)
            cmd = os.path.basename(vals[at]).lower() if at is not None else ""
            if cmd in _SHELLS or cmd in _SOURCE or cmd == "eval":
                continue
            if stmt.end in ("|", "|&") and i + 1 < len(stmts):
                nxt = _stmt_vals(stmts[i + 1], keeps)
                _, nat, _, _ = _lead(nxt)
                if nat is not None and os.path.basename(nxt[nat]).lower() in _SHELLS:
                    continue
            nl = text.find("\n", red.target.end)
            if nl >= 0:
                end = text.find("\n", nl + 1 + len(red.body or "") + (1 if red.body else 0))
                spans.append((nl + 1, len(text) if end < 0 else end))
    return spans


def _in(spans, pos: int) -> bool:
    """Whether `pos` is in one of the spans (in text order, apart): a bisection, not a walk of them all."""
    i = bisect.bisect_right(spans, (pos, float("inf"))) - 1
    return i >= 0 and spans[i][0] <= pos < spans[i][1]


def _scan(script, depth: int, spans_out: list | None = None) -> bool:
    keeps = _sr.KEEPS_START | {"{"}
    assigned: set[str] = set()
    allexport = pending = pending_cli = False
    spans = _data_spans(script, keeps)
    if spans_out is not None:
        spans_out.extend(spans)
    stmts = [st for st in script.statements if not (spans and st.words and _in(spans, st.words[0].start))]
    later = [False] * (len(stmts) + 1)           # later[i]: a statement from i on runs the CLI
    for i in range(len(stmts) - 1, -1, -1):
        later[i] = later[i + 1] or _runs_cli(_stmt_vals(stmts[i], keeps))
    for idx, stmt in enumerate(stmts):
        vals = _stmt_vals(stmt, keeps)
        if not vals:
            continue
        if pending:                                   # a name exported before, and now a statement that gets it
            return True
        hits, at, bare, payloads = _lead(vals)
        if pending_cli and _is_cli(vals, at):         # (a generic name: only the CLI gets it)
            return True
        cli = _is_cli(vals, at)
        if any(_person(name, value, cli) for name, value in hits):
            return True
        if _env_file_option(vals, at) or _container_env(vals, at) or (stmt.end in ("|", "|&") and idx + 1 < len(stmts)
                                        and _piped_assignment(vals, at, _stmt_vals(stmts[idx + 1], keeps))):
            return True
        for payload in payloads:
            if _shell(payload, depth + 1):
                return True
        for name, value in bare:
            assigned.add(name)
            if allexport and _person(name, value):    # `set -a; NAME=x; cmd`
                pending = True
            elif allexport and _person(name, value, True):
                pending_cli = True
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
                elif m and _person(m.group(1), m.group(2), True):
                    pending_cli = True
                elif not m and a in assigned and _person(a, ""):
                    pending = True                    # `NAME=x; export NAME`
                elif not m and a in assigned and _person(a, "", True):
                    pending_cli = True
        elif cmd == "set":
            for k, a in enumerate(args):
                if _ALLEXPORT_ON.match(a) or (a == "-o" and args[k + 1:k + 2] == ["allexport"]) or a == "-oallexport":
                    allexport = True
                elif _ALLEXPORT_OFF.match(a) or (a == "+o" and args[k + 1:k + 2] == ["allexport"]) or a == "+oallexport":
                    allexport = False
        elif cmd in _SOURCE:
            # a settings file read into the shell: the person's when it is a profile's, or when the same text then runs the CLI
            if args and (allexport or _DOTENV_FILE.fullmatch(os.path.basename(args[0]))) and (
                    _profile_file(args[0]) or later[idx + 1]):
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
    opaque, spans, scripts, runs_cli = False, [], _sr.scripts(text), False
    for script in scripts:
        opaque = opaque or script.opaque
        if _scan(script, depth, spans):
            return True
        runs_cli = runs_cli or any(_runs_cli([w.value for w in st.words]) for st in script.statements)
    m = _ENV_FILE_LOADED.search(text)
    if m and (runs_cli or any(_profile_file(t) for t in _ENV_TOKEN.findall(m.group()))):
        return True
    if opaque:
        for a, b in sorted(set(spans), reverse=True):    # a document's body is data: not read for the plain shape
            text = text[:a] + text[b:]
        return bool(_DUMB.search(text))
    return False


# -- code: `os.environ[...] =`, `putenv`, `env={...}` handed to a process call ------------------------------------------------
_KEYQ = rf"""['"](?P<q>{_ALT})['"]"""
_KEYP = _KEYQ.replace("?P<q>", "?P<p>")
_ASSIGN_KEY = re.compile(rf"{_KEYQ}\s*\]\s*[-+|]?=(?!=)|(?:putenv|setdefault)\s*\(\s*{_KEYP}", re.I)
_LISTED_KEY = re.compile(rf"{_KEYQ}\s*:|(?<![\w.])(?P<u>{_ALT})\s*=(?!=)", re.I)
#: What hands a mapping to a process, or changes this one's environment for the next.
_HANDS_ON = re.compile(r"\b(?:Popen|run|call|check_output|check_call|system|popen|getoutput|getstatusoutput|exec\w*|spawn\w*"
                       r"|create_subprocess_\w+|startfile)\s*\(|\benviron\s*\.\s*update\b|\benviron\s*(?:\|=|=)")
_VALUE_AFTER = re.compile(r"""\s*(?:\]\s*[-+|]?=|[:=,])?\s*(?:['"](?P<q>[^'"\n]{0,400})['"]|(?P<u>[^\s'";)\]]{0,400}))""")


def _code_hit(m: re.Match, text: str, launches: bool = False) -> bool:
    d = m.groupdict()
    name = d.get("q") or d.get("p") or d.get("u") or ""
    if not _NAMED.fullmatch(name):
        return launches and bool(_GENERIC.fullmatch(name))     # a generic name: only when the same code launches the CLI
    if name not in PLACES:
        return True
    v = _VALUE_AFTER.match(text, m.end())
    value = (v.group("q") if v and v.group("q") is not None else (v.group("u") if v else "")) or ""
    return not _same(name, value)


_LOADS_DOTENV = re.compile(r"\bload_dotenv\s*\(")
_LITERAL = re.compile(r"""['"]([^'"\n]{1,300})['"]""")
_LAUNCHES = re.compile(r"\b(?:emporia|hermes)\b")
_PROCESS = re.compile(r"\b(?:Popen|run|call|check_output|check_call|system|popen|getoutput|getstatusoutput|exec\w*|spawn\w*"
                      r"|create_subprocess_\w+|startfile)\s*\(")
#: An environment change whose name the text does not spell: `os.environ[k] = v`, `os.environ.update(d)`, `putenv(k, v)`, or
#: `env=d` handed to a process with a mapping built by key.
_COMPUTED = re.compile(r"\benviron\s*\[\s*(?!['\"])[^\]\n]+\]\s*[-+|]?=(?!=)|\benviron\s*\.\s*(?:update|setdefault)\s*\(\s*(?!['\"{]|\w+\s*=)"
                       r"|\bputenv\s*\(\s*(?!['\"])")
_BUILT_ENV = re.compile(r"\benv\s*=\s*[A-Za-z_]\w*\s*[,)]")
_BUILT_BY_KEY = re.compile(r"\b[A-Za-z_]\w*\s*\[\s*[A-Za-z_][^\]\n]*\]\s*[-+|]?=(?!=)|\.update\s*\(")


def _code(text: str) -> bool:
    if not _QUICK.search(text):
        return False
    launches = bool(_LAUNCHES.search(text) and _PROCESS.search(text))
    for m in _LOADS_DOTENV.finditer(text):       # a settings file read into this process's environment, as `source` does:
        if launches or any(_profile_file(t) for t in _LITERAL.findall(text[m.end():m.end() + 300])):
            return True                          # a profile's own, or then the CLI runs with it
    if launches and (_COMPUTED.search(text) or (_BUILT_ENV.search(text) and _BUILT_BY_KEY.search(text))):
        return True                              # a name the text does not spell, and the CLI runs after it
    if any(_code_hit(m, text, launches) for m in _ASSIGN_KEY.finditer(text)):
        return True
    if _HANDS_ON.search(text):
        return any(_code_hit(m, text, launches) for m in _LISTED_KEY.finditer(text))
    return False


def sets_setting(args: dict) -> bool:
    """Whether a call's command or code sets a person's setting for what it runs (see the module text)."""
    _HOME_MEMO.clear()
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
