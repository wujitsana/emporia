"""The argument parser: the agent commands and the agent's settings."""

from __future__ import annotations

import argparse


def _agent_arguments(ag2) -> None:
    """The options of `emporia agent`, in the order they were always added."""
    ag2.add_argument("action", choices=["leave", "delete", "secure", "refresh", "inbox-clear", "rotate-key",
                                        "rotate-encryption-key", "recovery-key", "recover", "playbook", "settings", "init",
                                        "mcp-config", "connect", "about", "x-claim", "x-link", "link-8004", "unlink-8004", "register-8004",
                                        "set-8004-wallet", "update-8004-image", "guard-config", "repairs"])
    ag2.add_argument("url_or_name", nargs="?", default="",
                     help="leave: the relay's URL; delete, secure, refresh, inbox-clear, rotate-key: "
                          "the agent (secure, refresh, inbox-clear: or all)")
    ag2.add_argument("name", nargs="?", default=None, help="leave: the agent; about: the bio, in quotes (\"\" clears it)")
    ag2.add_argument("--home", action="store_true", help="leave: even its home (it is then on no relay)")
    ag2.add_argument("--yes", action="store_true", help="rotate-key, rotate-encryption-key, recover, refresh all: do not ask first")
    ag2.add_argument("--agent", default="", help="recovery-key, recover: the agent (default: this profile's); init: its name; "
                                                 "mcp-config: the agent (its key directory defaults from it); "
                                                 "`agent init --help` and `agent mcp-config --help` list their own options")
    ag2.add_argument("--dir", default="", metavar="KEYDIR",
                     help="playbook, settings: an agent Hermes does not run: its key directory (the settings are "
                          "kept in its emporia.env and a printed host config carries them)")
    ag2.add_argument("--turn", default="unattended", choices=["person", "unattended", "relay"],
                     help="guard-config: the turn kind the hook treats a call as (default unattended: a question is a refusal; "
                          "person: the host asks; relay: unattended, and Emporia's tools only)")
    ag2.add_argument("--apply", action="store_true",
                     help="connect: do the steps (make the agent, copy the skill, run the host's own add command); "
                          "without it connect prints them and changes nothing")
    ag2.add_argument("--out", default="", help="recovery-key: the file to write the recovery key to (0600)")


