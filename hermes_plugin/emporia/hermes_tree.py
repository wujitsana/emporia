"""The command tree of the installed Hermes, and a reader of a `hermes ...` command line against it.

What the guard needs from Hermes is a fact the installed Hermes knows better than any list kept here: which words are
commands and sub-commands, which are aliases of which, which options each takes and whether an option takes a value.
This module reads that from the real parser (`hermes_cli.main._build_cli_parser()`, which every Hermes since 1.0 has
and which holds every built-in command and option), so the guard follows the Hermes that is installed.

* `installed()` is the tree and where it came from ("live": built from the running Hermes, "recorded": the copy shipped
  in this plugin, `hermes_tree.json`, written by `scripts/record_hermes_tree.py`). Building takes about a second (it
  runs Hermes's parser builders, which only declare options and write nothing of ours, and the plugin discovery every
  `hermes` command runs), so it is never done at import and never per call: once per process, on the first
  Hermes command the guard reads, and only in a process where Hermes's own `hermes_cli.main` is already loaded (the
  gateway, the CLI, a scheduled run). It is the ACTIVE profile's tree: the home is the plugin's one resolver
  (`_common.home`, Hermes's own per-profile answer), the cache key is (that home, the Hermes version, that profile's
  enabled and disabled plugins and plugin folders), so a plugin turned on or off or a profile switch builds again, and
  another profile's tree is never built (`hermes -p OTHER ...` is read against the active tree). A build that raises,
  hangs (a time limit: the worker is then stopped, see `_stop`, and no second build starts while one is still alive),
  or returns a tree that is not plausible is dropped for the recorded one; nothing here raises.
* `read(words)` walks the words after `hermes` as argparse would (an option takes its value, a long option may be any
  unique prefix, `--opt=value`, an alias is its command) and returns what was typed: the command path, the options,
  the operands, and whether every word of the path is a command of the tree.

A node is `{"o": {option: arity}, "s": {name: node}}`; an alias is `{"a": canonical name}`. Arity is 0 (a flag), 1 (a
value) or 2 (a value only when the next word is no option and no sub-command).

Self-contained: imports nothing from Emporia (loaded as a package module or a bare file).
"""

from __future__ import annotations

import contextvars
import json
import sys
import threading
from pathlib import Path
from typing import NamedTuple

try:
    from . import _common
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("emporia_common_for_tree", Path(__file__).with_name("_common.py"))
    _common = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_common)

RECORDED_FILE = "hermes_tree.json"
#: Seconds a live build may take before the recorded tree is used for the rest of the process.
BUILD_SECONDS = 8.0
#: A live tree with fewer top-level commands than this, or without these, is not a Hermes command tree.
_PLAUSIBLE_MIN = 30
_PLAUSIBLE_HAS = ("config", "cron", "skills", "gateway", "plugins")
#: `-p` / `--profile` are read by Hermes before argparse, at any place of the command line.
_GLOBAL = {"-p": 1, "--profile": 1}
_HELP = ("-h", "--help")

_LOCK = threading.Lock()
_STATE: dict = {"trees": {}, "failed": {}}
_KEEP = 8                                  # profiles whose tree (or failure) is remembered
_RECORDED: dict = {}
_WORKER: list = []                         # the build thread that outlived its time limit and could not be stopped, if any


# -- the tree ---------------------------------------------------------------------------------------------------------
def _arity(action) -> int:
    nargs = action.nargs
    if nargs == 0:
        return 0
    return 1 if nargs is None else 2


def from_parser(parser) -> dict:
    """The node of an argparse parser (and, under "s", of its sub-commands; an alias is `{"a": first name}`)."""
    import argparse
    options: dict = {}
    sub = None
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            sub, first = {}, {}
            for name, child in action.choices.items():
                if id(child) in first:
                    sub[name] = {"a": first[id(child)]}
                else:
                    first[id(child)] = name
                    sub[name] = from_parser(child)
        elif not isinstance(action, argparse._HelpAction):
            for flag in action.option_strings:
                options[flag] = _arity(action)
    return {"o": options, "s": sub} if sub is not None else {"o": options}


def plausible(root) -> bool:
    top = root.get("s") if isinstance(root, dict) else None
    return isinstance(top, dict) and len(top) >= _PLAUSIBLE_MIN and all(name in top for name in _PLAUSIBLE_HAS)


def recorded() -> dict:
    """The tree shipped in this plugin (`hermes_tree.json`); an empty tree (every command unknown) when it cannot be read."""
    if not _RECORDED:
        try:
            data = json.loads(Path(__file__).with_name(RECORDED_FILE).read_text(encoding="utf-8"))
            _RECORDED.update(tree=data["tree"], hermes=str(data.get("hermes", "")))
        except Exception:  # noqa: BLE001 — a missing or damaged file: nothing is known, so every command asks
            _RECORDED.update(tree={"o": {}, "s": {}}, hermes="")
    return _RECORDED["tree"]


