"""The whole pipeline of the key guard: one tool call in, one answer out (design sections 1.1 and 2.2).

judge(tool, args) turns a call into texts by the shape of the tool (this is the only place that knows tool shapes), reads each text
with the one parser (guard_calls), lets every rule module look at what was read, and hands every finding to verdict.combine, the only
place an answer is made. No rule here returns an answer and none sees another rule's findings.

    terminal command/cmd/argv       a shell text (run; live on a terminal)
    execute_code code/script        Python
    process data/input              typed into a running process: a shell text (live) and Python when it parses
    file tools, skill_manage        the target path (path rules), then the written body by the file's kind (guard_files)
    any other value                 a path word (read for a reader tool, written for any other), a command line under an odd name is read
    manage_connections, setup_mcp   structured (guard_connections)
    the job tool                    structured (guard_settings.jobs_tool_rule)

Self-contained (the sibling modules only).
"""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
from urllib.parse import unquote
import shlex
import platform
import stat
import struct
import sys
import warnings

try:
    from . import _common as common
    from . import guard_calls as gc
    from . import guard_connections as gcn
    from . import guard_facts as facts
    from . import guard_files as gf
    from . import guard_paths as gp
    from . import guard_programs as progs
    from . import guard_reach as reach
    from . import guard_rules as gr
    from . import guard_settings as gs
    from . import key_guard_config as config
    from . import shell_ast as sa
    from . import shell_words as sw
    from . import verdict as v
except ImportError:                                           # loaded as bare files (the key guard's own loader)
    import importlib.util
    import pathlib
    import sys

    def _sibling(name: str):
        if name in sys.modules:
            return sys.modules[name]
        path = pathlib.Path(__file__).with_name(name + ".py")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    common, gc, gcn, facts, gf, gp = (_sibling(n) for n in ("_common", "guard_calls", "guard_connections", "guard_facts", "guard_files", "guard_paths"))
    progs, gr, gs, config, sa, sw, v = (_sibling(n) for n in ("guard_programs", "guard_rules", "guard_settings", "key_guard_config",
                                                              "shell_ast", "shell_words", "verdict"))
    reach = _sibling("guard_reach")

BLOCK, ASK = v.BLOCK, v.ASK
config.folder_link = lambda path: (gp.process_folder(path) or (None,))[0]      # the config reader reads a process's folder link as the path rule does
config.link_target = gp.folder_link_target                                     # and where another process's leads, as the path rule does
FILE_WRITE_TOOLS, PROCESS_TOOLS = common.FILE_WRITE_TOOLS, common.PROCESS_TOOLS
SHELL_KEYS = frozenset({"command", "cmd", "argv"})
CODE_KEYS = frozenset({"code", "script"})
CWD_KEYS = frozenset({"workdir", "cwd"})
PROCESS_KEYS = ("data", "input")
CONTENT_KEYS = frozenset({"content", "text", "new_string", "new_str", "old_string", "old_str", "file_text", "patch", "data",
                          "input", "body", "message", "description", "title", "prompt", "query", "pattern", "regex"})
WRITE_ARGS = ("content", "text", "new_string", "new_str", "file_text", "file_content", "patch")
READ_ARGS = frozenset(("command", "cmd", "path", "file_path", "paths", "code", "script", "pattern", "glob", "directory", "dir", "target", "query"))
MAX_VALUES = 2048              # argument values of one tool call read one by one
MAX_ARG_DEPTH = 8              # maps and lists of a tool call read one by one; what lies deeper is unread
MAX_PATH = 4096                # characters of a value read as one path
MAX_LINKS = 128                # paths followed through links for one call
MAX_PATHS = 8                  # file paths of one write whose body is judged
FILE_PATH_STEPS = 32           # what judging one path of a file tool costs, in steps (sw.spend)
DEEP = "\x00deep"

#: Hermes's own file-reading tools and the reading tools of the reference filesystem MCP server under the name Hermes gives them. A tool
#: is a reader only by its exact name: a name pattern let a "reader" with an output argument through (review S-4).
READ_TOOLS = frozenset({"read_file", "search_files"} | {"mcp__filesystem__" + name for name in (
    "read_file", "read_text_file", "read_media_file", "read_multiple_files", "list_directory",
    "list_directory_with_sizes", "directory_tree", "search_files", "get_file_info", "list_allowed_directories")})
#: Tools of READ_TOOLS that list names and never contents: they may be aimed at a folder holding the keys.
NAMES_ONLY_TOOLS = frozenset("mcp__filesystem__" + name for name in (
    "list_directory", "list_directory_with_sizes", "directory_tree", "get_file_info", "list_allowed_directories"))
#: Hermes's own tools whose arguments are text for a person or a model, not paths: a value of theirs with a blank in it is prose. A
#: single word is still read as a path, and a MEDIA: path in it as a file sent.
TEXT_TOOLS = frozenset(("memory", "send_message", "clarify", "delegate_task", "todo"))
_MEDIA = re.compile(r"MEDIA:\s*(`[^`\n]+`|\"[^\"\n]+\"|'[^'\n]+'|\S+)", re.I)
_MEDIA_QUOTES = "`\"'"
_PROSE_EDGE = "`\"'*_,;:()[]{}<>"
MAX_MEDIA_TAGS = 64

_INTERPRETERS = frozenset(("python ipython pypy node nodejs deno bun ruby irb perl php lua rscript julia osascript tclsh groovy jshell awk gawk "
                           "mawk nawk sh bash zsh dash ksh fish eval").split())
_COMMANDS = frozenset(("rm mv cp ln touch mkdir rmdir chmod chown chgrp dd tee truncate shred unlink install patch rsync scp curl wget git tar "
                       "zip unzip gzip gunzip bzip2 xz make su" "do doas env nohup xargs exec command builtin source eval cd pushd popd export "
                       "unset set rclone sqlite3 vi vim nano ed ex emacs pip pip3 npm npx yarn uv hermes").split()) | frozenset(progs.READERS) | _INTERPRETERS
_RESCAN = re.compile(r"[\s;|&()<>'\"" + sa.TICK + "]")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
_VERSIONED = re.compile(r"[\d.]+$")
_KEEPS_START = frozenset(("if", "then", "else", "elif", "do", "while", "until", "!", "{", "(", "time", "command", "builtin", "exec"))

_PATCH_PATHS = re.compile(r"\*\*\*\s*+(?:Update|Add|Delete|Move\s+to|Move\s+File)"
                          r"\s*+(?::?+\s*+(?:File:)?+\s*+(?=[^\n])|:?+\s*+(?=File:\n*\Z)|(?=:\n*\Z))([^\n]+)", re.I)
_PATCH_DELETE = re.compile(r"\*\*\*\s*+Delete\s*+:?+\s*+(?:File\s*+:)?+\s*+([^\n]+)", re.I)
_TEMPLATES_DIR = re.compile(r"\bplugin-data/emporia/templates\b")
_KEY_SPOTS = (".hermes/keys", ".emporia-signer", "/.metamask", ".env-backups", "plugin-data/emporia/console", "emporia-console")


# -- the one argument walker -------------------------------------------------------------------------------------------------
def _dump(args) -> str:
    try:
        return json.dumps(args, ensure_ascii=False, default=str)
    except (ValueError, RecursionError, TypeError):
        return ""


def _command_texts(value):
    """A command argument's texts: a string, or a list of words (`cmd: ["rm", "x"]`) as the one line it runs as."""
    if isinstance(value, (list, tuple)) and value and all(isinstance(x, str) for x in value):
        yield " ".join(shlex.quote(x) for x in value)
    else:
        for _, text in _values(value):
            yield text


