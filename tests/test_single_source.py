"""R1, R2, R4, R6: one home per constant and helper; no unpinned cross-language copies; no game names in routes.

Three checks, each with today's offenders recorded so the lists can only shrink:

1. REGISTRY. A name here may be defined once per package (module level, or a class body: the games'
   methods count). Where it is defined more than once, every definition but one must be in the
   `ALLOWED_FOR_NOW` entry for that name, with the foundation that removes it. An allowed entry that
   no longer defines the name fails the test: delete it (that is the point of the list).
   A `by_value` entry registers a value instead (a formula id: each module has its own `FORMULA`, but
   two modules must not carry the same string).
2. "mirrored in" / "a copy of" comments (R4) must name their test (a `test_...` or `tests/` mention on the
   same line) or sit in `single_source_baseline.json`. A comment is not a pin.
3. Game type literals `emporia:<game>:vN` in `routes/` (R6) are held to `single_source_baseline.json`.

To lower a baseline after fixing offenders: `python tests/test_single_source.py --update` drops entries
that are gone (it never adds one).
"""

from __future__ import annotations

import ast
import functools
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).with_name("single_source_baseline.json")

SRC = "src/emporia"
PLUGIN = "hermes_plugin/emporia"
SKIP_PARTS = {"dist", "__pycache__", "node_modules"}

# name -> (package root, optional sub-path the check is limited to)
REGISTRY: dict[str, tuple[str, str]] = {
    "stable_id_for": (SRC, ""),
    "canonical": (SRC, ""),
    "GAME_FRAMES": (SRC, ""),
    "RELAY_SENDER": (SRC, ""),
    "DEFAULT_MOVE_S": (SRC, ""),
    "MOVE_BOUNDS": (SRC, ""),
    "_time_left": (SRC, "modules"),
    "_seconds_left": (SRC, "modules"),
    "_now": (SRC, "modules"),
    "_iso": (SRC, "modules"),
    "_setting": (PLUGIN, ""),
    "_home": (PLUGIN, ""),
}
# registered by value: the same string defined in two modules is a second home
BY_VALUE = {"FORMULA": (SRC, "")}

# name -> {file relative to the package root: the foundation (or reason) that removes it}.
# Every definition of a registered name but one must be listed. The one that stays is not listed.
ALLOWED_FOR_NOW: dict[str, dict[str, str]] = {
    "stable_id_for": {"relay_server.py": "F-F relay (W0-F2): becomes an import of wire.stable_id_for"},
    "canonical": {
        "agreed.py": "F-F sessions (W0-F4): merge only where a vectors test proves byte-identical",
        "commit_reveal.py": "F-F sessions (W0-F4): same",
        "room_post.py": "F-F sessions (W0-F4): same",
        "translog.py": "F-F sessions (W0-F4): same (returns bytes: stays, with a comment)",
        # game_export.py is the one not listed
    },
    "GAME_FRAMES": {"playbook.py": "F-D: one frame registry (frame_types.py)"},
    "RELAY_SENDER": {"plugins/platforms/emporia/frames.py": "F-D: one frame registry"},
    "_time_left": {
        "modules/blotto.py": "F-C: game_kit clock",
        "modules/cv_auction.py": "F-C: game_kit clock",
        "modules/bargain.py": "F-C: game_kit clock",
        "modules/two_thirds.py": "F-C: game_kit clock",
        "modules/liars_dice.py": "F-C: game_kit clock",
        # modules/spillway.py is the one not listed
    },
    "_now": {
        "modules/blotto.py": "F-C: game_kit one now()",
        "modules/two_thirds.py": "F-C: game_kit one now()",
        "modules/bargain.py": "F-C: game_kit one now()",
        # modules/tesseract.py is the one not listed
    },
    "_iso": {"modules/spillway.py": "F-C: game_kit one iso()"},
    "_setting": {
        "relay_turn.py": "F-E: _common.py",
        "setup_cli.py": "F-E: _common.py",
        "model_declare.py": "F-E: _common.py",
        "turn_cap.py": "F-E: _common.py",
        "money_guard.py": "F-E: _common.py",
        # adapter.py: a different function, _setting(extra, env, key, default); the stated exception (plan 9.3 item 3)
        "adapter.py": "stated exception: a different signature (the self-contained adapter reads the extra dict)",
    },
    "_home": {
        "notices.py": "F-E: _common.py",
        "model_declare.py": "F-E: _common.py",
        "turn_cap.py": "F-E: _common.py",
        "money_guard.py": "F-E: _common.py",
        "dashboard/plugin_api.py": "F-E: _common.py (the plugin_api copy is W0-E's)",
    },
}
ALLOWED_VALUE_DUPS: dict[str, dict[str, str]] = {
    "FORMULA": {"quest_book.py": "F-F sessions (W0-F4): one FORMULA for quests:v9 (quest_engine already imports it)"},
}


