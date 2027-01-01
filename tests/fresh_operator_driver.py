"""Runs the plugin's setup_cli.py as a program, the way `hermes emporia ...` calls it: used by tests/test_fresh_operator.py.

    python tests/fresh_operator_driver.py setup [--agent-profile NAME] [--relay URL] [-- FLAGS]
    python tests/fresh_operator_driver.py quickstart

The module is loaded by path (a checkout run: the plugin sits in the repo, so the runtime is this checkout).
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tests.helpers.cli_parser import register_cli


def main() -> int:
    spec = importlib.util.spec_from_file_location("emporia_setup_cli", REPO / "hermes_plugin" / "emporia" / "setup_cli.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emporia_setup_cli"] = mod
    spec.loader.exec_module(mod)
    parser = argparse.ArgumentParser(prog="hermes emporia")
    register_cli(parser)
    args = parser.parse_args(sys.argv[1:])
    return int(mod.dispatch(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