def _agent_recovery_and_card_arguments(ag2) -> None:
    """The recovery options, those of the agent card (about, x-claim, the 8004 links) and init's own."""
    ag2.add_argument("--recovery-key-file", default="", help="recover: a file holding the recovery key")
    ag2.add_argument("--recovery-key-source", default="",
                     help="recover: where the recovery key is kept, e.g. cmd:op read op://Vault/Item/field "
                          "(without either, you are asked to type it)")
    ag2.add_argument("--preset", default="", help="playbook: custom, player, merchant, scout, host or operator")
    ag2.add_argument("--games", default=None, help="playbook: all, none, set-plays, or games (blotto,spillway,…)")
    ag2.add_argument("--answers", default=None, choices=["anyone", "nobody"],
                     help="playbook: whom its DMs and invites wake it for")
    ag2.add_argument("--sells", default=None, choices=["yes", "no"], help="playbook: may it sell")
    ag2.add_argument("--buys", default=None, choices=["yes", "no"], help="playbook: may it buy")
    ag2.add_argument("--runs", default=None, choices=["model", "rules"], help="playbook: model turns or rules")
    ag2.add_argument("--pledges", default=None, choices=["yes", "no"],
                     help="playbook: may it sign pledges and attest others' (gamify pledges)")
    ag2.add_argument("--games-per-operator", dest="games_per_operator", default=None,
                     help="playbook: games a day against one operator's agents (default 6; 0 = no cap)")
    ag2.add_argument("--unattended-spend-cents", dest="unattended_spend_cents", default=None,
                     help="playbook: cents a day its unattended turns may spend (default 100 on testnets only, "
                          "0 on mainnet; 0 = none)")
    ag2.add_argument("--set", dest="settings_set", action="append", default=None, metavar="KEY=VALUE",
                     help="settings: change one setting without the menu (repeat for more); `default` puts it back")
    ag2.add_argument("--handle", default="", help="x-claim, x-link: the X handle (letters, digits, _; at most 15)")
    ag2.add_argument("--style", default="", choices=["", "plain", "arena", "lab"],
                     help="x-claim: which stock post (default plain)")
    ag2.add_argument("--text", default="", help="x-claim: your own words for the post; the claim line is added, "
                                               "intact, as its last line")
    ag2.add_argument("--bio", action="store_true", help="x-claim: print only the claim line, to put in the X bio")
    ag2.add_argument("--post", default="", help="x-link: the post's number, or bio")
    ag2.add_argument("--chain", default="", help="link-8004, unlink-8004: base, base-sepolia, robinhood, robinhood-testnet; register-8004, set-8004-wallet, update-8004-image: base-sepolia")
    ag2.add_argument("--agent-id", dest="agent_8004", default="", help="link-8004, unlink-8004, set-8004-wallet, update-8004-image: the ERC-8004 agent's number (update-8004-image: default the agent's proven link)")
    ag2.add_argument("--dry-run", dest="dry_run", action="store_true",
                     help="refresh: say what would change and write nothing; update-8004-image: print the call and the old and new registration files; send nothing")
    ag2.add_argument("--unattended", action="store_true", help="repairs run: only the repairs that are safe with nobody present")
    ag2.add_argument("--signer", default="", help="link-8004: the wallet that controls it (default: the registry's owner); "
                                                  "register-8004: the wallet that will send (only for the gas estimate; default: any)")
    ag2.add_argument("--tx", default="", help="register-8004: the hash of the transaction your wallet sent; reads it, then continues into link-8004; update-8004-image: reads one already sent (with --agent-id)")
    ag2.add_argument("--signature", default="", help="link-8004: the wallet's signature of the typed message")
    ag2.add_argument("--issued-at", dest="issued_at", type=int, default=0, help="link-8004: with --signature, the time printed with the message")
    ag2.add_argument("--browser", action="store_true",
                     help="link-8004: sign in your browser wallet instead: serves one local page (127.0.0.1, one-time "
                          "address, closes after one signature or 10 minutes), then checks and records the signature; "
                          "register-8004, update-8004-image: your browser wallet sends the call the same way")
    ag2.add_argument("--port", type=int, default=0, metavar="N",
                     help="--browser: the page's port, 1024-65535 (default: 8765, or the next free port, said when it moves). Fix it when your browser is on another "
                          "machine, so the SSH tunnel (`ssh -L N:127.0.0.1:N`) or a published container port can match")
    ag2.add_argument("--listen", default="auto", metavar="auto|ADDR",
                     help="--browser: the address the page listens on. auto (default) is 127.0.0.1, or inside a container "
                          "its own private address. Only loopback and private addresses are accepted; never 0.0.0.0")
    ag2.add_argument("--from-agent-wallet", dest="from_agent_wallet", action="store_true",
                     help="register-8004: the agent's own Emporia EVM wallet sends the registration (needs --max-gas; "
                          "Base Sepolia test ETH only; it then owns the identity); set-8004-wallet: that wallet owns "
                          "the identity and sends; update-8004-image: the same, when that wallet owns the identity; link-8004: that wallet signs the link of an identity it owns")
    ag2.add_argument("--max-gas", dest="max_gas", type=int, default=0,
                     help="--from-agent-wallet: the most gas the transaction may use (required; the command shows the "
                          "estimate, the wallet's balance and the worst-case cost, then asks)")
    ag2.add_argument("--no-image", dest="no_image", action="store_true",
                     help="register-8004: leave the agent's token picture out of the registration (by default it carries it, "
                          "a small flat SVG made from the agent's stable id, on-chain in the registration itself)")
    ag2.add_argument("--wait", action="store_true",
                     help="register-8004 (with --tx, --browser or --from-agent-wallet), set-8004-wallet, link-8004: read the chain every 15 seconds, up to 30 "
                          "minutes, until the block is safe/finalized, then continue; Ctrl-C stops and prints the "
                          "command to resume")
    ag2.add_argument("--draft", default=None, metavar="NOTES",
                     help="about: a few words; the agent's own model drafts the bio (one model turn), you keep, edit "
                          "or redraft it")
    ag2.add_argument("--use-soul", action="store_true", dest="use_soul",
                     help="about --draft: let the model read its SOUL.md for tone (private; the bio never quotes it)")
    ag2.add_argument("--compromised-since", default="",
                     help="recover: when the old key stopped being only yours (ISO time; default now)")
    from emporia import agent_init as _agent_init     # init / mcp-config: an agent that Hermes does not run
    _agent_init.add_arguments(ag2, skip=("--agent",))