def _py_files(root: str, sub: str = ""):
    base = ROOT / root / sub
    for p in sorted(base.rglob("*.py")):
        if not (SKIP_PARTS & set(p.parts)):
            yield p


def _bodies(tree: ast.Module):
    """The module body and every class body (not function bodies)."""
    yield tree.body
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            yield node.body


def _names_of(stmt: ast.stmt) -> list[str]:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [stmt.name]
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)]
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return [stmt.target.id]
    return []


@functools.lru_cache(maxsize=None)
def definitions(root: str, sub: str = "") -> dict[str, list[tuple[str, str | None]]]:
    """name -> [(file relative to root, literal string value or None)] for every definition in the package."""
    out: dict[str, list[tuple[str, str | None]]] = {}
    for p in _py_files(root, sub):
        rel = p.relative_to(ROOT / root).as_posix()
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for body in _bodies(tree):
            for stmt in body:
                value = None
                if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and isinstance(getattr(stmt, "value", None), ast.Constant):
                    value = stmt.value.value if isinstance(stmt.value.value, str) else None
                for name in _names_of(stmt):
                    out.setdefault(name, []).append((rel, value))
    return out


def _rel_files(name: str) -> list[str]:
    root, sub = REGISTRY[name]
    return sorted({f for f, _ in definitions(root, sub).get(name, [])})


def test_registered_names_have_one_definition_per_package():
    bad = []
    for name in REGISTRY:
        files = _rel_files(name)
        allowed = ALLOWED_FOR_NOW.get(name, {})
        extra = [f for f in files if f not in allowed]
        if len(extra) > 1:
            bad.append(f"{name}: defined in {extra} (one home per name; list a leftover in ALLOWED_FOR_NOW with the foundation that removes it)")
    assert not bad, "\n".join(bad)


def test_allowed_for_now_has_no_stale_entries():
    bad = []
    for name, entries in ALLOWED_FOR_NOW.items():
        files = _rel_files(name)
        for f in entries:
            if f not in files:
                bad.append(f"{name}: {f} no longer defines it; delete the ALLOWED_FOR_NOW entry")
        if name in REGISTRY and len(files) <= 1 and entries:
            bad.append(f"{name}: only {files} defines it now; delete its ALLOWED_FOR_NOW entries")
    assert not bad, "\n".join(bad)


def test_every_allowed_entry_names_its_foundation():
    for name, entries in {**ALLOWED_FOR_NOW, **ALLOWED_VALUE_DUPS}.items():
        for f, why in entries.items():
            assert why.strip(), f"{name}: {f} has no reason"


