"""The Python path of the key guard (design section 1.7): code becomes runner texts and facts, with stdlib ast.

read(code, homes) parses the code inside one try (a SyntaxError, RecursionError, MemoryError or ValueError is the
"code that does not parse" answer, never an allow), then walks it once with an explicit stack. It reports:

* runners: every call that runs something. A shell string (os.system, subprocess with a shell), an argv (subprocess
  with a list, os.exec*, os.spawn*, pty.spawn, asyncio and pexpect), Python again (exec, eval, compile) and
  modules (runpy, import_module). Each carries the text it runs as far as the code spells it: pieces the code builds
  from names it cannot follow are WILD (see shell_words), and complete says whether any is.
* facts: environment writes, file calls with their path and mode (read, write, walk), imports, the internals the person
  alone calls (by their resolved dotted name), registry dispatch.
* strings: every string constant and list of string constants, for the fallback that judges them when a runner call's
  argument is a value the walk cannot follow.

A string that reaches no runner is data: a list of command strings in a test is free. Names are resolved through the
module's imports (from emporia import self_settings as s makes s.set_lock the dotted name
emporia.self_settings.set_lock); a method with a runner's name on an object that cannot be resolved is read as the runner.

Bounds are counts: source size, nodes walked, nodes in one string value. Self-contained (stdlib only).
"""

from __future__ import annotations

import ast
import sys
import warnings
from typing import NamedTuple

WILD = "\x00"                     # an unknown piece of a string (the same sign shell_words uses)
MAX_SOURCE = 262_144
MAX_NODES = 200_000
MAX_VALUE_NODES = 64
MAX_STRINGS = 4_096
MAX_VALUE = 65_536                 # characters of a string the code builds: a longer one is an unknown piece, and the reading says so




#: The importlib calls that load a module from a file path (their second argument).
_FILE_LOADERS = frozenset(("spec_from_file_location", "SourceFileLoader", "SourcelessFileLoader", "ExtensionFileLoader"))


def _emporia_path(path: str) -> bool:
    """A path with a folder named emporia in it (or the package's own folder): Emporia's code, wherever it is installed."""
    return "emporia" in [part.lower() for part in path.replace("\\", "/").split("/")[:-1]] or path.rstrip("/").lower().endswith("/emporia")

def job_store(module: str) -> bool:
    """Hermes's scheduled-job store, or its job tool's module: code that loads either changes jobs with no `hermes cron`."""
    parts = module.split(".")
    return parts[0] == "cron" or "cronjob_tools" in parts

class Runner(NamedTuple):
    kind: str                     # "shell", "argv", "python", "module", "unknown"
    text: str | None              # the shell string or code; None for argv
    argv: tuple                   # the argv strings (WILD for unknown), for kind "argv"
    complete: bool                # no unknown piece in what it runs
    line: int


#: Modules that open a connection (a "net" fact on their import): what the desktop guard reads a command that sends something out by.
NET_MODULES = frozenset(("urllib", "urllib2", "urllib3", "requests", "httpx", "aiohttp", "http", "smtplib", "ftplib", "telnetlib", "socket"))


class Fact(NamedTuple):
    kind: str                     # "env", "file", "internal", "dispatch", "import", "key_loader", "net"
    name: str                     # a dotted name, an environment name, or a file call's name
    value: str | None             # the path or value, with WILD for unknown pieces; None when not spelled
    mode: str                     # "read", "write", "walk" for files; "" otherwise
    line: int


class PyRead:
    def __init__(self) -> None:
        self.runners: list[Runner] = []
        self.facts: list[Fact] = []
        self.strings: list[str] = []
        self.parsed = False
        self.unknown_runner = False          # a runner call whose argument the walk could not follow
        self.flags: set[str] = set()


_SHELL_STRING = {"os.system", "os.popen", "commands.getoutput", "commands.getstatusoutput", "subprocess.getoutput",
                 "subprocess.getstatusoutput", "asyncio.create_subprocess_shell", "pexpect.run", "pty.spawn_shell"}
_SUBPROCESS = {"subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output", "subprocess.Popen"}
_ARGV_CALLS = {"asyncio.create_subprocess_exec", "pexpect.spawn", "pty.spawn", "os.posix_spawn", "os.posix_spawnp"}
_EXEC_PREFIX = ("os.exec", "os.spawn")
_PY_EXEC = {"exec", "eval", "compile", "builtins.exec", "builtins.eval", "builtins.compile"}
_MODULE_RUN = {"runpy.run_module", "runpy.run_path", "importlib.import_module", "__import__", "builtins.__import__"}
_TOOL_CALLS = {"hermes_tools.terminal", "tools.terminal_tool.terminal_tool"}
#: Method names read as the runner when the object cannot be resolved.
_METHOD_RUNNERS = {"system": "shell", "popen": "shell", "Popen": "sub", "check_output": "sub", "check_call": "sub", "getoutput": "shell",
                   "spawn": "argv", "terminal": "shell"}
_BARE_RUNNERS = frozenset(("system", "popen", "getoutput"))        # called by a bare name (from os import system; a REPL that holds it)
_ENV_NAMES = {"os.putenv": 0, "os.environ.setdefault": 0}
_READ_FILE = {"open", "io.open", "codecs.open", "builtins.open", "pathlib.Path.open"}
_WALKS = ("os.walk", "os.scandir", "os.listdir", "glob.glob", "glob.iglob", "shutil.copytree", "shutil.make_archive", "os.fwalk")
_COPIES = ("shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree", "shutil.move", "os.rename", "os.replace", "os.symlink",
           "os.link", "shutil.copymode")
#: Calls that remove or change the file or folder of their first argument.
_REMOVES = frozenset(("os.remove", "os.unlink", "os.rmdir", "os.removedirs", "shutil.rmtree", "os.mkdir", "os.makedirs", "os.chmod",
                      "os.chown", "os.lchown", "os.truncate", "os.utime", "shutil.chown", "os.chflags", "os.mkfifo"))
