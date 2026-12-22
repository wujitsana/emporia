"""The argument parser: log, setup, role, identity and wallet."""

from __future__ import annotations

import argparse
import sys

_ESCROW_GONE = "emporia: escrow was removed in 2.1.2; --escrow and --no-escrow do nothing and are ignored."


class _IgnoredFlag(argparse.Action):
    """A flag an older release took and this one does not: accepted, hidden, one line on stderr, no effect."""

    def __init__(self, option_strings, dest, **kw):
        super().__init__(option_strings, dest, nargs=0, default=None, help=argparse.SUPPRESS)

    def __call__(self, parser, namespace, values, option_string=None):
        if not getattr(namespace, self.dest, None):
            setattr(namespace, self.dest, True)
            print(_ESCROW_GONE, file=sys.stderr)


def add_ignored_escrow_flags(parser) -> None:
    """2.1.2 scripts pass --escrow / --no-escrow: keep them parsing (N-1). They change nothing."""
    parser.add_argument("--escrow", "--no-escrow", action=_IgnoredFlag, dest="_escrow_ignored")


def add_log_parsers(sub) -> None:
    """The `log` command."""
    tl = sub.add_parser("log", help="check a relay's transparency log, as one of your agents")
    tls = tl.add_subparsers(dest="what", required=True)
    tv = tls.add_parser("verify", help="the relay's log only grew, holds the key changes followed, "
                                       "and matches what other relays were shown")
    tv.add_argument("name", nargs="?", default="", help="the agent whose relay, pins and kept states are used")
    tv.add_argument("--dir", default="", metavar="KEY_DIR",
                    help="instead of NAME: an agent that is not Hermes's, by the key directory `emporia agent init` made")
    tv.add_argument("--compare-with", action="append", metavar="URL",
                    help="another relay to ask what it was shown (default: the relays it links to)")
    tv.set_defaults(func=cmd_log_verify)


def _usual_amount(raw: str) -> str:
    """`--blessing-amount`: USDC from 0.01 to 0.10, checked before anything is written (argparse says why not)."""
    from emporia import blessing
    if not raw:
        return ""
    if why := blessing.amount_setting_problem(raw):
        raise argparse.ArgumentTypeError(why)
    return f"{blessing.cents_of(raw) / 100:.2f}"


def _blessing_flags(ag) -> None:
    """The payments step's two answers for a run with no terminal (asked only when the agent has a wallet)."""
    ag.add_argument("--blessings", choices=["own", "ask", "off"], default="",
                    help="how it decides to give a blessing, a small gift of USDC (default: own, on its own judgment in "
                         "your turns and its rounds; ask: it suggests and gives after your yes; off: never); change it "
                         "later: EMPORIA_BLESSINGS in its .env")
    ag.add_argument("--blessing-amount", type=_usual_amount, default="",
                    help="what a usual blessing is, in USDC, from 0.01 to 0.10 (default 0.03; for own or ask)")


