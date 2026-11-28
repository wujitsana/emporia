"""A git-URL install of the plugin (`hermes plugins install "<repo>#hermes_plugin/emporia"`) is a community source: Hermes
scans it, and one HIGH finding makes the verdict "caution", which blocks the install. 2.1.1's first key-guard
patterns did that (a regex alternation read as an environment dump piped to a command), caught by the default-answer
install test. The first test runs Hermes's own scanner where Hermes is installed; the second mirrors the rule that
fired, so CI (no Hermes) still catches it."""
import re
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
HERMES = Path("/opt/hermes")


def test_hermes_scans_the_plugin_as_safe_from_a_community_source():
    if not (HERMES / "hermes_cli" / "plugins_install_scan.py").is_file():
        pytest.skip("Hermes is not installed here")
    sys.path.insert(0, str(HERMES))
    try:
        from hermes_cli import plugins_install_scan as scan       # what `hermes plugins install` runs
    except Exception as exc:  # noqa: BLE001 — a Hermes we cannot import is not this test's subject
        pytest.skip(f"Hermes's plugin scan does not import here: {exc}")
    finally:
        sys.path.remove(str(HERMES))
    result = scan.scan_plugin(PLUGIN, source="file://emporia#hermes_plugin/emporia")
    high = [f"{f.file}:{f.line} {f.pattern_id}" for f in result.findings if f.severity in ("high", "critical")]
    assert result.verdict == "safe", f"Hermes would block a git-URL install: {high}"
    allowed, why = scan.should_allow_plugin_install(result)[:2]
    assert allowed, why


#: Hermes skills_guard `dump_all_env` (HIGH): `env` piped to a command.
_ENV_PIPE = re.compile(r"printenv|(?<![A-Za-z0-9_])env\s*\|(?!\|)(?!\s*[{(])", re.I)


def test_no_plugin_file_reads_as_an_environment_dump():
    hits = [f"{p.relative_to(PLUGIN)}:{n}" for p in sorted(PLUGIN.rglob("*.py"))
            for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1) if _ENV_PIPE.search(line)]
    assert not hits, f"Hermes's install scan reads these as an environment dump (HIGH, blocks a git-URL install): {hits}"