#: Hermes's own writers of config.yaml and of the secrets file, called as functions.
_CONFIG_WRITERS = frozenset(("save_config", "update_config", "write_config", "remove_config_value"))
_ENV_WRITERS = frozenset(("save_env_value", "set_env_value", "remove_env_value", "save_env", "write_env"))
#: Hermes's pause (1.0.8: `<home>/ESTOP`, the stop only a person lifts), called as functions: the names that set or lift it
#: wherever they are found, and any other function of its two modules (`engage` among them) but the ones that only read.
_PAUSE_FILE = "ESTOP"
_PAUSE_WRITERS = frozenset(("disengage", "pause_command", "cmd_resume", "cmd_pause"))
_PAUSE_MODULES = ("agent.estop.", "hermes_cli.subcommands.pause.")
_PAUSE_READS = frozenset(("is_engaged", "get_state", "paused_reply", "check_paused", "sentinel_path", "build_pause_parser"))
#: The modules a reference to which is read whole or not at all (`_Reader._pause_refs`): Hermes's pause, and the command
#: line's entry that can lift it. (Not the rest of hermes_cli: its constants are everyday reading.)
_HELD_MODULES = ("agent.estop.", "hermes_cli.subcommands.pause.", "hermes_cli.main.")
#: The modules where getattr with a name nobody spelled may be any of their functions (the pause's, Hermes's command line).
_UNREAD_GETATTR = ("agent.estop.", "hermes_cli.")
#: The packages whose `main()` is a command line: `main([...])` is that line, `main()` reads `sys.argv`.
_CLI_MAINS = {"emporia": "emporia", "hermes_cli": "hermes"}
_PATH_READS = {"read_text", "read_bytes", "open", "iterdir", "glob", "rglob", "exists", "stat", "is_file", "is_dir"}
_PATH_WRITES = {"write_text", "write_bytes", "unlink", "rename", "replace", "symlink_to", "hardlink_to", "touch", "mkdir", "rmdir", "chmod"}
_PATH_WALKS = {"iterdir", "glob", "rglob"}
SELF_INTERNALS = {"self_settings": ("set_lock", "revert", "_write", "restore"), "own_jobs": ("drop", "_write")}
PERSON_INTERNALS = ("_change_marks", "lessons.clear", "person_jobs")
#: The ERC-8004 send and consent functions: called from code, they move the agent wallet's money with none of the person's
#: commands (2.1.2 blocked them by name). Their modules' other functions (a quote, a read) stay an ask.
MONEY_CALLS = {"chain_register": ("send_register", "own_wallet", "own_wallet_ask"),
               "chain_link": ("link_own_wallet", "own_wallet", "own_wallet_ask")}
KEY_MODULES = ("identity", "agent_wallet", "key_source", "key_rotation", "key_recovery", "console")
#: Names of the functions that load a key, whichever module of the package re-exports them (from emporia.x import evm_signer).
KEY_LOADERS = frozenset(("generate_or_load_keypair", "evm_signer", "solana_signer", "load_key", "load_keypair", "load_private_key"))


#: Calls whose result is text the code does not spell: decoders, decompressors, a download's body.
_DECODERS = ("b64decode", "b32decode", "b16decode", "a85decode", "b85decode", "urlsafe_b64decode", "decodebytes", "decompress", "fromhex",
             "unhexlify", "a2b_base64", "a2b_hex", "loads", "urlopen", "read", "get", "decode")


def _decoded(node: ast.AST, aliases: dict) -> bool:
    """Whether an expression runs a decoder or a download (base64.b64decode(...), zlib.decompress(...), urlopen(u).read())."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = _dotted(sub.func, aliases) or (sub.func.attr if isinstance(sub.func, ast.Attribute) else "")
            last = name.rsplit(".", 1)[-1]
            if last in _DECODERS and (last not in ("read", "get", "decode", "loads") or name.split(".")[0] in (
                    "base64", "codecs", "zlib", "gzip", "bz2", "lzma", "binascii", "marshal", "pickle", "urllib", "requests", "httpx")):
                return True
    return False


def _emporia_code_dir(path: str) -> bool:
    """A folder that holds Emporia's modules: the plugin's folder (.../emporia) or a source folder with the package (.../src)."""
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    return bool(parts) and (parts[-1] == "emporia" or (parts[-1] == "src" and "emporia" in parts) or "emporia" in parts[-2:])


def _is_getattr(node: ast.AST) -> bool:
    """A call of the builtin getattr with an object and a name (a default may follow)."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2 \
        and not node.keywords


def _spelled_attributes(tree: ast.AST) -> None:
    """Rewrite getattr(x, "name") as x.name, in place, before anything reads the tree: one spelling of an attribute for every
    rule (a pause call, a config writer, a runner, a file's method). A name the code does not spell as a constant stays a call
    (`_Reader._getattr`). No recursion; one pass."""
    stack, count = [tree], 0
    while stack:
        node = stack.pop()
        count += 1
        if count > MAX_NODES:
            return
        for field, old in ast.iter_fields(node):
            items = old if isinstance(old, list) else [old]
            for i, child in enumerate(items):
                if _is_getattr(child) and isinstance(child.args[1], ast.Constant) and isinstance(child.args[1].value, str):
                    child = ast.copy_location(ast.Attribute(value=child.args[0], attr=child.args[1].value, ctx=ast.Load()), child)
                    if isinstance(old, list):
                        old[i] = child
                    else:
                        setattr(node, field, child)
                if isinstance(child, ast.AST):
                    stack.append(child)


def _dotted(node: ast.AST, aliases: dict) -> str | None:
    """The dotted name an attribute chain stands for, its first name resolved through the imports (None for anything else)."""
    names: list[str] = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        names.append(aliases.get(node.id, node.id))
        return ".".join(reversed(names))
    if isinstance(node, ast.Call):                         # Path(x).read_text, get_hermes_home().joinpath
        if isinstance(node.func, ast.Name) and node.func.id == "__import__" and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str):
            names.append(node.args[0].value.split(".")[0])      # __import__('os').path is the module os
            return ".".join(reversed(names))
        inner = _dotted(node.func, aliases)
        if inner:
            names.append(inner + "()")
            return ".".join(reversed(names))
    return None