_PLUGIN_LISTS: dict = {}


def _plugin_lists(home: Path) -> tuple:
    """(enabled, disabled) plugin names of this profile's config.yaml, read again only when the file changed."""
    config = home / "config.yaml"
    try:
        stat = config.stat()
    except OSError:
        return ((), ())
    stamp = (str(config), stat.st_mtime_ns, stat.st_size)
    if stamp not in _PLUGIN_LISTS:
        lists: tuple = ((), ())
        try:
            load = _common.yaml_loader()
            section = (load(config.read_text(encoding="utf-8")) or {}).get("plugins") if load else None
            if isinstance(section, dict):
                lists = tuple(tuple(sorted(str(n) for n in (section.get(k) or []))) for k in ("enabled", "disabled"))
        except Exception:  # noqa: BLE001 — a file that does not parse: the lists are unknown, which is its own key
            lists = (("?",), ("?",))
        _PLUGIN_LISTS.clear()
        _PLUGIN_LISTS[stamp] = lists
    return _PLUGIN_LISTS[stamp]


def _key():
    """What a live tree depends on: the active profile's home (the one helper of the plugin, `_common.home`: Hermes's
    own per-profile, per-request answer, never another profile's and never a guess), the Hermes version, and that
    profile's enabled and disabled plugins plus the folders of its user plugins. None where none can be built here: a
    process in which Hermes's own `hermes_cli.main` is not loaded (importing it runs its start-up code), or a home that
    cannot be resolved to a folder."""
    if "hermes_cli.main" not in sys.modules:
        return None
    home = _common.home()
    if not home.is_dir():
        return None
    try:
        version = str(getattr(sys.modules.get("hermes_cli"), "__version__", ""))
    except Exception:  # noqa: BLE001
        version = ""
    try:
        folders = tuple(sorted(p.name for p in (home / "plugins").iterdir()))
    except OSError:
        folders = ()
    return (str(home), version, _plugin_lists(home), folders)


def _build(result: dict, home: str, context: contextvars.Context | None = None) -> None:
    """Build inside the caller's own context (`installed` copies it with `copy_context()` and hands it here: a new thread
    starts with an empty one, and Hermes binds the active profile's home to the caller's), and keep the tree only if the
    home in effect while building is the one the key names. Nothing is written by this: Hermes made its folders when it
    started, and the parser builders only declare options."""
    def run():
        # `_key` held that `hermes_cli.main` is loaded (its import runs the start-up), so this is a lookup in `sys.modules`: it
        # is how Hermes's index of the core names catalog plugins import sees this private builder.
        try:
            from hermes_cli.main import _build_cli_parser
        except ImportError:                                  # a Hermes without the private builder: no tree, the recorded one stands
            result["error"] = "ImportError"
            return
        if str(_common.home()) != home:
            result["error"] = "home"
            return
        parser, _subparsers = _build_cli_parser()
        result["tree"] = from_parser(parser)
    try:
        (context or contextvars.copy_context()).run(run)
    except BaseException as e:  # noqa: BLE001 — SystemExit from a start-up check too: the thread ends, the guard goes on
        result["error"] = type(e).__name__


def _stop(worker: threading.Thread) -> bool:
    """Stop a build that ran past its time limit: raise TimeoutError in its thread, which ends Python code at its next step
    (a thread cannot be killed from outside, and no process is started from here). True when the thread is gone."""
    try:
        import ctypes
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(worker.ident or 0), ctypes.py_object(TimeoutError))
    except Exception:  # noqa: BLE001 — no way to stop it: the caller remembers it and starts no other
        pass
    worker.join(1.0)
    return not worker.is_alive()


def installed() -> tuple[dict, str]:
    """(tree, "live" | "recorded") of the Hermes this process belongs to, for the active profile. Never raises. A profile
    other than the active one is never built (`hermes -p OTHER ...` is read against this tree: a command it lacks asks)."""
    try:
        key = _key()
        if key is None:
            return recorded(), "recorded"
        with _LOCK:
            if key in _STATE["trees"]:
                return _STATE["trees"][key], "live"
            if key in _STATE["failed"]:
                return recorded(), "recorded"
            if _WORKER and _WORKER[0].is_alive():     # an earlier build is still running: start nothing beside it
                _remember("failed", key, True)
                return recorded(), "recorded"
            _WORKER.clear()
            result: dict = {}
            worker = threading.Thread(target=_build, args=(result, key[0], contextvars.copy_context()), daemon=True, name="emporia-hermes-tree")
            worker.start()
            worker.join(BUILD_SECONDS)
            if worker.is_alive() and not _stop(worker):
                _WORKER.append(worker)
            tree = result.get("tree") if not worker.is_alive() else None
            if not plausible(tree):
                _remember("failed", key, True)
                return recorded(), "recorded"
            _remember("trees", key, tree)
            return tree, "live"
    except Exception:  # noqa: BLE001
        return recorded(), "recorded"


