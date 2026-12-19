#!/usr/bin/env python3
"""Write `tests/corpus/guard/*.jsonl` from the guard's tests: the strings they use and the row tables of the reviews.

    python scripts/build_guard_corpus.py            # rewrite the corpus
    python scripts/build_guard_corpus.py --check    # exit 1 when the files on disk differ from what the tests give

The corpus is data once written: tests read the files, and a new guard test string or row that is not in them fails
`tests/test_guard_corpus.py`, so the person reviewing a change sees the new rows in the diff. Rewriting the corpus
means the oracle (`scripts/guard_oracle.py`) is recorded again for the new rows.
"""
from __future__ import annotations

import argparse
import ast
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("EMPORIA_NO_DOTENV", "1")

from tests.helpers import guard_corpus as gc


def harvest_strings() -> list[str]:
    """Every string constant (docstrings left out) of the guard's own test files, 4 to 3000 characters, in file order.
    Constants with three glob parts in a row are left out here as at int-216 (that guard walks the disk for them)."""
    strings: dict[str, int] = {}
    names = sorted(p for pattern in gc.TEST_GLOB for p in ROOT.glob(pattern))
    for path in names:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)
                and isinstance(n.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
                    and 4 <= len(node.value) <= 3000 and not gc.WALKS_THE_DISK.search(node.value)):
                strings[node.value] = 1
    return list(strings)


def build(base: Path) -> dict[str, list[dict]]:
    from tests import test_key_guard_matrix as matrix
    from tests import test_key_guard_review_216 as r216
    from tests import test_key_guard_shape as shape
    from tests import test_key_guard_w15 as w15
    worlds = gc.build_worlds(base)
    plain, spaced = worlds["plain"], worlds["spaced"]
    os.environ["HERMES_HOME"] = plain.H                      # the matrix spells the home variable by this
    out: dict[str, list[dict]] = {name: [] for name in gc.CORPUS_FILES}
    frozen = {row["id"] for name in gc.FROZEN_FILES for row in gc.read_rows(name)}   # a frozen row keeps its id: a string the tests
    out["strings"] = [{"text": s} for s in harvest_strings()                            # spell again is that row, not a second one
                      if not any(f"{tool}|{s}" in frozen for tool, _ in gc.STRING_TOOLS)]
    seen: set[str] = set()

    def add(file: str, prefix: str, world: str, rows, expect_of=lambda r: r[3]) -> None:
        w = worlds[world]
        for row in rows:
            name, tool, args = row[0], row[1], row[2]
            key = f"{prefix}|{name}"
            n = 1
            while key in seen:                               # a repeated name keeps its first row's id
                n += 1
                key = f"{prefix}|{name}#{n}"
            seen.add(key)
            out[file].append({"id": key, "world": world, "tool": tool, "args": gc.templatize(args, w.root),
                              "expect": expect_of(row)})

    s = plain.shape
    add("review-217", "row", "plain", shape.review_rows(s))
    add("review-217", "spaced", "spaced", shape.b1_spaced_rows(spaced.shape) + shape.b1_spaced_free_rows(spaced.shape))
    add("everyday", "row", "plain", shape.everyday_rows(s) + shape.speed_bump_rows(s))
    add("review-216", "row", "plain", r216.all_rows(s))
    refuse = lambda r: "REFUSE"
    add("w15", "w15", "plain", [(n, t, a, "") for n, t, a in w15.non_literal_calls() + w15.variable_calls() + w15.command_word_calls()],
        refuse)
    # A quoted word that is no Hermes command (`hermes 'ba*'`) is no call of the backup command, and the command policy
    # (hermes_policy) asks about a `hermes` word it has no row for: these three are listed in `tests/corpus/guard/classes.json`.
    asks = ("free|hermes 'ba*'", 'free|hermes "{backup,}"', "free|hermes '$x'")
    add("w15", "w15free", "plain", [(n, t, a, "") for n, t, a in w15.free_calls()],
        lambda r: "ASK" if r[0] in asks else "ALLOW")
    add("matrix", "matrix", "plain", [(n, t, a, "") for n, t, a in matrix.matrix(s)], refuse)
    add("matrix", "media", "plain", [(n, t, a, "") for n, t, a in matrix.media_calls(s)], refuse)
    add("matrix", "deeper", "plain", [(n, t, a, "") for n, t, a in matrix.deeper(s)], refuse)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    opts = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        built = build(Path(tmp))
    bad = []
    for name, rows in built.items():
        path = gc.corpus_path(name)
        same = path.exists() and gc.stored_text(name) == gc.rows_text(rows)       # the rows, not the compressed bytes (zlib differs)
        if opts.check:
            if not same:
                bad.append(name)
        elif same:
            print(f"{name}: {len(rows)} rows, unchanged")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gc.render_rows(name, rows))
            print(f"{name}: {len(rows)} rows")
    if bad:
        print("out of date:", ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
