#!/usr/bin/env python3
"""Record what the key guard of one commit says of every row of the corpus (`tests/corpus/guard/`).

    python scripts/build_guard_baseline.py SHA LABEL      # writes tests/corpus/guard/baseline-LABEL.jsonl.gz
    python scripts/build_guard_baseline.py HERE LABEL     # the guard in this working tree (a proof of an equal refactor)

The guard is read from `git archive SHA` into a throwaway folder and run as a bare file, over worlds built on disk, with
every call read as the person's own turn. An older guard (a sha other than this tree) is not run on a row whose word
has three glob parts in a row: it walks the disk for them (the int-216 guard: seconds to minutes and 1.2 GB), and
those rows are the head's own. A row is recorded as (id, action, message hash, rule key).
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("EMPORIA_NO_DOTENV", "1")

from tests.helpers import guard_corpus as gc


def record(plugin_dir: Path, skip_walks: bool) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        worlds = gc.build_worlds(Path(tmp) / "worlds")
        templates = [t for t in gc.all_templates() if not (skip_walks and t["walks"])]
        guard = gc.load_guard_dir(plugin_dir)
        return gc.verdicts_of(guard, gc.calls_for(templates, worlds))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("sha", help="a commit, or HERE for the working tree")
    ap.add_argument("label")
    opts = ap.parse_args()
    home = tempfile.mkdtemp()
    os.environ["HERMES_HOME"] = home
    started = time.time()
    if opts.sha == "HERE":
        verdicts = record(ROOT / "hermes_plugin" / "emporia", skip_walks=False)
        sha = "working tree"
    else:
        with tempfile.TemporaryDirectory() as tmp:
            verdicts = record(gc.archive_dir(opts.sha, Path(tmp)), skip_walks=opts.sha not in _head_shas())
        sha = opts.sha
    gc.write_baseline(opts.label, sha, verdicts)
    print(f"{opts.label}: {len(verdicts)} rows in {time.time() - started:.0f} s")
    return 0


def _head_shas() -> set[str]:
    """The commits whose guard is known to read a triple-glob word without walking the disk (int-219 and later)."""
    return {"efff4c88", "4ef70ffb", "acdc4cd1", "3d5917c5"}


if __name__ == "__main__":
    sys.exit(main())