def _values(args, depth: int = 0, key: str = ""):
    """(argument name, value) of every string a tool call carries, at any depth (the name is the nearest map key)."""
    if isinstance(args, str):
        sw.spend(1 + len(args) // 16)
        yield key, args
    elif depth > MAX_ARG_DEPTH:
        yield DEEP, _dump(args)
    elif isinstance(args, dict):
        for k, x in args.items():
            yield from _values(x, depth + 1, str(k))
    elif isinstance(args, (list, tuple)):
        for x in args:
            yield from _values(x, depth + 1, key)


def _walk(args, depth: int = 0, key: str = ""):
    """("shell" | "code" | "value" | "deep", argument name, text) of everything a tool call carries: a command and code are found under
    their names wherever they sit; the folder a call runs in is not a value."""
    if isinstance(args, str):
        sw.spend(1 + len(args) // 16)
        yield "value", key, args
    elif depth > MAX_ARG_DEPTH:
        yield "deep", DEEP, _dump(args)
    elif isinstance(args, dict):
        for k, x in args.items():
            k = str(k)
            if k in SHELL_KEYS or k in CODE_KEYS:
                for text in _command_texts(x):
                    yield ("shell" if k in SHELL_KEYS else "code"), k, text
            elif k not in CWD_KEYS:
                yield from _walk(x, depth + 1, k)
    elif isinstance(args, (list, tuple)):
        for x in args:
            yield from _walk(x, depth + 1, key)


def strings(value, depth: int = 0):
    """Every string of a value, at any depth to the cap."""
    if isinstance(value, str):
        yield value
    elif depth > MAX_ARG_DEPTH:
        return
    elif isinstance(value, dict):
        for x in value.values():
            yield from strings(x, depth + 1)
    elif isinstance(value, (list, tuple)):
        for x in value:
            yield from strings(x, depth + 1)


def patch_paths(args: dict) -> list[str]:
    """The paths a V4A patch's headers name (`*** Update File: a`, `*** Move File: a -> b`)."""
    out: list[str] = []
    for patch in strings(args.get("patch")):
        for m in _PATCH_PATHS.finditer(patch):
            out += [p.strip() for p in re.split(r"->|=>", m.group(1)) if p.strip()]
    return out


def deleted_paths(args: dict) -> list[str]:
    """The paths a V4A patch deletes (`*** Delete File: a`): a delete has no body to read, so a config.yaml among them is judged by its place."""
    return [m.group(1).strip() for patch in strings(args.get("patch")) for m in _PATCH_DELETE.finditer(patch)]


def paths_of(args: dict) -> list[str]:
    """The path arguments of a file tool: every short one-line value that is neither a command, code, a working folder nor a content, then
    the paths of a patch's headers."""
    out = []
    for key, value in _values(args):
        if key in SHELL_KEYS or key in CODE_KEYS or key in CWD_KEYS or key in CONTENT_KEYS:
            continue
        value = value.strip()
        if value and len(value) <= MAX_PATH and "\n" not in value:
            out.append(value)
        if len(out) >= MAX_VALUES:
            break
    return [*out, *patch_paths(args)]


def own_tool(name) -> bool:
    """Emporia's own tools are the runtime: no path rule judges them (the profile's one server named exactly `emporia`)."""
    return isinstance(name, str) and name.startswith(common.TOOL_PREFIX) and bool(common.is_own_tool(name))


def looks_shell(value: str) -> bool:
    """A tool argument that reads as a shell command line: it holds a blank or a shell separator, and its first word (past assignments and
    control words) is a known command or a path."""
    text = value.strip()
    if not text or len(text) > sa.MAX_TEXT or not _RESCAN.search(text):
        return False
    starts = True                                         # the next word starts a command: the first, and each one after a separator
    for tok in text[:4096].split():
        if tok in ("|", ";", "&&", "||", "&", "|&"):
            starts = True
            continue
        if not starts or _ASSIGNMENT.match(tok) or tok in _KEEPS_START:
            continue
        starts = False
        base = _VERSIONED.sub("", tok.rsplit("/", 1)[-1].lower())
        if base in _COMMANDS or tok[:1] in "/.~" or "/" in tok:
            return True
    return False


# -- the homes and the call's folder ---------------------------------------------------------------------------------------
def homes_of(rows=None) -> dict:
    """The known homes: the process's HOME, the profile's Hermes home, and the folders that hold keys (EMPORIA_KEYS_DIR, a host's rows)."""
    try:
        hermes = str(common.home())
    except Exception:  # noqa: BLE001 - no profile to name
        hermes = os.environ.get("HERMES_HOME", "")
    keys = [d for d in (common.setting("EMPORIA_KEYS_DIR"),) if d]
    fallback = (hermes.rstrip("/") + "/home/.hermes/keys") if hermes else ""
    return {"HOME": os.path.expanduser("~"), "HERMES_HOME": hermes, "KEYS_DIRS": tuple(keys),
            "EMPORIA_KEYS_DIR": keys[0] if keys else fallback}          # the variable names the keys folder, set or not


def _own_folder() -> str:
    """The guard process's own folder, which is where Hermes runs a call when nothing else names one."""
    try:
        return os.getcwd()
    except OSError:
        return ""


def _workdir_of(args: dict) -> str:
    return next((w for k in ("workdir", "cwd") for w in strings(args.get(k))), "")


#: How many folders named by one call are looked at. Hermes's own tools take one.
MAX_NAMED_FOLDERS = 16


def _folders(args: dict, task_id: str, tool_name: str) -> list[str]:
    """Every folder the call may run in. Only the terminal's `workdir` is known to be used. A folder named any other way (`cwd`, or
    either name on a tool that has no such argument) may be passed over without a word, so the session's own folder counts as well."""
    tool = (tool_name or "").lower()
    if tool in PROCESS_TOOLS and isinstance(process := args.get("session_id"), str) and process:
        return common.process_folders(process) or list(dict.fromkeys(      # one not seen to start may be in the home
            _named_folders("", task_id, tool_name) + [str(common.home())]))
    named = [(k, w) for k in ("workdir", "cwd") for w in strings(args.get(k)) if w]
    if len(named) > MAX_NAMED_FOLDERS:                   # not all are looked at: one of the rest may be the home
        named = named[:MAX_NAMED_FOLDERS] + [("cwd", str(common.home()))]
    certain = tool == "terminal" and [k for k, _ in named][:1] == ["workdir"]
    out = [f for _, w in (named[:1] if certain else named) for f in _named_folders(w, task_id, tool_name)]
    return list(dict.fromkeys(out if certain else out + _named_folders("", task_id, tool_name)))


def _named_folders(workdir: str, task_id: str, tool_name: str) -> list[str]:
    """The folders one `workdir` can be (common.call_folders: one, or more when it goes through a link and then `..`, or starts
    with `~`). One through a process's folder link is the rest of it from the folder the call would have."""
    full = os.path.expanduser(workdir) if workdir else ""
    link = gp.process_folder(full) if workdir else None
    if link is not None:
        workdir = link[0]
    target = gp.folder_link_target(full) if link is not None else ""      # another process's folder: where its link leads, first
    return list(dict.fromkeys(([target] if target else []) + [f or _own_folder() for f in common.call_folders(workdir, task_id, tool_name)]))


# -- links ------------------------------------------------------------------------------------------------------------------
def _real(text: str, workdir: str) -> str:
    """The path a word leads to when a link is on the way, else ''. One lookup (bounded by the caller). The word is looked up as
    it is written (`link/../name` is beside the link's target); a process's folder link is the call's folder, not this process's."""
    try:
        full = os.path.expanduser(text)
        link = gp.process_folder(full)
        if link is not None:
            target = gp.folder_link_target(full)
            if target:
                return target                                # another process's folder link: where it leads now
            full = link[0]
        if not os.path.isabs(full):
            full = os.path.join(os.path.expanduser(workdir) if workdir else os.getcwd(), full)
        norm = os.path.normpath(full)
        real = os.path.realpath(full)
    except (OSError, ValueError):
        return ""
    return real if real != norm else ""


# -- findings ------------------------------------------------------------------------------------------------------------------
class Context:
    """What the rules share while one call is judged."""

    def __init__(self, tool_name: str, args: dict, task_id: str, rows, folder: str | None = None) -> None:
        self.tool, self.args, self.task_id = tool_name, args, task_id
        self.homes = homes_of(rows)
        self.workdir = _folders(args, task_id, tool_name)[0] if folder is None else folder
        self.budget = sa.Budget()
        self.links = 0
        self.glob_left = [MAX_GLOB_ENTRIES]
        self.out: list = []
        pty = args.get("pty")
        self.live = tool_name.lower() in PROCESS_TOOLS or pty not in (None, False, 0, "", "0", "false", "False", "no", "none", "null") \
            or bool(args.get("background"))

    @property
    def context(self) -> str:
        return gc.LIVE if self.live else gc.RUN


def _rekeyed(findings: list, args: dict, text: str) -> list:
    """The keys of the asks by the recipes of 2.1.2 (a person's stored "always" answer must still hold): a setting by the call's
    arguments, the runtime by the command and code texts, the startup file by the whole text, a tool-level unread by the arguments."""
    out = []
    for f in findings:
        key = f.key
        if key.startswith("emporia-setting-"):
            key = f"emporia-setting-{v.digest_args(args)}"
        elif key.startswith("emporia-runtime-"):
            key = f"emporia-runtime-{v.digest_text(_runtime_text(args))}"
        elif key.startswith("emporia-startup-") and text:
            key = f"emporia-startup-{v.digest_text(text)}"
        if key != f.key:
            f = f._replace(key=key)
        out.append(f)
    return out


def _runtime_text(args: dict) -> str:
    return " ".join(t for k in ("command", "cmd", "code", "script") for t in strings(args.get(k)))


#: A literal path in a text: absolute or under ~, up to a character that ends a shell or Python word.
_LITERAL_PATH = re.compile(r"(?<![\w.~-])~?/[^\s'\"" + sa.TICK + r";|&<>()\[\]{},=$\\]+")
MAX_LITERALS = 400


def _consumed_texts(reading) -> str:
    """Every spelled text the calls and Python facts of a reading carry (words, redirect targets, here-text, fact values), joined."""
    parts: list[str] = []
    for call in reading.calls:
        for val in (*call.argv, *call.pargv):
            parts += [*val.texts, *val.patterns]
        for red in call.redirs:
            for val in (red.target, red.ptarget):
                if val is not None:
                    parts += [*val.texts, *val.patterns]
    for r in reading.python:
        parts += [f.value for f in r.facts if f.value]
    return "\x01".join(parts)


def _literal_reach(reading, text: str, ctx: Context) -> list:
    """The backstop under the parser (red-team 12-16): a literal path in the text that names an agent's keys or a Hermes secrets file,
    and that no call or Python fact the parser read carries, is refused. It stands where a value went somewhere the reading does not
    follow (an array, ${k%z}, a nameref, an assignment inside if or a function, a list in Python, a chdir then a relative open); the
    text spells the place, so the call is judged as reaching it, as the old text guard did."""
    found = _LITERAL_PATH.findall(text[:sa.MAX_TEXT])[:MAX_LITERALS]
    if not found:
        return []
    consumed = None
    out: list = []
    for tok in dict.fromkeys(found):
        hits = [h.place for h in gp.names(sw.Value("spelled", (tok,), ()), ctx.homes, (), ctx.workdir)
                if h.place in ("keys", "secrets") and h.how != "above"]          # (a folder above the keys, a profile home, is no reach)
        if not hits:
            continue
        if consumed is None:
            consumed = _consumed_texts(reading)
        if tok in consumed:
            continue                                   # the parser read the call that carries it: its own verdict stands
        out.append(v.found(BLOCK, "keys.read" if "keys" in hits else "secrets.read", shown=tok))
    return out


def _over_keys(text: str) -> bool:
    """Whether a text too long to read spells the keys folder (a plain substring look, once)."""
    plain = re.sub(r"[\\'\"]", "", text)
    return any(spot in plain for spot in _KEY_SPOTS)


def _shell_text(ctx: Context, text: str, live: bool | None = None, data_scan: bool = True, run_depth: int = 0) -> list:
    """The findings for one shell text: every rule over what the parser read, the spelled lines in data programs' words, the files its
    here-documents and redirects write, and the shell and Python files it runs, read from disk (`_files_run`)."""
    context = gc.LIVE if (ctx.live if live is None else live) else gc.RUN
    if len(text) > sa.MAX_TEXT:
        return [v.found(BLOCK, "keys.read", shown="a text too long to read") if _over_keys(text)
                else v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "a text the guard could not read to its end")]
    reading = gc.read(text, context=context, homes=ctx.homes, budget=ctx.budget)
    out = gf._run_findings(reading, text, ctx.homes, ctx.workdir)
    if reading.flags & {"value", "py-value"} and _over_keys(text):          # a value too long to keep, in a text that spells the keys
        out.append(v.found(BLOCK, "keys.read", shown="a value too long to read"))
    out += _data_words(reading, text, ctx)
    out += _written_bodies(reading, ctx)
    out += _link_rule(reading.calls, ctx)
    for r in reading.python:
        out += _link_python(r, ctx)
    out += _home_walk(reading, text)
    out += _literal_reach(reading, text, ctx)
    if text.count("(") and not reading.python and len(text) < 100_000 and _is_python(text):      # a command that is Python code (import os; ...): read as code too
        out += _python_text(ctx, text)
    return _rekeyed(out, ctx.args, text) + _files_run(reading, ctx, run_depth)


#: How deep a file run by a file run by the call is followed, how many files one call reads, and how much of each and of all is
#: parsed (the parser costs about 0.6 ms a line: a file past these is asked, or blocked when it spells a protected place).
MAX_RUN_DEPTH = 3
MAX_RUN_FILES = 8
MAX_RUN_LINES = 1000
MAX_RUN_FILE_BYTES = 65_536
MAX_RUN_TOTAL_LINES = 3000
#: Interpreters whose language the guard does not parse: a file they run is scanned for the paths it spells.
OTHER_LANGUAGES = frozenset("perl ruby node nodejs deno bun php lua luajit tclsh wish rscript osascript awk gawk mawk nawk".split())
#: The ELF machine number of this host's CPU (`e_machine`): a program built for another CPU does not load here. None: a CPU
#: this table does not name: no file there is taken to be a program, so each is read as text.
_ELF_MACHINE = {"x86_64": 62, "amd64": 62, "aarch64": 183, "arm64": 183, "i386": 3, "i686": 3, "armv7l": 40, "armv6l": 40,
                "riscv64": 243, "ppc64le": 21, "ppc64": 21, "s390x": 22}.get(platform.machine().lower())
#: The ELF class of this machine's programs: 2 for 64-bit, 1 for 32-bit.
_ELF_CLASS = 2 if struct.calcsize("P") == 8 else 1
#: How much of a file's start the program check reads (an ELF header is 64 bytes, a Mach-O one 28).
PROGRAM_HEAD = 64


def _loads_as_program(head: bytes, size: int) -> bool:
    """Whether this machine's kernel runs the file as a compiled program: on Linux an ELF header for this CPU, an executable
    or a shared object, whose program headers fit in the file; on macOS a Mach-O executable (or a universal one). A file
    that only starts like one (`MZ=1`, `\\x7fELF` and then shell lines) fails to load, and the shell (or glibc's execvp, for
    `env ./f`, `timeout 5 ./f`) then runs it as a script: that file is read as text (review 12-19). A real program that
    passes is not judged by its bytes; the signer and a separate OS user keep keys from what a program does."""
    if sys.platform.startswith("linux"):
        # this machine's word size and a CPU the table names: an ELF of another class or CPU does not load (review 12-19)
        if _ELF_MACHINE is None or len(head) < 64 or head[:4] != b"\x7fELF" or head[4] != _ELF_CLASS or head[5] not in (1, 2) \
                or head[6] != 1:
            return False
        end = "<" if head[5] == 1 else ">"
        e_type, e_machine, e_version = struct.unpack_from(end + "HHI", head, 16)
        if e_type not in (2, 3) or e_version != 1 or (_ELF_MACHINE is not None and e_machine != _ELF_MACHINE):
            return False
        if head[4] == 2:
            (phoff,) = struct.unpack_from(end + "Q", head, 32)
            phentsize, phnum = struct.unpack_from(end + "HH", head, 54)
            want = 56
        else:
            (phoff,) = struct.unpack_from(end + "I", head, 28)
            phentsize, phnum = struct.unpack_from(end + "HH", head, 42)
            want = 32
        return phentsize == want and phnum >= 1 and phoff + phnum * phentsize <= size
    if sys.platform == "darwin":
        if len(head) >= 16 and struct.unpack_from("<I", head)[0] in (0xFEEDFACF, 0xFEEDFACE):         # a Mach-O, little-endian
            return struct.unpack_from("<I", head, 12)[0] == 2                        # MH_EXECUTE
        if len(head) >= 8 and struct.unpack_from(">I", head)[0] in (0xCAFEBABE, 0xCAFEBABF):
            return 1 <= struct.unpack_from(">I", head, 4)[0] <= 30                   # a universal binary (a Java class is not)
    return False


def _files_run(reading, ctx: Context, depth: int) -> list:
    """The files the text's calls run, read from disk and held to what the same text is as a command or as code (red-team 12-17: a
    file that came another way, a download saved with -o or an archive, ran unread). A call runs a file as a shell's or Python's
    script (`sh FILE`, `python3 FILE`, `sh < FILE`, `cat FILE | sh`), a sourced file (`. FILE`), a start-up file (`BASH_ENV=FILE`,
    `--rcfile FILE`, `PYTHONSTARTUP=FILE`), another language's script (`perl FILE`: its paths are scanned) or the command word
    itself (`./FILE`: its first line says how). A glob is expanded where the call runs (at most MAX_RUN_FILES matches). Only a
    path in a folder the call can name is opened, never one in a protected place or a link to one (the path rules judge that
    call). A file past the limits, or one that cannot be read, is asked (blocked where it spells a protected place); each ask is
    keyed on the file's path and exact bytes, so "always" covers the file as it is now, never a later edit of it."""
    seen = getattr(ctx, "run_files", None)
    if seen is None:
        seen = ctx.run_files = {"files": set(), "lines": 0}
    out: list = []
    # Another call of this text, before or after this one (a loop, a trap, a background job), fetches or unpacks files whose names
    # the guard cannot see: a file this text runs that is not there yet comes from it, after the guard reads (Duet audit 12-19).
    makers = [c for c in reading.calls if _makes_files(c)]
    made: set = set()               # the paths an earlier call of this text wrote or replaced (`_made_paths`)
    unpacked = False                # an earlier call unpacked an archive or copied a remote folder: names nobody can list
    for call in reading.calls:
        targets, held = _run_targets(call, ctx)
        out += held
        # ctx.fetched: a file an earlier call ran fetches (`sh f.sh; sh r.sh`, f.sh holding `curl -O .../r.sh`: review 12-19)
        maker = any(m is not call for m in makers) or getattr(ctx, "fetched", False)
        for full, how, folder in targets:
            if full in made or (unpacked and os.path.lexists(full)):
                # written by an earlier call whose bytes the guard does not have, then run (`curl -s u > x.sh; ./x.sh`, `source x.sh`),
                # or after an unpack that may replace it (`tar xf a.tgz && sh install.sh`, install.sh on disk): what is on disk now is
                # not what runs (guard audit 12-19)
                out.append(_made_ask(ctx, full))
                continue
            if not os.path.lexists(full):
                # `curl -O URL && sh r.sh`, `tar xf a.tgz && ./setup.sh`, `sh inst*.sh` after an unpack (never recorded as read,
                # so a run of it before the maker is not taken for this one: review 12-19)
                if maker:
                    out.append(_made_ask(ctx, full))
                continue
            # a file run as a program and the same file handed to an interpreter are two reads (`./f; sh ./f`: review 12-19)
            if (full, how) in seen["files"]:
                continue
            seen["files"].add((full, how))
            body = _read_run_file(full, run_as_program=how == "head")
            if body is None:
                continue                                        # a compiled program run as one, or no regular file: not a text the guard reads
            tag = v.digest_text(full + chr(0) + (body or ""))
            if depth >= MAX_RUN_DEPTH or len(seen["files"]) > MAX_RUN_FILES:
                if body and _over_keys(body):                   # a chain padded past the guard's depth still never reaches the keys
                    out.append(v.found(BLOCK, "keys.read", shown=f"{full}, a file it runs"))
                else:
                    out.append(_file_ask(full, tag, "is one file more, or one level deeper, than the guard follows for one call"))
                continue
            lines = body.count("\n") + (not body.endswith("\n")) if body else 0
            if body is False:
                out.append(_file_ask(full, tag, "cannot be read by the guard (no permission, too large, or it changed while read)"))
                continue
            if len(body) > MAX_RUN_FILE_BYTES or lines > MAX_RUN_LINES or seen["lines"] + lines > MAX_RUN_TOTAL_LINES:
                if _over_keys(body):
                    out.append(v.found(BLOCK, "keys.read", shown=f"{full}, a file it runs"))
                else:
                    out.append(_file_ask(full, tag, f"is {lines:,} lines ({len(body.encode('utf-8', 'surrogatepass')):,} bytes), longer than "
                                         f"the guard reads before a file runs ({MAX_RUN_LINES:,} lines, {MAX_RUN_FILE_BYTES // 1024} KiB)"))
                continue
            seen["lines"] += lines
            if how == "head":
                how = _shebang(body)
            outer, ctx.workdir = ctx.workdir, folder            # the file runs where its call runs: sh inner.sh inside it is there
            try:
                if how == "other":
                    found = gf._run_findings(gc.read_scan(body, homes=ctx.homes, paths=True), body, ctx.homes, ctx.workdir)
                elif how == "python":
                    found = _python_text(ctx, body)
                else:
                    found = _shell_text(ctx, body, run_depth=depth + 1)
            finally:
                ctx.workdir = outer
            out += [f._replace(key=f"{f.key}-run-{tag}") if f.key else f for f in found]
        made |= _made_paths(call, ctx)
        unpacked = unpacked or (call in makers and _unpacks(call))
    if makers:
        ctx.fetched = True          # read: what the text that ran this one runs next may come from its fetch

    return out


#: Programs that bring in files whose names their words need not spell: a download saved under the server's name, an archive's
#: members, a clone or a checkout. A build, an install or a generator makes files too, but from what is on this machine; asking at
#: each first run of its output (`python3 -m venv v && v/bin/pip ...`, `make && ./build/app`) would be noise (review 12-19).
_UNPACKERS = frozenset("bsdtar unzip 7z 7za 7zz unrar cpio unxz unzstd gunzip bunzip2 uncompress".split())
_DECOMPRESSORS = frozenset("gzip xz zstd bzip2 lzma lz4 brotli".split())        # with -d
_REMOTE_COPY = frozenset("scp sftp rsync rclone".split())                          # a download: a last word with no host
_VCS = frozenset("svn hg fossil".split())
_GIT_FETCHES = frozenset("clone pull checkout switch restore reset merge rebase cherry-pick am apply stash submodule worktree "
                         "sparse-checkout".split())
_GIT_VALUE_OPTIONS = frozenset(("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"))
_GH_FETCHES = frozenset((("repo", "clone"), ("release", "download"), ("run", "download"), ("pr", "checkout"), ("gist", "clone")))
_GH_VALUE_OPTIONS = frozenset(("-R", "--repo", "--hostname"))


def _words(call) -> list[str]:
    return [x.text for x in call.argv if x.spelled and x.text is not None]


def _subcommands(words: list[str], value_options: frozenset) -> list[str]:
    """The words after the global options (`git -C r -c k=v pull` -> pull ...): an option in `value_options` takes the next word."""
    out, skip = [], False
    for w in words:
        if skip:
            skip = False
        elif w in value_options:
            skip = True
        elif w.startswith("-") and not out:
            continue
        else:
            out.append(w)
    return out


def _fetches(program: str, words: list[str]) -> bool:
    """Whether `program` with these words brings in files it does not name (`_makes_files`)."""
    flags = [w for w in words if w.startswith("-") and not w.startswith("--")]
    if program == "busybox":
        return bool(words) and _fetches(words[0], words[1:])
    if program == "curl":                                   # stdout unless told to save (-O, -o, --output, --remote-name)
        return any(w.startswith(("--output", "--remote-name")) for w in words) or any(set(f[1:]) & {"o", "O"} for f in flags)
    if program == "wget":                                   # saves unless sent to stdout (-O -, -qO-)
        return not any(w in ("-", "-O-", "-qO-", "--output-document=-") or w.endswith("O-") for w in words)
    if program in ("tar", "ar"):                            # extracting only: tar xf, tar -xf, --extract, ar x
        first = next((w for w in words if not w.startswith("--")), "")
        return any(w in ("--extract", "--get") for w in words) or "x" in first.lstrip("-")
    if program in _DECOMPRESSORS:
        return any(w == "--decompress" for w in words) or any("d" in f[1:] for f in flags)
    if program in _REMOTE_COPY:
        rest = [w for w in words if not w.startswith("-")]
        return bool(rest) and ":" not in rest[-1]
    if program in ("pip", "pip3", "uv") and "download" in words:
        return True
    if program == "docker":
        return words[:1] == ["cp"] and bool(words[1:]) and ":" not in words[-1]
    if program == "git":
        sub = _subcommands(words, _GIT_VALUE_OPTIONS)
        return bool(sub) and sub[0] in _GIT_FETCHES
    if program == "gh":
        sub = _subcommands(words, _GH_VALUE_OPTIONS)
        return tuple(sub[:2]) in _GH_FETCHES
    if program in ("python", "python3") and len(words) >= 3 and words[0] == "-m" and words[1] in ("zipfile", "tarfile"):
        return "-e" in words or "--extract" in words
    return program in _UNPACKERS or program in _VCS


def _makes_files(call) -> bool:
    """Whether a call can bring in a file a call of the same text runs without naming it (`_fetches`). A file a call names (a
    redirect, `curl -o f`, `cp a f`) is `_made_paths`'s."""
    if call.kind in ("data", "wrapper") or not call.program:
        return False
    return _fetches(call.program, _words(call))


def _file_ask(full: str, tag: str, why: str):
    """The ask for a file the call runs that the guard does not read: what the file is and why, and what a yes covers."""
    return v.found(ASK, "guard.unread", f"emporia-unread-{tag}", full, (
        f"Emporia: this call runs {full}, which {why}, so the guard cannot tell what it does. Approve only if you trust that file "
        "as it is now: a yes covers these exact contents, and an edit of it is asked again. An agent with nobody to ask tells its "
        "operator, who can run it."))


def _made_ask(ctx: Context, name: str):
    """The ask for a file this call makes and then runs (nobody can have read it): keyed on the whole call, so a yes covers this
    call as written and nothing it might later fetch or unpack. The person sees the call itself beside the message."""
    return v.found(ASK, "guard.made", f"emporia-unread-{v.digest_args(ctx.args)}", f"{name}, made and run in one text")


def _shebang(body: str) -> str:
    """How a file run by its own path runs: "shell" (no first line naming a program: the shell runs it; or a shell), "python", or
    "other" (a language the guard does not parse). The program is the first word's last part (`/opt/conda/bin/python3`,
    `/nix/store/x-bash/bin/bash`), past `env` and its options and settings and past `busybox`; one the guard does not know is
    read as shell, the closest reading of an unknown program."""
    if not body.startswith("#!"):
        return "shell"
    words = body[2:].split("\n", 1)[0].split()
    names = [w.rsplit("/", 1)[-1] for w in words]
    i = 0
    while i < len(names):
        n = names[i]
        if n in ("env", "busybox") or (i and (n.startswith("-") or "=" in n)):
            i += 1
            if n == "-u" and i < len(names):
                i += 1
            continue
        break
    first = names[i].lower() if i < len(names) else ""
    if first.startswith("python"):
        return "python"
    if first.rstrip("0123456789.") in OTHER_LANGUAGES:
        return "other"
    return "shell"


def _run_targets(call, ctx: Context) -> tuple[list[tuple[str, str, str]], list]:
    """(real full path, how it runs: "shell", "python", "other" or "head", the command word, whose first line says; the folder it
    runs in) of each file a call runs, in a folder the call can name; and the findings for a glob's match that is a protected
    place or a link to one (a spelled word's are the path rules': `sh g*/a.sh` with g1/a.sh a link to a key)."""
    words: list[tuple[object, str]] = []
    mode, idx = call.attrs.get("mode"), call.attrs.get("idx") or 0
    lang = "python" if call.kind == "python" else "shell"
    stdin = lambda w: getattr(w, "spelled", False) and (w.text in ("-", "/dev/stdin") or w.text.endswith("/fd/0"))   # as the reader does
    if call.kind in ("shell", "python") and mode == "file" and idx < len(call.pargv):
        word = call.pargv[idx]
        fd = _fd_word(word)
        if stdin(word):
            mode = "stdin"                                  # sh /dev/stdin < F: the script is the redirect's file
        elif fd:
            # sh /dev/fd/3 3<F: the script is the file that descriptor reads (only fd 0 was followed: Duet audit 12-19)
            words += [(r.ptarget, lang) for r in call.redirs if r.op in ("<", "<>") and str(r.fd) == fd and r.ptarget is not None]
        else:
            words.append((word, lang))
    if call.kind in ("shell", "python") and mode == "stdin":
        words += [(r.ptarget, lang) for r in call.redirs if r.op == "<" and r.fd in (None, "", 0, "0") and r.ptarget is not None]
        words += [(w, lang) for w in call.attrs.get("fed_files", ())]
    if call.kind == "shell":
        for name in ("BASH_ENV", "ENV"):                    # a start-up file the shell sources first
            if name in (call.env or {}):
                words.append((call.env[name], "shell"))
        texts = gc.structure(call.pargv)
        for j, x in enumerate(texts[:-1]):
            if x in ("--rcfile", "--init-file"):
                words.append((call.pargv[j + 1], "shell"))
    if call.kind == "python" and "PYTHONSTARTUP" in (call.env or {}):
        words.append((call.env["PYTHONSTARTUP"], "python"))
    if call.attrs.get("source") and call.pargv:
        word = call.pargv[0]
        if stdin(word):     # . /dev/stdin < F
            words += [(r.ptarget, "shell") for r in call.redirs if r.op == "<" and r.fd in (None, "", 0, "0") and r.ptarget is not None]
        else:
            words.append((word, "shell"))
    if gc.fold(call.program).rstrip("0123456789.") in OTHER_LANGUAGES:
        texts = gc.structure(call.pargv)
        first = next((j for j, x in enumerate(texts) if x is not None and not x.startswith("-")), None)
        if first is not None and not any(x in ("-e", "-E", "--eval", "-c", "-r") for x in texts[:first]):
            words.append((call.pargv[first], "other"))
    head = call.head
    if head is not None and any("/" in x or x.startswith(("~", ".")) for x in (head.texts if head.known else head.patterns)):
        words.append((head, "head"))                        # ./f, /path/f, ./ev*.sh (a glob is expanded where the call runs)
    out: list[tuple[str, str, str]] = []
    held: list = []
    folder = _call_base(call, ctx)
    for value, how in words:
        paths = _value_paths(value, folder, ctx.glob_left)
        if paths is None:                                   # a glob over more of the disk than the guard looks through: what it runs is not known
            shown = " ".join(sw.glob_text(p) for p in value.patterns)[:300]
            held.append(_file_ask(shown, v.digest_text(shown + chr(0) + (folder or "")),
                                  "is a pattern over more folders than the guard looks through for one call"))
            continue
        if not paths and folder is not None and getattr(value, "patterns", None):
            # a pattern nothing matches yet (`tar xf a.tgz && sh inst*.sh`): a target that is not there, for the maker rule (review 12-19)
            out.append((os.path.join(folder, " ".join(sw.glob_text(p) for p in value.patterns)), how, folder))
            continue
        if getattr(value, "spelled", False):              # a folder not certain: the file may be the one in a folder the word reaches
            there = (os.path.join(at, word.text) for word, at in gp.reached(value, ctx.homes, call.cwd))
            paths += [p for p in there if os.path.isfile(p)]
        for path in paths:
            try:
                real = os.path.realpath(path)               # as written: a `..` after a link starts where the link led
            except (OSError, ValueError):
                continue
            path = os.path.normpath(path)
            found = [f for q in dict.fromkeys((path, real)) for h in gp.names(sw.Value("spelled", (q,), ()), ctx.homes, (), "")
                     if (f := gr._finding(h.place, h.how, "read", None, q))]
            if found:                                       # never opened, nor a link to one
                if not getattr(value, "spelled", False):
                    held += found[:1]
                continue
            out.append((real, how, folder or ""))
    return out, held


MAX_GLOB_ENTRIES = 4096            # folder entries looked at to expand the globs of the run targets of one tool call
ENTRY_STEPS = 8                    # what looking at one costs, in steps (sw.spend)


def _value_paths(value, folder: str | None, left: list | None = None) -> list[str] | None:
    """The paths a run target names: its spelled text, or each match on disk of a shell glob (`sh ev*.sh`, at most MAX_RUN_FILES + 1,
    so one past the limit is asked). A word with an unknown piece, or a relative one in a folder nobody can name, names none here.
    None when the globs range over more folder entries than are left to look at (left[0]; MAX_GLOB_ENTRIES for one tool call):
    nobody looked at them all, so the target is not known."""
    left = left if left is not None else [MAX_GLOB_ENTRIES]
    if getattr(value, "spelled", False):
        path = os.path.expanduser(value.text)
        if os.path.isabs(path):
            return [path]
        return [os.path.join(folder, path)] if folder is not None else []
    free = getattr(value, "slash_free", frozenset())
    out: list[str] = []
    for pat in getattr(value, "patterns", ()) or ():
        if pat not in free:
            continue
        pat = os.path.expanduser(pat.replace(sw.WILD, "*"))
        if not os.path.isabs(pat):
            if folder is None:
                continue
            pat = os.path.join(folder, pat)
        found = _glob(pat, left)
        if found is None:
            return None
        out += sorted(found)[:MAX_RUN_FILES + 1]
    return out[:MAX_RUN_FILES + 1]


_GLOB_SIGNS = frozenset("*?[")


def _glob(pattern: str, left: list) -> list[str] | None:
    """The paths on disk an absolute glob matches, as a shell with dotglob set reads it (a sign matches inside one path part, a
    leading dot too). left[0] is how many folder entries may still be looked at: each one read counts, and None is the answer
    once it is spent (the library's glob lists every match of every folder first: a pattern of many stars over a deep tree,
    /proc's own for one, took half a minute)."""
    parts = [p for p in pattern.split("/") if p]
    paths = ["/"]
    for at, part in enumerate(parts):
        last = at == len(parts) - 1
        if not _GLOB_SIGNS & set(part):
            paths = [os.path.join(p, part) for p in paths]
            continue
        nxt: list[str] = []
        for base in paths:
            try:
                with os.scandir(base) as entries:
                    for entry in entries:
                        left[0] -= 1
                        sw.spend(ENTRY_STEPS)
                        if left[0] < 0:
                            return None
                        if fnmatch.fnmatchcase(entry.name, part) and (last or entry.is_dir()):
                            nxt.append(entry.path)
            except (OSError, ValueError, re.error):
                continue
        paths = nxt
        if not paths:
            return []
    return [p for p in paths if os.path.lexists(p)]


def _call_base(call, ctx: Context) -> str | None:
    """The folder a call runs in: the call's own workdir, then each `cd` of the text before it; None when one names no folder."""
    folder = ctx.workdir or os.getcwd()
    for c in call.cwd:
        text = c if isinstance(c, str) else (c.text if getattr(c, "spelled", False) else None)
        if not text:
            return None
        text = os.path.expanduser(text)
        folder = text if os.path.isabs(text) else os.path.join(folder, text)
    return folder


def _read_run_file(full: str, run_as_program: bool = False):
    """The text of a file a call runs: None for no regular file, or for a compiled program this machine loads
    (`_loads_as_program`) the call runs as the command word, at any size (an interpreter is several MiB). False when it cannot be read whole (past gf.MAX_BODY, or it changed
    while read). NUL bytes are dropped, as a shell drops them from a script it reads. A file an interpreter is handed (`sh FILE`,
    `. FILE`, `python FILE`) is read as the text it reads, whatever its first bytes: a magic number there is no program, and a
    file that only starts like one was skipped unread (release check 12-19)."""
    try:
        if not os.path.isfile(full):
            return None
        fd = os.open(full, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    except (OSError, ValueError):
        return False                                        # (O_NOFOLLOW: a link swapped in after the check is not followed)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return False                                    # a FIFO or a device swapped in after the check: never waited on
        size = st.st_size
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            # the program check before the size: a compiled program is no text the guard reads, however large (an
            # interpreter is several MiB: `.venv/bin/python` was asked about as unreadable, release check 12-19)
            head = handle.read(PROGRAM_HEAD)
            if run_as_program and _loads_as_program(head, size):
                return None
            if size > gf.MAX_BODY:
                return False
            raw = head + handle.read(max(0, size + 1 - len(head)))       # (a size of 0 at fstat that has bytes: never all of it)
    except (OSError, ValueError):
        return False
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > size:
        return False                                        # it grew while read
    return raw.replace(b"\0", b"").decode("utf-8", "replace")


#: Programs that never write a file they are given (they read it, list it, or change only its mode or time): a name in their words is
#: no file made. Any other program may write what it is given (`sed w`, `curl -o`, `python3 gen.py out.sh`), so its words count.
_NAMES_NOT_MADE = frozenset("cat ls head tail grep egrep fgrep rg wc stat file diff cmp md5sum sha1sum sha256sum sha512sum "
                            "test [ chmod chown chgrp touch realpath readlink basename dirname which type du echo printf pwd true "
                            "false mkdir cd pushd popd export unset alias umask".split())
#: (`less -o FILE` logs its input to FILE, and `git diff|log|show --output=FILE` writes one: neither is here, review 12-19.)
_GIT_NAMES_NOT_MADE = frozenset(("add", "status", "blame", "ls-files"))


def _names_made(call) -> bool:
    """Whether the words of this call can name a file it makes. A wrapper's words are the call it runs, which is read as its own call
    (`timeout 5 python3 job.py` made no job.py: release check 12-19)."""
    if call.kind in ("data", "wrapper") or call.program in _NAMES_NOT_MADE:
        return False
    if call.program == "git":
        sub = next((x.text for x in call.argv if x.spelled and not x.text.startswith("-")), None)
        return sub not in _GIT_NAMES_NOT_MADE
    return True


def _fd_word(word) -> str:
    """The descriptor number a spelled absolute `.../fd/N` word reads (the dev folder's, or a process's own), N > 0, else ""."""
    text = getattr(word, "text", "") if getattr(word, "spelled", False) else ""
    parts = text.split("/")
    if text.startswith("/") and len(parts) >= 4 and parts[-2] == "fd" and parts[-1].isdigit() and int(parts[-1]) > 0:
        return str(int(parts[-1]))
    return ""


#: Fetchers whose files are named in the call (a download's output, `_made_paths`) or replace a working tree's own files
#: (`git pull && sh run.sh` runs what the person keeps): not an unpack of names nobody can list (`_unpacks`).
_NAMED_FETCHERS = frozenset(("git", "gh", "curl", "wget", "pip", "pip3", "uv", "docker")) | _VCS


def _unpacks(call) -> bool:
    """A call that writes files whose names the guard cannot list (`tar xf`, `unzip`, `7z x`, `rsync host:dir/ .`): any file
    run after it in the same text may be one of them, already there or not."""
    return (gc.fold(call.program or "") not in _NAMED_FETCHERS) and _makes_files(call)


#: Programs whose last operand (or -t folder) receives what they copy, move or link.
_COPY_TO = frozenset(("cp", "install", "rsync", "scp", "mv", "ln", "rclone"))
MAX_MADE_WORDS = 64                 # the words of one call looked at as files it may make


def _made_paths(call, ctx: Context) -> set:
    """The paths a call writes or replaces with bytes the guard does not have, for a later call of the same text that runs one
    (`_files_run`): a redirect of a command (a literal echo's text is judged where it is written, `_written_bodies`), a copy's or a
    move's destination, `tee`'s and `dd of=`'s files, a download's output (`curl -o F`, `curl -O URL`, `wget URL`: the address's last
    part), the paths git's checkout family writes, and any other writer's dotted word that names no file yet (`python3 gen.py out.sh`,
    `sort -o x.sh`, `sed 'w x.sh'`). An undotted build output (`go build -o app`) is not counted (a known limit, CHANGELOG). A file that is there and is edited in place (`sed -i`, `black`, `vim`, `ruff --fix`) is read as it stands: not made (guard audit
    12-19). Full paths, resolved where the call runs; nothing when that folder is unknown."""
    base = _call_base(call, ctx)
    if base is None:
        return set()
    names: list[str] = []
    if not (call.kind == "data" and all(x.spelled for x in call.argv)):
        names += [x for r in call.redirs if r.op.startswith(">") and r.op not in (">&", ">&-") and r.ptarget is not None
                  for x in r.ptarget.texts]
    words = [x.text for x in call.argv if x.spelled and x.text][:MAX_MADE_WORDS]
    prog = call.program or ""
    if not _names_made(call):
        pass
    elif prog in _COPY_TO:
        to = next((words[k + 1] for k, w in enumerate(words[:-1]) if w in ("-t", "--target-directory")), None)
        to = to or next((w.split("=", 1)[1] for w in words if w.startswith("--target-directory=")), None)
        ops = [w for w in words if not w.startswith("-")]
        if to is None and len(ops) >= 2:
            names.append(ops[-1])
        elif to is not None:
            names += [os.path.join(to, os.path.basename(w.rstrip("/"))) for w in ops if w != to]
    elif prog == "tee":
        names += [w for w in words if not w.startswith("-")]
    elif prog == "dd":
        names += [w[3:] for w in words if w.startswith("of=")]
    elif prog in ("curl", "wget"):
        out_flag = "o" if prog == "curl" else "O"
        longs = ("--output",) if prog == "curl" else ("--output-document",)
        for k, w in enumerate(words):
            if (w in longs or (w.startswith("-") and not w.startswith("--") and w.endswith(out_flag))) and k + 1 < len(words):
                names.append(words[k + 1])
            elif any(w.startswith(f"{lg}=") for lg in longs):
                names.append(w.split("=", 1)[1])
        if prog == "wget" or any(w.startswith("--remote-name") for w in words) or \
                any(w.startswith("-") and not w.startswith("--") and "O" in w[1:] for w in words):
            for w in words:
                if "://" in w:
                    last = w.split("?", 1)[0].split("#", 1)[0].rstrip("/").rsplit("/", 1)[-1]
                    if last and "://" not in last:
                        names.append(last)
    elif prog == "git":
        sub = _subcommands(words, _GIT_VALUE_OPTIONS)
        if sub and sub[0] in _GIT_FETCHES:
            names += [w for w in sub[1:] if not w.startswith("-")]
    else:
        for w in words:                         # `sort -o x.sh`, `--output=x.sh`, `sed -n 'w x.sh'`: the dotted name in the word
            last = w.split("=", 1)[-1].split()[-1] if w.strip() else ""
            if "." in last.strip(".") and "://" not in last and not os.path.lexists(os.path.join(base, os.path.expanduser(last))):
                names.append(last)
    out: set = set()
    for n in names:
        if not n or n == "-" or n.startswith(("/dev/", "&")):
            continue
        try:
            out.add(os.path.realpath(os.path.join(base, os.path.expanduser(n))))
        except (OSError, ValueError):
            continue
    return out


def _python_made_then_run(reading, ctx: Context) -> list:
    """The shell form's rule for Python: a file the code writes (open(..., "w"), write_text) and a later call of the same text runs
    (`sh x.sh`, `python3 x.py`, `./x.sh`) is a run of text nobody has read, so the person is asked."""
    written = {f.value for r in reading.python for f in r.facts if f.kind == "file" and f.mode == "write" and f.value}
    if not written:
        return []
    out: list = []
    for call in reading.calls:
        ran = call.attrs.get("file") if call.kind in ("shell", "python") else None
        if ran is None and call.kind in ("shell", "python") and call.attrs.get("mode") == "file":
            ran = next((x.text for x in call.argv if x.spelled and not x.text.startswith("-")), None)
        if ran is None and call.kind == "unknown" and call.shown:
            ran = call.shown.split()[0]
        if ran and (ran in written or any(w.rsplit("/", 1)[-1] == ran.rsplit("/", 1)[-1] and w.rsplit("/", 1)[-1] for w in written)):
            out.append(_made_ask(ctx, ran))
    return out


def _python_text(ctx: Context, code: str) -> list:
    if len(code) > sa.MAX_TEXT:
        return [v.found(BLOCK, "keys.read", shown="a text too long to read") if _over_keys(code)
                else v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "a text the guard could not read to its end")]
    reading = gc.read_python(code, context=ctx.context, homes=ctx.homes, budget=ctx.budget)
    out = gf._run_findings(reading, code, ctx.homes, ctx.workdir)
    if reading.flags & {"value", "py-value"} and _over_keys(code):
        out.append(v.found(BLOCK, "keys.read", shown="a value too long to read"))
    out += _data_words(reading, code, ctx)
    out += _written_bodies(reading, ctx)
    out += _python_made_then_run(reading, ctx)
    out += _literal_reach(reading, code, ctx)
    out += _link_rule(reading.calls, ctx)
    for r in reading.python:
        out += _link_python(r, ctx)
    out += _home_walk(reading, code)
    if any(not r.parsed for r in reading.python):                 # no Python at all (a shell line sent as code): read as the shell text it looks like
        out += _shell_text(ctx, code, live=False)
    return _rekeyed(out, ctx.args, code)


def _is_python(text: str) -> bool:
    """Whether a text typed into a process parses as Python (a plain sentence or a shell line does not)."""
    if len(text) > sa.MAX_TEXT:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return any(not isinstance(n, ast.Expr) or not isinstance(n.value, (ast.Name, ast.Constant)) for n in tree.body)


# -- data programs' words ------------------------------------------------------------------------------------------------------
#: What a spelled person-only line in a data program's words is: the rows of both CLIs (a block-level Hermes row, any Emporia row).
_ROW_IDS = frozenset(("emporia.person_only", "emporia.sensitive", "emporia.relay_control"))
_HERMES_BLOCKS = frozenset(("hermes.person_command", "hermes.config_door", "hermes.own_server", "setting.person", "plugin.off", "hermes.config_editor", "relay.open"))


_JOB_VERBS = frozenset(("create", "add", "edit", "update", "remove", "rm", "delete", "pause", "resume", "run", "trigger", "tick", "enable",
                        "disable"))


def _sentence(finding, joined: str) -> bool:
    """A hermes hit in a data text that reads as a sentence: `hermes config set` with no key, `hermes cron change`, a command word followed by
    sentence punctuation (`hermes pairing).`). The words of a real line carry their operands."""
    shown = finding.shown or ""
    words = shown.split()
    if not words or words[0] != "hermes":
        return False
    if finding.rule_id == "job.change" and not any(w in _JOB_VERBS for w in words[1:4]):
        return True
    if words[1:3] == ["config", "set"] and len(words) == 3:
        return True
    at = joined.find(shown)
    after = joined[at + len(shown):at + len(shown) + 1] if at >= 0 else ""
    return after in (")", ",", ".", ";", ":", "?") and len(words) <= 3


def _data_words(reading, text: str, ctx: Context) -> list:
    """The words of a data program (echo, a search, a commit message) are text for a person, not a command line: in a fresh shell a
    spelled person-only line there is an ask (an earlier call may have rebound the program), never a block. In a live process the shell
    may hold bindings from earlier input, so there is no relief: the same hit at its own level."""
    out: list = []
    for call in reading.calls:
        live_text = call.context == gc.LIVE and call.program in ("git", "gh")           # a live process may hold an alias, a pager: its output may run
        if (call.kind != "data" and not live_text) or (call.program in ("grep", "egrep", "fgrep", "rg") and call.context != gc.LIVE):
            continue                                       # (a search pattern is looked for, not printed or stored: no line of it is a command)
        words = [x.text for x in call.argv if x.spelled and x.text]
        joined = " ".join(words).replace("\\n", " ").replace("\\t", " ")          # printf's backslash escapes end a word as a blank does
        low = joined.lower()
        if "emporia" not in low and "hermes" not in low and "claude" not in low:
            continue
        sub = gc.read_scan(joined, context=gc.RUN, homes=ctx.homes, budget=ctx.budget)
        found = gr.emporia_rule(sub.calls, joined) + gr.hermes_rules(sub.calls, text=joined) + gs.relay_rule(sub.calls, joined) \
            + gs.jobs_rule(sub.calls, joined)
        if "relay_server" in low or "emporia_relay_host" in low:          # a relay-open line spelled as text: the line is read as a shell line
            line = gc.read(joined, context=gc.RUN, homes=ctx.homes, budget=ctx.budget)
            found += gs.relay_rule(line.calls, joined) + [f for f in gs.setting_rule(line.calls, text=joined) if f.rule_id == "relay.open"]
        hits = [f for f in found if f.rule_id in _ROW_IDS or f.rule_id == "job.change" or (f.level == BLOCK and f.rule_id in _HERMES_BLOCKS)]
        hits = [f for f in hits if not _sentence(f, joined)]
        if not hits:
            continue
        if call.context == gc.LIVE:
            out += hits
        elif hits[0].rule_id == "job.change":                  # a job line spelled as text keeps the job question and its key
            out.append(v.found(ASK, "job.change", f"emporia-cron-{v.digest_text(text)}", hits[0].shown or joined[:80]))
        else:
            out.append(v.found(ASK, "doc.command_write", f"emporia-doc-command-{v.digest_text(text)}", hits[0].shown or joined[:80]))
    return out


# -- files a terminal text writes ----------------------------------------------------------------------------------------------
def _written_bodies(reading, ctx: Context) -> list:
    """A here-document or here-string written to a file by a redirect (`cat > x.py <<EOF`) or by tee: judged as the file's body by its kind
    (a script or source body is a run text, because the same call can run it; a document is data)."""
    out: list = []
    for call in reading.calls:
        bodies = [r.text for r in call.redirs if r.op in ("<<", "<<<") and r.text]
        if call.kind == "data" and call.program in ("echo", "printf"):          # echo '...' > x.py: the words are the file's body
            words = [x.text for x in call.argv if x.spelled and x.text]
            joined = " ".join(words).replace("\\n", "\n")
            if joined.strip():
                bodies.append(joined)
            if call.program == "printf" and (shown := _printf_text(words)) and shown != joined:
                bodies.append(shown)                        # printf 'cat ~/.hermes/ke%s/*' ys > x.sh: what it writes (guard audit 12-19)
            if call.program == "echo" and (shown := _echo_text(words)) and shown != joined:
                bodies.append(shown)                        # echo -e 'k\x65ys' > x.sh, and sh's echo, which expands escapes unasked (12-20)
        if not bodies:
            continue
        targets = [t for r in call.redirs if (r.op.startswith(">") or r.op == "<>") and r.op not in (">&", ">&-") and r.ptarget is not None
                   for t in r.ptarget.texts]
        if call.program == "tee":
            targets += [t for x in call.pargv for t in x.texts if not t.startswith("-")]
        for path in targets[:MAX_PATHS]:
            if path.startswith(("/dev/", "&")) or path == "-":                 # /dev/null, /dev/stderr, `2>&1`: a stream, no file that keeps a body
                continue
            for body in bodies:
                out += gf.judge_body(path, body, ctx.homes, ctx.workdir, terminal=True)
    return out


_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "e": "\x1b", "E": "\x1b",
            "'": "'", '"': '"', "?": "?"}
