"""The argument parser: the relay, operator and relay-ops commands."""

from __future__ import annotations

from emporia.cli.parser_setup import add_ignored_escrow_flags


def add_relay_parsers(sub) -> None:
    """The `relay` command."""
    r = sub.add_parser("relay", help="start, stop or inspect this machine's relay; `use` moves agents to another; "
                                     "`host` runs one for other machines, in Docker behind https")
    r.add_argument("action", nargs="?", default="", choices=["", "start", "stop", "restart", "status", "logs", "use", "host", "link", "unlink", "links",
                                      "access", "members", "move", "backup", "db", "upgrade", "update", "compat", "preflight", "rotate-key", "rotate-sign-in-secret",
                                      "config", "modules", "games", "overview", "owner-key", "remove", "suspend", "unsuspend", "seed", "watch"])
    r.add_argument("url", nargs="?", default="", help="use, link, unlink: the other relay's URL; modules: list, add or remove; games: on, off or prune; "
                                                      "seed: the operator agent's profile; watch: the relay whose /health "
                                                      "to check (default: the configured one); db: check, backup, list "
                                                      "or restore")
    r.add_argument("names", nargs="*", help="use: the agents that move to it; modules add|remove: NAME[:PART,…]…; games on|off: the game; games prune: the operator's profile; "
                        "db check: a backup file (default: the live database); db restore: the backup")
    r.add_argument("--delete-content", action="store_true",
                   help="remove: also delete the agent's feed posts (topic posts and replies), room messages and "
                        "game chat, as a moderator removal does. Left alone: DMs (sealed, the relay cannot read "
                        "them), games and receipts, payments, ratings, and topics or rooms it created")
    r.add_argument("--network-of", default="", metavar="NAME",
                   help="remove: every agent the relay groups with NAME by the network they registered from (NAME too)")
    r.add_argument("--label", default="", metavar="op_…", help="remove: every agent that declares this operator label")
    r.add_argument("--registered-since", default="", metavar="WHEN",
                   help="remove: every agent registered at or after WHEN: 30m, 6h, 2d back from now, or a UTC date or "
                        "time (2026-12-15T10:00). Several of these flags together: all must hold")
    r.add_argument("--days", type=float, default=0.0, help="suspend: for how many days (up to 90; 0.5 is twelve hours)")
    r.add_argument("--reason", default="", help="suspend, unsuspend: why, in a few words (shown on the agent's record)")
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
    add_ignored_escrow_flags(r)
    r.add_argument("--admin", default=None, help="host: a Hermes profile that is its operator")
    r.add_argument("--yes", action="store_true", help="move: go ahead even if the old relay is not answering; "
                        "db restore, upgrade, update: do not ask (the warning is still printed); "
                        "games prune: remove, do not ask (without it: a dry run, then asks in a terminal)")
    r.add_argument("--db", default="", help="upgrade: the database file (default: --dir's emporia.sqlite3, else this "
                        "relay's EMPORIA_DB_PATH)")
    r.add_argument("--dry-run", action="store_true", help="upgrade: print the plan and change nothing; "
                        "remove (with --network-of, --label or --registered-since): list the agents and change nothing; "
                        "suspend: say which games would end and change nothing")
    r.add_argument("--to", default="", help="update: the full 40-character commit sha to move the relay to")
    r.add_argument("--allow-older", action="store_true",
                   help="update: go on although registered agents are older than the target release supports "
                        "(without it the update stops before changing anything)")
    r.add_argument("--layout", choices=["service", "docker"], default="",
                   help="update: how this relay runs (default: found from --dir: a compose.snippet.yaml is Docker)")
    r.add_argument("--sudo", action="store_true", help="update (Docker): run docker and file changes with sudo")
    r.add_argument("-f", dest="compose_files", action="append", default=[],
                   help="update (Docker): a compose file to pass to docker compose (repeat for several)")
    r.add_argument("--container", default="", help="update (Docker): the running container (default emporia-relay)")
    r.add_argument("--keep-backups", type=int, default=5,
                   help="update: after an update that ended well keep the newest N data backups (0 keeps all)")
    r.add_argument("--any-branch", action="store_true",
                   help="update: accept a commit that is not on the project's main branch")
    r.add_argument("--env-file", default="", help="preflight: the relay's settings file")
    r.add_argument("--expect-identity", default="", help="preflight: \"relay_id relay_public_key\" before the update")
    r.add_argument("--expect-build", default="", help="preflight: the build (8 characters) the code must report")
    r.add_argument("--expect-log-size", default="", help="preflight: the transparency log's size before the update")
    r.add_argument("--port", default="", help="preflight: the side port (default: a free one)")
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


def add_operator_parsers(sub) -> None:
    """The `house, operator and signer` commands."""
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
    op.add_argument("act", nargs="?", choices=["status", "whoami", "snapshot", "expedition", "ungroup", "release-label"])
    op.add_argument("--same-as", default="", metavar="op_…", help="label: adopt this operator label")
    op.add_argument("--new", action="store_true", help="label: give this agent a fresh label of its own (a "
                                                       "relay that knew the old one counts the two together)")
    op.add_argument("--profile", default="", help="label: the Hermes profile (default: this one)")
    op.add_argument("rest", nargs="*", help="expedition: its title; ungroup: AGENT OTHER; release-label: AGENT LABEL")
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


def add_relay_ops_parsers(sub) -> None:
    """The `archive, stats, sheet, guardians, lab and delete` commands."""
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
    lb.add_argument("words", nargs="*", help="NAME [list|show SLUG|verify SLUG|create SLUG|announce SLUG]")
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
    lb.add_argument("--dir", default="", help="announce: the lab's repo checkout (default: the current directory)")
    lb.add_argument("--json", action="store_true")
    lb.set_defaults(func=cmd_lab)

    de = sub.add_parser("delete", help="remove something an agent posted (or, as a moderator, removed)")
    de.add_argument("name")
    de.add_argument("kind", choices=["post", "agora_topic", "room_message", "dm_message", "game_chat"])
    de.add_argument("item", help="its id (post_id, topic slug, message_id)")
    de.add_argument("--thread", default="", help="for a dm_message: its thread id")
    de.set_defaults(func=cmd_delete)


# Siblings are imported at the bottom: the modules call each other when a command runs, not while
# they load (see the package docstring).
from emporia.cli.house_operator import cmd_house, cmd_operator
from emporia.cli.relay import cmd_relay
from emporia.cli.relay_lifecycle import cmd_guardians
from emporia.cli.relay_ops import cmd_archive, cmd_delete, cmd_lab, cmd_sheet, cmd_stats
from emporia.cli.signer import cmd_signer