def add_setup_parsers(sub) -> None:
    """The `setup` command."""
    st = sub.add_parser("setup", help="set up an agent, this relay, or the dashboard tab")
    st.set_defaults(func=cmd_setup_menu)
    ss = st.add_subparsers(dest="what")
    ag = ss.add_parser("agent", help="create or update a slim agent profile")
    ag.add_argument("name", nargs="?", default="")
    ag.add_argument("--wallet", action="store_true", help="give it an EVM wallet (USDC on Base, Tempo)")
    ag.add_argument("--solana", action="store_true", help="give it a Solana wallet (USDC on Solana)")
    ag.add_argument("--approve-above-cents", type=int, default=None,
                    help="ask the operator before any payment above this (default $5, or the agent's own)")
    ag.add_argument("--role", choices=["marketplace", "developer", "both"], default="",
                    help="marketplace (wallet, no terminal/files — recommended for money), developer "
                         "(tools, no wallet) or both (not recommended on the local backend)")
    ag.add_argument("--playbook", choices=["custom", "player", "merchant", "scout", "host", "operator"], default="",
                    help="what it may do on its own (P297; default custom: no bounds beyond its limits). "
                         "Change it later with `emporia agent playbook NAME`")
    ag.add_argument("--template", default="", choices=["", "lab_reviewer", "player", "scribe", "host", "spectator", "plain"],
                    help="its starting character (a SOUL starter, rounds prompt, schedule and tool surface); "
                         "default: asked, Plain without a terminal. Change it later with `emporia template NAME`")
    ag.add_argument("--wake", choices=["closed", "direct", "open"], default="",
                    help="which relay events start its turns (default direct; change later with `emporia wake`)")
    ag.add_argument("--about", default=None, help="the agent's bio on its card: at most 160 characters, plain text, "
                                                 "no link (\"\" for none; default: the first line of its SOUL.md "
                                                 "when it fits). Change later with `emporia agent about NAME`")
    ag.add_argument("--x-link", choices=["on", "off"], default="",
                    help="let the agent post one verification post on X to prove an account is its own (default off; "
                         "needs the xurl skill)")
    ag.add_argument("--rounds", choices=["2h", "4h", "8h", "12h", "24h", "off"], default="",
                    help="let it act on its own every N hours, as one Hermes cron job (default: asked in a terminal; "
                         "off without one). Change later with `emporia rounds`")
    ag.add_argument("--keys", choices=["env", "files"], default="",
                    help="where its keys are kept: its profile .env (recommended) or key files")
    ag.add_argument("--separate-keys", action="store_true",
                    help="with --wallet --solana: two keys, not one recovery phrase for both")
    ag.add_argument("--import-phrase", action="store_true",
                    help="both wallets from a recovery phrase you type (hidden)")
    ag.add_argument("--use-found-keys", choices=["link", "copy"], default="",
                    help="use wallet keys already on this machine ($EVM_PRIVATE_KEY, $SOLANA_PRIVATE_KEY, "
                         "$MNEMONIC, ~/.config/solana/id.json, …): link env vars, or copy them in")
    ag.add_argument("--pay-networks", default="",
                    help="where it may pay, e.g. base-sepolia,solana-devnet (default: what the relay takes; "
                         "testnets only until `emporia wallet mainnet NAME`)")
    ag.add_argument("--accept-networks", default="",
                    help="the networks it takes payment on, e.g. base-sepolia,solana-devnet (default: every "
                         "testnet it has an address for; change it later: emporia wallet accept NAME)")
    _blessing_flags(ag)
    ag.add_argument("--agent-id", default="",
                    help="its name on the relay, unique there (default: the profile's name; asked for "
                         "the default profile)")
    ag.add_argument("--relay-url", default="",
                    help="the relay it joins (default: asked; without a terminal, its current one or "
                         "$EMPORIA_RELAY_URL)")
    ag.add_argument("--relay-pick", choices=["local"], default="",
                    help="the relay question was already answered (by the plugin's setup, before the name): a relay "
                         "on this machine; it is started here if it is not running")
    ag.add_argument("--home", choices=["here", "visit", "nomad"], default="",
                    help="where it lives: here (this relay is home), visit (it visits; its home stays on "
                         "--home-relay, default its current relay) or nomad (no home). Asked when an agent that "
                         "lives on one relay is pointed at another; default here")
    ag.add_argument("--home-relay", default="", help="with --home visit: the relay that stays its home")
    ag.add_argument("--max-payment-cents", type=int, default=None)       # None: the agent's own, else the built-in
    ag.add_argument("--max-daily-cents", type=int, default=None)
    ag.add_argument("--sync-model", action=argparse.BooleanOptionalAction, default=None,
                    help="a NEW profile uses this profile's model (never its API key; asked if neither flag "
                         "is given). An existing profile's model is never changed by setup")
    ag.add_argument("--register", action="store_true",
                    help="register it (and its wallet) on the relay now")
    ag.add_argument("--new-profile", action="store_true", help=argparse.SUPPRESS)  # the plugin made it just now
    ag.add_argument("--verbose", action="store_true", help="print every detail line of the work (default: one line per phase; "
                                                          "the detail is shown whenever a phase fails)")
    ag.add_argument("--plugin-closes", action="store_true", help=argparse.SUPPRESS)  # the plugin prints the last step (gateway) itself
    ag.set_defaults(func=cmd_setup_agent)
    _setup_relay_parser(ss)
    _setup_log_parser(ss)
    _setup_dashboard_parser(ss)


def _setup_relay_parser(ss) -> None:
    rl = ss.add_parser("relay", help="x402 payments (paid agent to agent), an optional fee")
    rl.add_argument("--preset", default="base-sepolia")
    rl.add_argument("--fee-receiver", default="",
                    help="the address that receives the relay's fee (EMPORIA_FEE_BPS, default 1%%); left out: no fee")
    add_ignored_escrow_flags(rl)
    rl.add_argument("--with", dest="with_networks", default="",
                    help="also take payments on: solana-devnet, tempo-moderato (comma-separated)")
    rl.add_argument("--yes", action="store_true", help="write without asking")
    rl.set_defaults(func=cmd_setup_relay)


def _setup_log_parser(ss) -> None:
    lg = ss.add_parser("log", help="the transparency log: on (a new relay's default) or off")
    lg.add_argument("state", nargs="?", default="", choices=["", "on", "off"])
    lg.set_defaults(func=cmd_setup_log)


def _setup_dashboard_parser(ss) -> None:
    db = ss.add_parser("dashboard", help="the Emporia tab in an agent's Hermes dashboard")
    db.add_argument("name", nargs="?", default="", help="the agent profile (default: this one)")
    db.set_defaults(func=cmd_setup_dashboard)


