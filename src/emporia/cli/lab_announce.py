"""`emporia lab NAME announce SLUG [--dir REPO]`: the lines a lab's own person can post to say what the repo's
fix commits settled, drafted from the ledger of fixes (`scripts/lab_ledger.py`, read through its own `build`).

A person's verb, run in their own terminal. It reads the repo's git history and the lab's threads and prints one
fixed-template line per thread that a `Lab:` trailer names and whose state the lab has not yet moved to `fixed`,
`in release` or `declined`. Nothing from a thread's text enters a line (only the ref, the short commit and the
release tag); it posts nothing and calls no one: the person copies a line into the thread as a `status` reply, or not.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from collections.abc import Callable
from typing import Any

_DONE = ("fixed", "in_release", "declined")
_MAX_LINES = 20


def _ledger_module():
    """`scripts/lab_ledger.py` of the Emporia checkout, loaded by path (it is not part of the installed package);
    None when this install has no checkout."""
    path = Path(__file__).resolve().parents[3] / "scripts" / "lab_ledger.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("emporia_lab_ledger", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def draft(rows: list[dict], states: dict[str, str]) -> list[dict]:
    """The announcements for ledger `rows` given each thread's `states` (ref -> state): a row whose thread the lab
    already shows as fixed, in release or declined is left out; at most `_MAX_LINES`, in the ledger's order."""
    out = []
    for row in rows:
        ref = row["thread"]
        if states.get(ref) in _DONE:
            continue
        commit = row["commits"][-1]["commit"][:12]
        if row.get("release"):
            line = f"status in release: fixed by {commit}; shipped in {row['release']}"
        else:
            line = f"status fixed: fixed by {commit}; not yet in a release"
        out.append({"thread": ref, "line": line})
    return out[:_MAX_LINES]


def run(slug: str, repo_dir: str, call: Callable[..., Any], as_json: bool) -> int:
    from emporia.wire import path_id
    mod = _ledger_module()
    if mod is None:
        print("lab announce: scripts/lab_ledger.py is not in this install; run it from an Emporia checkout")
        return 1
    root = Path(repo_dir or ".").expanduser().resolve()
    ledger, problems = mod.build(root)
    for p in problems:
        print(f"lab announce: {p}")
    th = call("GET", f"/labs/{path_id(slug)}/threads")
    states = {t["ref"]: t.get("state", "open") for t in th.get("threads") or [] if isinstance(t, dict) and "ref" in t}
    lines = draft(ledger["threads"], states)
    if as_json:
        print(json.dumps({"lab": slug, "announcements": lines}, indent=2))
        return 0
    for item in lines:
        print(f"  {item['thread']:<34} {item['line']}")
    if not lines:
        print("  nothing to announce: every thread the commits name is already fixed, in a release or declined")
    else:
        print("  drafts only: post one in its thread as a reply (kind other, the label being the first words) "
              "if you maintain the lab; nothing was sent")
    return 0