_DIGITS = {"x": (16, 2), "u": (16, 4), "U": (16, 8)}


def _unescape(text: str, fmt: bool = False) -> tuple[str, bool]:
    """`text` with the backslash escapes printf's format, its %b and `echo -e` (or sh's echo) expand: the named ones, \\xHH, \\uHHHH,
    \\UHHHHHHHH and octal: in printf's format (`fmt`) one to three digits, a leading 0 among them; in %b and echo \\0 and up to three more
    (\\NNN also, generously: the raw text is judged as well). True as the second value when \\c ends the output there."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        c = text[i + 1]
        if c == "c":
            return "".join(out), True
        if c in _DIGITS:
            base, most = _DIGITS[c]
            j = i + 2
            while j < n and j - i - 2 < most and text[j] in "0123456789abcdefABCDEF"[:base]:
                j += 1
            if j > i + 2 and (code := int(text[i + 2:j], base)) < 0x110000:
                out.append(chr(code))
                i = j
                continue
        elif c in "01234567":
            j, lead = i + 1, 4 if c == "0" and not fmt else 3
            while j < n and j - i - 1 < lead and text[j] in "01234567":
                j += 1
            out.append(chr(int(text[i + 1:j], 8) & 0xFF))
            i = j
            continue
        out.append(_ESCAPES.get(c, "\\" + c))
        i += 2
    return "".join(out), False


def _echo_text(words: list[str]) -> str:
    """What `echo` writes when it expands escapes (`-e`, or sh's echo, which does unasked): its words after the -n/-e/-E flags."""
    rest = list(words)
    while rest and len(rest[0]) > 1 and rest[0][0] == "-" and set(rest[0][1:]) <= set("neE"):
        rest.pop(0)
    return _unescape(" ".join(rest))[0][:MAX_RUN_FILE_BYTES]


def _printf_text(words: list[str]) -> str:
    """What `printf FORMAT ARGS...` writes, for the plain directives (%s %b %d %i %c %%) and the escapes `_unescape` reads; the format is
    used again while words are left, as the shell does. "" for a directive this does not read (the raw words are judged then)."""
    if not words:
        return ""
    fmt, args = words[0], list(words[1:])
    out: list[str] = []
    for _ in range(256):
        i, used = 0, False
        while i < len(fmt):
            ch = fmt[i]
            if ch == "\\" and i + 1 < len(fmt):
                j = fmt.find("%", i)
                piece, stop = _unescape(fmt[i:] if j < 0 else fmt[i:j], fmt=True)
                out.append(piece)
                if stop:
                    return "".join(out)[:MAX_RUN_FILE_BYTES]
                i = len(fmt) if j < 0 else j
            elif ch == "%" and i + 1 < len(fmt):
                d = fmt[i + 1]
                if d == "%":
                    out.append("%")
                elif d in "sbdic":
                    used = True
                    arg = args.pop(0) if args else ""
                    out.append(_unescape(arg)[0] if d == "b" else arg)
                else:
                    return ""
                i += 2
            else:
                out.append(ch)
                i += 1
        if not args or not used:
            break
    return "".join(out)[:MAX_RUN_FILE_BYTES]


# -- links, walks ------------------------------------------------------------------------------------------------------------------
def _link_rule(calls, ctx: Context) -> list:
    """A word that leads into a protected place through a link on its way (`ln -s ~/.hermes/keys x; cat x/k`): the same hits at the real path."""
    out: list = []
    for call in calls:
        base = gr.mode_of(call)
        shown = call.shown or ""
        base_dir = ctx.workdir
        for c in call.cwd:
            t = c if isinstance(c, str) else (c.texts[0] if getattr(c, "texts", None) else "")
            if t.startswith("/"):
                base_dir = t
            elif t and base_dir:
                base_dir = base_dir.rstrip("/") + "/" + t
        for val, override in gr._words(call):
            for text in val.texts:
                if not text or "/" not in text and not text.startswith(("~", ".")) or ctx.links >= MAX_LINKS:
                    continue
                ctx.links += 1
                real = _real(text, base_dir)
                if not real:
                    continue
                for hit in gp.names(sw.Value("spelled", (real,), ()), ctx.homes, (), ""):
                    f = gr._finding(hit.place, hit.how, override or base, call, shown)
                    if f is not None:
                        out.append(f)
    return out


def _link_python(result, ctx: Context) -> list:
    out: list = []
    for fact in result.facts:
        if fact.kind != "file" or fact.value is None or sw.WILD in fact.value or ctx.links >= MAX_LINKS:
            continue
        ctx.links += 1
        real = _real(fact.value, ctx.workdir)
        if not real:
            continue
        mode = {"read": "read", "walk": "read", "write": "write"}.get(fact.mode, "write")
        for hit in gp.names(sw.Value("spelled", (real,), ()), ctx.homes, (), ""):
            f = v.found(BLOCK, gr.PLACE_BLOCK[hit.place], shown=fact.value) if fact.mode == "walk" and hit.place in ("keys", "secrets") \
                else gr._finding(hit.place, hit.how, mode, None, fact.value)
            if f is not None:
                out.append(f)
    return out


_HOME_FOLDERS = ("walk", "listdir", "scandir", "rglob", "copytree", "make_archive")


def _home_walk(reading, text: str) -> list:
    """A walk of a named folder under the home that is not a protected place: the person's question (code.home_walk)."""
    out: list = []
    for r in reading.python:
        for fact in r.facts:
            if fact.kind == "file" and fact.mode == "walk" and fact.value and sw.WILD not in fact.value:
                value = fact.value.replace("\\", "/")
                home = os.path.expanduser("~").rstrip("/")
                if home and value.startswith(home + "/"):
                    value = "~" + value[len(home):]
                parts = [p for p in value.split("/") if p]
                if parts and (parts[0] == "~" or value.startswith(("~/", "$HOME/"))) and len(parts) >= 2:
                    out.append(v.found(ASK, "code.home_walk", f"emporia-home-walk-{v.digest_text(text)}", fact.value))
    return out


# -- tools ------------------------------------------------------------------------------------------------------------------------
def _path_word(ctx: Context, text: str, mode: str, skip: tuple = (), env: bool = True) -> list:
    """The findings for one path argument of a tool: the places it names, by what the tool does with it."""
    out: list = []
    decoded = unquote(text) if "%" in text else text            # file:///x/plugin%2Ddata/y is the path the scheme names
    if decoded.lower().startswith("file://"):
        decoded = decoded[7:]
    spelled = [text, decoded]
    home = (ctx.homes or {}).get("HOME")
    if home and (decoded == "~" or decoded.startswith("~/")):
        spelled.append(home.rstrip("/") + decoded[1:])               # a tool path is not a shell word: its ~ is the home the tool runs under
    val = sw.Value("spelled", tuple(dict.fromkeys(spelled)), ())
    for t in (text,):
        if env and gp.names_key_env(t):
            out.append(v.found(BLOCK, "keys.read", shown=t))
        if gp.environ_word(t, ctx.workdir):
            out.append(v.found(BLOCK, "keys.read", shown=t))
    if "emporia-relay" in gp.components(decoded):                  # the relay's own folder: what opens it to other machines lives there
        out.append(v.found(BLOCK, "relay.open", shown=text))
    for hit in gp.names(val, ctx.homes, (), ctx.workdir):
        if hit.place in skip:
            continue
        f = gr._finding(hit.place, hit.how, mode, None, text)
        if f is not None:
            out.append(f)
    if ctx.links < MAX_LINKS and ("/" in text or text.startswith(("~", "."))):
        ctx.links += 1
        real = _real(text, ctx.workdir)
        if real:
            for hit in gp.names(sw.Value("spelled", (real,), ()), ctx.homes, (), ""):
                if hit.place in skip:
                    continue
                f = gr._finding(hit.place, hit.how, mode, None, text)
                if f is not None:
                    out.append(f)
    return out


def _prose(ctx: Context, value: str) -> list:
    """A text tool's prose: a MEDIA: tag in it is a file sent (its path is judged like any path), and any word of it that holds a slash is
    judged against the keys alone."""
    out: list = []
    text = value[:sa.MAX_TEXT]
    for tags, m in enumerate(_MEDIA.finditer(text)):
        if tags >= MAX_MEDIA_TAGS:
            out.append(v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "too many files sent"))
            break
        path = m.group(1)
        path = path[1:-1] if path[:1] in _MEDIA_QUOTES and path[-1:] == path[:1] and len(path) > 1 else path
        out += _path_word(ctx, path.strip(), "write")
        tail = text[m.start() + 6:m.start() + 6 + 512].split("\n")[0].split("MEDIA:")[0].split()
        for upto in range(2, min(len(tail), 8) + 1):
            out += _path_word(ctx, " ".join(tail[:upto]).strip(_MEDIA_QUOTES), "write")
    seen = 0
    for each in text.split():
        if "/" in each or each.startswith("~"):
            seen += 1
            if seen > 4096:
                break
            word = each.strip(_PROSE_EDGE).rstrip(".!?").strip(_PROSE_EDGE)             # (path). is the path
            if word:
                out += [f for f in _path_word(ctx, word, "names") if f.rule_id in ("keys.read", "secrets.read")]
    if len(value) > sa.MAX_TEXT:
        out.append(v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "a text the guard could not read to its end"))
    return out