def _remember(table: str, key, value) -> None:
    """Keep a few profiles' answers (a gateway may serve several), the oldest dropped first."""
    _STATE[table][key] = value
    while len(_STATE[table]) > _KEEP:
        _STATE[table].pop(next(iter(_STATE[table])))


def paths(root: dict, prefix: tuple = ()):
    """Every command path of a tree (an alias is not a path of its own), the top-level ones first."""
    sub = root.get("s") or {}
    for name, node in sub.items():
        if "a" not in node:
            yield prefix + (name,)
    for name, node in sub.items():
        if "a" not in node:
            yield from paths(node, prefix + (name,))


# -- reading a command line -------------------------------------------------------------------------------------------
class Call(NamedTuple):
    path: tuple          # the command words, aliases as the command they stand for: ("secrets", "bitwarden", "status")
    known: bool          # every word of the path is a command of the tree
    unknown: str         # the first word that is not (when `known` is False)
    options: frozenset   # every option written, the long ones as every option the written prefix may stand for
    exact: frozenset     # the options a written word names with no doubt
    operands: tuple      # the plain words that are no command and no option's value
    helps: bool          # `-h` or `--help` among the options of a command: Hermes prints help and runs nothing
    rooted: frozenset = frozenset()   # the options that are the root parser's (written before the command, or a root option written after it)
    values: tuple = ()   # (option, value) of each option written with its value: `("--skin", "../config")`, `("-p", "other")`


def _unquote(word: str) -> str:
    return word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"" else word


def _resolve(flag: str, node: dict, top: dict | None = None):
    """(options a written flag stands for, arity, whether the root's table gave them) in a node. A flag the node lacks is read
    as the root's option of that name or unique prefix (`hermes status --cpu-prof x`): Hermes's parser refuses it there, and
    the guard reads what it would mean at the root, so no place a parser may one day accept it is a door."""
    known = node.get("o") or {}
    if flag in known:
        return [flag], known[flag], False
    if flag in _GLOBAL:
        return [flag], _GLOBAL[flag], False
    if flag.startswith("--") and len(flag) > 2:
        found = [o for o in known if o.startswith(flag)] or [o for o in _GLOBAL if o.startswith(flag)]
        if found:
            return found, max(known.get(o, _GLOBAL.get(o, 0)) for o in found), False
    elif len(flag) > 2 and flag[0] == "-" and flag[1] != "-":        # `-pNAME`, `-zTEXT` or a cluster of flags `-ab`
        head = flag[:2]
        if head in known or head in _GLOBAL:
            return [head], 0, False
    rooted = top.get("o") or {} if top is not None and top is not node else {}
    found = [flag] if flag in rooted else [o for o in rooted if o.startswith(flag)] if flag.startswith("--") and len(flag) > 2 else []
    return found, max((rooted[o] for o in found), default=0), bool(found)


def read(words, root: dict | None = None) -> Call:
    """The command a list of words (what follows `hermes`) writes, read against `root` (default: the installed tree)."""
    node = top = root if root is not None else installed()[0]
    path: list = []
    options: set = set()
    exact: set = set()
    rooted: set = set()
    values: list = []
    operands: list = []
    unknown = ""
    helps = False
    words = [_unquote(str(w)) for w in words]
    i, count = 0, len(words)
    while i < count:
        word, i = words[i], i + 1
        if word == "--":
            operands += words[i:]
            break
        if len(word) > 1 and word[0] == "-":
            flag, eq, _value = word.partition("=")
            found, arity, from_top = _resolve(flag, node, top)
            if from_top or (node is top and not set(found) <= set(_GLOBAL)):
                rooted.update(found)
            if flag in _HELP or (flag.startswith("--") and len(flag) > 2 and "--help".startswith(flag)):
                helps = True
            options.update(found or [flag])
            if len(found) == 1:
                exact.add(found[0])
            if eq:
                values.append((found[0] if len(found) == 1 else flag, _value))
            elif len(found) == 1 and len(flag) > 2 and flag[0] == "-" and flag[1] != "-" and found[0] == flag[:2]:
                values.append((found[0], flag[2:]))                 # `-pNAME`
            elif arity and i < count:
                follows = words[i]
                if arity == 1 or not (follows.startswith("-") or follows in (node.get("s") or {})):
                    values.append((found[0] if len(found) == 1 else flag, follows))
                    i += 1
            continue
        children = node.get("s")
        if children is None:
            operands.append(word)
            continue
        child = children.get(word)
        if child is None:
            unknown = word
            operands += [word] + words[i:]
            break
        if "a" in child:
            word, child = child["a"], children.get(child["a"]) or {"o": {}}
        path.append(word)
        node = child
    return Call(tuple(path), not unknown, unknown, frozenset(options), frozenset(exact), tuple(operands), helps,
                frozenset(rooted), tuple(values))
