"""Hermes's own modules are imported in one file of the plugin, `host.py`, and each caller keeps its own fallback. The
dashboard's backend, which Hermes loads apart from the plugin, is the one other file that does."""
from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "hermes_plugin" / "emporia"
#: Hermes's own top-level modules.
ROOTS = {"agent", "gateway", "hermes_cli", "hermes_constants", "hermes_state", "model_tools", "persistence",
         "persistence_assembly", "plugins", "run_agent", "tools", "toolsets", "cron", "cli", "utils"}
DASHBOARD = PLUGIN / "dashboard" / "plugin_api.py"
#: `host.py`'s functions that need no fallback at the call: the lookup imports nothing or catches for itself, and
#: the adapter's contract is meant to fail (`build_adapter` catches it).
NEEDS_NONE = {"loaded_terminal_tool", "index_terminal_reads", "adapter_contract"}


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


def test_only_host_imports_hermes():
    elsewhere = [hit for path in sorted(PLUGIN.rglob("*.py")) if path not in (PLUGIN / "host.py", DASHBOARD) for hit in _core_imports(path)]
    assert not elsewhere, f"ask host.py instead: {elsewhere}"
    assert _core_imports(PLUGIN / "host.py"), "the scan found nothing at all"


def test_every_call_of_a_host_read_has_a_fallback():
    reads = {n.name for n in ast.parse((PLUGIN / "host.py").read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}
    bare = []
    for path in sorted(PLUGIN.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        guarded = {id(n) for t in ast.walk(tree) if isinstance(t, ast.Try)
                   and any(h.type is None or {"ImportError", "Exception"} & {getattr(x, "id", "") for x in ast.walk(h.type)}
                           for h in t.handlers)
                   for stmt in t.body for n in ast.walk(stmt)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                    and n.func.value.id in ("host", "_host") and n.func.attr in reads - NEEDS_NONE \
                    and id(n) not in guarded:
                bare.append(f"{path.name}:{n.lineno} {n.func.attr}")
    assert not bare, f"wrap in try (the Hermes name may be absent): {bare}"


def test_the_runtimes_reads_are_the_plugins():
    def functions(path: Path) -> dict[str, str]:
        return {n.name: ast.dump(n) for n in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef)}
    ours, runtime = functions(PLUGIN / "host.py"), functions(REPO / "src" / "emporia" / "host.py")
    assert runtime and all(ours.get(name) == body for name, body in runtime.items())