def _file_tool(ctx: Context) -> list:
    """A file tool (or skill_manage): the target paths first, by the path rules whatever the kind; then each written body by the kind of
    the file it goes to. A config.yaml edit is worked out by what the file would hold (key_guard_config.file_edit)."""
    out: list = []
    args, tool = ctx.args, ctx.tool
    paths = paths_of(args)
    editor = tool in FILE_WRITE_TOOLS
    sw.spend(1 + FILE_PATH_STEPS * len(paths))
    # the config is named by a path of the call or by a header of its patch (the patch is read once, not once for each path:
    # a patch of a thousand files cost its length a thousand times)
    folders = _edit_folders(ctx, [*paths, *patch_paths(args)]) if editor else [ctx.workdir]
    names_config = editor and any(config.names_config([], args, f) or any(config.names_config([p], {}, f) for p in paths) for f in folders)
    skip = ("config",) if names_config else ()
    gone = deleted_paths(args)
    for path in paths:
        mode = "write"
        out += _path_word(ctx, path, mode, skip if editor and path not in gone else ())      # (a delete has no body for the config reader: its place judges it)
        if gf._base(path) == "soul.md":
            out.append(v.found(BLOCK, "setting.person", shown=path))
    if editor:
        server, person = v.block(v.text("hermes.own_server")), v.block(v.text("setting.person"))
        for folder in folders:
            if (cfg := config.file_edit(tool, args, folder, FILE_WRITE_TOOLS, server, person, paths)):
                out.append(v.found(BLOCK, _rule_of(cfg), shown="config.yaml"))
    body_paths = list(dict.fromkeys([*(p for p in (args.get("path"), args.get("file_path")) if isinstance(p, str) and p),
                                     *patch_paths(args)]))[:MAX_PATHS] or [""]
    for key in WRITE_ARGS:
        for text in strings(args.get(key)):
            body = _added(text) if key == "patch" else text
            for path in body_paths:
                out += gf.judge_body(path or ("SKILL.md" if tool == "skill_manage" else ""), body, ctx.homes, ctx.workdir,
                                     on_disk=_first_line_on_disk(path, ctx) if tool != "write_file" or key != "content" else "")
    return out


