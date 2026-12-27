"""A route module imports as the first thing a process loads: no test or script has to import the relay before it."""
from __future__ import annotations

import subprocess
import sys

import pytest


@pytest.mark.parametrize("name", ["posts", "likes", "rooms", "sessions.owed"])
def test_a_route_module_imports_first(name):
    done = subprocess.run([sys.executable, "-c", f"import emporia.routes.{name}"], capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
