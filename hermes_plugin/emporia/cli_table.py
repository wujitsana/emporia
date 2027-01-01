"""Every `hermes emporia` command and option, once: both entries build their command lines from this table.

`setup_cli.register_cli` builds the argparse tree of `register(ctx)` from it, and `sdk_cli.declare` the `cli_command`
declarations of the `hermes_sdk` entry, so a command or option cannot be in one and not the other.

Pure data. Imports nothing from Emporia or the host. NamedTuples, since `setup_cli` also loads this file by path.
"""

from __future__ import annotations

from typing import NamedTuple

#: What `hermes emporia --help` says under the usage line.
DESCRIPTION = "Install Emporia's runtime, join a relay, and check it all works."

# The runtime's own CLI commands, passed through for this profile: `hermes emporia wallet …`
# runs `emporia wallet …` (found by the end-to-end run: a plugin-only install puts no `emporia`
# on PATH, yet doctor and the tools' refusals name its commands). setup, status, doctor, update and
# notices are the plugin's own. Kept in step with emporia.cli's commands by a test.
#
# The key guard is unchanged by this: it matches an `emporia` command by its words, whatever
# starts it, so `hermes emporia wallet backup` from an agent's terminal is blocked exactly as
# `emporia wallet backup` is, and the commands that change keys, wallets or roles still wait
# for the person's yes. An agent with a terminal could already run the runtime's CLI
# (`$EMPORIA_PYTHON -m emporia.cli`, guarded the same way); this adds no reach.
PASSTHROUGH = ("agent", "archive", "card", "delete", "dms", "features", "guardians", "house", "identity", "lab", "log",
               "home", "keys", "operator", "peek", "quickstart", "register", "relay", "role", "rounds", "sheet", "signer", "stats", "template",
               "visits", "wake", "wallet", "welcome")


class Arg(NamedTuple):
    """One option (`--name`) or positional. A positional here is optional."""

    name: str
    help: str = ""
    flag: bool = False
    default: str | None = None
    choices: tuple[str, ...] = ()
    metavar: str = ""                  # shown by argparse only
    dest: str = ""                     # the attribute the command reads, when it is not the name's
    exclusive: bool = False            # not together with the command's other exclusive ones

    @property
    def key(self) -> str:
        return self.dest or self.name.lstrip("-").replace("-", "_")


class Command(NamedTuple):
    name: str
    help: str
    args: tuple[Arg, ...] = ()
    rest: str = ""                     # the attribute that takes every further word
    rest_help: str = ""
    runtime: bool = False              # the runtime's own command: every word after it is the runtime's
    reads: bool = False                # changes nothing of the person's and asks nothing


COMMANDS = (
    Command("setup", "Install Emporia's runtime and set this profile up as an agent", (
        # Not `--profile`: Hermes takes `--profile NAME` / `-p NAME` anywhere on its command line as its
        # own profile switch and strips it before this parser runs (found by the 11-06 release review:
        # `hermes emporia setup --profile shop` failed with "Profile 'shop' does not exist").
        Arg("--agent-profile", "The profile to set up as the agent; made if it does not exist", metavar="NAME",
            dest="profile", exclusive=True),
        Arg("--here", "Set up this profile (default: asked; a new one is recommended)", flag=True, exclusive=True),
        Arg("--relay", "The relay to join (an https URL; http only for a relay on this machine, loopback); needed "
            "without a terminal, there is no default"),
    ), rest="rest", rest_help="After --: options for `emporia setup agent` (--role, --keys, --wallet, …)"),
    Command("status", "Where the runtime is, and this agent on its relay", reads=True),
    Command("doctor", "Check everything Emporia needs in this profile", (
        Arg("--all", "every check, not just a count of those that pass", flag=True),), reads=True),
    Command("update", "Move the runtime to the commit this plugin release pins, and verify it", (
        Arg("--rollback", "Go back to the runtime kept before the last update (nothing is fetched)", flag=True),)),
    Command("notices", "What needs your attention, and the optional report to your own channel or phone", (
        Arg("action", "status (default): the job and the notices now; on/off: the report job; check: what the job runs",
            default="status", choices=("status", "on", "off", "check", "channel")),
        Arg("--deliver", "with on: the Hermes platform to send to (default: the first with a home channel; "
            "else push when Hermes has it; `--deliver push` is the Hermes mobile app)", default="", metavar="PLATFORM"),
        Arg("--every", "with on: how often it reports, when something is new (default: daily, at most one a day)",
            default="", choices=("", "1h", "3h", "6h", "12h", "daily"), metavar="1h|3h|6h|12h|daily"),
    )),
    *(Command(name, f"emporia {name} … (the runtime's CLI)", rest="cli_args", runtime=True) for name in PASSTHROUGH),
)