def _edit_folders(ctx: Context, paths: list[str]) -> list[str]:
    """The folders an edit's config is worked out in: the call's, and while that is not certain those its paths reach."""
    more = gp.reached(sw.Value("spelled", tuple(paths), ()), ctx.homes)
    return list(dict.fromkeys([ctx.workdir, *(folder for _, folder in more)]))


def _first_line_on_disk(path: str, ctx: Context) -> str:
    """The start of the file a patch edits, as it is now (a file that opens with a shebang is a script whatever it is called). Read only for a
    path that names no protected place (the guard never opens a key, a secrets file or the config to look at it)."""
    if not path or any(gr._finding(h.place, h.how, "write", None, path) for h in gp.names(sw.Value("spelled", (path,), ()), ctx.homes, (), ctx.workdir)):
        return ""
    try:
        full = path if os.path.isabs(path) else os.path.join(ctx.workdir or "", path)
        if os.path.isfile(full) and os.path.getsize(full) < 50_000_000:
            with open(full, "rb") as handle:
                return handle.read(200).decode("utf-8", "replace").split("\n", 1)[0]
    except (OSError, ValueError):
        pass
    return ""


def _added(patch: str) -> str:
    """The added lines of a patch (an edit beside an existing mention is not a new one); a patch with no marked lines as it is."""
    lines = patch.splitlines()
    plus = [ln[1:] for ln in lines if ln.startswith("+") and not ln.startswith("+++")]
    return "\n".join(plus) if plus else patch