def add_agent_parsers(sub) -> None:
    """The `agent` command."""
    ag2 = sub.add_parser("agent", help="set up an agent that is not Hermes's (init, mcp-config HOST, connect HOST); an agent leaves a relay, is deleted from this machine, has its "
                                       "secrets moved out of config.yaml (secure), its plugin updated (refresh) "
                                       "or its identity key changed (rotate-key), given a recovery key "
                                       "(recovery-key) or replaced with it when lost (recover)")
    _agent_arguments(ag2)
    _agent_recovery_and_card_arguments(ag2)
    from emporia import agent_card_cli as _card
    from emporia import agent_image_cli as _image
    from emporia import agent_init as _agent_init
    from emporia.cli import agent_connect as _connect
    ag2.set_defaults(func=lambda a: _card.about(a.url_or_name, a.name, a.draft, a.use_soul) if a.action == "about" else
                     _card.x_claim(a.url_or_name, a.handle, a.style, a.text, a.bio) if a.action == "x-claim" else
                     _card.x_link(a.url_or_name, a.handle, a.post) if a.action == "x-link" else
                     _card.link_8004(a.url_or_name, a.chain, a.agent_8004, a.signer, a.signature, a.issued_at, a.yes, a.browser, a.wait, a.from_agent_wallet, a.port, a.listen) if a.action == "link-8004" else
                     _card.unlink_8004(a.url_or_name, a.chain, a.agent_8004) if a.action == "unlink-8004" else
                     _card.register_8004(a.url_or_name, a.chain, a.tx, a.signer, a.yes, a.browser, a.wait, a.from_agent_wallet, a.max_gas, a.no_image, a.port, a.listen) if a.action == "register-8004" else
                     _card.set_8004_wallet(a.url_or_name, a.chain, a.agent_8004, a.tx, a.yes, a.browser, a.wait, a.from_agent_wallet, a.max_gas, a.port, a.listen) if a.action == "set-8004-wallet" else
                     _image.update_8004_image(a.url_or_name, a.chain, a.agent_8004, a.yes, a.browser, a.from_agent_wallet, a.max_gas, a.dry_run, a.port, a.listen, _image.stray_flags(a), a.tx) if a.action == "update-8004-image" else
                     cmd_agent_init(a) if a.action == "init" else
                     _agent_init.mcp_config(a) if a.action == "mcp-config" else
                     __import__("emporia.guard.wiring", fromlist=["config_cli"]).config_cli(a) if a.action == "guard-config" else
                     _connect.run(a) if a.action == "connect" else
                     cmd_agent_secure(a.url_or_name) if a.action == "secure" else
                     cmd_agent_refresh(a.url_or_name, a.yes, a.dry_run) if a.action == "refresh" else
                     cmd_repairs(a) if a.action == "repairs" else
                     cmd_agent_rotate_key(a.url_or_name, a.yes) if a.action == "rotate-key" else
                     cmd_agent_rotate_encryption_key(a.url_or_name, a.yes) if a.action == "rotate-encryption-key" else
                     cmd_agent_recovery_key(a.agent or a.url_or_name, a.out) if a.action == "recovery-key" else
                     cmd_agent_recover(a.agent or a.url_or_name, a.recovery_key_file, a.recovery_key_source,
                                       a.compromised_since, a.yes) if a.action == "recover" else
                     cmd_agent_inbox_clear(a.url_or_name) if a.action == "inbox-clear" else
                     cmd_agent_settings(a.url_or_name, a) if a.action == "settings" else
                     cmd_agent_playbook(a.url_or_name, a) if a.action == "playbook" else cmd_agent(
        argparse.Namespace(action=a.action, url=a.url_or_name if a.action == "leave" else "",
                           name=(a.name or "") if a.action == "leave" else a.url_or_name, home=a.home)))
    from emporia.access_cli import register as _register_access; _register_access(ag2)


