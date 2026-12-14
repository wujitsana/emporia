"""Hermes keeps an index of the core names every catalog plugin imports (`scripts/ci/catalog_core_imports`, built with the
parser `hermes plugins validate` uses), and warns the author of a core change that removes one. A name this plugin reads
through `sys.modules` is invisible to it, so each such read sits beside a guarded import of the same names, made only once the
module is loaded (a lookup, no start-up run, no behavior change). This asks Hermes's own parser, in Hermes's Python."""
from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
HERMES = Path("/opt/hermes")

#: The names this plugin reads from Hermes at run time without importing them at load.
LAZY = {
    ("hermes_cli.main", "_build_cli_parser"),
    ("hermes_cli.plugins", "PluginManager"),
    *(("tools.terminal_tool", n) for n in ("tool_session_cwd", "get_session_cwd", "resolve_task_overrides", "_get_env_config",
                                           "task_env_type")),
}

PROBE = """
import json, sys
from pathlib import Path
sys.path.insert(0, {root!r})
from hermes_cli.plugin_validate_private_imports import hermes_import_sites
found = hermes_import_sites(Path({plugin!r}))
def walk(choice, out):
    for branch in choice.branches:
        out.extend((s.module, s.name) for s in branch.sites)
        for c in branch.choices:
            walk(c, out)
sites = [(s.module, s.name) for s in found.plain]
for c in found.choices:
    walk(c, sites)
print(json.dumps(sorted(set(sites))))
"""


def test_hermes_import_index_sees_the_names_read_through_sys_modules(tmp_path):
    python = HERMES / ".venv" / "bin" / "python"
    if not python.exists():
        pytest.skip("Hermes is not installed here")
    out = subprocess.run([str(python), "-I", "-B", "-c", PROBE.format(root=str(HERMES), plugin=str(PLUGIN))], cwd=str(HERMES),
                         capture_output=True, text=True, timeout=120,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "HOME": str(tmp_path)})
    assert out.returncode == 0, out.stderr[-2000:]
    seen = {tuple(x) for x in json.loads(out.stdout.strip().splitlines()[-1])}
    assert seen >= LAZY, sorted(LAZY - seen)


def test_the_marker_imports_run_only_where_the_module_is_already_loaded():
    """No module-level import of these names: the lookups sit inside the functions that already know the module is loaded."""
    for name in ("_common.py", "hermes_tree.py", "money_guard.py"):
        tree = ast.parse((PLUGIN / name).read_text())
        top = [n for n in tree.body if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] in ("tools", "hermes_cli")]
        assert not top, (name, [n.module for n in top])