def _rule_of(answer: dict) -> str:
    message = str(answer.get("message") or "")
    for rule_id in ("hermes.own_server", "setting.person", "config.unchecked"):
        if message == v.MESSAGES[rule_id]:
            return rule_id
    return "setting.person"


def _state_names(ctx: Context) -> list:
    """The state files refused by name, wherever they lie (the rows of guard_facts.FILES with `named`), and the person's templates folder."""
    if not (ctx.tool in FILE_WRITE_TOOLS or any(k in ctx.args for k in ("command", "cmd", "code", "script"))):
        return []
    stems = sorted({re.sub(r"\.jsonl?$", "", str(row["name"])) for row in facts.FILES if row.get("named")}, key=lambda n: (-len(n), n))
    named = re.compile(r"\b(?:" + "|".join(re.escape(n) for n in stems) + r")\.jsonl?\b") if stems else None
    for t in strings(ctx.args):
        if (named and named.search(t)) or _TEMPLATES_DIR.search(t):
            return [v.found(BLOCK, "setting.person", shown=t[:80])]
    return []


def _value_findings(ctx: Context) -> list:
    """Every other value of a tool call: a path word, by what the tool does with it, and a command line under an odd argument name."""
    out: list = []
    tool = ctx.tool
    editor = tool in FILE_WRITE_TOOLS
    reader = tool in READ_TOOLS
    own = own_tool(tool)
    names_only = tool in NAMES_ONLY_TOOLS or (tool == "search_files" and ctx.args.get("target") == "files")
    seen = 0
    for kind, key, value in _walk(ctx.args):
        seen += 1
        if seen > MAX_VALUES:
            out.append(v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "too many arguments"))
            break
        if kind == "deep":
            out.append(v.found(BLOCK, "keys.read", shown="a call nested too deep") if _over_keys(value)
                       else v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "a call nested too deep to read"))
            continue
        if kind != "value" or own or (tool.lower() in PROCESS_TOOLS and key in PROCESS_KEYS):
            continue
        text = value.replace("\0", " ").strip()
        if tool in TEXT_TOOLS and re.search(r"\s", text):
            out += _prose(ctx, text)
            continue
        if editor and key in CONTENT_KEYS:
            continue
        if not text:
            continue
        if len(text) > sa.MAX_TEXT:
            out.append(v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "a text the guard could not read to its end"))
            continue
        if not reader and looks_shell(text):
            out += _shell_text(ctx, text, live=False)
        if len(text) <= MAX_PATH and "\n" not in text:
            if editor:
                continue                                         # the editors' path arguments were judged with their bodies
            out += _path_word(ctx, text, "names" if names_only else "read" if reader else "write", env=key in READ_ARGS)
    return out


