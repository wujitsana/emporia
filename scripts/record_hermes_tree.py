#!/usr/bin/env python3
"""Record the command tree of an installed Hermes into the plugin (`hermes_plugin/emporia/hermes_tree.json`).

    HERMES_HOME=<a throwaway folder> /opt/hermes/.venv/bin/python scripts/record_hermes_tree.py [HERMES_CHECKOUT]
    ... --check      # exit 1 when the recorded file differs from what this Hermes builds

Building the tree writes folders into HERMES_HOME: always give it a throwaway one. The recorded tree is what the guard
reads when it cannot build the live one (`hermes_tree.installed`); `tests/test_hermes_policy.py` holds it against the
policy table, so a command a newer Hermes adds is seen by the next Emporia release.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "hermes_plugin" / "emporia" / "hermes_tree.json"


def _tree_module():
    spec = importlib.util.spec_from_file_location("emporia_hermes_tree", ROOT / "hermes_plugin" / "emporia" / "hermes_tree.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emporia_hermes_tree"] = mod
    spec.loader.exec_module(mod)
    return mod


def build(checkout: str) -> dict:
    sys.path.insert(0, checkout)
    import hermes_cli
    from hermes_cli.main import _build_cli_parser
    tree = _tree_module()
    parser, _subparsers = _build_cli_parser()
    root = tree.from_parser(parser)
    if not tree.plausible(root):
        raise SystemExit("the tree built here is not a Hermes command tree")
    return {"hermes": str(getattr(hermes_cli, "__version__", "")), "tree": root}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    data = build(args[0] if args else "/opt/hermes")
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":")) + "\n"
    if "--check" in sys.argv:
        same = TARGET.exists() and TARGET.read_text(encoding="utf-8") == text
        print("the recorded tree is current" if same else "the recorded tree differs from this Hermes")
        return 0 if same else 1
    TARGET.write_text(text, encoding="utf-8")
    print(f"{TARGET.name}: Hermes {data['hermes']}, {sum(1 for _ in _tree_module().paths(data['tree']))} commands")
    return 0


if __name__ == "__main__":
    sys.exit(main())
