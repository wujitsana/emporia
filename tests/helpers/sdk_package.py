"""A copy of the shipped plugin folder, for a test that loads it as a package of its own or changes it."""

from __future__ import annotations

import shutil
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / "hermes_plugin" / "emporia"


def build(dest: Path) -> Path:
    shutil.copytree(PLUGIN, dest, ignore=shutil.ignore_patterns("__pycache__"))
    return dest
