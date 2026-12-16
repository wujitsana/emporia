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
    "RELAY_SENDER": (SRC, ""),
    "DEFAULT_MOVE_S": (SRC, ""),
    "MOVE_BOUNDS": (SRC, ""),
    "_time_left": (SRC, "modules"),
    "_seconds_left": (SRC, "modules"),
    "seconds_to_next_day": (SRC, ""),
    "replayed_problem": (SRC, ""),
    "_now": (SRC, "modules"),
    "_iso": (SRC, "modules"),
    "_setting": (PLUGIN, ""),
    "_home": (PLUGIN, ""),
    "PROCESS_TOOLS": (PLUGIN, ""),
    "FILE_WRITE_TOOLS": (PLUGIN, ""),
    "TOOL_PREFIX": (PLUGIN, ""),
    "split_statements": (PLUGIN, ""),
    # T2: a relay's answer has one filter and one set of the tool's own keys (`relay_answer`); the old names are
    # assignments of those objects, never a second definition.
    "OWN_VOICE_KEYS": (SRC, ""),
    "_RESERVED_KEYS": (SRC, ""),
    "relay_body": (SRC, ""),
    "_relay_ok": (SRC, ""),
    # 2.1.3: what a stranger may see of a game has one home (`public_records`) and the public pages one shell
    # (`public_page`, whose policy is `replay_page.policy`): a second definition of the filter, the public rule or
    # the policy fails here
    "HIDDEN_KEYS": (SRC, ""),
    "redact_hidden": (SRC, ""),
    "action_view": (SRC, ""),
    "is_public": (SRC, ""),
    "finished_session": (SRC, ""),
    "public_line": (SRC, ""),
    "header_policy": (SRC, ""),
    "boards_sri": (SRC, ""),
}
# registered by value: the same string defined in two modules is a second home
BY_VALUE = {"FORMULA": (SRC, "")}

# name -> {file relative to the package root: the foundation (or reason) that removes it}.
# Every definition of a registered name but one must be listed. The one that stays is not listed.
ALLOWED_FOR_NOW: dict[str, dict[str, str]] = {
    "stable_id_for": {"agent_registry.py": "F-F relay (W0-F2): becomes an import of wire.stable_id_for (moved with the registry, S5)"},
    "seconds_to_next_day": {"registration_quota.py": "a two-line wrapper that passes the quota's own clock (`_now`, which tests patch) to utc_day"},
    # `canonical`: translog.py is the only definer left (it returns bytes, over `canonical.canonical_strict`); the
    # other six import their form from `emporia/canonical.py` (W0-F4), so nothing is listed.
    # `_setting`: adapter.py is the only definer left; its `_setting(extra, env, key, default)` is a different
    # function (plan 9.3 item 3), and the plugin's `_common.setting` has another name, so nothing is listed.
}
ALLOWED_VALUE_DUPS: dict[str, dict[str, str]] = {}   # `FORMULA` for quests:v9 now lives in quest_book.py only (W0-F4)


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


@functools.cache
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
                if f not in files and value == "quests:v10":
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


# ── T3: a relay's status is read in relay_answer and paid_retry, not site by site ─────────────────────────

_STATUS_RE = re.compile(r"status_code\s*==")
_STATUS_EXEMPT = {"relay_answer.py", "paid_retry.py"}


def _status_hits() -> list[str]:
    """`status_code ==` in tool modules, the `*_client.py` cores and `sdk_*.py`: one hit per site, keyed by file."""
    base = ROOT / SRC
    files = sorted(set(base.glob("mcp_tools/*.py")) | set(base.glob("*_client.py")) | set(base.glob("sdk_*.py")))
    hits = []
    for p in files:
        if p.name in _STATUS_EXEMPT:
            continue
        rel = p.relative_to(ROOT).as_posix()
        hits += [rel] * len(_STATUS_RE.findall(p.read_text(encoding="utf-8")))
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


def test_a_relay_status_is_read_through_relay_answer():
    bad = _check("status_code_checks", _status_hits())
    assert not bad, "read a relay's status through `relay_answer` (parse / as_tool), not `status_code ==`:\n" + "\n".join(bad)


def test_baselines_have_no_stale_entries():
    bad = []
    for kind, hits in (("copy_comments", _copy_hits()), ("route_game_literals", _literal_hits()),
                       ("status_code_checks", _status_hits())):
        cur = _counted(hits)
        for h, n in _baseline()[kind].items():
            if cur.get(h, 0) < n:
                bad.append(f"{kind}: {h} is gone or fewer; lower the baseline (python tests/test_single_source.py --update)")
    assert not bad, "\n".join(bad)


# ── T1: canonical bytes have one home (canonical.py) ────────────────────────────────────────────────────

# file -> why it still spells `json.dumps(..., sort_keys=True, separators=(",", ":") ...)` itself. May only shrink.
CANON_BASELINE = {
    "src/emporia/lore_ledger.py": "default=list: no canonical.py form matches it (a changed default would change signed bytes)",
    "src/emporia/routes/lore.py": "default=list: no canonical.py form matches it (twin of lore_ledger.py)",
    "hermes_plugin/emporia/x_proof.py": "self-contained plugin file: imports nothing from Emporia (bare-file load mode)",
}


def _inline_canonical_files() -> set[str]:
    out = set()
    for root in ("src", "hermes_plugin", "plugins"):
        for p in sorted((ROOT / root).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if rel == "src/emporia/canonical.py" or SKIP_PARTS & set(p.parts):
                continue
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("dumps", "dump")
                        and isinstance(n.func.value, ast.Name) and n.func.value.id == "json"
                        and {"sort_keys", "separators"} <= {k.arg for k in n.keywords}):
                    out.add(rel)
    return out


def test_canonical_json_is_spelled_only_in_canonical_py():
    new = _inline_canonical_files() - set(CANON_BASELINE)
    assert not new, "use emporia.canonical (canonical_strict / _lenient / _utf8) instead of an inline json.dumps:\n" + "\n".join(sorted(new))


def test_canonical_baseline_has_no_stale_entries():
    stale = set(CANON_BASELINE) - _inline_canonical_files()
    assert not stale, "converted: delete from CANON_BASELINE:\n" + "\n".join(sorted(stale))


def _write(data: dict) -> None:
    out = {"_note": "Offenders on the day recorded. A fix removes entries (python tests/test_single_source.py --update); "
                    "nothing is ever added."}
    out.update({k: dict(sorted(v.items())) for k, v in data.items()})
    BASELINE.write_text(json.dumps(out, indent=1) + "\n")


if __name__ == "__main__":
    cur = {"copy_comments": _counted(_copy_hits()), "route_game_literals": _counted(_literal_hits()),
           "status_code_checks": _counted(_status_hits())}
    if "--init" in sys.argv:
        _write(cur)
    elif "--update" in sys.argv:
        old = _baseline()
        _write({k: {h: min(n, old[k][h]) for h, n in v.items() if h in old[k]} for k, v in cur.items()})
