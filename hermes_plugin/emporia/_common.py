"""What the plugin's modules share: one home for the profile-scoped setting read, the Hermes home, and the
tool names more than one guard names. (The hook wrapper is `verdict.safe_hook`.) Imports nothing from Emporia and nothing from the rest of the plugin: it is
loaded as a package module or, in tests and by the dashboard, as a bare file.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

try:
    from . import profile_paths
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("emporia_profile_paths", Path(__file__).with_name("profile_paths.py"))
    profile_paths = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(profile_paths)
#: This folder's `host.py`, the Hermes reads; None in a package without one, whose entry hands in its own.
host = profile_paths.host

#: Hermes 0.23 names an MCP server's tools mcp__<server>__<tool>; the double underscore keeps a server named
#: emporia_x out.
TOOL_PREFIX = "mcp__emporia__"
#: Set to 1 in the environment of what an agent's own tools start (`register`); `emporia.person` reads it.
AGENT_MARK = "EMPORIA_AGENT_TOOL"
#: Hermes's tool for a background process (tools/process_registry.py): its `data` (action write/submit) is typed
#: into the process's stdin, so it is a command like any other.
PROCESS_TOOLS = frozenset({"process_manage", "process"})
#: The file-writing tools (Hermes's and the common editors'): what they write is judged like a command.
FILE_WRITE_TOOLS = frozenset({"write_file", "patch", "edit_file", "create_file", "write", "edit", "str_replace_editor"})


def setting(name: str) -> str:
    """A profile setting, read the way Hermes scopes them (the gateway may serve several profiles; this
    profile's value), else the process environment. Never the .env file itself. Read from `agent.secret_scope` (`host.get_secret`), not through
    `gateway.platforms`, whose import loads Hermes's whole gateway: a guard asks this inside its first hook call."""
    try:
        value = host.get_secret(name, "")
    except Exception:  # noqa: BLE001 — no Hermes, or no profile bound to this call (Hermes raises): the environment is it
        value = None
    return str(value if value is not None else os.environ.get(name, "")).strip()


def yaml_loader():
    """A safe YAML loader, in the order the key guard's config rule reads: ruamel.yaml (the parser Hermes itself uses),
    else PyYAML, else None (the caller treats that as unknown and fails closed)."""
    try:
        from ruamel.yaml import YAML
    except ImportError:
        pass
    else:
        return YAML(typ="safe", pure=True).load
    try:
        import yaml
    except ImportError:
        return None
    return yaml.safe_load


def server_prefix_of(name) -> str:
    """The tool prefix Hermes gives an MCP server of this name (`tools/mcp/schema.py`: every character outside
    [A-Za-z0-9_] becomes `_`), lowercased."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_]", "_", str(name or "")).lower() + "__"


def takes_own_prefix(name) -> bool:
    """Whether an MCP server of this name would get tools that start with Emporia's prefix: `emporia` itself and any
    lookalike (`emporia-`, `emporia.`, `emporia__fs`, `Emporia`). The key guard keeps a pinned copy
    (`guard_connections`), held equal by a test."""
    return server_prefix_of(name).startswith(TOOL_PREFIX)


_CONFIG_CACHE: dict[str, tuple[tuple, Any]] = {}
_RACY_NS = 2_000_000_000


def profile_config(config: Path | None = None) -> dict | None:
    """The profile's config.yaml as a dict (read with `yaml_loader`, cached on the file's mtime and size), or None when
    it cannot be read: no file, over 1 MB, not a mapping, a parse error, no YAML parser. Read-only; never a `.env`."""
    try:
        config = config or home() / "config.yaml"
        st = config.stat()
        stamp = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        key = str(config)
        hit = _CONFIG_CACHE.get(key)
        # A coarse clock stamps two quick rewrites alike: a file changed in the last 2 s is read again (int-218 S-4).
        if hit and hit[0] == stamp and time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns) > _RACY_NS:
            return hit[1]
        doc = None
        load = yaml_loader()
        if load is not None and st.st_size <= 1_000_000:
            parsed = load(config.read_text(encoding="utf-8"))
            doc = parsed if isinstance(parsed, dict) else None
        if doc is not None:                          # a failed parse is not kept: the next call reads again
            if len(_CONFIG_CACHE) > 64:
                _CONFIG_CACHE.clear()
            _CONFIG_CACHE[key] = (stamp, doc)
        return doc
    except Exception:  # noqa: BLE001 — anything unreadable: unknown (the callers fail closed)
        return None


def _own_server_alone(config: Path) -> bool:
    """True when the profile's `mcp_servers` holds exactly one server that takes Emporia's prefix and its key is
    exactly `emporia`. Unreadable, no parser, no `mcp_servers`: False."""
    doc = profile_config(config)
    servers = doc.get("mcp_servers") if isinstance(doc, dict) else None
    return isinstance(servers, dict) and [k for k in servers if takes_own_prefix(k)] == ["emporia"]


def is_own_tool(name) -> bool:
    """Whether a tool name is Emporia's own MCP server's tool. The prefix alone is not enough: Hermes sanitizes a
    server's name, so another server (`emporia-`, `emporia__fs`) gets the same prefix. It counts only when this
    profile's config.yaml configures exactly one server with that prefix and it is the one named `emporia`; any
    collision, no config, or no YAML parser means no tool is Emporia's (fail closed). MCP servers that plugins ship
    (not in config.yaml; `hermes_cli.plugins.get_portable_mcp_server_names_nowait`, read, never written) count in
    the collision check too. A Hermes without that call, or a call that raises, is a collision (no tool is Emporia's until
    it answers); with no Hermes at all the config check stands alone."""
    if not (isinstance(name, str) and name.startswith(TOOL_PREFIX)):
        return False
    try:
        config = home() / "config.yaml"
    except profile_paths.WrongProfile:               # no profile to ask: no tool is Emporia's (fail closed)
        return False
    return _own_server_alone(config) and not _plugin_server_collides()


def _plugin_server_collides() -> bool:
    """Whether a plugin ships an MCP server that takes Emporia's prefix. Emporia's own server lives in config.yaml
    (`hermes emporia setup`), so a plugin-shipped one with that prefix is somebody else's."""
    try:
        get_portable_mcp_server_names_nowait = host.portable_mcp_names_reader()
    except ModuleNotFoundError as exc: # no Hermes here: no plugin of it ships a server, and the config check stands alone
        return exc.name not in ("hermes_cli", "hermes_cli.plugins")
    except ImportError:                # a Hermes without this call: nobody can say who ships a server, so none is Emporia's
        return True
    try:
        names = get_portable_mcp_server_names_nowait()
        return any(takes_own_prefix(n) for n in names)
    except Exception:  # noqa: BLE001 — the call exists and failed: nobody can say who ships a server, so none is Emporia's
        return True