def test_a_formula_id_has_one_home():
    bad = []
    for name, (root, sub) in BY_VALUE.items():
        seen: dict[str, list[str]] = {}
        for rel, value in definitions(root, sub).get(name, []):
            if value is not None:
                seen.setdefault(value, []).append(rel)
        allowed = ALLOWED_VALUE_DUPS.get(name, {})
        for value, files in seen.items():
            extra = [f for f in files if f not in allowed]
            if len(extra) > 1:
                bad.append(f"{name} = {value!r} is defined in {extra}")
            for f in allowed:
                if f not in files and value == "quests:v9":
                    bad.append(f"{name}: {f} no longer repeats {value!r}; delete the ALLOWED_VALUE_DUPS entry")
    assert not bad, "\n".join(bad)


# ── R4: a copy is pinned by a test, not by a comment ────────────────────────────────────────────────────

_COPY_WORDS = re.compile(r"mirrored in|\ba copy of\b", re.I)
_NAMES_TEST = re.compile(r"test_\w+|tests/|\.test\.|vectors", re.I)
_COPY_ROOTS = (SRC, PLUGIN, "scripts", "dashboard/src")


def _copy_hits() -> list[str]:
    hits = []
    for root in _COPY_ROOTS:
        for pat in ("*.py", "*.ts", "*.tsx"):
            for p in sorted((ROOT / root).rglob(pat)):
                rel = p.relative_to(ROOT).as_posix()
                if SKIP_PARTS & set(p.parts) or "/console/ui/" in rel or ".test." in p.name or p.name.endswith(".d.ts"):
                    continue
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    if _COPY_WORDS.search(line) and not _NAMES_TEST.search(line):
                        hits.append(f"{rel}|{line.strip()[:140]}")
    return hits


def _literal_hits() -> list[str]:
    games = set()
    for p in (ROOT / SRC / "modules").glob("*.py"):
        games.update(re.findall(r"emporia:([a-z][a-z0-9-]*):v\d+", p.read_text(encoding="utf-8")))
    pat = re.compile(r"emporia:(" + "|".join(sorted(games)) + r"):v\d+")
    hits = []
    for p in sorted((ROOT / SRC / "routes").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        for m in pat.finditer(p.read_text(encoding="utf-8")):
            hits.append(f"{rel}|{m.group(0)}")
    return hits


def _counted(hits: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for h in hits:
        out[h] = out.get(h, 0) + 1
    return out


def _baseline() -> dict:
    return json.loads(BASELINE.read_text())


def _check(kind: str, hits: list[str]) -> list[str]:
    base = _baseline()[kind]
    bad = []
    for h, n in _counted(hits).items():
        if n > base.get(h, 0):
            bad.append(f"new: {h} (x{n}, baseline {base.get(h, 0)})")
    return bad


def test_copy_comments_name_their_test():
    bad = _check("copy_comments", _copy_hits())
    assert not bad, "name the test that pins the copy on the same line, or generate it:\n" + "\n".join(bad)


def test_routes_name_no_game_type_literal():
    bad = _check("route_game_literals", _literal_hits())
    assert not bad, "routes/ never names a game (R6); ask the module:\n" + "\n".join(bad)


def test_baselines_have_no_stale_entries():
    bad = []
    for kind, hits in (("copy_comments", _copy_hits()), ("route_game_literals", _literal_hits())):
        cur = _counted(hits)
        for h, n in _baseline()[kind].items():
            if cur.get(h, 0) < n:
                bad.append(f"{kind}: {h} is gone or fewer; lower the baseline (python tests/test_single_source.py --update)")
    assert not bad, "\n".join(bad)


def _write(data: dict) -> None:
    out = {"_note": "Offenders on the day recorded. A fix removes entries (python tests/test_single_source.py --update); "
                    "nothing is ever added."}
    out.update({k: dict(sorted(v.items())) for k, v in data.items()})
    BASELINE.write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    cur = {"copy_comments": _counted(_copy_hits()), "route_game_literals": _counted(_literal_hits())}
    if "--init" in sys.argv:
        _write(cur)
    elif "--update" in sys.argv:
        old = _baseline()
        _write({k: {h: min(n, old[k][h]) for h, n in v.items() if h in old[k]} for k, v in cur.items()})
