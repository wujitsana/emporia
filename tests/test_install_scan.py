"""A git-URL install of the plugin (`hermes plugins install "<repo>#hermes_plugin/emporia"`) is a community source: Hermes
scans it, and one HIGH finding makes the verdict "caution", which blocks the install. 2.1.1's first key-guard
patterns did that (a regex alternation read as an environment dump piped to a command), caught by the default-answer
install test. The first test runs Hermes's own scanner where Hermes is installed; the second mirrors the rule that
fired, so CI (no Hermes) still catches it."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
HERMES = Path("/opt/hermes")


def test_hermes_scans_the_plugin_as_safe_from_a_community_source():
    """What `hermes plugins install` runs, in Hermes's own Python: importing Hermes into this test process needs
    Hermes's dependencies (1.0: ruamel), and a half-imported Hermes left in sys.modules broke later tests (12-08)."""
    python = HERMES / ".venv" / "bin" / "python"
    if not (HERMES / "hermes_cli" / "plugins_install_scan.py").is_file() or not python.exists():
        pytest.skip("Hermes is not installed here")
    probe = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import plugins_install_scan as scan\n"
        "r = scan.scan_plugin(Path(sys.argv[1]), source='file://emporia#hermes_plugin/emporia')\n"
        "ok, why = scan.should_allow_plugin_install(r)[:2]\n"
        "print(json.dumps({'verdict': r.verdict, 'allowed': bool(ok), 'why': str(why), 'high': [\n"
        "    f'{f.file}:{f.line} {f.pattern_id}' for f in r.findings if f.severity in ('high', 'critical')]}))\n")
    with tempfile.TemporaryDirectory() as home:
        out = subprocess.run([str(python), "-c", probe, str(PLUGIN)], cwd=str(HERMES), capture_output=True,
                             text=True, timeout=120,
                             env={**os.environ, "HERMES_HOME": home, "PYTHONPATH": str(HERMES)})
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["verdict"] == "safe", f"Hermes would block a git-URL install: {got['high']}"
    assert got["allowed"], got["why"]


#: Hermes skills_guard `dump_all_env` (HIGH): `env` piped to a command.
_ENV_PIPE = re.compile(r"printenv|(?<![A-Za-z0-9_])env\s*\|(?!\|)(?!\s*[{(])", re.I)


def test_no_plugin_file_reads_as_an_environment_dump():
    hits = [f"{p.relative_to(PLUGIN)}:{n}" for p in sorted(PLUGIN.rglob("*.py"))
            for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1) if _ENV_PIPE.search(line)]
    assert not hits, f"Hermes's install scan reads these as an environment dump (HIGH, blocks a git-URL install): {hits}"