def profile_flag(at: Path | None = None) -> str:
    """How a `hermes` command names the profile at `at` (this one by default): "-p NAME ", "" for the default profile."""
    name = profile_paths.of(at or home()).name
    return "" if name == "default" else f"-p {name} "


#: A provider of the home, for a host that is not Hermes (the neutral guard entry sets it): `HOME()` answers a folder, and every
#: place lookup of the guards asks it first. Unset (Hermes's own hook), `home()` is what it always was.
HOME: Any = None


def home() -> Path:
    """The Hermes home this call is for: `profile_paths.active()` (Hermes scopes it per profile and per request). Never
    `~/.hermes`: with no Hermes home it stops (WrongProfile). Reading the root profile is fine; writing it is not
    (`make_folder`)."""
    if HOME is not None:
        return Path(HOME())
    found = profile_paths.active()
    if found is None:
        raise profile_paths.WrongProfile("No Hermes profile is active for this call (HERMES_HOME is unset).")
    return found.path


def _home_or_empty() -> str:
    try:
        return str(home())
    except Exception:  # noqa: BLE001 — no profile to name: the caller falls back to the process folder
        return ""


def _usable(path: str) -> bool:
    """Hermes's own test (`terminal_backends/local.py` `_cwd_usable`): a directory this process can enter."""
    return os.path.isdir(path) and os.access(path, os.X_OK)


