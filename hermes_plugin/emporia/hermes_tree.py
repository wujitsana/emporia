"""The command tree of Hermes, and a reader of a `hermes ...` command line against it.

What the guard needs from Hermes is which words are commands and sub-commands, which are aliases of which, which options
each takes and whether an option takes a value. That is a recording: `hermes_tree.json`, shipped in this plugin, written by
`scripts/record_hermes_tree.py` from Hermes's own parser and recorded again for each release of Emporia. Nothing here builds
Hermes's parser or imports anything of Hermes's: a hook reads a file that is already in memory, in no time and with no lock.

* `installed()` is that tree and where it came from (always "recorded"). An installed Hermes newer than the recording has
  commands and options the tree lacks: the reader then says so (`Call.unknown`, an option that resolves to nothing), and the
  policy asks for each (a command this table does not classify; an option the table does not list), never allows by a guess.
  `mismatch()` names the two versions when they differ, for `emporia doctor`.
* `read(words)` walks the words after `hermes` as argparse would (an option takes its value, a long option may be any
  unique prefix, `--opt=value`, an alias is its command) and returns what was typed: the command path, the options,
  the operands, and whether every word of the path is a command of the tree.

A node is `{"o": {option: arity}, "s": {name: node}}`; an alias is `{"a": canonical name}`. Arity is 0 (a flag), 1 (a
value) or 2 (a value only when the next word is no option and no sub-command).

Self-contained: imports nothing from Emporia (loaded as a package module or a bare file).
"""

from __future__ import annotations

import json
import sys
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
#: A tree with fewer top-level commands than this, or without these, is not a Hermes command tree (the recorder's check).
_PLAUSIBLE_MIN = 30
_PLAUSIBLE_HAS = ("config", "cron", "skills", "gateway", "plugins")
#: `-p` / `--profile` are read by Hermes before argparse, at any place of the command line.
_GLOBAL = {"-p": 1, "--profile": 1}
_HELP = ("-h", "--help")

_RECORDED: dict = {}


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


def installed() -> tuple[dict, str]:
    """(tree, "recorded"): the tree the guard reads, which is the one shipped in this plugin. Never raises."""
    return recorded(), "recorded"


def _numbers(version: str) -> tuple | None:
    """A version's leading numbers (1.0.6 as (1, 0, 6)), None when it has none."""
    out = []
    for piece in version.strip().lstrip("vV").split("."):
        digits = 0
        while digits < min(len(piece), 8) and piece[digits] in "0123456789":
            digits += 1
        if not digits:
            break
        out.append(int(piece[:digits]))
    return tuple(out) or None


def mismatch() -> tuple[str, str] | None:
    """(the recorded Hermes version, the running one) when this process is a Hermes newer than the recording, or one whose
    version cannot be compared with it; None when it is the same or older, or no Hermes is loaded here. The running version
    is read from the module Hermes itself loaded (its public `__version__`); nothing is imported."""
    recorded()
    try:
        running = str(getattr(sys.modules.get("hermes_cli"), "__version__", "") or "")
    except Exception:  # noqa: BLE001 — a lazy `__version__` that raises: a version that cannot be compared (12-20)
        return (_RECORDED["hermes"], "unreadable")
    if not running or running == _RECORDED["hermes"]:
        return None
    have, here = _numbers(_RECORDED["hermes"]), _numbers(running)
    return None if have and here and here <= have else (_RECORDED["hermes"], running)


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
    helps: bool          # `-h`, `--help`, `--version` or `-V` among the options of a command: Hermes prints help and runs nothing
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
            if flag in _HELP or flag in ("--version", "-V") or (flag.startswith("--") and len(flag) > 2 and "--help".startswith(flag)):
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
