#!/usr/bin/env python3
"""The 2.1.2 counter: the six numbers the plan's goal names, taken before and after.

    python scripts/count_surface.py [--src PATH] [--json]

Read-only and deterministic: it parses source files (ast, regex) and imports the CLI parser and the feature table
from the checkout at PATH (default: the checkout this script is in); it writes nothing and starts nothing. Run it at
any commit or tag (`git worktree add ../x v2.1.1`, then `--src ../x`). A count that cannot be taken at a commit
(the module is not there yet) prints `n/a` rather than failing.

The six counts, and what each counts:
  1. setup questions    call sites that ask a person something in setup (ask/choose/prompt/input calls in
                        hermes_plugin/emporia/setup_*.py, src/emporia/cli/setup*.py). A static upper bound: not
                        every site is on the default path.
  2. settings           distinct EMPORIA_* names written in code (src, hermes_plugin, installer; a name that is a
                        prefix, ending in `_`, is left out). docs/environment.md rows are printed beside it.
  3. core agent tools   tools of the core feature (`features.tools_of([])`); all tools beside it.
  4. doc pages          docs/*.md.
  5. key-guard rules    module-level compiled patterns in hermes_plugin/emporia/key_guard*.py, plus the
                        person-only command table's entries.
  6. operator surface   what `emporia --help` leads to: every command and sub-command, plus every choice of a
                        positional `action` argument.

Counts at v2.1.1 (f5559ef6):
  setup questions 21 · settings 242 (documented rows 202) · core tools 71 (all 87) · doc pages 27
  · key-guard rules 65 · operator surface 166
(The plan's "about 215 settings" and "about 400 operator things" were estimates from other counts; these are what
this script finds, so a later run is compared with them.)
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

_QUESTION = re.compile(r"(?<![\w.])(?:ask|_ask\w*|choose|choose_setting|choose_profile|prompt|_prompt\w*|input|ask_yes\w*)\(")
_DEF = re.compile(r"^\s*def\s")
_SETTING = re.compile(r"\bEMPORIA_[A-Z0-9_]*[A-Z0-9]\b")
_SOURCES = ("src", "hermes_plugin", "installer")


def _py(root: Path, *parts: str):
    for p in parts:
        base = root / p
        yield from sorted(base.rglob("*.py")) if base.is_dir() else ([base] if base.is_file() else [])


def setup_questions(root: Path) -> int:
    files = [*sorted((root / "hermes_plugin" / "emporia").glob("setup_*.py")), *sorted((root / "src" / "emporia" / "cli").glob("setup*.py"))]
    n = 0
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            if not _DEF.match(line) and _QUESTION.search(line.split("#", 1)[0]):
                n += 1
    return n


def settings(root: Path) -> tuple[int, int]:
    names: set[str] = set()
    for f in _py(root, *_SOURCES):
        names.update(_SETTING.findall(f.read_text(encoding="utf-8", errors="replace")))
    env = root / "docs" / "environment.md"
    rows = len(re.findall(r"^\| `EMPORIA_", env.read_text(encoding="utf-8"), re.M)) if env.is_file() else 0
    return len(names), rows


def tools(root: Path) -> tuple[int, int] | None:
    sys.path.insert(0, str(root / "src"))
    try:
        from emporia import features
        return len(features.tools_of([])), len(features.all_tools())
    except Exception:  # noqa: BLE001 — a commit without the table: n/a
        return None
    finally:
        sys.path.remove(str(root / "src"))
        for m in [m for m in sys.modules if m == "emporia" or m.startswith("emporia.")]:
            del sys.modules[m]


def doc_pages(root: Path) -> int:
    return len(list((root / "docs").glob("*.md")))


def key_guard_rules(root: Path) -> int:
    n = 0
    for f in sorted((root / "hermes_plugin" / "emporia").glob("key_guard*.py")):
        for node in ast.parse(f.read_text(encoding="utf-8")).body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                if "re.compile(" in ast.unparse(node.value):
                    n += 1
                elif any(getattr(t, "id", "") == "_PERSON_ONLY" for t in (node.targets if isinstance(node, ast.Assign) else [node.target])):
                    n += len(getattr(node.value, "elts", []))
    return n


def _walk(parser: argparse.ArgumentParser) -> int:
    n = 0
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            for sub in act.choices.values():
                n += 1 + _walk(sub)
        elif not act.option_strings and act.choices:
            n += len(act.choices)
    return n


def operator_surface(root: Path) -> int | None:
    sys.path.insert(0, str(root / "src"))
    try:
        from emporia.cli.parser import build_parser
        return _walk(build_parser())
    except Exception:  # noqa: BLE001
        return None
    finally:
        sys.path.remove(str(root / "src"))
        for m in [m for m in sys.modules if m == "emporia" or m.startswith("emporia.")]:
            del sys.modules[m]


def count(root: Path) -> dict:
    n_settings, rows = settings(root)
    t = tools(root)
    return {"setup_questions": setup_questions(root), "settings": n_settings, "settings_documented": rows,
            "core_tools": t[0] if t else None, "all_tools": t[1] if t else None, "doc_pages": doc_pages(root),
            "key_guard_rules": key_guard_rules(root), "operator_surface": operator_surface(root)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", default=str(Path(__file__).resolve().parents[1]), help="the checkout to count")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    got = count(Path(a.src).resolve())
    if a.json:
        print(json.dumps(got, indent=1, sort_keys=True))
        return 0
    show = {k: "n/a" if v is None else v for k, v in got.items()}
    print(f"setup questions   {show['setup_questions']}\nsettings          {show['settings']}  (documented rows {show['settings_documented']})\n"
          f"core tools        {show['core_tools']}  (all {show['all_tools']})\ndoc pages         {show['doc_pages']}\n"
          f"key-guard rules   {show['key_guard_rules']}\noperator surface  {show['operator_surface']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