def existing_folder(path: str) -> str:
    """The folder a command recorded for `path` really runs in: Hermes's local backend (`_resolve_safe_cwd`) runs in `path` when it
    can be entered, else in its nearest enterable parent (a folder an earlier call removed is the common case), else in the
    temporary folder, and keeps the old record. The guard reads relative words where the command runs, so it takes the same
    steps, then the real path (a folder that is a link into a profile is that profile's). Any read that raises is not known:
    the profile home."""
    try:
        found = path
        if not _usable(found):
            parent = os.path.dirname(found) if found else ""
            while parent and not _usable(parent):
                above = os.path.dirname(parent)
                if above == parent:
                    parent = tempfile.gettempdir()
                    break
                parent = above
            found = parent or tempfile.gettempdir()
        return os.path.realpath(found)
    except (OSError, ValueError):  # a read racing a change, or an odd path: unknown, so the profile home
        return _home_or_empty()


def call_folder(workdir: str = "", task_id: str = "", tool: str = "") -> str:
    """The folder Hermes will run a call in, as the guards must read its relative paths and globs ("" = the guard
    process's own folder, which is also what Hermes uses when it is not loaded). The order is Hermes's own
    (`tools/terminal_tool.py` `_resolve_command_cwd` and `_plan_exec`, `file_tools.py`): an explicit `workdir` (a
    relative one from the folder the call would otherwise run in, as Hermes's local backend joins it), then the
    session's recorded folder (`tool_session_cwd(task_id)`, the last `cd` of an earlier call), then the task's `cwd`
    override, then the configured terminal folder (`TERMINAL_CWD` / `terminal.cwd`). Hermes's module is only looked up
    in `sys.modules`, never imported (`host.loaded_terminal_tool`). A folder that is gone runs in its nearest enterable parent (`existing_folder`); code
    execution runs in the next rung that exists instead (`code_execution_env._child_cwd_ladder`: the process's own folder
    last), which this cannot name, so a gone folder there is the profile home. A read that raises, or a container or remote
    backend (its folders are not this host's), is not known: the profile home is returned, so a relative path or glob counts
    as possibly inside it."""
    if workdir:
        return _workdir_folders(workdir, lambda: call_folder("", task_id, tool))[0]
    tt = host.loaded_terminal_tool()
    if tt is None:
        return ""
    try:
        host.index_terminal_reads()
        reader = getattr(tt, "tool_session_cwd", None)
        if reader is None:                           # a Hermes without the session's folder: not known
            return _home_or_empty()
        task = task_id or None
        config = tt._get_env_config()
        overrides = tt.resolve_task_overrides(task) or {}
        env_type = tt.task_env_type(config, overrides)
        if env_type != "local":
            return _home_or_empty()
        folder = reader(task) or overrides.get("cwd") or tt.get_session_cwd(task) or config.get("cwd") or ""
    except Exception:  # noqa: BLE001 — the folder cannot be read: unknown, so the profile home
        return _home_or_empty()
    if not isinstance(folder, str):
        return _home_or_empty()
    if not folder.strip():
        return ""
    folder = os.path.abspath(os.path.expanduser(folder))
    if tool == "execute_code" and not _usable(folder):
        return _home_or_empty()
    folder = existing_folder(folder)
    return "" if folder == os.getcwd() else folder


def _workdir_folders(workdir: str, own: Any) -> list[str]:
    """The folders an explicit `workdir` can be, the one the kernel leads to first. The path is taken as it is written: a
    `..` after a link starts where the link led (a chdir, Hermes's own test of the folder, and bash's `cd` when the folder the
    names spell is not there), so `link/../logs` is beside the link's target. Bash's `cd` takes each `..` back by name when
    that folder exists, so that reading is second when it is another folder. With no link on the way they are one. `own()` is
    the folder the call would have without a `workdir`."""
    given = [os.path.expanduser(workdir)]            # Hermes expands ~ in a call's workdir as a shell does
    if (workdir == "~" or workdir.startswith("~/")) and (profile := _home_or_empty()):
        there = os.path.join(profile, "home", workdir[2:].lstrip("/"))  # a profile's shell has its own HOME: <profile>/home
        if _usable(there):                           # one that is not there is not where the call runs, nor is its parent
            given.append(there)
    if not os.path.isabs(given[0]):                  # run from the folder the call would have: `cd cron` in the profile
        given[0] = os.path.join(own() or os.getcwd(), given[0])                         # home is <home>/cron (12-20)
    return list(dict.fromkeys(existing_folder(path) for g in given for path in (g, os.path.normpath(g))))


