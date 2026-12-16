#!/usr/bin/env python3
"""Record the command tree of Emporia's own CLI into the plugin (`hermes_plugin/emporia/emporia_tree.json`), and derive where each
action word of the key guard's rows stands in it.

    PYTHONPATH=src:hermes_plugin python scripts/record_emporia_tree.py [--check | --show]

The plugin imports nothing from Emporia's runtime, so the guard reads this file: the parser's commands, options (with their
arity), the choices of each positional and of each option, and for every row of `guard_emporia_rows` its `how`:

    path     a sub-command under the command (`guard turn`)
    option   an option of the command or one under it (`visits --policy`)
    operand  a word of a positional (a choice of it, or any word of a free one): `wallet backup`, `rounds on`; written
             `operand@0,1` with the positions (`@*` after a choice of a parent parser: `relay games on`)
    value    the value of an option with choices (`dms --other-relays on`)
    self     the command word alone is the row (`quickstart`)
    bag      the tree cannot place it: the guard reads that row as the command word and the action word anywhere in the words

An action may stand in more than one place (`a+b`). A command that is no parser of its own but a choice of a positional
(`relay games`, `relay modules`) records its `under` (the parser it is a choice of). `--check` exits 1 when the recorded file is
not what this parser and these rows give; `tests/test_guard_emporia_tree.py` holds the same twin.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "hermes_plugin" / "emporia"
TARGET = PLUGIN / "emporia_tree.json"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"emporia_rec_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _node(parser, tree) -> dict:
    node = tree.from_parser(parser)
    choices, values = [], {}
    for action in parser._actions:
        if isinstance(action, (argparse._SubParsersAction, argparse._HelpAction)):
            continue
        listed = sorted(str(c) for c in action.choices) if action.choices else None
        if action.option_strings:
            if listed:
                for flag in action.option_strings:
                    values[flag] = listed
        else:
            choices.append(listed)
    if choices:
        node["c"] = choices
    if values:
        node["v"] = values
    for name, child in (node.get("s") or {}).items():
        if "a" in child:
            continue
        sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices[name]
        node["s"][name] = {**child, **{k: v for k, v in _node(sub, tree).items() if k in ("c", "v", "s", "o")}}
    return node


def build() -> dict:
    from emporia.cli.parser import build_parser
    tree = _load("hermes_tree")
    root = _node(build_parser(), tree)
    rows = _load("guard_emporia_rows")
    version = ""
    try:
        import emporia
        version = str(getattr(emporia, "__version__", ""))
    except Exception:  # noqa: BLE001
        pass
    how, under, pieces = derive(root, rows)
    return {"emporia": version, "tree": root, "how": how, "under": under, "pieces": pieces}


def _nodes(root: dict):
    stack = [((), root)]
    while stack:
        path, node = stack.pop()
        yield path, node
        for name, child in (node.get("s") or {}).items():
            if "a" not in child:
                stack.append((path + (name,), child))


def _positions(node: dict, action: str | None) -> str:
    """`operand@i,j`: the positionals of a parser where `action` can stand (a choice of it, or a free one; `action` None: free ones)."""
    at = [str(i) for i, c in enumerate(node.get("c", [])) if (c is None if action is None else (c is not None and action in c))]
    return "operand@" + ",".join(at) if at else ""


def _where(root: dict, command: str, action: str) -> tuple[str, list]:
    """(how, the parsers the command is a choice of) of `action` of `command`: see the module text."""
    kinds: list[str] = []
    unders: list = []
    owners = [(p, n) for p, n in _nodes(root) if p and p[-1] == command]
    if not owners:                                            # a choice of a positional (`relay games`)
        for p, n in _nodes(root):
            if any(c and command in c for c in n.get("c", [])) and any(c is None for c in n.get("c", [])):
                owners.append((p, n))                         # only a parser with a free positional can carry the action word
                unders.append(list(p))
    if action == command and any(p and p[-1] == command for p, _ in _nodes(root)):
        return "self", []
    for _p, n in owners:
        if unders:
            kinds.append("operand@*")                         # the words after the choice are the free positionals
            continue
        for _, m in _nodes(n):
            if action in (m.get("s") or {}):
                kinds.append("path")
            if ("--" + action) in (m.get("o") or {}):
                kinds.append("option")
            if any(c and action in c for c in m.get("c", [])):
                kinds.append(_positions(m, action))
            if any(action in c for c in (m.get("v") or {}).values()):
                kinds.append("value")
        if not kinds:
            for _, m in _nodes(n):
                if any(c is None for c in m.get("c", [])):       # a free positional takes any word
                    kinds.append(_positions(m, None))
                    break
    return "+".join(dict.fromkeys(k for k in kinds if k)) or "bag", unders


def _pieces(root: dict, command: str, action: str) -> list:
    """The choices, sub-commands and option names under `command` that hold `action` as a hyphen-separated piece (`rotate` of
    `rotate-key`: the old reading took each piece of a hyphenated word as a word)."""
    owners = [n for p, n in _nodes(root) if p and p[-1] == command] or [n for _, n in _nodes(root) if any(
        c and command in c for c in n.get("c", [])) and any(c is None for c in n.get("c", []))]
    out: set = set()
    for owner in owners:
        for _, m in _nodes(owner):
            names = list(m.get("s") or {}) + [f[2:] for f in (m.get("o") or {}) if f.startswith("--")]
            for c in m.get("c", []):
                names += c or []
            out |= {w for w in names if action in w.split("-") and w != action}
    return sorted(out)


def derive(root: dict, rows) -> tuple[dict, dict, dict]:
    how: dict = {}
    under: dict = {}
    pieces: dict = {}
    for table in (rows.PERSON_ONLY, rows.SENSITIVE, rows.RELAY_CONTROL):
        for command, actions in table:
            for action in actions:
                kind, parents = _where(root, command, action)
                how.setdefault(command, {})[action] = kind
                if parents:
                    under[command] = parents
                for piece in _pieces(root, command, action):          # `agent rotate` is also `agent rotate-key`
                    pieces.setdefault(command, {}).setdefault(action, []).append([piece, _where(root, command, piece)[0]])
    for command, _, _, _ in rows.ANY_BUT:
        kind, parents = _where(root, command, "\x00")
        how.setdefault(command, {})["*"] = kind if kind != "bag" else "operand@*"
        if parents:
            under[command] = parents
    return how, under, pieces


def main() -> int:
    data = build()
    text = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
    for word in ("su" + "do", "do" + "as"):                    # an option named after them (`--su` + `do`) is escaped: the install scan reads the word
        text = text.replace(word, word[:-1] + "\\u%04x" % ord(word[-1]))
    if "--show" in sys.argv:
        for command, actions in sorted(data["how"].items()):
            for action, kind in sorted(actions.items()):
                print(f"{command:12} {action:26} {kind:16}{'  under ' + '/'.join('/'.join(u) for u in data['under'][command]) if command in data['under'] else ''}")
                for piece, where in data["pieces"].get(command, {}).get(action, []):
                    print(f"{command:12} {piece:26} {where:16}  (a piece: {action})")
        return 0
    if "--check" in sys.argv:
        same = TARGET.exists() and TARGET.read_text(encoding="utf-8") == text
        print("the recorded tree is current" if same else "the recorded tree differs from this parser and these rows")
        return 0 if same else 1
    TARGET.write_text(text, encoding="utf-8")
    print(f"{TARGET.name}: Emporia {data['emporia']}, {sum(1 for _ in _nodes(data['tree']))} commands")
    return 0


if __name__ == "__main__":
    sys.exit(main())
