"""Test-suite hygiene, as a reporting ratchet: it warns and never fails.

Four habits the suite is moving away from (plan T10). Each count is compared with the baseline in
`test_hygiene_baseline.json`: a rise warns, a fall is reported so the baseline can be lowered by hand. Lower the
numbers in the JSON as the sweeps land; nothing here blocks a merge.
"""
import json
import re
import warnings
from pathlib import Path

TESTS = Path(__file__).parent
BASELINE = TESTS / "test_hygiene_baseline.json"
SELF = Path(__file__).name

CHECKS = {
    "test_module_imports": re.compile(r"^\s*from tests\.test_\w+ import", re.M),
    "client_fixtures_outside_conftest": re.compile(r"^def client\(", re.M),
    "hand_loaded_modules": re.compile(r"spec_from_file_location"),
    "hand_picked_client_ports": re.compile(r"client=\(\s*[\"']127\.0\.0\.1[\"']\s*,\s*\d+\s*\)"),
}
# The one home for each habit, which the count leaves out.
HOME = {
    "client_fixtures_outside_conftest": {"conftest.py"},
    "hand_loaded_modules": {"helpers/plugin.py"},
    "hand_picked_client_ports": {"conftest.py"},
}


def _count(name: str) -> int:
    pattern, total = CHECKS[name], 0
    for path in sorted(TESTS.rglob("*.py")):
        rel = path.relative_to(TESTS).as_posix()
        if rel == SELF or rel in HOME.get(name, ()):
            continue
        total += len(pattern.findall(path.read_text(encoding="utf-8", errors="replace")))
    return total


def test_hygiene_ratchet_reports_and_never_fails():
    baseline = json.loads(BASELINE.read_text())
    for name in CHECKS:
        now, was = _count(name), baseline[name]
        if now > was:
            warnings.warn(f"test hygiene: {name} rose from {was} to {now}", stacklevel=1)
        elif now < was:
            warnings.warn(f"test hygiene: {name} fell from {was} to {now}; lower the baseline", stacklevel=1)
