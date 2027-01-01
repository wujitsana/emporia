"""`hermes emporia` under `hermes_sdk`: one `cli_command` per row of `cli_table`, each run by `setup_cli.dispatch`.

Hermes parses only what is declared and has no argument for "the rest of the line", so the words of the runtime's
commands are declared as `arg1` to `argN`: plain words go as typed, and a word that starts with `-` needs `--` before
it (`hermes emporia wallet -- --help`). Hermes takes the first `--` out, so the runtime gets the line without it.

The command runs in the process the person typed in: its standard streams, environment and files are the ones
`register(ctx)` has, so the runtime's person-only checks see the same facts. Under `plugins.isolation: host` it runs in
the plugin host, which has no terminal and is not the process the person started: only the commands that change
nothing run there, and every other one is refused.
"""

from __future__ import annotations

import argparse
import os
import sys

from hermes_sdk import CliArgument, CliResult

from . import cli_table, cli_terminal, setup_cli

REST_WORDS = 40
INTERRUPTED = 130
#: Set by Hermes in the process a hosted plugin runs in.
HOST_PROCESS = "HERMES_PLUGIN_HOST_PROCESS"
HOSTED_REFUSAL = ("hermes emporia {name}: under `plugins.isolation: host` Hermes runs plugins without your terminal, so only "
                  "status, doctor and `notices status` run there. Set plugins.isolation to in_process for this profile "
                  "to run it. Nothing was done.")
_WORDS = tuple(f"arg{n}" for n in range(1, REST_WORDS + 1))


def _argument(arg: cli_table.Arg) -> CliArgument:
    # Hermes names the value after the option, so `--agent-profile` is read back as `agent_profile`.
    return CliArgument(arg.name, arg.help, flag=arg.flag, default=arg.default, choices=arg.choices,
                       optional=not arg.name.startswith("-"))


def arguments(command: cli_table.Command) -> tuple[CliArgument, ...]:
    out = [_argument(a) for a in command.args]
    if command.rest:
        hint = command.rest_help or (f"Words of the runtime's command. Put -- before them when one starts with -, as in: "
                                     f"hermes emporia {command.name} -- --help")
        out += [CliArgument(word, hint if word == _WORDS[0] else "", optional=True) for word in _WORDS]
    return tuple(out)


def namespace(command: cli_table.Command | None, values) -> argparse.Namespace:
    """The values Hermes parsed, under the names the command reads them by."""
    if command is None:
        return argparse.Namespace(emporia_command=None)
    read = {a.key: values[_argument(a).dest] for a in command.args}
    if command.rest:
        read[command.rest] = [values[w] for w in _WORDS if values[w] is not None]
    return argparse.Namespace(emporia_command=command.name, **read)


def hosted(ctx) -> bool:
    """Whether this is a plugin host: Hermes says a person can answer, yet there is no terminal to read."""
    return bool(os.environ.get(HOST_PROCESS)) or (ctx.interactive and not sys.stdin.isatty())


def _runs_hosted(command: cli_table.Command | None, args: argparse.Namespace) -> bool:
    return command is None or command.reads or (command.name == "notices" and args.action == "status")


def run(command: cli_table.Command | None, ctx, values) -> CliResult:
    args = namespace(command, values)
    exclusive = [a.name for a in (command.args if command else ()) if a.exclusive and getattr(args, a.key)]
    if len(exclusive) > 1:
        return CliResult(f"hermes emporia {command.name}: error: argument {exclusive[1]}: not allowed with argument "
                         f"{exclusive[0]}", 2)
    away = hosted(ctx)
    if away and not _runs_hosted(command, args):
        return CliResult(HOSTED_REFUSAL.format(name=command.name), 2)
    try:
        with cli_terminal.bound(lambda: ctx.wait(0), ctx.echo if away else None):
            code = setup_cli.dispatch(args)
    except KeyboardInterrupt:
        return CliResult(status=INTERRUPTED)
    return CliResult(status=(code or 0) & 255)              # a child ended by a signal reads as `sys.exit` shows it


def declare(plugin) -> None:
    for command in (None, *cli_table.COMMANDS):
        def handler(ctx, args, _command=command):
            return run(_command, ctx, args)
        if command is None:
            plugin.cli_command("emporia", cli_table.DESCRIPTION)(handler)
        else:
            plugin.cli_command(f"emporia {command.name}", command.help, arguments=arguments(command))(handler)
