"""The plugin imports no module of Hermes's own: its reads are asked of `_common.host`, each caller keeping its own fallback.
The dashboard's backend, which Hermes loads apart from the plugin, is the one file that does."""
from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"
#: Hermes's own top-level modules.
ROOTS = {"agent", "gateway", "hermes_cli", "hermes_constants", "hermes_state", "model_tools", "persistence",
         "persistence_assembly", "plugins", "run_agent", "tools", "toolsets", "cron", "cli", "utils"}
DASHBOARD = PLUGIN / "dashboard" / "plugin_api.py"
def _functions(path: Path) -> set[str]:
    return {n.name for n in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}


def _core_imports(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = [node.module]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str) \
                and ast.unparse(node.func) in ("importlib.import_module", "import_module", "__import__"):
            names = [node.args[0].value]
        else:
            continue
        found += [f"{path.name}:{node.lineno} {n}" for n in names if n.split(".")[0] in ROOTS]
    return found


def test_the_plugin_imports_no_hermes_module():
    elsewhere = [hit for path in sorted(PLUGIN.rglob("*.py")) if path != DASHBOARD for hit in _core_imports(path)]
    assert not elsewhere, f"ask `_common.host` instead: {elsewhere}"
    assert _core_imports(DASHBOARD), "the scan found nothing at all"


def test_every_call_of_a_host_read_has_a_fallback():
    reads = _functions(PLUGIN / "plain_host.py") - {"_absent"}
    bare = []
    for path in sorted(PLUGIN.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        guarded = {id(n) for t in ast.walk(tree) if isinstance(t, ast.Try)
                   and any(h.type is None or {"ImportError", "Exception"} & {getattr(x, "id", "") for x in ast.walk(h.type)}
                           for h in t.handlers)
                   for stmt in t.body for n in ast.walk(stmt)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                    and n.func.value.id in ("host", "_host") and n.func.attr in reads and id(n) not in guarded:
                bare.append(f"{path.name}:{n.lineno} {n.func.attr}")
    assert not bare, f"wrap in try (the Hermes name may be absent): {bare}"


def test_every_host_has_the_same_reads():
    plain = _functions(PLUGIN / "plain_host.py") - {"_absent"}
    assert plain == _functions(PLUGIN / "sdk_host.py") - {"install", "use", "_bound", "_make_below_a_live_profile"}
    assert set() < _functions(REPO / "src" / "emporia" / "host.py") <= plain