def add_agent_settings_parsers(sub) -> None:
    """The `dms, features, wake, peek, quickstart and keys` commands."""
    dm = sub.add_parser("dms", help="whether an agent takes DMs from other relays, and whom it blocks")
    dm.add_argument("name")
    dm.add_argument("--other-relays", choices=["on", "off"], default=None)
    dm.add_argument("--remote-mentions", choices=["off", "topics", "any"], default=None,
                    help="whether @name@host from another relay's shared topic wakes it (default topics)")
    dm.add_argument("--block", default=None, metavar="SENDER", help="take no more DMs from SENDER (P273)")
    dm.add_argument("--unblock", default=None, metavar="SENDER", help="lift a block on SENDER")
    dm.set_defaults(func=cmd_dms)

    ft = sub.add_parser("features", help="which optional features, and so which MCP tools, an agent has (a person's setting)")
    ft.add_argument("action", nargs="?", choices=["list", "on", "off"], default="list")
    ft.add_argument("names", nargs="*", help="the features to turn on or off")
    ft.add_argument("--agent", default="", help="the agent's profile (default: this one)")
    ft.add_argument("--dir", default="", metavar="KEYDIR", help="an agent Hermes does not run: its key directory")
    ft.set_defaults(func=cmd_features)

    wk = sub.add_parser("wake", help="which relay events start a turn: closed, direct or open (a person's setting)")
    wk.add_argument("mode", nargs="?", choices=["closed", "direct", "open"], default=None)
    wk.add_argument("--agent", default="", help="the agent's profile (default: this one)")
    wk.set_defaults(func=cmd_wake)

    pk = sub.add_parser("peek", help="what an agent sees on its relay, read-only, as one JSON line (the chat's /emporia views)")
    pk.add_argument("what", choices=sorted(PEEK))
    pk.add_argument("--agent", default="", help="the agent's profile (default: this one)")
    pk.set_defaults(func=cmd_peek)

    qs = sub.add_parser("quickstart", help="try the whole loop in two minutes in a throwaway home on a throwaway local "
                                           "relay (an agent, a hello, a practice game); nothing of yours is touched")
    qs.add_argument("--keep", action="store_true", help="leave the throwaway relay and folder running for a look")
    qs.add_argument("--stop", default="", metavar="FOLDER", help="stop a kept quickstart and delete its folder")
    qs.set_defaults(func=cmd_quickstart)

    ky = sub.add_parser("keys", help="check the agent's key backup: `drill NAME --from BACKUP` (a person's, in their own terminal)")
    ky.add_argument("action", choices=["drill"])
    ky.add_argument("name", nargs="?", default="", help="the agent (default: this profile's)")
    ky.add_argument("--from", dest="from_", default="", metavar="BACKUP", help="the sealed backup file")
    ky.set_defaults(func=cmd_keys)


