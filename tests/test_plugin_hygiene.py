"""Hermes hygiene for the plugin: the skill index rows, the guarded Hermes imports, one name in three places, and the
one folder maker. Each keeps the plugin loading on an older or newer Hermes than the one it was built on."""
from __future__ import annotations

import ast
import importlib.util
import sys
import json
import re
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
#: Hermes's own top-level modules: what a plugin may not assume is there on every Hermes it supports.
HERMES_ROOTS = {"hermes_constants", "hermes_cli", "hermes_state", "gateway", "plugins", "agent", "tools", "run_agent",
                "model_tools"}
#: The platform adapter is the one file that is the Hermes gateway's own contract: it is only imported when the
#: platform registers, and a Hermes without these names cannot run it at all (the failure is loud, not silent).
HARD_CONTRACT = {"adapter.py"}


def _load(name: str):
    if name == "__init__":                   # the package's own file imports its siblings: load it as a package
        spec = importlib.util.spec_from_file_location("emporia_hygiene_pkg", PLUGIN / "__init__.py",
                                                      submodule_search_locations=[str(PLUGIN)])
    else:
        spec = importlib.util.spec_from_file_location(f"emporia_hygiene_{name}", PLUGIN / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def _catches_import_errors(node: ast.Try) -> bool:
    for h in node.handlers:
        names = [] if h.type is None else [h.type] if not isinstance(h.type, ast.Tuple) else list(h.type.elts)
        if h.type is None or any(getattr(n, "id", "") in {"ImportError", "ModuleNotFoundError", "Exception",
                                                           "BaseException"} for n in names):
            return True
    return False


def _unguarded_hermes_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots = [node.module.split(".")[0]]
        elif isinstance(node, ast.Import):
            roots = [a.name.split(".")[0] for a in node.names]
        else:
            continue
        if not HERMES_ROOTS & set(roots):
            continue
        cur, guarded = node, False
        while cur in parents:
            cur = parents[cur]
            # only the `try` body guards: an import in an `except` or `finally` block does not
            if isinstance(cur, ast.Try) and _catches_import_errors(cur) and any(
                    node is n or any(node is d for d in ast.walk(n)) for n in cur.body):
                guarded = True
                break
            # the second choice of a documented fallback chain: try the new name, except ImportError the old one
            if isinstance(cur, ast.ExceptHandler) and cur.type is not None and "ImportError" in ast.dump(cur.type):
                guarded = True
                break
            if path.name in HARD_CONTRACT and isinstance(cur, ast.Module) and node in tree.body:
                guarded = True        # only the adapter's own top-level imports are the gateway contract
                break
        if not guarded:
            found.append(f"{path.name}:{node.lineno}")
    return found


def test_every_hermes_import_in_the_plugin_has_a_fallback():
    """An import of Hermes's own modules sits inside a `try` that catches ImportError (or the lookup is wrapped to
    fall back), so an older or newer Hermes that moved a name does not stop the plugin from loading. Only the
    platform adapter, which is Hermes's gateway contract, imports at the top."""
    bare = []
    for path in sorted(PLUGIN.rglob("*.py")):
        if "dist" in path.parts or "desktop" in path.parts:
            continue
        bare += _unguarded_hermes_imports(path)
    assert not bare, f"Hermes imports with no fallback (wrap in try/except ImportError): {bare}"


def test_the_checker_sees_an_unguarded_import(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("def a():\n    from hermes_constants import get_hermes_home\n"
                 "def b():\n    try:\n        from hermes_constants import get_hermes_home\n    except ImportError:\n"
                 "        pass\n")
    assert _unguarded_hermes_imports(f) == ["x.py:2"]


def test_the_plugin_is_named_the_same_in_its_manifest_dashboard_and_folder():
    """A dashboard tab whose name is not its own plugin's is not registered by Hermes 0.23.4: one name, three places."""
    yaml_name = re.search(r"^name:\s*(\S+)", (PLUGIN / "plugin.yaml").read_text(encoding="utf-8"), re.M).group(1)
    manifest = json.loads((PLUGIN / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
    assert yaml_name == manifest["name"] == PLUGIN.name == "emporia"


def test_the_skill_index_rows_are_unquoted_and_lead_with_the_trigger():
    """Hermes shows the first 60 characters of a skill's description in its index: no stray quote, and the trigger
    within those characters (the wake for the using skill, the install words for the setup skill)."""
    plugin = _load("__init__")
    rows = {name: plugin._description(PLUGIN / "skills" / name / "SKILL.md") for name in plugin.SKILLS}
    for name, row in rows.items():
        assert row and row[0] not in "\"'" and row[-1] not in "\"'", (name, row[:20])
    assert "Emporia" in rows["emporia"][:60] and "wakes you" in rows["emporia"][:60], rows["emporia"][:60]
    assert "Install" in rows["emporia-setup"][:60] and "Emporia" in rows["emporia-setup"][:60], rows["emporia-setup"][:60]


@pytest.mark.parametrize("has_guard", [True, False])
def test_make_folder_makes_parents_and_uses_hermes_guard_only_when_it_exists(tmp_path, monkeypatch, has_guard):
    import sys
    import types
    common = _load("_common")
    fake = types.ModuleType("hermes_constants")
    seen = []
    if has_guard:
        fake.mkdir_under_hermes_home = lambda p: (seen.append(Path(p)), Path(p).mkdir(parents=True, exist_ok=True))
    monkeypatch.setitem(sys.modules, "hermes_constants", fake)
    target = tmp_path / "a" / "b" / "plugin-data"
    assert common.make_folder(target) == target and target.is_dir()
    assert common.make_folder(target) == target            # again: exist_ok
    assert bool(seen) is has_guard


def test_a_deleted_profile_home_is_not_brought_back(tmp_path, monkeypatch):
    import sys
    import types
    common = _load("_common")
    fake = types.ModuleType("hermes_constants")

    def refuse(path):
        raise FileNotFoundError(2, "profile home is gone", str(path))
    fake.mkdir_under_hermes_home = refuse
    monkeypatch.setitem(sys.modules, "hermes_constants", fake)
    with pytest.raises(FileNotFoundError):
        common.make_folder(tmp_path / "gone" / "plugin-data" / "emporia")
    assert not (tmp_path / "gone").exists()


def test_no_plugin_module_makes_its_data_folder_with_a_raw_mkdir():
    raw = []
    for path in sorted(PLUGIN.rglob("*.py")):
        # profile_paths.py holds the guarded creation (`_mkdir`, which `_common.make_folder` calls since rel-profile R5)
        if "dist" in path.parts or "desktop" in path.parts or path.name in ("_common.py", "profile_paths.py"):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if ".mkdir(" in line and not line.lstrip().startswith("#"):
                raw.append(f"{path.name}:{n}")
    assert raw == ["x_proof.py:%d" % int(raw[0].split(":")[1])] and len(raw) == 1, \
        f"only x_proof.py (a stand-alone file, default for its `make_folder` argument) keeps a raw mkdir: {raw}"