class LegacyFolders:
    """The folders from Hermes's own terminal module (`call_folder`): it is the session's record, so nothing else is read."""

    def call_folders(self, workdir: str = "", task_id: str = "", tool: str = "") -> list[str]:
        if workdir:
            return _workdir_folders(workdir, lambda: call_folder("", task_id, tool))
        return [call_folder("", task_id, tool)]

    def reach(self, tool_name: str, args: dict, workdir: str = "") -> str | None:
        return None


class PlainFolders:
    """For a host that says nothing of folders: a call runs in the guard's own, or in the `workdir` it names."""

    def call_folders(self, workdir: str = "", task_id: str = "", tool: str = "") -> list[str]:
        return _workdir_folders(workdir, lambda: "") if workdir else [""]

    def reach(self, tool_name: str, args: dict, workdir: str = "") -> str | None:
        return None


#: Who says where a call runs: Hermes's terminal module, or under `hermes_sdk` the folder the plugin pins on the call
#: (`folder_track.SdkFolders`).
FOLDERS: Any = LegacyFolders()


def call_folders(workdir: str = "", task_id: str = "", tool: str = "") -> list[str]:
    """Every folder a call may run in: the call's folder, then the second reading of a `workdir` that goes through a link and
    then `..` (`_workdir_folders`). The guards judge the call in each and keep every finding."""
    return FOLDERS.call_folders(workdir, task_id, tool)


def folder_reach(tool_name: str, args: dict, workdir: str = "") -> str | None:
    """None when `call_folders` is certain; else what stands before a relative word in the folder nobody knows (the call's own
    relative `workdir`, or ""), for the guard to read such words from wherever they could reach (`guard_reach`)."""
    return FOLDERS.reach(tool_name, args, workdir)


#: How many processes under a background one are asked for their folder.
MAX_PROCESSES = 32


#: The background processes the terminal started here: Hermes's id for one -> (the folders it may have started in, its process id).
_processes: OrderedDict[str, tuple[list[str], int]] = OrderedDict()
MAX_KNOWN_PROCESSES = 512


def note_process(result: Any, folders: list[str]) -> None:
    """Remember a background process from the terminal's own answer, which names its id and process id."""
    try:
        said = json.loads(result) if isinstance(result, str) else result
        name, pid = said.get("session_id"), said.get("pid")
    except (ValueError, AttributeError, RecursionError):
        return
    if isinstance(name, str) and name:
        _processes[name] = ([f for f in folders if f], pid if type(pid) is int and pid > 0 else 0)
        while len(_processes) > MAX_KNOWN_PROCESSES:
            _processes.popitem(last=False)


def process_folders(process_id: Any) -> list[str]:
    """Where text typed into a background process is read: the folders it may have started in, and the folders it and the processes
    under it are in now (a shell in a shell, a `cd` typed earlier). [] = not one the terminal was seen to start."""
    known = _processes.get(process_id) if isinstance(process_id, str) else None
    if known is None:
        return []
    found, pids = list(known[0]), [known[1]] if known[1] else []
    for pid in pids:                                 # grows while it runs: each process adds its children
        if len(pids) < MAX_PROCESSES:
            pids += _children(pid)
        try:
            found.append(os.readlink(f"/{'proc'}/{pid}/cwd"))
        except OSError:                              # it ended, or the system has no such links
            continue
    return list(dict.fromkeys(found))


def _children(pid: int) -> list[int]:
    try:
        with open(f"/{'proc'}/{pid}/task/{pid}/children", encoding="ascii") as f:
            return [int(p) for p in f.read().split()[:MAX_PROCESSES]]
    except (OSError, ValueError):
        return []


