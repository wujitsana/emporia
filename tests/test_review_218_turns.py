"""int-218 review B-4c: Hermes called through python reads as a Hermes call."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "kgh_218", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard_hermes.py")
kgh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kgh)


def _split(text):
    return [text]


@pytest.mark.parametrize("cmd,rest", [
    ("python3 -mhermes_cli.main cron remove abc", ["cron", "remove", "abc"]),
    ("python3 -m hermes_cli cron remove abc", ["cron", "remove", "abc"]),
    ("python3.12 /opt/hermes/hermes_cli/main.py cron remove abc", ["cron", "remove", "abc"]),
    ("python3 hermes_cli/main.py cron remove abc", ["cron", "remove", "abc"]),
    ("python3 -c 'import runpy; runpy.run_module(\"hermes_cli.main\")'", []),
    ("python3 -u -X dev -m hermes_cli.main setup --reset", ["setup", "--reset"]),
])
def test_python_forms_are_hermes_calls(cmd, rest):
    got = [r for _s, r in kgh._hermes_calls([cmd], _split)]
    assert rest in got
