"""Walk the `emporia` argparse tree and print every command path with its option strings, as sorted JSON.

    PYTHONPATH=<tree>/src python scripts/cli_snapshot.py > tests/fixtures/api_vX.Y.Z/cli.json

Each key is a command path ("" for the top level, "agent seed", ...); each value is a sorted list of option
strings, a hidden option (help suppressed) marked with a trailing " [hidden]", a hidden command with the entry
"[command hidden]". tests/test_cli_n1.py reads the file recorded at the previous release tag. Reads only the
parser; runs no command.
"""
from __future__ import annotations

import argparse
import json
import sys


def walk(parser: argparse.ArgumentParser, path: str, out: dict[str, list[str]]) -> None:
    opts: set[str] = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            hidden = {c.dest for c in action._choices_actions if c.help is argparse.SUPPRESS}
            for name, sub in action.choices.items():
                child = f"{path} {name}".strip()
                walk(sub, child, out)
                if name in hidden:
                    out[child] = sorted(set(out[child]) | {"[command hidden]"})
            continue
        mark = " [hidden]" if action.help is argparse.SUPPRESS else ""
        opts.update(f"{s}{mark}" for s in action.option_strings)
    out[path] = sorted(opts)


def snapshot() -> dict[str, list[str]]:
    from emporia.cli.parser import build_parser
    out: dict[str, list[str]] = {}
    walk(build_parser(), "", out)
    return dict(sorted(out.items()))


if __name__ == "__main__":
    json.dump(snapshot(), sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