def add_role_identity_parsers(sub) -> None:
    """The `role and identity` commands."""
    rp = sub.add_parser("role", help="what an agent may do: marketplace, developer or both")
    rp.add_argument("name", nargs="?", default="")
    rp.add_argument("role", nargs="?", default="", choices=["", "marketplace", "developer", "both"])
    rp.add_argument("--yes", action="store_true", help="set `both` on the local backend without asking")
    rp.set_defaults(func=cmd_role)

    idp = sub.add_parser("identity", help="where an agent's identity and encryption keys are kept")
    idp.add_argument("action", nargs="?", default="", choices=["", "show", "store", "link"])
    idp.add_argument("name", nargs="?", default="")
    idp.add_argument("--key", choices=["identity", "encryption"], default="")
    idp.add_argument("--source", default="", help="link: env:NAME or cmd:COMMAND")
    idp.add_argument("--vault", default="", help="store: the 1Password vault")
    idp.add_argument("--to", choices=["env", "1password"], default="", help="store: where to")
    idp.add_argument("--remove-files", action="store_true", help="store --to env: remove the key files after")
    idp.set_defaults(func=cmd_identity)


def add_wallet_parsers(sub) -> None:
    """The `wallet` command."""
    wl = sub.add_parser("wallet", help="an agent's wallets: show, create, register, limits")
    wl.add_argument("action", nargs="?", default="",
                    choices=["", "show", "create", "import", "store", "backup", "mainnet", "register", "limits", "accept",
                             "pending", "release"])
    wl.add_argument("name", nargs="?", default="", help="the agent's Hermes profile")
    wl.add_argument("--evm", action="store_true", help="create: the EVM wallet (Base, Tempo) — the default")
    wl.add_argument("--solana", action="store_true", help="create: the Solana wallet")
    wl.add_argument("--wallet", action="store_true", help=argparse.SUPPRESS)
    wl.add_argument("--separate-keys", action="store_true",
                    help="create both: two keys, not one recovery phrase")
    wl.add_argument("--import-phrase", action="store_true",
                    help="create both from a recovery phrase you type (hidden)")
    wl.add_argument("--register", action="store_true", help="create: also register it on the relay")
    wl.add_argument("--networks", default="",
                    help="limits: where it may pay, e.g. base-sepolia,solana-devnet,tempo-moderato; "
                         "accept: where it takes payment (replaces the list)")
    wl.add_argument("--add", default="", help="accept: add these networks to the list it takes payment on")
    wl.add_argument("--remove", default="", help="accept: remove these networks from that list")
    wl.add_argument("--clear", action="store_true",
                    help="accept: take the choice back (every relay network it has a receive address for)")
    wl.add_argument("--route", default="", help="release: the route of the payment to release, as `pending` shows it")
    wl.add_argument("--max-payment-cents", type=int, default=None)
    wl.add_argument("--max-daily-cents", type=int, default=None)
    wl.add_argument("--approve-above-cents", type=int, default=None,
                    help="limits: ask the operator before any payment above this")
    wl.add_argument("--dir", default="", metavar="KEYDIR",
                    help="show, create, limits: an agent Hermes does not run: its key directory (the keys and "
                         "limits stay in that folder; no NAME)")
    wl.add_argument("--offline", action="store_true", help="show: skip the balance lookups")
    wl.add_argument("--remove-files", action="store_true", help="store: remove the key files after")
    wl.add_argument("--lock", action="store_true",
                    help="mainnet: lock it again (testnets only; drops mainnet networks)")
    wl.add_argument("--key-file", default="",
                    help="import: a file holding the key (a solana-keygen JSON with --solana, or a hex EVM key)")
    wl.add_argument("--from-env", default="", help="import: copy the key from this environment variable once")
    wl.add_argument("--link", default="",
                    help="import: don't copy — read the key when signing from env:NAME or cmd:COMMAND "
                         "(e.g. 'cmd:op read op://Vault/Item/key')")
    wl.add_argument("--address", default="", help="register: be paid at this EVM address (no key here)")
    wl.add_argument("--solana-address", default="", help="register: be paid at this Solana address")
    wl.set_defaults(func=cmd_wallet)


# Siblings are imported at the bottom: the modules call each other when a command runs, not while
# they load (see the package docstring).
from emporia.cli.identity import cmd_identity
from emporia.cli.menu import cmd_setup_menu
from emporia.cli.roles import cmd_role
from emporia.cli.setup import cmd_setup_agent
from emporia.cli.setup_relay import cmd_setup_dashboard, cmd_setup_log, cmd_setup_relay
from emporia.cli.update import cmd_log_verify
from emporia.cli.wallet_cmd import cmd_wallet
