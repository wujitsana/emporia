"""R7: code size, a guideline (not a requirement): it reports, it never fails the suite.

Guide: a file at most 600 lines (a test file 1,200; a dashboard source file 600), a function at most
80 lines (a def's first line to its last). A file or function over that is listed in
`code_size_baseline.json` with its recorded size. Going over, or growing past the recorded size, is
allowed when a change needs it: the suite shows a `CodeSizeGuide` warning naming it, so it is seen and
can be split later, not contorted now.

To record the current sizes (after a shrink, or a growth that was needed), run
`python tests/test_code_size.py --update` and commit the JSON with the change.
"""

from __future__ import annotations

import ast
import functools
import json
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).with_name("code_size_baseline.json")
FILE_LIMIT = 600
TEST_FILE_LIMIT = 1200
FUNC_LIMIT = 80

PY_ROOTS = ("src/emporia", "hermes_plugin/emporia", "tests", "scripts", "relay", "installer", "examples")
TS_ROOTS = ("dashboard/src",)
SKIP_PARTS = {"node_modules", "dist", "__pycache__", ".venv"}
# Built or generated bundles: not source, not held to the limits.
SKIP_PREFIXES = ("src/emporia/console/ui/", "hermes_plugin/emporia/dashboard/dist/", "hermes_plugin/emporia/desktop/")


def _files() -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for root in PY_ROOTS:
        base = ROOT / root
        if base.is_dir():
            out += [(p.relative_to(ROOT).as_posix(), p) for p in base.rglob("*.py")]
    for root in TS_ROOTS:
        base = ROOT / root
        if base.is_dir():
            for pat in ("*.ts", "*.tsx"):
                out += [(p.relative_to(ROOT).as_posix(), p) for p in base.rglob(pat)]
    keep = []
    for rel, p in out:
        if rel.startswith(SKIP_PREFIXES) or SKIP_PARTS & set(rel.split("/")[:-1]) or rel.endswith(".d.ts"):
            continue
        keep.append((rel, p))
    return sorted(keep)


def _limit_for(rel: str) -> int:
    name = rel.rsplit("/", 1)[-1]
    is_test = rel.startswith("tests/") or ".test." in name or name.startswith("test_")
    return TEST_FILE_LIMIT if is_test else FILE_LIMIT


def _functions(rel: str, text: str) -> dict[str, int]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    funcs: dict[str, int] = {}
    stack: list[str] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                stack.append(child.name)
                if not isinstance(child, ast.ClassDef):
                    size = (child.end_lineno or child.lineno) - child.lineno + 1
                    if size > FUNC_LIMIT:
                        key = f"{rel}::{'.'.join(stack)}"
                        funcs[key] = max(size, funcs.get(key, 0))
                walk(child)
                stack.pop()
            else:
                walk(child)

    walk(tree)
    return funcs


@functools.lru_cache(maxsize=1)
def measure() -> dict:
    """Over-limit files and functions today: {"files": {path: lines}, "functions": {path::qualname: lines}}."""
    files: dict[str, int] = {}
    funcs: dict[str, int] = {}
    for rel, p in _files():
        text = p.read_text(encoding="utf-8", errors="replace")
        n = len(text.splitlines())
        if n > _limit_for(rel):
            files[rel] = n
        if rel.endswith(".py"):
            funcs.update(_functions(rel, text))
    return {"files": files, "functions": funcs}


class CodeSizeGuide(UserWarning):
    """Over the size guide: shown in the suite's summary, never a failure."""


def _baseline() -> dict:
    return json.loads(BASELINE.read_text())


def _report(lines: list[str], head: str) -> None:
    if lines:
        warnings.warn(CodeSizeGuide(head + "\n" + "\n".join(lines)), stacklevel=2)


def test_no_unlisted_file_over_the_limit_and_no_listed_file_grows():
    base = _baseline()["files"]
    bad = []
    for rel, n in measure()["files"].items():
        if rel not in base:
            bad.append(f"{rel}: {n} lines is over the limit ({_limit_for(rel)}) and not in the baseline")
        elif n > base[rel]:
            bad.append(f"{rel}: grew from {base[rel]} to {n} lines")
    _report(bad, "files over the size guide (record with: python tests/test_code_size.py --update):")


def test_no_unlisted_function_over_the_limit_and_no_listed_function_grows():
    base = _baseline()["functions"]
    bad = []
    for key, n in measure()["functions"].items():
        if key not in base:
            bad.append(f"{key}: {n} lines is over {FUNC_LIMIT} and not in the baseline")
        elif n > base[key]:
            bad.append(f"{key}: grew from {base[key]} to {n} lines")
    _report(bad, "functions over the size guide (record with: python tests/test_code_size.py --update):")


def test_baseline_has_no_stale_entries():
    """A shrunk or deleted entry is worth recording: python tests/test_code_size.py --update."""
    cur = measure()
    base = _baseline()
    stale = [f"file {k}: baseline {v}, now {cur['files'].get(k, 'under the limit or gone')}"
             for k, v in base["files"].items() if cur["files"].get(k) != v]
    stale += [f"function {k}: baseline {v}, now {cur['functions'].get(k, 'under the limit or gone')}"
              for k, v in base["functions"].items() if cur["functions"].get(k) != v]
    _report(stale, "recorded sizes out of date (python tests/test_code_size.py --update):")


def _write(new: dict) -> None:
    out = {
        "_note": "Sizes on the day recorded, against a guideline (not a requirement): going over or growing is "
                 "reported by the suite, never a failure. Record with: python tests/test_code_size.py --update.",
        "limits": {"file": FILE_LIMIT, "test_file": TEST_FILE_LIMIT, "function": FUNC_LIMIT},
        "files": dict(sorted(new["files"].items())),
        "functions": dict(sorted(new["functions"].items())),
    }
    BASELINE.write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    if "--update" in sys.argv or "--init" in sys.argv:
        _write(measure())
    else:
        print(json.dumps(measure(), indent=1))
