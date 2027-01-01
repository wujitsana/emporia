"""`hermes emporia`'s command line as an argparse tree, built from the plugin's one table. Hermes builds the real one from
`sdk_cli`'s declarations (`tests/test_sdk_cli.py` holds the two alike)."""

from __future__ import annotations

import argparse

from tests.helpers.plugin import load_plugin_module

COMMANDS_TABLE = load_plugin_module("cli_table")


def register_cli(parser: argparse.ArgumentParser) -> None:
    """The argparse tree of `cli_table`: the typed line `hermes emporia ...` read as the command reads it."""
    sub = parser.add_subparsers(dest="emporia_command")
    for command in COMMANDS_TABLE.COMMANDS:
        if command.runtime:
            # No option of its own (prefix_chars nobody types): every word after the command,
            # --help included, goes to the runtime's `emporia NAME`.
            p = sub.add_parser(command.name, add_help=False, prefix_chars="\x00", help=command.help)
            p.add_argument(command.rest, nargs=argparse.REMAINDER)
            continue
        p = sub.add_parser(command.name, help=command.help)
        group = p.add_mutually_exclusive_group() if any(a.exclusive for a in command.args) else None
        for arg in command.args:
            options: dict = {"help": arg.help}
            if arg.flag:
                options["action"] = "store_true"
            else:
                options["default"] = arg.default
                if arg.choices:
                    options["choices"] = arg.choices
                if arg.metavar:
                    options["metavar"] = arg.metavar
                if not arg.name.startswith("-"):
                    options["nargs"] = "?"
            if arg.dest:
                options["dest"] = arg.dest
            (group if arg.exclusive else p).add_argument(arg.name, **options)
        if command.rest:
            p.add_argument(command.rest, nargs=argparse.REMAINDER, help=command.rest_help)
