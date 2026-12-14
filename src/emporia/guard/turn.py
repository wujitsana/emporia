"""`emporia guard turn begin|end --dir KEY_DIR --kind KIND [--key K] [--sender S] [--scope threads=a,b;rooms=c]`: the person's wiring
tells the server whose turn it is (`emporia.turn_record`), from the host's prompt and stop hooks.

Run by the host, never by the agent (the key guard refuses an agent's call that names it). It reads one JSON object on stdin when
there is one (a hook's input) only for its `session_id`, the turn's key; it prints nothing and never fails a host's hook: a
record that could not be written is a turn the server cannot see, which it treats the closed way.
"""
from __future__ import annotations

import json
import os
import sys

from emporia import turn_record


def _scope(text: str) -> dict[str, list[str]]:
    """`threads=a,b;rooms=c` as a scope dict (`autonomy_reads.clean_scope` keeps only what it knows)."""
    out: dict[str, list[str]] = {}
    for part in text.split(";"):
        key, _, vals = part.partition("=")
        if key.strip() and vals.strip():
            out[key.strip()] = [v.strip() for v in vals.split(",") if v.strip()]
    return out


def run(argv: list[str], stdin_text: str = "") -> int:
    """0 on success, 2 for a command line it does not know (a hook reads 2 as a block, so a wiring typo is seen at once)."""
    if not argv or argv[0] not in ("begin", "end"):
        return 2
    action, opts, it = argv[0], {"dir": "", "kind": "own", "key": "", "sender": "", "scope": ""}, iter(argv[1:])
    try:
        for a in it:
            if not a.startswith("--") or a[2:] not in opts:
                return 2
            opts[a[2:]] = next(it)
    except StopIteration:
        return 2
    key_dir = opts["dir"] or os.environ.get("EMPORIA_KEYS_DIR", "")
    if not key_dir:
        return 2
    key = opts["key"]
    if not key and stdin_text.strip():
        try:
            payload = json.loads(stdin_text)
            key = str(payload.get("session_id") or "") if isinstance(payload, dict) else ""
        except ValueError:
            key = ""
    try:
        if action == "begin":
            turn_record.begin(key_dir, opts["kind"], key or turn_record.DEFAULT_KEY, opts["sender"], _scope(opts["scope"]) or None)
        else:
            turn_record.end(key_dir, key or turn_record.DEFAULT_KEY)
    except ValueError:
        return 2
    except Exception:  # noqa: BLE001 - never fail the host's hook; the server sees no turn and fails closed
        return 0
    return 0


def main(argv: list[str]) -> int:
    try:
        text = sys.stdin.read(65536) if not sys.stdin.isatty() else ""
    except Exception:  # noqa: BLE001
        text = ""
    return run(argv, text)