#: A `cd` whose target the guard cannot know: `cd -`, `popd`, a bare `pushd`, `cd $OLDPWD`, a bare `cd` (the shell's
#: $HOME). Such a text reads its relative words in the profile home too.
UNKNOWN_CD = re.compile(r"(?:^|[;&|(\n])[^\S\n]*(?:popd\b|(?:cd|pushd)(?=[^\S\n]*(?:[;&|)\n]|$))"
                        r"|(?:cd|pushd)[^\S\n]+[\"']?(?:-|\+\d+|\$\{?OLDPWD\}?)[\"']?(?=[^\S\n]*(?:[;&|)\n]|$)))")


def unknown_cd_folders(text: str) -> list[str]:
    """The folders a text's relative words may be in after a `cd` of unknown target: the profile home and the user's."""
    if not UNKNOWN_CD.search(text):
        return []
    return [f for f in (_home_or_empty(), os.path.expanduser("~")) if f]


def data_of(base: Path | str | None = None) -> Path:
    """The Emporia data folder (`plugin-data/emporia`) of a Hermes home: the home given, else this call's."""
    return profile_paths.of(base if base is not None else home()).data


#: The folder of the runtime a person's command is moving (`moving_runtime`), for this call only.
_MOVING: contextvars.ContextVar[Path | None] = contextvars.ContextVar("emporia_moving_runtime", default=None)


@contextlib.contextmanager
def moving_runtime(folder: Path | None):
    """While a person's `hermes emporia update` (or setup, or `--rollback`) moves the runtime in `folder`
    (`plugin-data/emporia`), `make_folder` makes that folder and what is in it, in the root profile too: 2.1.2's setup put the
    runtime there, for agents that have profiles of their own. None gives nothing away. The caller has checked who runs it."""
    token = _MOVING.set(Path(folder) if folder is not None else None)
    try:
        yield
    finally:
        _MOVING.reset(token)


def make_folder(path: Path | str) -> Path:
    """Create `path` (parents too, as `mkdir(parents=True, exist_ok=True)` does) in a Hermes profile that may be written:
    the root profile is refused unless Emporia is set up in it (`profile_paths.writable`), and Hermes 0.23.3 and later
    refuse to bring back the home of a deleted or renamed named profile (`mkdir_under_hermes_home`): a gateway still
    bound to a profile that is gone must not recreate `plugin-data/emporia/`."""
    moving = _MOVING.get()
    if moving is not None:
        p = Path(os.path.abspath(path))
        if p == moving or moving in p.parents:
            return profile_paths._mkdir(p)
    return profile_paths.ensure_path(path)


def plugin_data(base: Path | None = None) -> Path:
    """The plugin's data folder in the Hermes home (not created): `Home.data` of the active profile. (Hermes's own
    `plugin_data_dir` names the same folder and refuses a deleted profile; the guard is in `make_folder`.)"""
    return profile_paths.of(base).data if base is not None else profile_paths.need().data


#: What any child process of the plugin is given from the parent's environment (catalog rule 11): the search path, the home,
#: the locale, the network's proxies and certificates, the caches, and where Hermes's profile is (HERMES_HOME) - nothing else.
#: Never a provider key or token Hermes holds, nor Hermes's Python settings or its approval bypasses (rule 12). The one list:
#: `setup_cli` (its `_base_env`, `_tool_env`, `_child_env`), `notices.py` (every `hermes` child, and the notices job's script)
#: and the dashboard backend's `hermes cron` children all take it from here.
TOOL_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TERM",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "PIP_CERT", "GIT_SSL_CAINFO",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
            "XDG_CACHE_HOME", "UV_CACHE_DIR", "PIP_CACHE_DIR", "NO_COLOR")
#: The Hermes variables a child needs to find its profile, and the operator's "download nothing"; nothing else of Hermes's.
HERMES_ENV = ("HERMES_HOME", "HERMES_REAL_HOME", "HERMES_DISABLE_LAZY_INSTALLS")


def base_env(home: Path | str | None = None) -> dict[str, str]:
    """The allowlisted environment of a child (`TOOL_ENV`, `HERMES_ENV` and the `LC_*` locale names), with HERMES_HOME set
    to `home` when one is given."""
    env = {k: v for k, v in os.environ.items() if k in TOOL_ENV or k in HERMES_ENV or k.startswith("LC_")}
    if home is not None:
        env["HERMES_HOME"] = str(home)
    return env
