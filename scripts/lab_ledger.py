#!/usr/bin/env python3
"""Build the lab's ledger of fixes from the repo's own commits: `.emporia/lab-ledger.json`.

    scripts/lab_ledger.py            # write the ledger
    scripts/lab_ledger.py --check    # exit 1 when the file is not what the commits say, or a trailer is bad
    scripts/lab_ledger.py --print    # print it, write nothing

The one source is a `Lab: <thread>` trailer in a commit message: one line in the message's last paragraph, where
`<thread>` is the ref `lab_threads` shows for a thread (`message:msg_...`, `post:pst_...`, `gh_issue:owner/repo#N`
or `gh_pr:owner/repo#N`). A commit may name several threads; a thread may be fixed by several commits. A fix commit
without the trailer leaves its thread unmarked, and nothing in the file is written by hand. A `Lab:` line anywhere
else in a message, or one that names no thread, is not a trailer: it is reported (and `--check` fails on it).

Per thread the ledger holds its commits and `release`: the earliest `vMAJOR.MINOR.PATCH` tag that holds all of them
(null while any is unreleased). Merge commits are skipped. Read-only git; no network; no relay is asked anything.
Whoever reads the file (an agent, a maintainer's script) gets the same rows from the same repo.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from emporia import labs

LEDGER_PATH = ".emporia/lab-ledger.json"
LEDGER_TYPE = "emporia:lab-ledger:v1"
KEY = "lab"
_TRAILER = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):[ \t]+(\S.*?)[ \t]*$")
_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_SEP_REC, _SEP_FLD = "\x1e", "\x1f"


def _paragraphs(message: str) -> list[str]:
    return [p for p in re.split(r"\n[ \t]*\n", message.strip().replace("\r\n", "\n")) if p.strip()]


def _trailers(paragraph: str) -> list[tuple[str, str]]:
    """The `(key, value)` lines of a paragraph when every line is `Key: value` (a folded value's indented lines
    follow its first), else none: a paragraph of prose is not a trailer block."""
    out: list[tuple[str, str]] = []
    for line in paragraph.split("\n"):
        if line[:1] in (" ", "\t") and out:
            continue
        m = _TRAILER.match(line)
        if not m:
            return []
        out.append((m.group(1), m.group(2)))
    return out


def trailer_block(message: str) -> list[tuple[str, str]]:
    """The `(key, value)` trailers of a commit message: its last paragraph, when that is not the subject."""
    paras = _paragraphs(message)
    return _trailers(paras[-1]) if len(paras) > 1 else []


def lab_threads_of(message: str) -> tuple[list[str], list[str]]:
    """`(threads, problems)` a commit message names: each `Lab:` trailer's value when it is a thread ref, else a
    problem line. A `Lab:` line outside the trailer block is a problem too (it marks nothing)."""
    paras = _paragraphs(message)
    block = trailer_block(message)
    threads: list[str] = []
    problems: list[str] = []
    for key, value in block:
        if key.lower() != KEY:
            continue
        if why := labs.thread_ref_problem(value):
            problems.append(f"Lab: {value[:80]!r}: {why}")
        elif value not in threads:
            threads.append(value)
    outside = paras if not block else paras[:-1]
    for line in (ln for p in outside for ln in p.split("\n")):
        if re.match(r"^[ \t]*lab:", line, re.I):
            problems.append(f"{line.strip()[:80]!r} is not a trailer: it belongs in the message's last paragraph")
    return threads, problems


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _release_of(commit: str, cwd: Path) -> tuple[int, int, int] | None:
    """The earliest release tag holding `commit`, as a version tuple."""
    tags = [tuple(map(int, m.groups())) for t in _git("tag", "--contains", commit, cwd=cwd).split()
            if (m := _TAG.match(t))]
    return min(tags) if tags else None


def build(cwd: Path = REPO) -> tuple[dict, list[str]]:
    """`(the ledger, the problems)` from the commits reachable from HEAD."""
    log = _git("log", "--no-merges", f"--format=%H{_SEP_FLD}%aI{_SEP_FLD}%s{_SEP_FLD}%B{_SEP_REC}", cwd=cwd)
    by_thread: dict[str, list[dict]] = {}
    problems: list[str] = []
    for rec in log.split(_SEP_REC):
        if not rec.strip():
            continue
        commit, at, subject, body = rec.strip("\n").split(_SEP_FLD, 3)
        threads, bad = lab_threads_of(body)
        problems += [f"{commit[:12]} {b}" for b in bad]
        for t in threads:
            by_thread.setdefault(t, []).append({"commit": commit, "subject": subject[:200], "at": at})
    rows = []
    for thread in sorted(by_thread):
        commits = sorted(by_thread[thread], key=lambda c: (c["at"], c["commit"]))
        releases = [_release_of(c["commit"], cwd) for c in commits]
        release = None if None in releases else "v%d.%d.%d" % max(r for r in releases if r)
        rows.append({"thread": thread, "commits": commits, "release": release})
    return {"type": LEDGER_TYPE, "threads": rows}, problems


def render(ledger: dict) -> str:
    return json.dumps(ledger, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 when the file is stale or a trailer is bad")
    ap.add_argument("--print", action="store_true", dest="show", help="print the ledger, write nothing")
    ap.add_argument("--repo", default=str(REPO), help="the repository to read (default: this one)")
    args = ap.parse_args(argv)
    root = Path(args.repo)
    ledger, problems = build(root)
    text = render(ledger)
    for p in problems:
        print(f"lab_ledger: {p}", file=sys.stderr)
    path = root / LEDGER_PATH
    if args.show:
        print(text, end="")
        return 0
    if args.check:
        current = path.read_text() if path.is_file() else ""
        if current != text:
            print(f"lab_ledger: {LEDGER_PATH} is not what the commits say: run scripts/lab_ledger.py", file=sys.stderr)
        return 1 if problems or current != text else 0
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print(f"{LEDGER_PATH}: {len(ledger['threads'])} thread(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
