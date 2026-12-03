"""docs/environment.md and docs/cli.md carry blocks written from the code, not by hand.

The settings block comes from the settings registry (`src/emporia/settings_registry.py`), the command block from
the `emporia` parser; `scripts/build_docs.py` writes them. A change to a setting or a command that leaves the
committed docs behind fails here (run `scripts/build_docs.py`), the way a golden file does.
"""
import importlib.util
import re
import sys
from pathlib import Path

from emporia import settings_registry

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("build_docs_gen", REPO / "scripts" / "build_docs.py")
build_docs = importlib.util.module_from_spec(_spec)
sys.modules["build_docs_gen"] = build_docs
_spec.loader.exec_module(build_docs)

GENERATED = (("docs/environment.md", "settings"), ("docs/cli.md", "commands"))


def test_the_committed_settings_and_command_blocks_are_what_the_code_gives():
    old = [line for line in build_docs.stale() if line.startswith(tuple(f"{rel}:" for rel, _ in GENERATED))]
    assert not old, f"{old}: run `python scripts/build_docs.py`"


def test_every_registry_setting_is_in_the_environment_doc():
    text = (REPO / "docs" / "environment.md").read_text()
    block = text[text.index("BEGIN GENERATED: settings"):text.index("END GENERATED: settings")]
    shown = set(re.findall(r"`(EMPORIA_[A-Z0-9_]+|[A-Z][A-Z0-9_]+)`", block))
    missing = sorted(n for n in settings_registry.env_names() if n not in shown)
    assert not missing, missing


def test_every_top_level_command_is_in_the_command_doc():
    from emporia import cli
    text = (REPO / "docs" / "cli.md").read_text()
    block = text[text.index("BEGIN GENERATED: commands"):text.index("END GENERATED: commands")]
    parser = cli.build_parser()
    names = next(a.choices for a in parser._actions if hasattr(a, "choices") and a.choices)
    missing = sorted(n for n in names if f"**emporia {n}**" not in block)
    assert not missing, missing
