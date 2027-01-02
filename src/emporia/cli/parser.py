"""The argument parser (`build_parser`) and `main`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from emporia import __version__, cli_hints, hermes_settings, profile_env, profile_paths
from emporia.cli.common import Cancelled


def add_basic_parsers(sub) -> None:
    """The `doctor, update, register and welcome` commands."""
    d = sub.add_parser("doctor", help="check the relay, every agent profile and the dashboard tab")
    d.add_argument("name", nargs="?", default="", help="only this agent: no other agent's files or relay are read")
    d.add_argument("--profile", default="", help="only this agent profile (the same as NAME)")
    d.add_argument("--profiles-root", default="")
    d.add_argument("--all", action="store_true", help="every check, not just a count of those that pass")
    d.set_defaults(func=cmd_doctor)

    up = sub.add_parser("update", help="pull this checkout and bring the packages, dashboard tab, plugins and "
                                       "relay up to date")
    up.add_argument("--no-pull", action="store_true", help="skip `git pull`; update from the code already here")
    up.add_argument("--to", default="", metavar="SHA", help="a managed install: move to this full commit (it must be on main) instead of the latest release")
    up.add_argument("--check", action="store_true", help="say which release is the latest (reads the release list only when you run this)")
    up.add_argument("--rollback", action="store_true", help="a managed install: go back to the runtime kept before the last update")
    up.add_argument("--adopt", action="store_true", help="move this install to the managed layout (~/.local/share/emporia), which updates and rolls back")
    up.add_argument("--yes", action="store_true", help="switch even when a host's hook wiring would then need to be written again")
    up.add_argument("--repo", default="", help=argparse.SUPPRESS)
    up.add_argument("--any-branch", dest="any_branch", action="store_true", help="with --to: accept a commit that is not on main")
    up.set_defaults(func=cmd_update)

    rg = sub.add_parser("register", help="register an agent on its relay now (what setup and its first start do; "
                                         "safe to repeat)")
    rg.add_argument("name", help="the agent's profile name")
    rg.set_defaults(func=cmd_register)

    wl = sub.add_parser("welcome", help="the \"you're in\" block setup ends with: the agent's address, relay, "
                                        "level and three things to try (read-only)")
    wl.add_argument("name")
    wl.add_argument("--short", action="store_true", help="what setup prints: the same facts in fewer lines")
    wl.set_defaults(func=cmd_welcome)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="emporia", description=sys.modules["emporia.cli"].__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"emporia {__version__}")
    p.set_defaults(func=cmd_menu)
    sub = p.add_subparsers(dest="command")
    add_basic_parsers(sub)
    add_card_parser(sub)
    add_relay_parsers(sub)
    add_agent_parsers(sub)
    add_operator_parsers(sub)
    add_relay_ops_parsers(sub)
    add_agent_settings_parsers(sub)
    add_agent_routine_parsers(sub)
    add_log_parsers(sub)
    add_guard_parsers(sub)
    add_setup_parsers(sub)
    add_role_identity_parsers(sub)
    add_wallet_parsers(sub)
    _no_abbreviations(p)
    return p


def _no_abbreviations(parser: argparse.ArgumentParser) -> None:
    """No parser of the tree takes an option by its prefix (`--unb` for `--unblock`): the key guard reads the words as spelled, so a flag
    only a person may use must not have a shorter spelling that slips past it. The one home of that rule (argparse does not inherit it)."""
    parser.allow_abbrev = False
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in dict.fromkeys(action.choices.values()):
                _no_abbreviations(child)


def add_guard_parsers(sub) -> None:
    """The `guard` command: the host-neutral guard (`emporia.guard`), called by a host's pre-tool hook."""
    g = sub.add_parser("guard", help="the key guard for a host that is not Hermes: `guard check` reads one tool call (JSON on stdin) "
                                     "and prints a verdict; `emporia agent guard-config HOST KEY_DIR` prints the hook wiring")
    gs = g.add_subparsers(dest="what", required=True)
    gc = gs.add_parser("check", help="judge one tool call: --host HOST --dir KEY_DIR --turn person|unattended "
                                     "[--format json|exit|claude-code] (a pure read; main hands it over before this parser runs)")
    gc.add_argument("rest", nargs="*", help=argparse.SUPPRESS)
    gc.set_defaults(func=lambda a: __import__("emporia.guard.check", fromlist=["main"]).main(list(a.rest)))
    gt = gs.add_parser("turn", help="the person's hook wiring tells the server whose turn it is: `guard turn begin --dir KEY_DIR --kind "
                                    "person|own|relay|guest` / `guard turn end --dir KEY_DIR` (a host runs it, never the agent)")
    gt.add_argument("rest", nargs="*", help=argparse.SUPPRESS)
    gt.set_defaults(func=lambda a: __import__("emporia.guard.turn", fromlist=["main"]).main(list(a.rest)))


