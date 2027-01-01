"""Which environment names the plugin's code reads, from its source: a literal, a string constant, or each item of a literal
list a loop or comprehension walks. A read whose name comes from somewhere else is reported by the function it stands in."""

from __future__ import annotations

import ast
import re
from pathlib import Path

#: Calls that read one name.
READERS = {"setting", "_setting", "get_secret", "_get_scoped_secret", "get_scoped_secret", "getenv"}
#: What is read from with `.get(NAME)` or `[NAME]`: the process environment and the mappings that stand for it.
ENVIRONS = {"os.environ", "environ", "env", "e"}
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+$|^(?:PATH|HOME|TERM|TZ|LANG|USER|LOGNAME)$")


def _strings(node: ast.AST, constants: dict[str, list[ast.AST]], seen: tuple = ()) -> list[str]:
    """Every string a literal, a constant or a list of them spells."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [s for x in node.elts for s in _strings(x, constants, seen)]
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and (node.value.id, node.attr) not in seen:
        return [s for x in constants.get(f"{node.value.id}.{node.attr}") or constants.get(node.attr, ()) for s in _strings(x, constants, (*seen, (node.value.id, node.attr), node.attr))]
    name = node.id if isinstance(node, ast.Name) else ""
    if name and name not in seen:
        return [s for x in constants.get(name, ()) for s in _strings(x, constants, (*seen, name))]
    return []


def _assigned(tree: ast.AST) -> dict[str, list[ast.AST]]:
    out: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value, (ast.Constant, ast.Tuple, ast.List, ast.Attribute)):
                    out.setdefault(target.id, []).append(node.value)
    return out


def _loops(tree: ast.AST) -> dict[str, list[ast.AST]]:
    """Loop variable -> what it takes: the literal or constant it walks (the item of its place, for a tuple target)."""
    out: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.For, ast.comprehension)):
            continue
        if isinstance(node.target, ast.Name):
            out.setdefault(node.target.id, []).append(node.iter)
        elif isinstance(node.target, ast.Tuple) and isinstance(node.iter, (ast.Tuple, ast.List)):
            for place, target in enumerate(node.target.elts):
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, []).extend(
                        x.elts[place] for x in node.iter.elts if isinstance(x, ast.Tuple))
    return out


def reads(folder: Path, skip: tuple = ()) -> tuple[dict[str, set[str]], set[str]]:
    """(name -> files that read it, "file:function" of each read whose name the source does not spell)."""
    trees = {p.relative_to(folder).as_posix(): ast.parse(p.read_text(encoding="utf-8"))
             for p in sorted(folder.rglob("*.py")) if p.name not in skip}
    shared: dict[str, list[ast.AST]] = {}
    for rel, tree in trees.items():
        for name, values in _assigned(tree).items():
            if name.isupper():
                shared.setdefault(name, []).extend(values)
                shared[f"{Path(rel).stem}.{name}"] = values      # `module.NAME`
    names: dict[str, set[str]] = {}
    unspelled: set[str] = set()
    for rel, tree in trees.items():
        constants = {**shared}
        for source in (_assigned(tree), _loops(tree)):
            for name, values in source.items():
                constants[name] = values
        functions = [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and hasattr(n, "name")]
        for node in ast.walk(tree):
            args = _read_args(node)
            if args is None:
                continue
            found = [s for a in args for s in _strings(a, constants) if _NAME.match(s) and s.isupper()]
            if found:
                for s in found:
                    names.setdefault(s, set()).add(rel)
            elif not any(isinstance(a, ast.Constant) for a in args):
                inner = [f for f in functions if f[0] <= node.lineno <= f[1]]
                unspelled.add(f"{rel}:{max(inner)[2] if inner else '<module>'}")
    return names, unspelled


def _read_args(node: ast.AST) -> list[ast.AST] | None:
    """The arguments that may name what this node reads, or None when it reads no environment name."""
    if isinstance(node, ast.Call):
        f = node.func
        called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if called in READERS:
            return node.args[:3]
        if called == "get" and isinstance(f, ast.Attribute) and ast.unparse(f.value) in ENVIRONS:
            return node.args[:1]
        if called == "get" and isinstance(f, ast.Attribute) and node.args and isinstance(node.args[0], ast.Constant) \
                and str(node.args[0].value).startswith("EMPORIA_"):
            return node.args[:1]
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and ast.unparse(node.value) in ENVIRONS:
        return [node.slice]
    return None