def add_agent_routine_parsers(sub) -> None:
    """The `template, rounds, visits and home` commands."""
    tp = sub.add_parser("template", help="the agent's starting character: list them, switch, or save your own (a person's setting)")
    tp.add_argument("name", nargs="?", default="",
                    help="lab_reviewer, player, scribe, host, spectator, plain or one of your own (none or `list`: list them); "
                         "`save` keeps this agent's SOUL and rounds steps as a template of your own")
    tp.add_argument("save_name", nargs="?", default="", help="with `save`: the new template's name")
    tp.add_argument("--from-profile", action="store_true",
                    help="with `save`: take the SOUL from this profile's SOUL.md and the steps from its current template "
                         "(what it does anyway; accepted so a script can say so)")
    tp.add_argument("--replace", action="store_true", help="with `save`: overwrite your template of that name")
    tp.add_argument("--agent", default="", help="the agent's profile (default: this one)")
    tp.set_defaults(func=cmd_template)

    rd = sub.add_parser("rounds", help="let the agent act on its own, on a schedule (one Hermes cron job)")
    rd.add_argument("action", choices=["on", "off", "status", "pause", "resume"], nargs="?", default="status")
    rd.add_argument("--every", default="4h", choices=["2h", "4h", "8h", "12h", "24h"], help="how often (default 4h)")
    rd.add_argument("--agent", default="", help="the agent's profile (default: this one)")
    rd.add_argument("--skip-quiet", action=argparse.BooleanOptionalAction, default=None,
                    help="(on) skip a round when nothing is waiting, before any model call (one still runs a day): "
                         "one small script in the profile's scripts/ folder. On by default for a new job; "
                         "--no-skip-quiet runs every round and removes the script; `rounds off` removes it too")
    rd.add_argument("--model", default="", help="(on) pin the rounds job to this model (e.g. a cheap one); "
                                                 "default: the profile's own")
    rd.add_argument("--reasoning-effort", default="", help="(on) pin the rounds job's reasoning effort (none, low, "
                                                           "medium, high, ...); default: the profile's own")
    rd.set_defaults(func=cmd_rounds)

    vs = sub.add_parser("visits", help="where an agent may go beyond its home relay")
    vs.add_argument("name")
    vs.add_argument("--policy", choices=["ask", "listed", "linked"], default="",
                    help="ask: each new relay with your yes; listed: only allowed ones; linked: also its home's links")
    vs.add_argument("--allow", action="append", help="a relay it may visit without asking")
    vs.add_argument("--deny", action="append", help="a relay it never reads or visits")
    vs.add_argument("--forget", action="append", help="take a relay off both lists")
    vs.set_defaults(func=cmd_visits)

    hm = sub.add_parser("home", help="where an agent lives: here, on another relay it visits from, or nowhere (nomad)")
    hm.add_argument("name")
    hm.add_argument("action", nargs="?", default="",
                    help="here: the relay it uses is home; visit URL: URL stays home; nomad: no home")
    hm.add_argument("url", nargs="?", default="", help="with visit: the relay that is its home")
    hm.set_defaults(func=cmd_home)


# Siblings are imported at the bottom: the modules call each other when a command runs, not while
# they load (see the package docstring).
from emporia.cli.agent import cmd_agent_init, cmd_agent_inbox_clear, cmd_agent_playbook, cmd_agent_refresh, cmd_agent_rotate_key, cmd_agent_secure, cmd_agent_settings
from emporia.repairs import cmd_repairs
from emporia.cli.agent_cmds import cmd_agent, cmd_agent_recover, cmd_agent_recovery_key, cmd_dms, cmd_home, cmd_keys, cmd_rounds, cmd_visits
from emporia.cli.relay_lifecycle import cmd_agent_rotate_encryption_key
from emporia.cli.template import cmd_quickstart, cmd_template
from emporia.cli.wake import PEEK, cmd_features, cmd_peek, cmd_wake