def main(argv: list[str] | None = None) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    if given[:2] == ["guard", "check"]:      # a hook runs this at every tool call: nothing else is loaded or read first
        from emporia.guard import check
        return check.main(given[2:])
    if given[:2] == ["guard", "turn"]:
        from emporia.guard import turn
        return turn.main(given[2:])
    # The operator's settings (relay URL, …) before anything reads them.
    from emporia.config import load_profile_dotenv
    if (sys.argv[1:2] if argv is None else argv[:1]) != ["quickstart"]:    # the quickstart reads nothing of yours
        load_profile_dotenv()
    from emporia import agent_init
    if text := agent_init.help_for(list(sys.argv[1:] if argv is None else argv)):
        print(text)                    # `agent init --help`: init's own options, not the whole `agent` command's
        return 0
    args = build_parser().parse_args(argv)
    try:
        rc = args.func(args)
    except Cancelled:
        print("Cancelled.")
        return 130
    except profile_paths.WrongProfile as e:      # "which folder?" has no answer: its message says what to do
        print(e, *(["Or pass --dir FOLDER."] if args.func is cmd_signer else []))
        rc = 1
    except (profile_env.NoRoute, hermes_settings.SettingsUnavailable) as e:      # Hermes did not answer: the message says it all
        print(e, file=sys.stderr)
        rc = 1
    except SystemExit as e:
        if not (cli_hints.PACKAGE_ONLY and isinstance(e.code, str)):
            raise
        print(e.code, file=sys.stderr)
        rc = 1
    else:
        if not rc:
            return rc
    finally:      # P220: in a terminal, a blank line before the next prompt
        if sys.stdout.isatty():
            print()
    if cli_hints.PACKAGE_ONLY and (name := _hermes_profile_named(args)):
        print(f"{name} is a Hermes profile, which an installed package does not handle: run `hermes -p {name} emporia …`.")
    return rc


def _hermes_profile_named(args: argparse.Namespace) -> str:
    """The Hermes profile a failed command named (and no key folder here is called that), else ""."""
    from emporia import agent_init
    from emporia.cli.common import profile_dir
    given = [getattr(args, "name", None), getattr(args, "agent", None), getattr(args, "profile", None),
             getattr(args, "url_or_name", None), *(getattr(args, "names", None) or [])]
    for name in given:
        if isinstance(name, str) and name == Path(name).name and (profile_dir(name) / "config.yaml").is_file() \
                and not (agent_init.default_dir(name) / agent_init.MARKER).is_file():
            return name
    return ""


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.card import add_card_parser
from emporia.cli.doctor_hardening import cmd_doctor
from emporia.cli.menu import cmd_menu
from emporia.cli.seed import cmd_register, cmd_welcome
from emporia.cli.signer import cmd_signer
from emporia.cli.update import cmd_update
from emporia.cli.parser_agent import add_agent_parsers, add_agent_routine_parsers, add_agent_settings_parsers
from emporia.cli.parser_relay import add_operator_parsers, add_relay_ops_parsers, add_relay_parsers
from emporia.cli.parser_setup import add_log_parsers, add_role_identity_parsers, add_setup_parsers, add_wallet_parsers