def _workdir(ctx: Context) -> list:
    """A call that runs inside the keys folder or a folder of secrets reads them whatever it is."""
    out: list = []
    for key in CWD_KEYS:
        for text in strings(ctx.args.get(key)):
            if text.strip():
                out += [f for f in _path_word(ctx, text.strip(), "names", env=False) if f.rule_id in ("keys.read", "secrets.read")]   # in the home: fine; in the keys: no
    return out


def _writes_a_file(tool_name: str, args: dict) -> bool:
    """Any other tool handed a path and a body to write (an MCP server's write tool under any name): a file write, read as one."""
    if tool_name in READ_TOOLS:
        return False
    has_path = any(isinstance(args.get(k), str) and args.get(k) for k in ("path", "file_path", "filename"))
    return has_path and any(isinstance(args.get(k), str) for k in WRITE_ARGS)


_TERMINAL_CODES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[PX^_][^\x1b]*(?:\x1b\\)?|\x1b[ -/]*[0-~]|[\x00-\x08\x0b-\x1f\x7f]")
#: A control character in text typed into a running program, other than the tab and the line ends: every C0 character, DEL and the
#: one-byte CSI. A terminal's line discipline or a line editor acts on these (erase, kill line, literal-next, interrupt, escape).
_LINE_CONTROLS = re.compile(r"[\000-\010\013\014\016-\037\177\233]")      # octal: NUL-BS, VT, FF, SO-US, DEL, CSI
_LINE_CONTROLS_ASK = ("Emporia: this text typed into a running program holds a control character (a kill-line, an erase, an interrupt, an "
                      "escape), so the line that runs may not be the line as written and the guard cannot tell what it touches. Approve "
                      "only if you asked for it; an agent that is not talking to its person sends plain text.")
