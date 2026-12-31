"""A runtime the Hermes plugin installs has no updater files (`runtime_swap.UPDATERS`): everything it keeps must load and
run without them. Every other test runs from the source tree, where they are there, so only this file sees such an import."""
import ast
import os
import subprocess
import sys
from pathlib import Path

from emporia import runtime_swap

SRC = Path(__file__).resolve().parents[1] / "src"
UPDATERS = runtime_swap.UPDATERS
NAMES = {p.removeprefix("src/").removesuffix(".py").replace("/", ".") for p in UPDATERS}
#: who may name one, inside a function: `update` refuses in such a runtime before it gets there, `relay` does without
MAY_ASK = {"emporia/cli/update.py", "emporia/cli/relay.py"}

LOAD_ALL = """
import importlib, pkgutil, sys
gone = set(sys.argv[1:])
sys.modules.update(dict.fromkeys(gone))
import emporia
bad, loaded = [], 0
for m in pkgutil.walk_packages(emporia.__path__, "emporia.", onerror=lambda n: None):
    if m.name in gone or m.name.endswith("__main__"):
        continue
    try:
        importlib.import_module(m.name)
        loaded += 1
    except ImportError as e:
        if e.name in gone or any(g in str(e) for g in gone):
            bad.append(f"{m.name}: {e}")
print("loaded", loaded)
print("\\n".join(bad))
sys.exit(bool(bad))
"""


def _run(tmp_path, code, *args):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "HERMES_HOME": str(tmp_path / ".hermes"), "TMPDIR": str(tmp_path),
           "EMPORIA_NO_DOTENV": "1", "EMPORIA_ALLOW_ROOT": "1", "PYTHONPATH": str(SRC)}
    return subprocess.run([sys.executable, "-c", code, *args], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=100)


def test_every_module_loads_without_the_updater_files(tmp_path):
    got = _run(tmp_path, LOAD_ALL, *sorted(NAMES))
    assert got.returncode == 0, got.stdout[-3000:] + got.stderr[-1500:]
    assert int(got.stdout.split()[1]) > 250, got.stdout


def test_only_two_commands_name_an_updater_and_only_when_asked():
    top, late = [], set()
    for path in sorted((SRC / "emporia").rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if f"src/{rel}" in UPDATERS:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                named = {node.module or ""} | {f"{node.module}.{a.name}" for a in node.names}
            elif isinstance(node, ast.Import):
                named = {a.name for a in node.names}
            else:
                continue
            if named & NAMES:
                late.add(rel)
                if node in tree.body:
                    top.append(rel)
    assert not top and late == MAY_ASK, (top, late)


def test_relay_status_says_nothing_of_releases_without_them(tmp_path):
    code = ("import sys; sys.modules.update(dict.fromkeys(sys.argv[1:]))\n"
            "from emporia.cli.relay import _newer_release_line\nprint(repr(_newer_release_line('2.1.3')))")
    got = _run(tmp_path, code, *sorted(NAMES))
    assert got.returncode == 0 and got.stdout.strip() == "''", got.stdout + got.stderr[-1500:]