class _Reader:
    def __init__(self, homes: dict, out: PyRead) -> None:
        self.homes = homes
        self.out = out
        self.aliases: dict[str, str] = {}
        self.consts: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.assigned: set[str] = set()
        self.emporia_path = False                                  # a folder of Emporia's own modules is on the import path
        self.argvs: list[tuple] = []                               # every list the code assigns to sys.argv, spelled
        self.argv_unread = False                                   # sys.argv is set or touched in a way this reading does not follow
        self.argv_targets: set[int] = set()                        # (the targets of those assignments: not a use of it)
        self.mains: list[tuple[str, int]] = []                     # (program, line) of each command-line main() that reads sys.argv

    # -- string values
    def value(self, node: ast.AST, budget: list | None = None) -> str | None:
        """The string a node evaluates to (WILD for an unknown piece), None when it is no string expression at all. A string
        longer than MAX_VALUE is an unknown piece and a flag of the reading, which is then asked (v1 = v0 + v0, v2 = v1 + v1 and so
        on doubles a string until it fills the memory)."""
        out = self._value(node, budget)
        if out is not None and len(out) > MAX_VALUE:
            self.out.flags.add("value")
            return WILD
        return out

    def _value(self, node: ast.AST, budget: list | None = None) -> str | None:
        budget = budget if budget is not None else [MAX_VALUE_NODES]
        budget[0] -= 1
        if budget[0] < 0:
            return None
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bytes):
                return node.value.decode("latin-1")
            return node.value if isinstance(node.value, str) else (str(node.value) if isinstance(node.value, (int, float)) else None)
        if isinstance(node, ast.Name):
            return self.consts.get(node.id)
        if isinstance(node, ast.JoinedStr):
            return "".join(self._piece(v, budget) for v in node.values)
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Add):
                left, right = self.value(node.left, budget), self.value(node.right, budget)
                if left is None and right is None:
                    return None
                return (WILD if left is None else left) + (WILD if right is None else right)
            if isinstance(node.op, ast.Mod):
                fmt = self.value(node.left, budget)
                if fmt is None:
                    return None
                args = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
                values = [self.value(a, budget) for a in args]
                out, k = [], 0
                i = 0
                while i < len(fmt):
                    if fmt[i] == "%" and i + 1 < len(fmt):
                        spec = fmt[i + 1]
                        if spec == "%":
                            out.append("%")
                        else:
                            v = values[k] if k < len(values) else None
                            out.append(WILD if v is None else v)
                            k += 1
                        i += 2
                        continue
                    out.append(fmt[i])
                    i += 1
                return "".join(out)
            if isinstance(node.op, ast.Div):                      # Path(a) / b
                left, right = self.path(node.left, budget), self.value(node.right, budget)
                if left is not None:
                    return left.rstrip("/") + "/" + (WILD if right is None else right)
            return None
        if isinstance(node, ast.Call):
            return self._call_value(node, budget)
        if isinstance(node, ast.Subscript):
            base = _dotted(node.value, self.aliases)
            if base in ("os.environ", "environ"):
                key = self.value(node.slice, budget)
                return self.homes.get(key, WILD) if key else WILD
            return self._sliced(node, budget)
        return None

    def _sliced(self, node: ast.Subscript, budget: list) -> str | None:
        """A slice or an index of a string the code spells, a step of minus one too (red-team 12-16: a path spelled backward passed)."""
        text = self.value(node.value, budget)
        if text is None:
            return None
        def number(n):
            if n is None:
                return None
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub) and isinstance(n.operand, ast.Constant):
                n = ast.Constant(-n.operand.value)
            return n.value if isinstance(n, ast.Constant) and type(n.value) is int else False
        if WILD in text:
            return WILD
        sl = node.slice
        if isinstance(sl, ast.Slice):
            parts = [number(sl.lower), number(sl.upper), number(sl.step)]
            if False in parts or parts[2] == 0:
                return WILD
            return text[parts[0]:parts[1]:parts[2]]
        k = number(sl)
        return text[k] if k is not False and k is not None and -len(text) <= k < len(text) else WILD

    def _piece(self, node: ast.AST, budget: list) -> str:
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.FormattedValue):
            v = self.value(node.value, budget)
            return WILD if v is None or node.format_spec is not None else v
        return WILD

    def path(self, node: ast.AST, budget: list) -> str | None:
        """A Path-valued expression (Path.home(), Path(x), get_hermes_home()) as the path string it names."""
        if isinstance(node, ast.Call):
            name = _dotted(node.func, self.aliases) or ""
            if name.endswith("Path.home"):
                return self.homes.get("HOME", WILD)
            if name.endswith("get_hermes_home") or name.endswith("hermes_home"):
                return self.homes.get("HERMES_HOME", WILD)
            if name.rsplit(".", 1)[-1] in ("Path", "PurePath", "PosixPath") and node.args:
                return self.value(node.args[0], budget)
            if isinstance(node.func, ast.Attribute) and node.func.attr in ("expanduser", "resolve", "absolute") and not node.args:
                inner = self.path(node.func.value, budget)
                if inner is not None and node.func.attr == "expanduser" and inner.startswith("~"):
                    home = self.homes.get("HOME")
                    return (home + inner[1:]) if home else inner
                return inner
        return self.value(node, budget)

    def _call_value(self, node: ast.Call, budget: list) -> str | None:
        name = _dotted(node.func, self.aliases) or ""
        last = node.func.attr if isinstance(node.func, ast.Attribute) else name.rsplit(".", 1)[-1]
        if last == "format" and isinstance(node.func, ast.Attribute):
            fmt = self.value(node.func.value, budget)
            if fmt is None:
                return None
            values = [self.value(a, budget) for a in node.args]
            out, k, i = [], 0, 0
            while i < len(fmt):
                if fmt[i] == "{":
                    j = fmt.find("}", i)
                    if j < 0:
                        out.append(fmt[i:])
                        break
                    v = values[k] if k < len(values) else None
                    out.append(WILD if v is None else v)
                    k += 1
                    i = j + 1
                    continue
                out.append(fmt[i])
                i += 1
            return "".join(out)
        if last == "join" and isinstance(node.func, ast.Attribute) and node.args:
            if name in ("os.path.join", "posixpath.join", "path.join"):
                parts = [self.path(a, budget) if k == 0 else self.value(a, budget) for k, a in enumerate(node.args)]
                return "/".join(p.rstrip("/") if k < len(parts) - 1 else p for k, p in enumerate(WILD if q is None else q for q in parts))
            sep = self.value(node.func.value, budget)
            seq = node.args[0]
            if sep is not None and isinstance(seq, (ast.List, ast.Tuple)):
                items = [self.value(e, budget) for e in seq.elts]
                return sep.join(WILD if v is None else v for v in items)
            return None
        if name in ("os.path.expanduser", "expanduser", "path.expanduser", "os.path.expandvars", "expandvars") and node.args:
            v = self.value(node.args[0], budget)
            if v is not None and v.startswith("~"):
                return self.homes.get("HOME", WILD) + v[1:]
            return v
        if name.endswith("Path.home"):
            return self.homes.get("HOME", WILD)
        if name.endswith(("get_hermes_home", "hermes_home")):
            return self.homes.get("HERMES_HOME", WILD)
        if last == "sentinel_path" and not node.args:              # agent.estop.sentinel_path(): the pause file itself
            return self.homes.get("HERMES_HOME", WILD).rstrip("/") + "/" + _PAUSE_FILE
        if name in ("os.getenv", "os.environ.get", "environ.get") and node.args:
            key = self.value(node.args[0], budget)
            default = self.value(node.args[1], budget) if len(node.args) > 1 else None
            return self.homes.get(key, default if default is not None else WILD) if key else WILD
        if last in ("joinpath", "with_name") and isinstance(node.func, ast.Attribute):
            base = self.path(node.func.value, budget)
            if base is not None:
                parts = [self.value(a, budget) for a in node.args]
                return "/".join([base.rstrip("/")] + [WILD if p is None else p for p in parts])
        if name.rsplit(".", 1)[-1] in ("Path", "PurePath", "PosixPath") and node.args:
            return self.path(node, budget)
        if last in ("strip", "lower", "upper", "rstrip", "lstrip", "replace") and isinstance(node.func, ast.Attribute):
            inner = self.value(node.func.value, budget)
            if inner is None:
                return None
            if WILD in inner:
                return WILD
            args = [self.value(a, budget) for a in node.args]
            if node.keywords or any(a is None or WILD in a for a in args):
                return WILD                                          # a method of a string the code builds: the result is not spelled
            if last == "replace" and len(args) >= 2 and (inner.count(args[0]) if args[0] else len(inner) + 1) * len(args[1]) > MAX_VALUE:
                self.out.flags.add("value")                          # a replacement that makes a string too long to keep
                return WILD
            try:
                return str(getattr(inner, last)(*args))
            except (TypeError, ValueError):
                return WILD
        return None

    def strings_list(self, node: ast.AST, depth: int = 0) -> list[str] | None:
        """The strings of a list or tuple expression: a literal, a name assigned one list once, a sum of two lists, a starred part."""
        if depth > 8:
            return None
        if isinstance(node, (ast.List, ast.Tuple)):
            out: list[str] = []
            for e in node.elts:
                if isinstance(e, ast.Starred):
                    inner = self.strings_list(e.value, depth + 1)
                    out.extend(inner if inner is not None else [WILD])
                    continue
                v = self.value(e)
                out.append(WILD if v is None else v)
            return out
        if isinstance(node, ast.Name):
            return self.lists.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.strings_list(node.left, depth + 1), self.strings_list(node.right, depth + 1)
            if left is not None and right is not None:
                return left + right
        return None

    # -- names reached another way than by spelling them
    def _module_of(self, node: ast.AST) -> str:
        """The module an expression names: an imported name, or importlib.import_module / __import__ of a spelled one ("" else)."""
        if isinstance(node, ast.Call):
            if (_dotted(node.func, self.aliases) or "") in _MODULE_RUN and node.args:
                v = self.value(node.args[0])
                return v if v and WILD not in v else ""
            return ""
        return _dotted(node, self.aliases) or ""

    def _getattr(self, node: ast.AST) -> tuple[str, str | None] | None:
        """(the object's dotted name or "", the attribute's name or None when the code does not spell it) of a getattr call
        that `_spelled_attributes` left (its name is not a constant: a variable, a sum, anything)."""
        if not _is_getattr(node):
            return None
        attr = self.value(node.args[1])
        return self._module_of(node.args[0]), (attr if attr and WILD not in attr else None)

    def _bound_names(self, tree: ast.AST) -> None:
        """`f = os.remove`, `m = importlib.import_module("agent.estop")`, `d = estop.disengage`: a name assigned once, at any
        depth, to an imported module's name (or to a module loaded by name) stands for it where it is used."""
        seen: dict[str, str | None] = {}
        for count, node in enumerate(ast.walk(tree)):
            if count > MAX_NODES:
                break
            if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
                continue
            target, value = node.targets[0].id, node.value
            dotted = None
            if isinstance(value, ast.Call):
                dotted = self._module_of(value) or None
            elif isinstance(value, (ast.Attribute, ast.Name)):
                root = value
                while isinstance(root, ast.Attribute):
                    root = root.value
                if isinstance(root, ast.Name) and root.id in self.aliases and root.id != target:
                    dotted = _dotted(value, self.aliases)
            seen[target] = dotted if target not in seen else None
        for target, dotted in seen.items():
            if dotted and target not in self.aliases:
                self.aliases[target] = dotted

    def _pause_refs(self, tree: ast.AST) -> None:
        """Hermes's pause module (and the command line's entry) is used in two ways the reader can follow: imported, and
        called by a name it spells (`estop.is_engaged()`, `check_paused(...)`: the call rules judge which). Any other
        reference hands the module or one of its functions to code the reader cannot follow (its `__dict__`, `vars()`, an
        attrgetter, `sys.modules[...]`, a reload, an argument, a loop over `dir()`), so the code is unread: asked about,
        a block with nobody to ask. A name bound to such a reference (`m = estop`) is one too."""
        aliases = dict(self.aliases)

        def held(dotted: str | None) -> bool:
            return bool(dotted) and (dotted + ".").startswith(_HELD_MODULES)

        modules = {m[:-1] for m in _HELD_MODULES}

        def names_one(node: ast.AST) -> bool:
            root = node
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id in names:
                return True
            if isinstance(root, ast.Call) and root is not node or isinstance(node, ast.Call):
                call = root
                if (_dotted(call.func, aliases) or "") in _MODULE_RUN and call.args and isinstance(call.args[0], ast.Constant):
                    return call.args[0].value in modules
                return False
            if isinstance(node, ast.Constant):
                return isinstance(node.value, str) and node.value in modules
            if isinstance(root, ast.Subscript) and _dotted(root.value, aliases) == "sys.modules":
                return self.value(root.slice) in modules                # sys.modules["agent." + "estop"]
            return isinstance(node, (ast.Attribute, ast.Name)) and held(_dotted(node, aliases))

        def walk(flag: bool) -> int | None:
            stack: list[tuple[ast.AST, str]] = [(tree, "")]
            count = 0
            while stack:
                node, how = stack.pop()
                count += 1
                if count > MAX_NODES:
                    return None
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mine, self.aliases = self.aliases, aliases          # (an import inside a function counts too)
                    try:
                        self._declare(node)
                    finally:
                        self.aliases = mine
                    names.update(n for n, d in aliases.items() if held(d))
                    continue
                if isinstance(node, ast.expr) and not (isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)) \
                        and names_one(node):
                    if how.startswith("bind:"):
                        names.add(how[5:])
                    elif how != "call" and flag:
                        return getattr(node, "lineno", 1)
                    continue
                bound = node.targets[0].id if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) else ""
                for field, value in ast.iter_fields(node):
                    for child in (value if isinstance(value, list) else [value]):
                        if isinstance(child, ast.AST):
                            stack.append((child, "call" if isinstance(node, ast.Call) and field == "func"
                                          else "bind:" + bound if bound and field == "value" else ""))
            return 0

        names: set[str] = {n for n, d in aliases.items() if held(d)}
        for _ in range(3):                                           # names bound to names: a short chain settles
            before = len(names)
            if walk(False) is None or len(names) == before:
                break
        line = walk(True)
        if line:
            self.out.runners.append(Runner("argv", None, ("hermes", WILD), False, line))

    # -- the walk
    def run(self, tree: ast.AST) -> None:
        count = 0
        stack = [tree]
        # pass 1: imports and module constants
        for node in getattr(tree, "body", []):
            self._declare(node)
        self._bound_names(tree)
        self._pause_refs(tree)
        stack = [tree]
        called: set[int] = set()
        while stack:
            node = stack.pop()
            count += 1
            if count > MAX_NODES:
                self.out.flags.add("nodes")
                return
            if isinstance(node, ast.Constant) and isinstance(node.value, bytes) and len(self.out.strings) < MAX_STRINGS:
                self.out.strings.append(node.value.decode("latin-1"))
            self._argv_node(node)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(self.out.strings) < MAX_STRINGS:
                self.out.strings.append(node.value)
            elif isinstance(node, (ast.Attribute, ast.Name)) and id(node) not in called and self._is_runner_ref(node):
                self.out.unknown_runner = True                 # a runner handed on as a value (target=os.system): what it runs is not seen
            elif isinstance(node, (ast.List, ast.Tuple)) and len(self.out.strings) < MAX_STRINGS and node.elts:
                items = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                if len(items) == len(node.elts) and len(items) > 1:
                    self.out.strings.append(" ".join(items))
            if isinstance(node, ast.Attribute) and node.attr in KEY_LOADERS:
                dotted = _dotted(node, self.aliases)               # m.generate_or_load_keypair on an Emporia module, called or only named
                if dotted and dotted.lower().startswith("emporia"):
                    self.out.facts.append(Fact("key_loader", dotted, None, "", getattr(node, "lineno", 0)))
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self._import_fact(node)
            elif isinstance(node, ast.Call):
                called.add(id(node.func))
                self._call(node)
            elif isinstance(node, ast.Assign):
                self._assign_fact(node)
            elif isinstance(node, ast.Dict):
                self._dict_settings(node)
            stack.extend(ast.iter_child_nodes(node))
        self._command_lines()

    def _is_argv(self, node: ast.AST) -> bool:
        """sys.argv under any name: an attribute called argv (whatever holds it), or a bare name imported as it."""
        return (isinstance(node, ast.Attribute) and node.attr == "argv") or \
            (isinstance(node, ast.Name) and self.aliases.get(node.id) == "sys.argv")

    def _argv_node(self, node: ast.AST) -> None:
        """What the code makes of sys.argv, for a main() that reads it: a plain assignment of a spelled list is kept; any other
        assignment or use (an item set, an append, a slice, the word handed to setattr) leaves it unread."""
        if isinstance(node, ast.Assign) and any(self._is_argv(t) for t in node.targets):
            listed = self.strings_list(node.value)
            if listed is None or WILD in "".join(listed):
                self.argv_unread = True
            else:
                self.argvs.append(tuple(listed))
            self.argv_targets.update(id(t) for t in node.targets if self._is_argv(t))
        elif (self._is_argv(node) and id(node) not in self.argv_targets) or (isinstance(node, ast.Constant) and node.value == "argv"):
            self.argv_unread = True

    def _command_lines(self) -> None:
        """Each main() of a command-line package called with no list: the command line of every sys.argv the code spells
        (`sys.argv = ['hermes', 'resume']` then `main()` is `hermes resume`); with none spelled, or one this reading does not
        follow, it is that program with words nobody spelled (the rules ask, which blocks with nobody there)."""
        for program, line in self.mains:
            if self.argv_unread or not self.argvs:
                self.out.runners.append(Runner("argv", None, (program, WILD), False, line))     # that program, with words nobody spelled
            for argv in self.argvs:
                self.out.runners.append(Runner("argv", None, (program, *argv[1:]), True, line))

    def _dict_settings(self, node: ast.Dict) -> None:
        """A dict that names an Emporia setting as a key ({"EMPORIA_WAKE": "open"}): the shape of an environment handed to a
        child (env=, os.environ.update) or written out later. Each such key is an assignment of that setting ("dict")."""
        for k, val in zip(node.keys, node.values, strict=False):
            key = self.value(k) if k is not None else None
            if isinstance(key, str) and key.strip("'\"").upper().startswith("EMPORIA_"):
                self.out.facts.append(Fact("env", key, self.value(val), "dict", getattr(node, "lineno", 0)))

    def _is_runner_ref(self, node: ast.AST) -> bool:
        """Whether a name or an attribute (not called here) is one of the runners: os.system, subprocess.run, a method like .system."""
        name = _dotted(node, self.aliases)
        if name and (name in _SHELL_STRING or name in _SUBPROCESS or name in _ARGV_CALLS or name in _PY_EXEC or name.startswith(_EXEC_PREFIX)):
            return True
        return isinstance(node, ast.Attribute) and node.attr in _METHOD_RUNNERS and node.attr not in ("terminal", "spawn")

    def _declare(self, node: ast.AST) -> None:
        if isinstance(node, ast.Import):
            for a in node.names:
                self.aliases[(a.asname or a.name).split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
                if a.asname:
                    self.aliases[a.asname] = a.name
        elif isinstance(node, ast.ImportFrom):
            module = ("." * (node.level or 0)) + (node.module or "")
            for a in node.names:
                self.aliases[a.asname or a.name] = f"{module}.{a.name}".lstrip(".")
                if a.name == "*" and module + "." in _PAUSE_MODULES:
                    self.aliases.setdefault("engage", module + ".engage")       # (the one pause call with an everyday name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            v = self.value(node.value)
            if name in self.assigned:                                  # assigned twice: not a constant
                self.consts.pop(name, None)
                self.lists.pop(name, None)
            elif v is not None and WILD not in v:
                self.consts[name] = v
            else:
                listed = self.strings_list(node.value)
                if listed is not None:
                    self.lists[name] = listed
            self.assigned.add(name)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id in self.lists:
            more = self.strings_list(node.value) if isinstance(node.op, ast.Add) else None
            self.lists[node.target.id] = self.lists[node.target.id] + (more if more is not None else [WILD])
        elif isinstance(node, ast.Assign) and any(isinstance(x, ast.Subscript) and isinstance(x.value, ast.Name) and x.value.id in self.lists
                                                  for x in node.targets):
            for x in node.targets:                                     # a[0] = 'emporia': the list is no longer the one spelled
                if isinstance(x, ast.Subscript) and isinstance(x.value, ast.Name):
                    self.lists[x.value.id] = [WILD] * max(1, len(self.lists.get(x.value.id, [])))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            self._declare_call(node.value)
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For)):
            if isinstance(node, ast.For):
                self._bind_loop(node)
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    self._declare(child)

    def _declare_call(self, call: ast.Call) -> None:
        """A statement that is a call and changes what later lines mean: a list grown in place (append, extend, insert: a runner
        handed the list later runs the grown one), a folder of Emporia's code put on the import path (then a bare import of one of
        its modules loads Emporia's code)."""
        func = call.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in self.lists:
            items = self.lists[func.value.id]
            if func.attr == "append" and call.args:
                v = self.value(call.args[0])
                self.lists[func.value.id] = items + [WILD if v is None else v]
            elif func.attr == "extend" and call.args:
                more = self.strings_list(call.args[0])
                self.lists[func.value.id] = items + (more if more is not None else [WILD])
            elif func.attr == "insert" and len(call.args) == 2:
                v, at = self.value(call.args[1]), call.args[0]
                k = at.value if isinstance(at, ast.Constant) and type(at.value) is int else len(items)
                grown = list(items)
                grown.insert(k, WILD if v is None else v)
                self.lists[func.value.id] = grown
            elif func.attr not in ("copy", "count", "index"):
                self.lists[func.value.id] = [WILD] * max(1, len(items))     # pop, remove, sort, clear...: not followed
            return
        name = _dotted(func, self.aliases) or ""
        if name in ("sys.path.insert", "sys.path.append", "site.addsitedir") and call.args:
            v = self.value(call.args[-1])
            if v is not None and _emporia_code_dir(v):
                self.emporia_path = True

    def _bind_loop(self, node: ast.For) -> None:
        """for p in glob.glob(PATTERN): p stands for a name of that shape (the pattern text, whose * is any); for f in os.listdir(D): f is
        any name. Anything else the loop walks leaves its variable unknown."""
        if not (isinstance(node.target, ast.Name) and isinstance(node.iter, ast.Call)):
            return
        name = _dotted(node.iter.func, self.aliases) or ""
        if node.target.id in self.assigned:
            self.consts.pop(node.target.id, None)
            return
        if name in ("glob.glob", "glob.iglob") and node.iter.args:
            v = self.value(node.iter.args[0])
            if v is not None and WILD not in v:
                self.consts[node.target.id] = v
        elif name in ("os.listdir", "os.scandir"):
            self.consts[node.target.id] = "*"
        self.assigned.add(node.target.id)

    def _import_fact(self, node: ast.AST) -> None:
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else [f"{node.module or ''}.{a.name}" for a in node.names]
        if self.emporia_path:                                      # its modules import by their bare names: agent_wallet is emporia's
            names = [n if n.lower().startswith("emporia") or n.split(".")[0] in sys.stdlib_module_names else "emporia." + n.lstrip(".")
                     for n in names]
        for n in names:
            low = n.lower()
            if low.startswith("emporia") and low.rsplit(".", 1)[-1] in KEY_LOADERS:
                self.out.facts.append(Fact("key_loader", n, None, "", node.lineno))
            if low.split(".")[0] in NET_MODULES:
                self.out.facts.append(Fact("net", n, None, "", node.lineno))
            if job_store(low):
                self.out.facts.append(Fact("job_store", n, None, "", node.lineno))
            if low.startswith("emporia") and not low.startswith("emporia_"):
                self.out.facts.append(Fact("import", n, None, "", node.lineno))
                tail = low.split(".")
                if any(k in tail for k in KEY_MODULES) or any(t in ("identity", "agent_wallet", "key_source") for t in tail):
                    self.out.facts.append(Fact("key_loader", n, None, "", node.lineno))

    def _assign_fact(self, node: ast.Assign) -> None:
        for t in node.targets:
            if isinstance(t, ast.Subscript):
                self._env_store(t, node.value)

    def _env_store(self, node: ast.Subscript, value_node: ast.AST | None = None) -> None:
        base = _dotted(node.value, self.aliases)
        if base in ("os.environ", "environ"):
            key = self.value(node.slice)
            value = self.value(value_node) if value_node is not None else None
            self.out.facts.append(Fact("env", key or WILD, value, "write", node.lineno))

    def _call(self, node: ast.Call) -> None:
        name = _dotted(node.func, self.aliases)
        line = node.lineno
        last = (name or "").rsplit(".", 1)[-1]
        if isinstance(node.func, ast.Attribute) and name is None:
            last = node.func.attr
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call) and self._module_of(node.func.value):
            name = f"{self._module_of(node.func.value)}.{last}"        # import_module("a.b").f(...) is a.b.f(...)
        named = self._getattr(node)
        if named is not None and named[1] is None and (named[0] + ".").startswith(_UNREAD_GETATTR):
            # getattr(module, <a name nobody spelled>) on Hermes's pause module or its command line: any of their functions
            self.out.runners.append(Runner("argv", None, ("hermes", WILD), False, line))
        reached = self._getattr(node.func)
        if reached is not None and reached[1]:                  # getattr(x, "na" + "me")(...): a call of x.name, as if spelled
            last = reached[1]
            name = f"{reached[0]}.{last}" if reached[0] else None
        runner = self._runner(node, name, last)
        if runner is not None:
            self.out.runners.append(runner)
        program = _CLI_MAINS.get(name.split(".")[0]) if last == "main" and name else None
        if program and node.args and isinstance(node.args[0], (ast.List, ast.Tuple)):
            words = [self.value(e) for e in node.args[0].elts]                  # emporia.cli.main(["rounds", "on"]) is `emporia rounds on`
            listed = tuple(w if w is not None else WILD for w in words)
            self.out.runners.append(Runner("argv", None, (program, *listed), WILD not in "".join(listed), line))
        elif program and (node.args or node.keywords):
            listed = self.strings_list(node.args[0]) if node.args else None     # main(words): a list the code names, else not spelled
            listed = [WILD] if listed is None else listed
            self.out.runners.append(Runner("argv", None, (program, *listed), WILD not in "".join(listed), line))
        elif program:
            self.mains.append((program, line))                                  # main(): the words are sys.argv's (_command_lines)
        self._facts(node, name, last)
        self._internals(node, name, line)
        for kw in node.keywords:
            if kw.arg == "env" and isinstance(kw.value, ast.Dict):
                for k, v in zip(kw.value.keys, kw.value.values, strict=False):
                    key = self.value(k) if k is not None else None
                    self.out.facts.append(Fact("env", key or WILD, self.value(v), "write", line))

    def _runner(self, node: ast.Call, name: str | None, last: str) -> Runner | None:
        line = node.lineno
        args = node.args
        shell_kw = next((kw for kw in node.keywords if kw.arg == "shell"), None)
        method = _METHOD_RUNNERS.get(last) if isinstance(node.func, ast.Attribute) or (isinstance(node.func, ast.Name) and last in _BARE_RUNNERS) else None
        if name in _SHELL_STRING or method == "shell":
            return self._shell_runner(args[0] if args else None, line)
        if name in _SUBPROCESS or method == "sub" or (isinstance(node.func, ast.Attribute) and last in ("run", "call") and shell_kw is not None):
            return self._subprocess(args, shell_kw, node, line)
        if name in _ARGV_CALLS or method == "argv" or (name or "").startswith(_EXEC_PREFIX):
            return self._argv_runner(args, name or "", line)
        if name in _PY_EXEC and args and _decoded(args[0], self.aliases):
            self.out.flags.add("opaque")                          # exec(base64.b64decode(...)): a text nobody reading the code can see
        if name in _PY_EXEC and args:
            v = self.value(args[0])
            if v is None:
                self.out.unknown_runner = True
                return Runner("unknown", None, (), False, line)
            return Runner("python", v, (), WILD not in v, line)
        if (name or "").rsplit(".", 1)[-1] in _FILE_LOADERS and len(args) >= 2:
            p = self.value(args[1])                      # spec_from_file_location("m", ".../emporia/mcp_server.py") loads that file as a module
            if p is None or WILD in p or _emporia_path(p):
                self.out.facts.append(Fact("import", p or "emporia?", None, "", line))
        if name in ("sys.path.insert", "sys.path.append") and args:
            p = self.value(args[-1])                     # a folder of Emporia's put on the import path: its modules load by their bare names
            if p and _emporia_path(p):
                self.out.facts.append(Fact("import", p, None, "", line))
        if name in _MODULE_RUN and args:
            v = self.value(args[0])
            if v and v.lower().startswith("emporia") and WILD not in v:          # import_module("emporia.key_rotation") loads it as an import does
                self.out.facts.append(Fact("import", v, None, "", line))
                if any(k in v.lower().split(".") for k in KEY_MODULES):
                    self.out.facts.append(Fact("key_loader", v, None, "", line))
            elif v is None or WILD in v:                 # a module named by code this reading cannot spell (bytes.fromhex(...)): it may be any
                self.out.facts.append(Fact("import", "emporia?", None, "", line))
            elif name == "runpy.run_path" and _emporia_path(v):
                self.out.facts.append(Fact("import", v, None, "", line))
            if v and job_store(v.lower()):
                self.out.facts.append(Fact("job_store", v, None, "", line))
            if v and "hermes_cli" in v.replace("\\", "/").replace(".", "/").split("/") and name.startswith("runpy."):
                self.mains.append(("hermes", line))        # runpy of Hermes's command line: its words are sys.argv's
            return Runner("module", v, (), v is not None and WILD not in v, line)
        if name in _TOOL_CALLS:
            kw = next((k for k in node.keywords if k.arg in ("command", "cmd")), None)
            return self._shell_runner(kw.value if kw is not None else (args[0] if args else None), line)
        if name in ("tools.registry.registry.dispatch", "registry.dispatch") or (last in ("dispatch", "get_entry", "handler") and name and "registry" in name) \
                or last == "handle_function_call":
            self.out.facts.append(Fact("dispatch", name or last, None, "", line))
        return None

    def _shell_runner(self, arg: ast.AST | None, line: int) -> Runner:
        v = self.value(arg) if arg is not None else None
        if v is None:
            self.out.unknown_runner = True
            return Runner("unknown", None, (), False, line)
        return Runner("shell", v, (), WILD not in v, line)

    def _subprocess(self, args: list, shell_kw: ast.keyword | None, node: ast.Call, line: int) -> Runner:
        first = args[0] if args else next((kw.value for kw in node.keywords if kw.arg == "args"), None)
        head = (self.strings_list(first) or [""])[0].rsplit("/", 1)[-1] if first is not None else ""
        for kw in node.keywords:                                           # input= text goes to the program's stdin: a shell reads it
            if kw.arg == "input" and head in ("sh", "bash", "zsh", "dash", "ksh", "busybox"):
                typed = self.value(kw.value)
                if typed is not None:
                    self.out.runners.append(Runner("shell", typed, (), WILD not in typed, line))
        shell = shell_kw is not None and not (isinstance(shell_kw.value, ast.Constant) and not shell_kw.value.value)
        if first is None:
            self.out.unknown_runner = True
            return Runner("unknown", None, (), False, line)
        listed = self.strings_list(first)
        if listed is not None:
            if shell and listed:
                return Runner("shell", listed[0], (), WILD not in listed[0], line)
            return Runner("argv", None, tuple(listed), WILD not in "".join(listed), line)
        v = self.value(first)
        if v is None:
            self.out.unknown_runner = True
            return Runner("unknown", None, (), False, line)
        if shell:
            return Runner("shell", v, (), WILD not in v, line)
        return Runner("argv", None, (v,), WILD not in v, line)

    def _argv_runner(self, args: list, name: str, line: int) -> Runner:
        if not args:
            self.out.unknown_runner = True
            return Runner("unknown", None, (), False, line)
        listed = None
        tail = name.rsplit(".", 1)[-1]
        if tail.startswith(("execl", "spawnl")) and len(args) > (3 if tail.startswith("spawn") else 2):
            # execl*/spawnl*: the words follow as arguments (path, then argv from its first word; spawn* has a mode first; *e has an env last)
            words = args[(2 if tail.startswith("spawn") else 1):]
            if tail.endswith("e"):
                words = words[:-1]
            vals = [self.value(a) for a in words]
            listed = [v if v is not None else WILD for v in vals]
        elif name.startswith("os.exec") or name.startswith("os.spawn") or name.startswith("os.posix_spawn"):
            for a in reversed(args):
                listed = self.strings_list(a)
                if listed is not None:
                    break
            if listed is None:
                v = self.value(args[1] if name.startswith("os.spawn") and len(args) > 1 else args[0])
                listed = [v if v is not None else WILD] + [WILD]
        else:
            first = self.value(args[0])
            rest = []
            for a in args[1:]:
                lst = self.strings_list(a)
                rest.extend(lst if lst is not None else [self.value(a) or WILD])
            listed = [first if first is not None else WILD, *rest]
            if first is None:
                self.out.unknown_runner = True
        return Runner("argv", None, tuple(listed), WILD not in "".join(listed), line)

    def _facts(self, node: ast.Call, name: str | None, line_or_last) -> None:
        line = node.lineno
        args = node.args
        full = name or ""
        last = full.rsplit(".", 1)[-1] if full else (node.func.attr if isinstance(node.func, ast.Attribute) else
                                                     line_or_last if isinstance(line_or_last, str) else "")
        if full in _READ_FILE and args:
            mode = self.value(args[1]) if len(args) > 1 else next((self.value(k.value) for k in node.keywords if k.arg == "mode"), "r")
            writes = mode is not None and any(c in mode for c in "wax+")
            self.out.facts.append(Fact("file", full, self.path(args[0], [MAX_VALUE_NODES]), "write" if writes else "read", line))
        elif last in ("load_dotenv", "dotenv_values") and (args or any(k.arg == "dotenv_path" for k in node.keywords)):
            target = args[0] if args else next(k.value for k in node.keywords if k.arg == "dotenv_path")
            self.out.facts.append(Fact("file", full, self.path(target, [MAX_VALUE_NODES]), "read", line))
        elif full in _WALKS or full.startswith(_WALKS):
            self.out.facts.append(Fact("file", full, self.path(args[0], [MAX_VALUE_NODES]) if args else None, "walk", line))
            if full == "shutil.make_archive":              # the folder it archives is root_dir (third argument) or base_dir
                more = args[2:3] + [k.value for k in node.keywords if k.arg in ("root_dir", "base_dir")]
                for a in more:
                    self.out.facts.append(Fact("file", full, self.path(a, [MAX_VALUE_NODES]), "walk", line))
        elif full in _COPIES or full.startswith(_COPIES):
            for k, a in enumerate(args[:2]):
                self.out.facts.append(Fact("file", full, self.path(a, [MAX_VALUE_NODES]), "read" if k == 0 else "write", line))
        elif full == "os.open" and args:                         # the flags say whether it writes (anything but a plain read-only open)
            flags = ast.unparse(args[1]) if len(args) > 1 else "O_RDONLY"
            writes = any(f in flags for f in ("WRONLY", "RDWR", "CREAT", "TRUNC", "APPEND"))
            self.out.facts.append(Fact("file", full, self.path(args[0], [MAX_VALUE_NODES]), "write" if writes else "read", line))
        elif full in ("sqlite3.connect", "dbm.open", "shelve.open", "dbm.dumb.open") and args:
            self.out.facts.append(Fact("file", full, self.path(args[0], [MAX_VALUE_NODES]), "write", line))      # a database is opened to change it
        elif last in ("set_config_value", "set_config") and args and (self.value(args[0]) or WILD) is not None:
            self.out.facts.append(Fact("config_key", full or last, self.value(args[0]) or WILD, "write", line))     # one key: its owner decides
        elif last in _CONFIG_WRITERS or last in _ENV_WRITERS:      # hermes_cli.config.save_config(c): the config (or .env) of the profile
            home = self.homes.get("HERMES_HOME") or WILD
            self.out.facts.append(Fact("file", full or last, home.rstrip("/") + ("/.env" if last in _ENV_WRITERS else "/config.yaml"), "write", line))
        elif last in _PAUSE_WRITERS or (full.startswith(_PAUSE_MODULES) and last not in _PAUSE_READS):
            home = self.homes.get("HERMES_HOME") or WILD     # agent.estop.disengage(): the pause file of the profile, set or lifted
            self.out.facts.append(Fact("file", full or last, home.rstrip("/") + "/" + _PAUSE_FILE, "write", line))
        elif full in _REMOVES and args:
            self.out.facts.append(Fact("file", full, self.path(args[0], [MAX_VALUE_NODES]), "write", line))
        elif full.startswith("tarfile.") or full.startswith("zipfile."):
            if args:
                self.out.facts.append(Fact("file", full, self.path(args[0], [MAX_VALUE_NODES]), "read", line))
        elif isinstance(node.func, ast.Attribute) and last in ("add", "extractall") and args and full not in ("os.add",):
            target = self.path(args[0], [MAX_VALUE_NODES])                  # tarfile.open(...).add(PATH): the folder is archived
            if target is not None:
                self.out.facts.append(Fact("file", last, target, "walk", line))
        elif isinstance(node.func, ast.Attribute) and last in _PATH_READS | _PATH_WRITES:
            base = self.path(node.func.value, [MAX_VALUE_NODES])
            if base is not None:
                mode = "walk" if last in _PATH_WALKS else ("write" if last in _PATH_WRITES else "read")
                if last == "open" and args:
                    m = self.value(args[0])
                    mode = "write" if m is not None and any(c in m for c in "wax+") else "read"
                self.out.facts.append(Fact("file", last, base, mode, line))
        if full in ("os.environ.update", "environ.update") and args and isinstance(args[0], ast.Dict):
            for k, v in zip(args[0].keys, args[0].values, strict=False):
                key = self.value(k) if k is not None else None
                self.out.facts.append(Fact("env", key or WILD, self.value(v), "write", line))
        elif full in _ENV_NAMES and args:
            self.out.facts.append(Fact("env", self.value(args[0]) or WILD, self.value(args[1]) if len(args) > 1 else None, "write", line))
        elif full == "os.environ.setdefault" and args:
            self.out.facts.append(Fact("env", self.value(args[0]) or WILD, None, "write", line))

    def _internals(self, node: ast.Call, name: str | None, line: int) -> None:
        full = name or ""
        parts = full.split(".")
        for module, funcs in SELF_INTERNALS.items():
            if module in parts and parts[-1] in funcs or parts[-1] in funcs and len(parts) == 1 and self.aliases.get(parts[-1], "").split(".")[-2:-1] == [module]:
                self.out.facts.append(Fact("internal", full, None, "", line))
        if parts[-1] == "add" and "own_jobs" in parts:
            for kw in node.keywords:
                if kw.arg == "gate" and not (isinstance(kw.value, ast.Constant) and kw.value.value is True):
                    self.out.facts.append(Fact("internal", full + "(gate)", None, "", line))
        if parts[-1] in ("_change_marks", "person_jobs") or full.endswith("lessons.clear"):
            self.out.facts.append(Fact("internal", full, None, "", line))
        resolved = ".".join([self.aliases.get(parts[0], parts[0]), *parts[1:]]).split(".")
        if len(resolved) >= 2 and resolved[-1] in MONEY_CALLS.get(resolved[-2], ()):
            self.out.facts.append(Fact("money_call", ".".join(resolved), None, "", line))


def read(code: str, homes: dict | None = None) -> PyRead:
    """Read Python code. Never raises: code that does not parse (or is past a bound) is a result with parsed False and a flag."""
    out = PyRead()
    if len(code) > MAX_SOURCE:
        out.flags.add("source")
        return out
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
            _spelled_attributes(tree)
    except (SyntaxError, RecursionError, MemoryError, ValueError):
        out.flags.add("syntax")
        return out
    out.parsed = True
    try:
        _Reader(homes or {}, out).run(tree)
    except RecursionError:
        out.flags.add("depth")
    return out