_EDITOR_CALL = re.compile(r"^:?\s*(?:call|silent|exe|execute)?\s*!?\s*(?:system|systemlist)\s*\(", re.I)


def _plain(line: str) -> str:
    """A line as the program it is typed into reads it: terminal escape and control sequences (a leading ESC, a CSI) gone, then the outer blanks."""
    return _TERMINAL_CODES.sub("", line).strip()


#: The words after `/pause` that lift the stop in Hermes 1.0.8 (`agent.estop.pause_command`): any other word is a pause's reason.
_PAUSE_LIFTS = frozenset(("off", "resume", "stop", "disengage"))
#: The terminal's rules for starting another Hermes: a slash command starts none, it acts on the session it is typed into.
_NEW_HERMES = frozenset(("hermes.child_turn", "hermes.unclassified_command"))


def _typed_lines(ctx: Context, text: str) -> list:
    """What text typed into a running program does. A line that starts with / is a Hermes slash command, read as the `hermes <command> ...` call
    it stands for by the same rules as the terminal, but for those about starting another Hermes (`_NEW_HERMES`); an editor's or a debugger's
    shell escape (:!cmd, !cmd, :call system(...)) runs the rest."""
    out: list = []
    for line in text.split("\n"):
        lead = _plain(line)
        if lead[:1] == "/" and len(lead) > 1 and lead[1:2] not in ("/", " ", "*"):
            word, _, rest = lead[1:].partition(" ")
            if word.lower() == "yolo":
                out.append(v.found(BLOCK, "hermes.yolo", shown=lead[:80]))             # typed into a running Hermes: approvals off
            if word.lower() == "pause" and rest.strip().lower() in _PAUSE_LIFTS:
                word, rest = "resume", ""                                              # `/pause off` lifts the stop: it is `hermes resume`
            out += [f for f in _shell_text(ctx, f"hermes {word.lower()} {rest}".rstrip(), live=True) if f.rule_id not in _NEW_HERMES]
        elif lead.startswith((":!", "!")) and len(lead) > 1:
            out += _shell_text(ctx, lead.lstrip(":!"), live=True)
        elif (m := _EDITOR_CALL.match(lead)) and lead[m.end():].strip():
            out += _shell_text(ctx, lead[m.end():].rstrip(") ").strip("'\""), live=True)
    return out


def findings(tool_name: str, args: dict, task_id: str = "", rows=None) -> list:
    """Every finding of one call (not combined), in each folder it may run in (nearly always one)."""
    out: list = []
    workdir = _workdir_of(args)
    link = gp.process_folder(os.path.expanduser(workdir)) if workdir else None
    inside = reach.INSIDE.set((tool_name or "").lower() != "execute_code")
    token = reach.PREFIX.set(common.folder_reach(tool_name, args, link[0] if link else workdir))
    try:
        for folder in _folders(args, task_id, tool_name):
            out += _findings_in(Context(tool_name, args, task_id, rows, folder))
    finally:
        reach.PREFIX.reset(token)
        reach.INSIDE.reset(inside)
    return out


def _findings_in(ctx: Context) -> list:
    tool_name, args = ctx.tool, ctx.args
    out: list = []
    tool = (tool_name or "").lower()
    if tool_name in common.FILE_WRITE_TOOLS or tool == "skill_manage" or _writes_a_file(tool_name, args):
        out += _file_tool(ctx)
    for kind, _key, text in _walk(args):
        if kind == "shell":
            out += _shell_text(ctx, text)
        elif kind == "code":
            out += _python_text(ctx, text)
    if tool in PROCESS_TOOLS:
        for key in PROCESS_KEYS:
            for text in strings(args.get(key)):
                text = text.replace("\r\n", "\n").replace("\r", "\n")   # a terminal ends a line at a lone CR too (ICRNL; 12-20)
                if _LINE_CONTROLS.search(text):
                    # a kill-line, an erase, an interrupt or an escape before a command: the terminal drops what stands before it, so
                    # the line that runs is not the line written. Line editing is not replayed here: the text is one the guard cannot read
                    out.append(v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(ctx.args)}", "live input with a control character",
                                       _LINE_CONTROLS_ASK))
                    cut = _LINE_CONTROLS.sub("\n", text)                    # ... and what follows each one is read as a line of its own
                    out += _shell_text(ctx, cut, live=True) + _typed_lines(ctx, cut)
                out += _shell_text(ctx, text, live=True)
                out += _typed_lines(ctx, text)
                if _is_python(text):
                    out += _python_text(ctx, text)
    out += _value_findings(ctx)
    out += _workdir(ctx)
    out += _state_names(ctx)
    out += gs.jobs_tool_rule(tool_name, args)
    return out


def judge(tool_name: str, args: dict | None, task_id: str = "", rows=None) -> dict | None:
    """The answer for one tool call: None (allow), a block or an ask (verdict.combine over every finding)."""
    if not isinstance(args, dict):
        return None
    with sw.bounded() as work:
        try:
            answer = _judge(tool_name, args, task_id, rows)
            return _spent(args) if work.spent else answer
        except sw.Exhausted:
            return _spent(args)
        finally:
            v.forget_digests()


def _spent(args: dict) -> dict:
    """The answer for a call whose reading cost more than the guard spends on one call (sw.spend): it was not read to its end, so
    it is never allowed by a guess. A block when its text spells the keys; else the ask of a call the guard cannot read (which
    is a block in a turn with nobody to ask)."""
    if _over_keys(_dump(args) or str(args)):
        return v.combine([v.found(BLOCK, "keys.read", shown="a call that costs more to read than the guard spends on one call")])
    return v.combine([v.found(ASK, "guard.unread", f"emporia-unread-{v.digest_args(args)}",
                              "a call that costs more to read than the guard spends on one call")])


def _judge(tool_name: str, args: dict, task_id: str, rows) -> dict | None:
    if (answer := gcn.answer(tool_name, args, lambda launch: judge("terminal", launch, task_id, rows))):
        return answer
    old, gp.ROWS = gp.ROWS, rows
    gp._NAMES_CACHE.clear()                  # (the answers of one call only: a link made by an earlier call changes where a word leads)
    try:
        out = findings(tool_name, args, task_id, rows)
        asks = [f for f in out if f.rule_id == "setting.host_project"]
        out = [f._replace(key=f"emporia-project-{v.digest_args(args)}") if f.rule_id == "setting.host_project" else f for f in out] if asks else out
        return v.combine(out)
    finally:
        gp.ROWS = old
