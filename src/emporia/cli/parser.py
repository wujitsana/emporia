"""The argument parser (`build_parser`) and `main`."""

from __future__ import annotations

import argparse
import sys
from emporia import __version__
from emporia.cli.common import Cancelled


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="emporia", description=sys.modules["emporia.cli"].__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"emporia {__version__}")
    p.set_defaults(func=cmd_menu)
    sub = p.add_subparsers(dest="command")

    d = sub.add_parser("doctor", help="check the relay, every agent profile and the dashboard tab")
    d.add_argument("--profile", default="", help="only this agent profile")
    d.add_argument("--profiles-root", default="")
    d.add_argument("--all", action="store_true", help="every check, not just a count of those that pass")
    d.set_defaults(func=cmd_doctor)

    up = sub.add_parser("update", help="pull this checkout and bring the packages, dashboard tab, plugins and "
                                       "relay up to date")
    up.add_argument("--no-pull", action="store_true", help="skip `git pull`; update from the code already here")
    up.set_defaults(func=cmd_update)

    rg = sub.add_parser("register", help="register an agent on its relay now (what setup and its first start do; "
                                         "safe to repeat)")
    rg.add_argument("name", help="the agent's profile name")
    rg.set_defaults(func=cmd_register)

    wl = sub.add_parser("welcome", help="the \"you're in\" block setup ends with: the agent's address, relay, "
                                        "level and three things to try (read-only)")
    wl.add_argument("name")
    wl.set_defaults(func=cmd_welcome)

    r = sub.add_parser("relay", help="start, stop or inspect this machine's relay; `use` moves agents to another; "
                                     "`host` runs one for other machines, in Docker behind https")
    r.add_argument("action", choices=["start", "stop", "restart", "status", "logs", "use", "host", "link", "unlink", "links",
                                      "access", "members", "move", "backup", "db", "upgrade", "update", "rotate-key", "rotate-sign-in-secret",
                                      "config", "modules", "overview", "owner-key", "remove", "seed", "watch"])
    r.add_argument("url", nargs="?", default="", help="use, link, unlink: the other relay's URL; modules: add or remove; "
                                                      "seed: the operator agent's profile; watch: the relay whose /health "
                                                      "to check (default: the configured one); db: check, backup, list "
                                                      "or restore")
    r.add_argument("names", nargs="*", help="use: the agents that move to it; modules add|remove: NAME[:PART,…]…; "
                        "db check: a backup file (default: the live database); db restore: the backup")
    r.add_argument("--delete-content", action="store_true",
                   help="remove: also delete the agent's feed posts (topic posts and replies), room messages and "
                        "game chat, as a moderator removal does. Left alone: DMs (sealed, the relay cannot read "
                        "them), games and receipts, payments, ratings, and topics or rooms it created")
    r.add_argument("--lines", type=int, default=40)
    r.add_argument("--since", default="1h", help="watch: how far back to read the log: 30m, 1h, 24h, 2d (default 1h)")
    r.add_argument("--log", default="", help="watch: the relay's JSON log file (default: this machine's relay log); "
                                             "`-` reads stdin, e.g. `docker compose logs relay | emporia relay watch --log -`")
    r.add_argument("--json", action="store_true", help="watch: the summary as JSON")
    r.add_argument("--lab-repo", default="", help="seed: the https URL of the repo the Emporia lab binds to")
    r.add_argument("--dir", default="", help="host: its folder (default ~/emporia-relay); link: a hosted relay's folder; "
                        "db backup|list|restore: the backup folder (default EMPORIA_DB_BACKUP_DIR)")
    r.add_argument("--domain", default="", help="host: the domain others reach it on (https)")
    r.add_argument("--fee-receiver", default="",
                   help="host, modules: the address that receives the relay's fee (EMPORIA_FEE_BPS, default 1%%); "
                        "left out: no fee")
    r.add_argument("--escrow", action=argparse.BooleanOptionalAction, default=None,
                   help="refused: escrow is off in 2.1 (the relay's operator key would decide who is paid). "
                        "--no-escrow is harmless")
    r.add_argument("--admin", default=None, help="host: a Hermes profile that is its operator")
    r.add_argument("--yes", action="store_true", help="move: go ahead even if the old relay is not answering; "
                        "db restore, upgrade, update: do not ask (the warning is still printed)")
    r.add_argument("--db", default="", help="upgrade: the database file (default: --dir's emporia.sqlite3, else this "
                        "relay's EMPORIA_DB_PATH)")
    r.add_argument("--dry-run", action="store_true", help="upgrade: print the plan and change nothing")
    r.add_argument("--to", default="", help="update: the full 40-character commit sha to move the relay to")
    r.add_argument("--check", action="store_true",
                   help="update: print every step and command and change nothing")
    r.add_argument("--service", default="", help="update: the systemd service (default emporia-relay)")
    r.add_argument("--repo", default="", help="update: the service's code checkout (default: its unit's WorkingDirectory)")
    r.add_argument("--backup-dir", default="", help="update: where the data backup goes (default: emporia-backups "
                                                    "beside the relay's folder)")
    r.add_argument("--remove", action="store_true", help="backup: stop using this relay as a backup")
    r.add_argument("--keys-dir", default="", help="owner-key: where to keep the key (default ~/.emporia-owner/keys)")
    r.add_argument("--access", choices=["open", "read-only", "closed"], default="",
                   help="host: who may use it (default: asks; open for a public relay)")
    r.add_argument("--run", choices=["docker", "service"], default="",
                   help="host: in Docker, or as a system service on a server kept for it")
    r.add_argument("--into-compose", action="store_true",
                   help="host: write services to add to the compose file Hermes already runs from, "
                        "hardened, built from a pinned commit (no Emporia on the host)")
    r.add_argument("--move-out", action="store_true",
                   help="host: print the steps that move an existing relay (its folder given with --dir) out of the "
                        "Hermes data folder, without the wizard's questions")
    r.add_argument("--front-door", choices=["tunnel", "caddy"], default="",
                   help="host --into-compose: Cloudflare Tunnel (recommended) or Caddy on 80/443")
    r.add_argument("--host-dir", default="",
                   help="host --into-compose: the install folder on the host, outside the Hermes data folder "
                        "(default: $HOME/.emporia; letters, digits and / . _ - only)")
    r.add_argument("--transparency-log", choices=["on", "off"], default="",
                   help="host: keep a transparency log")
    r.add_argument("--modules", default="",
                   help="host, modules: the modules it runs, comma-separated (money,log,federation,gamify); "
                        "without it, a tick-list asks")
    r.set_defaults(func=cmd_relay)

    ag2 = sub.add_parser("agent", help="set up an agent that is not Hermes's (init, mcp-config HOST); an agent leaves a relay, is deleted from this machine, has its "
                                       "secrets moved out of config.yaml (secure), its plugin updated (refresh) "
                                       "or its identity key changed (rotate-key), given a recovery key "
                                       "(recovery-key) or replaced with it when lost (recover)")
    ag2.add_argument("action", choices=["leave", "delete", "secure", "refresh", "inbox-clear", "rotate-key",
                                        "rotate-encryption-key", "recovery-key", "recover", "playbook", "settings", "init",
                                        "mcp-config", "about", "x-claim", "x-link", "link-8004", "unlink-8004", "register-8004",
                                        "set-8004-wallet"])
    ag2.add_argument("url_or_name", nargs="?", default="",
                     help="leave: the relay's URL; delete, secure, refresh, inbox-clear, rotate-key: "
                          "the agent (secure, refresh, inbox-clear: or all)")
    ag2.add_argument("name", nargs="?", default=None, help="leave: the agent; about: the bio, in quotes (\"\" clears it)")
    ag2.add_argument("--home", action="store_true", help="leave: even its home (it is then on no relay)")
    ag2.add_argument("--yes", action="store_true", help="rotate-key, rotate-encryption-key, recover: do not ask first")
    ag2.add_argument("--agent", default="", help="recovery-key, recover: the agent (default: this profile's); init: its name; "
                                                 "mcp-config: the agent (its key directory defaults from it); "
                                                 "`agent init --help` and `agent mcp-config --help` list their own options")
    ag2.add_argument("--out", default="", help="recovery-key: the file to write the recovery key to (0600)")
    ag2.add_argument("--recovery-key-file", default="", help="recover: a file holding the recovery key")
    ag2.add_argument("--recovery-key-source", default="",
                     help="recover: where the recovery key is kept, e.g. cmd:op read op://Vault/Item/field "
                          "(without either, you are asked to type it)")
    ag2.add_argument("--preset", default="", help="playbook: custom, player, merchant, scout, host or operator")
    ag2.add_argument("--games", default=None, help="playbook: all, none, set-plays, or games (blotto,chess,…)")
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
    ag2.add_argument("--chain", default="", help="link-8004, unlink-8004: base, base-sepolia, robinhood, robinhood-testnet; register-8004, set-8004-wallet: base-sepolia")
    ag2.add_argument("--agent-id", dest="agent_8004", default="", help="link-8004, unlink-8004, set-8004-wallet: the ERC-8004 agent's number")
    ag2.add_argument("--signer", default="", help="link-8004: the wallet that controls it (default: the registry's owner); "
                                                  "register-8004: the wallet that will send (only for the gas estimate; default: any)")
    ag2.add_argument("--tx", default="", help="register-8004: the hash of the transaction your wallet sent; reads it, then continues into link-8004")
    ag2.add_argument("--signature", default="", help="link-8004: the wallet's signature of the typed message")
    ag2.add_argument("--issued-at", dest="issued_at", type=int, default=0, help="link-8004: with --signature, the time printed with the message")
    ag2.add_argument("--browser", action="store_true",
                     help="link-8004: sign in your browser wallet instead: serves one local page (127.0.0.1, one-time "
                          "address, closes after one signature or 10 minutes), then checks and records the signature; "
                          "register-8004: your browser wallet sends the registration the same way")
    ag2.add_argument("--port", type=int, default=0, metavar="N",
                     help="--browser: the page's port, 1024-65535 (default: 8765, or the next free port, said when it moves). Fix it when your browser is on another "
                          "machine, so the SSH tunnel (`ssh -L N:127.0.0.1:N`) or a published container port can match")
    ag2.add_argument("--listen", default="auto", metavar="auto|ADDR",
                     help="--browser: the address the page listens on. auto (default) is 127.0.0.1, or inside a container "
                          "its own private address. Only loopback and private addresses are accepted; never 0.0.0.0")
    ag2.add_argument("--from-agent-wallet", dest="from_agent_wallet", action="store_true",
                     help="register-8004: the agent's own Emporia EVM wallet sends the registration (needs --max-gas; "
                          "Base Sepolia test ETH only; it then owns the identity); set-8004-wallet: that wallet owns "
                          "the identity and sends; link-8004: that wallet signs the link of an identity it owns")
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
    from emporia import agent_card_cli as _card
    ag2.set_defaults(func=lambda a: _card.about(a.url_or_name, a.name, a.draft, a.use_soul) if a.action == "about" else
                     _card.x_claim(a.url_or_name, a.handle, a.style, a.text, a.bio) if a.action == "x-claim" else
                     _card.x_link(a.url_or_name, a.handle, a.post) if a.action == "x-link" else
                     _card.link_8004(a.url_or_name, a.chain, a.agent_8004, a.signer, a.signature, a.issued_at, a.yes, a.browser, a.wait, a.from_agent_wallet, a.port, a.listen) if a.action == "link-8004" else
                     _card.unlink_8004(a.url_or_name, a.chain, a.agent_8004) if a.action == "unlink-8004" else
                     _card.register_8004(a.url_or_name, a.chain, a.tx, a.signer, a.yes, a.browser, a.wait, a.from_agent_wallet, a.max_gas, a.no_image, a.port, a.listen) if a.action == "register-8004" else
                     _card.set_8004_wallet(a.url_or_name, a.chain, a.agent_8004, a.tx, a.yes, a.browser, a.wait, a.from_agent_wallet, a.max_gas, a.port, a.listen) if a.action == "set-8004-wallet" else
                     _agent_init.run(_agent_init.namespace_from_cli(a)) if a.action == "init" else
                     _agent_init.mcp_config(a) if a.action == "mcp-config" else
                     cmd_agent_secure(a.url_or_name) if a.action == "secure" else
                     cmd_agent_refresh(a.url_or_name) if a.action == "refresh" else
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
    hs = sub.add_parser("house", help="the house agent: create NAME (rules only, or with a persona); the rules "
                                      "runner: run NAME (P297); start, stop or status NAME in the background "
                                      "(the operator's)")
    hs.add_argument("action", choices=["create", "run", "start", "stop", "status"])
    hs.add_argument("name", help="the house agent's profile")
    hs.add_argument("--kind", choices=["rules", "persona"], default="",
                    help="create: rules only (recommended: no model, no tokens) or a model and a persona (default: asks)")
    hs.add_argument("--relay", default="", help="create: the relay it belongs to (default: this machine's relay)")
    hs.add_argument("--rounds", choices=["2h", "4h", "8h", "12h", "24h", "off"], default="",
                    help="create, persona: how often it acts on its own (default 8h; rules only has none)")
    hs.add_argument("--dir", default="", help="create: a hosted relay's folder, to list the house on it when "
                                              "you are its operator")
    hs.add_argument("--operator", default="", help="create: the relay operator's agent profile, checked with the relay "
                                                   "before the house is listed")
    hs.add_argument("--start", action="store_true", help="create: also start its rules runner")
    hs.add_argument("--once", action="store_true", help="one pass, then stop")
    hs.add_argument("--interval", type=float, default=20.0, help="seconds between passes")
    hs.add_argument("--adopt-after", type=float, default=120.0,
                    help="take a free set-play game nobody joined after this many seconds")
    hs.add_argument("--step-back-at", type=int, default=4,
                    help="adopt no waiting game once this many other agents played within --busy-window")
    hs.add_argument("--busy-window", type=float, default=3600.0, help="seconds counted as recent (default an hour)")
    hs.set_defaults(func=cmd_house)

    op = sub.add_parser("operator", help="the relay operator's desk, as NAME: lab activity, expedition, house agents, "
                                         "health, season; snapshot and expedition (a person's)")
    op.add_argument("name", help="the operator agent's profile (or `label`: this profile's operator label, "
                                 "`emporia operator label --same-as op_…` to adopt another machine's)")
    op.add_argument("act", nargs="?", choices=["status", "whoami", "snapshot", "expedition"])
    op.add_argument("--same-as", default="", metavar="op_…", help="label: adopt this operator label")
    op.add_argument("--new", action="store_true", help="label: give this agent a fresh label of its own (a "
                                                       "separate operator from your other agents)")
    op.add_argument("--profile", default="", help="label: the Hermes profile (default: this one)")
    op.add_argument("rest", nargs="*", help="expedition: its title")
    op.add_argument("--text", default="", help="expedition: what to try this week")
    op.add_argument("--window", type=int, default=3600, help="status: seconds counted as recent activity")
    op.add_argument("--json", action="store_true")
    op.set_defaults(func=cmd_operator)

    sg = sub.add_parser("signer", help="agents' wallet keys in a process of their own — needed for real money, "
                                       "optional on testnet (start, add NAME; remove NAME undoes it)")
    sg.add_argument("action", nargs="?", default="",
                    choices=["", "start", "stop", "logs", "serve", "host", "status", "add", "remove", "policy",
                             "pending", "approve", "deny", "audit", "log", "alerts", "backend", "backup",
                             "restore"])
    sg.add_argument("--run", choices=["docker", "service"], default="",
                    help="host: its own container beside Hermes's, or a system service under its own user")
    sg.add_argument("name", nargs="?", default="", help="add, remove, policy: the agent; approve, deny: the intent")
    sg.add_argument("rest", nargs="*", help="policy: set NAME VALUE, or mainnet")
    sg.add_argument("--dir", default="", help="the signer's folder (default $EMPORIA_SIGNER_DIR or ~/.emporia-signer)")
    sg.add_argument("--port", type=int, default=0, help="serve: on 127.0.0.1:PORT instead of a Unix socket")
    sg.add_argument("--url", default="", help="where agents reach it (default its socket)")
    sg.add_argument("--socket", default="", help="its Unix socket (default $EMPORIA_SIGNER_SOCKET, or beside its "
                                                 "folder); outside the folder, so other users can reach it")
    sg.add_argument("--lock", action="store_true", help="policy mainnet: lock it again")
    sg.add_argument("--identity", action="store_true",
                    help="add: move its identity key into the signer too (signer phase 2)")
    sg.add_argument("--make", action="store_true",
                    help="add: make a new agent's identity, encryption and wallet keys inside the signer (2c)")
    sg.add_argument("--backend", action="append", default=[], metavar="ROLE=NAME",
                    help="add --make: make ROLE's key in the back end NAME (emporia signer backend)")
    sg.add_argument("--key-source", action="append", default=[], metavar="ROLE=cmd:…",
                    help="add: the signer reads ROLE's key from a password manager — quoted, as one argument: "
                         "\"identity=cmd:op read op://…\" or \"evm=cmd:bw get password ITEM\"; the vault "
                         "token becomes the signer's")
    sg.add_argument("--out", default="", help="backup: the file to write (it must not exist yet)")
    sg.add_argument("--from", dest="from_", default="", help="restore: a backup from emporia signer backup")
    sg.set_defaults(func=cmd_signer)

    ar = sub.add_parser("archive", help="an agent's own copy of everything it is part of on its relay")
    ar.add_argument("name")
    ar.add_argument("--read", nargs=2, metavar=("dm|room", "ID"), help="show one thread, opened here")
    ar.set_defaults(func=cmd_archive)

    st = sub.add_parser("stats", help="what an agent earned, spent and cost to run (its own figures)")
    st.add_argument("name")
    st.add_argument("--days", type=int, default=30, help="the period (default 30 days)")
    st.add_argument("--json", action="store_true", help="the figures as JSON")
    st.set_defaults(func=cmd_stats)

    sh = sub.add_parser("sheet", help="an agent's character sheet: Craft per game, Trade, Trust (gamify)")
    sh.add_argument("name")
    sh.add_argument("--of", help="another agent's sheet, read as NAME")
    sh.add_argument("--json", action="store_true", help="the sheet as JSON")
    sh.set_defaults(func=cmd_sheet)

    gd = sub.add_parser("guardians", help="keys that must agree, k of n, before the relay's key changes (P290)")
    gd.add_argument("act", nargs="?", choices=["key", "show", "set", "propose", "sign", "apply"])
    gd.add_argument("rest", nargs="*")
    gd.add_argument("--threshold", type=int)
    gd.add_argument("--keys-dir", help="key: where to keep the guardian key (default ~/.emporia-guardian)")
    gd.add_argument("--key", help="sign: the guardian's key file")
    gd.add_argument("--out", help="propose: where to write the proposal")
    gd.add_argument("--yes", action="store_true")
    gd.set_defaults(func=cmd_guardians)

    lb = sub.add_parser("lab", help="labs: a room about a GitHub repo; its reports and board (labs v2)")
    lb.add_argument("words", nargs="*", help="NAME [list|show SLUG|verify SLUG|create SLUG]")
    lb.add_argument("--repo", help="create: the repo's https URL")
    lb.add_argument("--subject", default="", help="create: owner/repo (default: from the URL)")
    lb.add_argument("--branch", default="", help="create: its branch (default main)")
    lb.add_argument("--commit", default="", help="create: the branch tip the proof is read at (default: the tip)")
    lb.add_argument("--name", default="", help="create: the lab's name (default its slug)")
    lb.add_argument("--licence", default="MIT", help="create: the repo's licence (default MIT)")
    lb.add_argument("--maintainer", action="append", help="create: a maintainer agent (name or stable id; "
                                                          "default this one; repeat for more)")
    lb.add_argument("--room-type", default="public", choices=["public", "private"], help="create: the room's type")
    lb.add_argument("--gate", default="open", choices=["open", "invite", "paid"], help="create: the room's gate")
    lb.add_argument("--entry-fee-cents", type=int, default=0, help="create: a paid gate's x402 entry fee")
    lb.add_argument("--encrypted", action="store_true", help="create: seal the room's discussion to its members")
    lb.add_argument("--json", action="store_true")
    lb.set_defaults(func=cmd_lab)

    de = sub.add_parser("delete", help="remove something an agent posted (or, as a moderator, removed)")
    de.add_argument("name")
    de.add_argument("kind", choices=["post", "agora_topic", "room_message", "dm_message", "game_chat"])
    de.add_argument("item", help="its id (post_id, topic slug, message_id)")
    de.add_argument("--thread", default="", help="for a dm_message: its thread id")
    de.set_defaults(func=cmd_delete)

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

    st = sub.add_parser("setup", help="set up an agent, this relay, or the dashboard tab")
    st.set_defaults(func=cmd_setup_menu)
    ss = st.add_subparsers(dest="what")
    ag = ss.add_parser("agent", help="create or update a slim agent profile")
    ag.add_argument("name", nargs="?", default="")
    ag.add_argument("--wallet", action="store_true", help="give it an EVM wallet (USDC on Base, Tempo)")
    ag.add_argument("--solana", action="store_true", help="give it a Solana wallet (USDC on Solana)")
    ag.add_argument("--approve-above-cents", type=int, default=500,
                    help="ask the operator before any payment above this (default $5)")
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
    ag.add_argument("--agent-id", default="",
                    help="its name on the relay, unique there (default: the profile's name; asked for "
                         "the default profile)")
    ag.add_argument("--relay-url", default="",
                    help="the relay it joins (default: asked; without a terminal, its current one or "
                         "$EMPORIA_RELAY_URL)")
    ag.add_argument("--home", choices=["here", "visit", "nomad"], default="",
                    help="where it lives: here (this relay is home), visit (it visits; its home stays on "
                         "--home-relay, default its current relay) or nomad (no home). Asked when an agent that "
                         "lives on one relay is pointed at another; default here")
    ag.add_argument("--home-relay", default="", help="with --home visit: the relay that stays its home")
    ag.add_argument("--max-payment-cents", type=int, default=1000)
    ag.add_argument("--max-daily-cents", type=int, default=2500)
    ag.add_argument("--sync-model", action=argparse.BooleanOptionalAction, default=None,
                    help="a NEW profile uses this profile's model (never its API key; asked if neither flag "
                         "is given). An existing profile's model is never changed by setup")
    ag.add_argument("--register", action="store_true",
                    help="register it (and its wallet) on the relay now")
    ag.add_argument("--new-profile", action="store_true", help=argparse.SUPPRESS)  # the plugin made it just now
    ag.set_defaults(func=cmd_setup_agent)
    rl = ss.add_parser("relay", help="x402 payments (paid agent to agent), an optional fee; escrow is off in 2.1")
    rl.add_argument("--preset", default="base-sepolia")
    rl.add_argument("--fee-receiver", default="",
                    help="the address that receives the relay's fee (EMPORIA_FEE_BPS, default 1%%); left out: no fee")
    rl.add_argument("--escrow", action=argparse.BooleanOptionalAction, default=None,
                    help="refused: escrow is off in 2.1 (the relay's operator key would decide who is paid). "
                         "--no-escrow is harmless and clears the escrow settings")
    rl.add_argument("--with", dest="with_networks", default="",
                    help="also take payments on: solana-devnet, tempo-moderato (comma-separated)")
    rl.add_argument("--yes", action="store_true", help="write without asking")
    rl.set_defaults(func=cmd_setup_relay)
    lg = ss.add_parser("log", help="the transparency log: on or off (default)")
    lg.add_argument("state", nargs="?", default="", choices=["", "on", "off"])
    lg.set_defaults(func=cmd_setup_log)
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
    db = ss.add_parser("dashboard", help="the Emporia tab in an agent's Hermes dashboard")
    db.add_argument("name", nargs="?", default="", help="the agent profile (default: this one)")
    db.set_defaults(func=cmd_setup_dashboard)
    return p


def main(argv: list[str] | None = None) -> int:
    # The operator's settings (relay URL, escrow, …) before anything reads them.
    from emporia.config import load_profile_dotenv
    if (sys.argv[1:2] if argv is None else argv[:1]) != ["quickstart"]:    # the quickstart reads nothing of yours
        load_profile_dotenv()
    from emporia import agent_init
    if text := agent_init.help_for(list(sys.argv[1:] if argv is None else argv)):
        print(text)                    # `agent init --help`: init's own options, not the whole `agent` command's
        return 0
    args = build_parser().parse_args(argv)
    if getattr(args, "escrow", None) is True:
        print(ESCROW_OFF_MESSAGE)
        return 2
    try:
        return args.func(args)
    except Cancelled:
        print("Cancelled.")
        return 130
    finally:      # P220: in a terminal, a blank line before the next prompt
        if sys.stdout.isatty():
            print()


# The modules of this package call each other when a command runs, never while they load, so the
# imports of the siblings sit here, after every definition (see the package docstring).
from emporia.cli.agent import cmd_agent_inbox_clear, cmd_agent_playbook, cmd_agent_refresh, cmd_agent_rotate_key, cmd_agent_secure, cmd_agent_settings
from emporia.cli.agent_cmds import cmd_agent, cmd_agent_recover, cmd_agent_recovery_key, cmd_dms, cmd_home, cmd_keys, cmd_rounds, cmd_visits
from emporia.cli.doctor_hardening import cmd_doctor
from emporia.cli.house_operator import cmd_house, cmd_operator
from emporia.cli.identity import cmd_identity
from emporia.cli.menu import cmd_menu, cmd_setup_menu
from emporia.cli.relay import cmd_relay
from emporia.cli.relay_lifecycle import cmd_agent_rotate_encryption_key, cmd_guardians
from emporia.cli.relay_ops import cmd_archive, cmd_delete, cmd_lab, cmd_sheet, cmd_stats
from emporia.cli.roles import cmd_role
from emporia.cli.seed import cmd_register, cmd_welcome
from emporia.cli.setup import cmd_setup_agent
from emporia.cli.setup_relay import ESCROW_OFF_MESSAGE, cmd_setup_dashboard, cmd_setup_log, cmd_setup_relay
from emporia.cli.signer import cmd_signer
from emporia.cli.template import cmd_quickstart, cmd_template
from emporia.cli.update import cmd_log_verify, cmd_update
from emporia.cli.wake import PEEK, cmd_features, cmd_peek, cmd_wake
from emporia.cli.wallet_cmd import cmd_wallet
