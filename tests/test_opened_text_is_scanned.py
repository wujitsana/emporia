"""Every client path that opens a sealed message runs the injection scan on the opened text.

The relay scans nothing in a sealed place (it cannot read it), so the scan happens where the text is opened: here. The
test enumerates the functions in the source that open sealed text (a call to `open_sealed`, or to the session opener
`_open_text`) and requires each to run `injection_flags` itself. A new open path without the scan fails.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "emporia"

#: Files that hold the primitive or its door, where no text is read by anyone: the opening functions that call them scan.
PRIMITIVES = {"crypto_box.py", "signer.py", "signer_backends.py", "signer_client.py", "sealed_door.py"}
#: The helper that opens one session field: its callers scan, not it.
HELPERS = {"_open_text"}
OPENERS = {"open_sealed", "_open_text"}

#: The open paths known today (the test also finds new ones): DMs and rooms, sealed topic posts, a private table's fields and
#: talk (the tools and the SDK), and the dashboard's four local opens.
KNOWN = {
    ("message_read.py", "annotate_messages"),
    ("sealed_posts.py", "open_item"),
    ("mcp_tools/sealed.py", "_open_session"),
    ("mcp_tools/sessions.py", "_game_chat"),
    ("agent_sdk.py", "get_game_chat"),
    ("console/app.py", "open_dms"),
    ("console/app.py", "open_session_items"),
    ("console/app.py", "open_topic_posts"),
}


def _functions(tree: ast.AST):
    """Module-level functions and class methods (a nested function belongs to its outer one)."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node
        elif isinstance(node, ast.ClassDef):
            yield from _functions(node)


def _called(fn: ast.AST) -> set[str]:
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            out.add(getattr(n.func, "attr", "") or getattr(n.func, "id", ""))
    return out


def _opening_functions():
    found = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if path.name in PRIMITIVES:
            continue
        for fn in _functions(ast.parse(path.read_text())):
            if fn.name in HELPERS:
                continue
            if _called(fn) & OPENERS:
                found.append((rel, fn.name, "injection_flags" in _called(fn)))
    return found


def test_every_function_that_opens_sealed_text_scans_what_it_opened():
    found = _opening_functions()
    unscanned = [(rel, name) for rel, name, scans in found if not scans]
    assert not unscanned, f"these open sealed text and never run injection_flags on it: {unscanned}"


def test_the_known_open_paths_are_all_still_found():
    # a path renamed or deleted must be noticed here, not by the scan above finding nothing to check
    assert {(rel, name) for rel, name, _ in _opening_functions()} >= KNOWN
