"""What an agent may do with each `hermes` command: the one table of policy, and the lookup that applies it.

Hermes's own command tree (`hermes_tree`) says which commands exist and how a command line reads; this file says only
what Emporia decides about them. Four classes:

* FREE    read-only or harmless: nothing is added to what the other rules of the guard say.
* LIMIT   free here, and judged by a rule of its own elsewhere in the guard (a config key, a scheduled job, an MCP
          server, a message to send, Emporia's own commands).
* ASK     starts another agent, a server or code, or changes the person's history, tools or skills: the person is
          asked in their own turn; in a turn with no person (a guest, another agent, a schedule) it is a block.
* PERSON  changes credentials, egress, approvals, plugins, profiles, keys or what the machine offers the network, or
          reads a secret: blocked in every turn; the person runs it in their own terminal.

A command the installed Hermes has and this table does not classify is ASK (`classify`, `unclassified`): another
plugin's command, a newer Hermes's command. `emporia doctor` lists them, and `tests/test_hermes_policy.py` holds the
recorded tree (`hermes_tree.json`) against this table, so each release of Emporia sees what a new Hermes adds.

How a row is found. Paths use the canonical command name (the first one Hermes registers: `bitwarden`, not `bw`;
`hermes_tree.read` reads an alias as the command it stands for). The longest row that is a prefix of the command's path
wins. A FREE or LIMIT row is for its own path only: each sub-command of it needs a row of its own, so a verb a newer
Hermes adds under it asks. An ASK or PERSON row covers everything under it that has no row of its own (the stricter
class is the safe default), and is how a group that is mostly the person's is written: the group's class, and a FREE row
for each read of it.

Options. A FREE or LIMIT row passes only the options listed for it (`ALLOWED`, read from the real parser's options): any other
option asks, as an unknown sub-command does, so an option a newer Hermes adds is a question until it is listed here. The
options of a command that are not listed are the ones that write, upload, delete, start something or print a secret; each
group below says why. Two root options are the person's on every path (`GLOBAL_PERSON`), `-c`/`-r` and their long forms
make any call a chat (`SESSION_FLAGS`), and `-p NAME` for another profile than the active one lifts FREE and LIMIT to ASK.

Self-contained apart from `hermes_tree` (loaded as a package module or a bare file).
"""

from __future__ import annotations

import re
from typing import NamedTuple

try:
    from . import hermes_tree as _tree
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _ilu
    import sys as _sys
    from pathlib import Path as _Path
    _tree = _sys.modules.get("emporia_hermes_tree")
    if _tree is None:
        _spec = _ilu.spec_from_file_location("emporia_hermes_tree", _Path(__file__).with_name("hermes_tree.py"))
        _tree = _ilu.module_from_spec(_spec)
        _sys.modules["emporia_hermes_tree"] = _tree
        _spec.loader.exec_module(_tree)

FREE, LIMIT, ASK, PERSON = "free", "limit", "ask", "person"
_RANK = {FREE: 0, LIMIT: 0, ASK: 1, PERSON: 2}

#: path -> (class, why).
ROWS: dict[tuple, tuple[str, str]] = {}


def _rows(cls: str, why: str, *paths: str) -> None:
    for text in paths:
        ROWS[tuple(text.split())] = (cls, why)


# -- Hermes as a whole ------------------------------------------------------------------------------------------------
_rows(ASK, "bare `hermes` and `chat` start another agent turn, outside this turn's guards", "", "chat")
_rows(FREE, "prints (`help` and `version` are no command of the tree: Hermes answers them with its usage)", "help", "version")
_rows(FREE, "prints", "status", "logs", "usage", "insights", "completion", "prompt-size", "doctor", "dump", "monitoring status",
      "security audit", "approvals test")
_rows(ASK, "monitoring and the security audit group: any other verb of it", "monitoring", "security")
_rows(LIMIT, "the send rule (an attachment path is judged against the protected places)", "send")
_rows(LIMIT, "Emporia's own commands judge themselves (the `emporia` class table)", "emporia")
_rows(ASK, "replaces Hermes (a config migration with --yes)", "update")
_rows(ASK, "runs a project's own commands", "verify")
_rows(ASK, "stops cron and new turns for everyone", "pause")
_rows(PERSON, "lifts the person's emergency stop", "resume")
_rows(PERSON, "replace, restore or remove the install or its config as a whole; the archive holds the keys",
      "setup", "import", "backup", "uninstall")
_rows(ASK, "changes the model or provider through a wizard (`config set model.default` is the agent's own door)", "model")
_rows(ASK, "uploads logs and system info to a public paste (or deletes one); the `--local` form only prints", "debug")

# -- credentials, secrets, egress, logins --------------------------------------------------------------------------------
_rows(PERSON, "provider and account logins", "login", "logout", "auth", "portal", "whatsapp", "whatsapp-cloud")
_rows(FREE, "names the pooled credentials, never a value", "auth list", "auth status")
_rows(FREE, "a summary and the tool routing, no secret", "portal info", "portal status", "portal tools", "portal open")
_rows(PERSON, "a secret source: reads, writes or syncs credentials into the environment", "secrets")
_rows(FREE, "the source's state, no value", "secrets bitwarden status", "secrets onepassword status")
_rows(PERSON, "the credential-injection firewall: any change is the person's", "egress")
_rows(FREE, "the state and the config path (tokens print only with --show-tokens)", "egress status", "egress config")
_rows(PERSON, "the encrypted vault of logins, cards and addresses", "vault")
_rows(FREE, "metadata only, never values", "vault list", "vault sources", "vault key")
_rows(PERSON, "another agent's setup, credentials or retired models are imported or rewritten", "migrate")
_rows(PERSON, "the person's signed-in browser sessions", "browser")
_rows(ASK, "closes the browser that locks the person's profile", "browser close-profile")
_rows(PERSON, "reads the person's clipboard, which may hold a password", "clipboard")
_rows(PERSON, "moves this install into a cloud agent, or back", "cloud")
_rows(PERSON, "reads a request (a path, a mode, upload targets) from standard input and uploads a local path to the person's connected "
              "storage, or pulls files from it: an egress whose path is not on the command line (Hermes 1.0.4)", "connector-transfer")
_rows(FREE, "lists", "cloud list")

# -- who may reach or change the agent ------------------------------------------------------------------------------------
_rows(PERSON, "plugins decide whether any guard runs, and are new code inside Hermes", "plugins")
_rows(FREE, "read-only", "plugins list", "plugins search", "plugins browse", "plugins check-updates",
      "plugins capabilities", "plugins show", "plugins idle-tasks", "plugins pack show", "plugins pack export")
_rows(ASK, "imports a directory's plugin and calls its `register` with the full environment (`--install-deps` installs into Hermes's own venv)",
      "plugins validate", "plugins doctor")
_rows(PERSON, "profiles hold other agents and their keys", "profile")
_rows(FREE, "reads", "profile list", "profile show", "profile info")
_rows(ASK, "reads or sets a profile's description", "profile describe")
_rows(PERSON, "who may talk to, and wake, the agent", "pairing")
_rows(FREE, "lists", "pairing list")
_rows(PERSON, "a source of turns that are never the person's", "webhook")
_rows(FREE, "lists", "webhook list")
_rows(ASK, "posts to a route, which may start a turn", "webhook test")
_rows(ASK, "shell hooks run code", "hooks")
_rows(PERSON, "revoking a hook turns a guard off", "hooks revoke")
_rows(FREE, "reads", "hooks list")
_rows(ASK, "runs every allowlisted shell hook once, even one whose script changed since it was approved", "hooks doctor")
_rows(PERSON, "the approval allowlist", "approvals")
_rows(PERSON, "a gateway client's ticket or a platform's credentials", "gateway enroll", "gateway setup", "gateway tickets",
      "gateway attach")
_rows(ASK, "runs, starts, stops, installs or moves the service", "gateway")
_rows(FREE, "state; and restart, which applies a setting and nothing a guard refused", "gateway status", "gateway service-status",
      "gateway list", "gateway restart")
_rows(ASK, "a proxy that lends the person's provider login", "proxy")
_rows(PERSON, "serves the person's OAuth login to whoever reaches the proxy", "proxy start")
_rows(FREE, "state", "proxy status", "proxy providers")
_rows(ASK, "another machine's gateway", "peer")
_rows(PERSON, "registers or removes another machine's gateway and its key", "peer add", "peer remove")
_rows(FREE, "reads", "peer list", "peer status")

# -- servers and interfaces ----------------------------------------------------------------------------------------------
_rows(ASK, "starts a server or an interface", "dashboard", "serve", "webapp", "desktop", "acp", "console", "slack")
_rows(PERSON, "who may sign in to the dashboard or the web app", "dashboard register", "dashboard password", "webapp register",
      "webapp password")

# -- tools, skills, memory, models -------------------------------------------------------------------------------------------
_rows(ASK, "a provider's install step, or the interactive tools editor", "tools")
_rows(FREE, "lists", "tools list")
_rows(LIMIT, "the config key rule: platform_toolsets and agent.disabled_toolsets are guarded keys", "tools enable", "tools disable")
_rows(FREE, "a bare group prints its usage", "skills", "skills snapshot", "skills tap")
_rows(FREE, "an agent's skills are its own to grow (Emporia's own two are the person's: see OPERANDS)", "skills list", "skills search",
      "skills browse", "skills inspect", "skills check", "skills audit", "skills list-modified", "skills diff", "skills install",
      "skills update", "skills uninstall", "skills reset", "skills opt-in", "skills opt-out", "skills repair-official",
      "skills config", "skills snapshot export", "skills snapshot import", "skills tap list", "skills tap add", "skills tap remove")
_rows(ASK, "what Hermes's own skill scan lets through; or an upload to a registry", "skills trust", "skills untrust", "skills publish")
_rows(ASK, "writes or removes skill bundles", "bundles")
_rows(FREE, "lists", "bundles list", "bundles show")
_rows(ASK, "writes the model slots", "moa")
_rows(FREE, "lists", "moa list")
_rows(ASK, "writes the fallback chain", "fallback")
_rows(FREE, "lists and checks", "fallback list", "fallback check")
_rows(ASK, "changes or erases the memory provider and its files", "memory")
_rows(FREE, "state", "memory status")
_rows(FREE, "looks only", "skin", "skin list", "skin use", "skin set")
_rows(ASK, "runs a background agent over skills, or changes, archives, restores or deletes them", "curator")
_rows(FREE, "state, usage and the ledger", "curator status", "curator usage", "curator list-unmanaged", "curator list-archived",
      "curator ledger")
_rows(ASK, "downloads or deletes a pet", "pets")
_rows(FREE, "browse, display and the pet's settings", "pets list", "pets show", "pets doctor", "pets select", "pets off", "pets scale")
_rows(FREE, "the timeline of what was learned", "journey", "journey list")
_rows(ASK, "deletes or edits a learned skill or memory", "journey delete", "journey edit")

# -- sessions, checkpoints, worktrees, projects, kanban, cron ----------------------------------------------------------------
_rows(ASK, "destroys, rewrites or imports the person's history", "sessions")
_rows(ASK, "an interactive picker that, on a choice, relaunches `hermes --resume ID`: a chat", "sessions browse")
_rows(FREE, "reads and labels", "sessions list", "sessions stats", "sessions pinned", "sessions export",
      "sessions rename", "sessions pin", "sessions unpin", "sessions retitle-skills")
_rows(ASK, "deletes or rewrites saved work", "checkpoints", "worktree")
_rows(FREE, "reads", "checkpoints status", "checkpoints list", "worktree list")
_rows(ASK, "writes projects", "project")
_rows(FREE, "reads", "project list", "project show")
_rows(ASK, "a kanban task runs as the person's own surface (platform cli): one made from a guest's turn would run with the person's standing",
      "kanban")
_rows(FREE, "reads", "kanban list", "kanban show", "kanban stats", "kanban log", "kanban runs", "kanban tail", "kanban watch",
      "kanban context", "kanban assignees", "kanban diagnostics", "kanban notify-list", "kanban attachments", "kanban boards list",
      "kanban boards show")
_rows(FREE, "a bare group lists", "cron")
_rows(LIMIT, "the scheduled-job rule (Emporia's jobs never; a script or monitor job needs the person)", "cron create", "cron edit",
      "cron pause", "cron resume", "cron run", "cron cancel", "cron remove", "cron notepad", "cron tick")
_rows(FREE, "reads", "cron list", "cron status", "cron runs", "cron incidents", "cron doctor")

# -- connections --------------------------------------------------------------------------------------------------------------
_rows(FREE, "a bare group prints its usage", "mcp")
_rows(LIMIT, "the connection rule (never Emporia's own server)", "mcp add", "mcp remove", "mcp configure", "mcp login",
      "mcp logout", "mcp enable", "mcp disable", "mcp test")
_rows(FREE, "reads", "mcp list", "mcp get")
_rows(ASK, "the person's connected accounts", "connectors")
_rows(FREE, "lists", "connectors list", "connectors accounts")
_rows(FREE, "a bare group prints its usage", "config")
_rows(FREE, "prints", "config show", "config get", "config path", "config env-path", "config check")
_rows(LIMIT, "the config key rule (guarded keys refused, the rest the agent's)", "config set", "config unset")
_rows(PERSON, "the whole config, unseen", "config edit", "config migrate")

# -- the machine ---------------------------------------------------------------------------------------------------------------
_rows(PERSON, "saved machines (1.0.6): adding or allowing one gives the agent another computer's shell (`device=`)", "machines",
      "machines add", "machines allow")
_rows(PERSON, "a saved machine's description is text in the agent's prompt (1.1.2; `machines add --description` too)",
      "machines describe")
_rows(ASK, "takes a machine away from the person's setup, or connects to one over SSH", "machines deny", "machines remove",
      "machines test")
_rows(FREE, "lists", "machines list")
_rows(PERSON, "desktop control: the driver, the screen grant, the headless screen", "computer-use")
_rows(FREE, "state", "computer-use status", "computer-use doctor", "computer-use permissions status", "computer-use screen status")
_rows(ASK, "language servers: downloads and runs an installer", "lsp")
_rows(FREE, "state", "lsp status", "lsp list", "lsp which", "lsp restart")
_rows(ASK, "rewrites codex's config", "codex-runtime")

#: Rows that cover the paths under them although they are not ASK or PERSON.
COVERS = frozenset({("emporia",)})
#: Rows of names the tree built here may lack: a plugin's command (loaded only where that plugin is), Hermes's usage words, a command of a Hermes newer than the recorded tree.
NOT_IN_TREE = frozenset({("emporia",), ("help",), ("version",), ("connector-transfer",)})

#: path -> options that raise the class (never lower it): (option, class, why). Read as Hermes's parser reads them (a unique
#: prefix of a long option too, and a prefix that stands for several options counts for each).
OPTIONS: dict[tuple, tuple[tuple[str, str, str], ...]] = {
    ("dump",): (("--show-keys", PERSON, "prints parts of each API key"),),
    # Hermes 1.0.4: --full (alias --all) and --deep (implies --full) add the API-keys section, the first and last four
    # characters of each key (mask_secret). The plain one-screen summary prints no part of a key.
    ("status",): (("--full", PERSON, "prints parts of each API key"), ("--all", PERSON, "prints parts of each API key"),
                  ("--deep", PERSON, "prints parts of each API key")),
    ("egress", "status"): (("--show-tokens", PERSON, "prints the injected tokens"),),
    ("doctor",): (("--fix", ASK, "repairs config and installs"), ("--ack", ASK, "acknowledges a security advisory")),
    ("vault", "sources"): (("--enable", PERSON, "turns a password manager on"), ("--disable", PERSON, "turns one off")),
    ("gateway", "run"): (("--listen", PERSON, "binds the gateway's HTTP and WebSocket listener (Hermes 1.0.4): what the machine offers the network"),),
    ("dashboard",): (("--host", PERSON, "offers it to the network"), ("--insecure", PERSON, "no sign-in")),
    ("serve",): (("--host", PERSON, "offers it to the network"), ("--insecure", PERSON, "no sign-in")),
    ("webapp",): (("--host", PERSON, "offers it to the network"), ("--insecure", PERSON, "no sign-in")),
    ("plugins", "idle-tasks"): (("--pause", PERSON, "pauses a plugin's task"), ("--resume", PERSON, "resumes it")),
    ("debug", "share"): (("--no-redact", PERSON, "uploads the logs unredacted"),),
    ("sessions", "export"): (
        ("--upload", PERSON, "uploads the session's transcript to a Hugging Face dataset"),
        ("--public", PERSON, "makes that dataset public"),
        ("--no-redact", PERSON, "leaves the secrets in the transcript"),
        ("--delete-after-verified", ASK, "deletes the session after exporting it"),
        ("--force", ASK, "overwrites an existing export file"),
        ("--yes", ASK, "answers the confirmation of a delete"), ("-y", ASK, "answers the confirmation of a delete")),
    ("config", "get"): (("--raw", PERSON, "prints a secret unmasked"),),
    ("journey",): (("--json", ASK, "prints the memory cards, USER.md among them, whole"),),
    ("gateway", "restart"): (
        ("--all", ASK, "stops every profile's gateway"), ("--system", ASK, "restarts the system service"),
        ("--force", ASK, "restarts a profile the default gateway serves"), ("--detach", ASK, "starts a background gateway"),
        ("-y", ASK, "interrupts live turns, cron jobs and delegations"), ("--yes", ASK, "interrupts live turns, cron jobs and delegations"),
        ("--interrupt", ASK, "interrupts live turns, cron jobs and delegations")),
}

#: path -> (the options that make it a look only, the other options such a call may carry): `update --check`.
FREE_WITH: dict[tuple, tuple[tuple[str, ...], tuple[str, ...]]] = {
    ("update",): (("--check",), ()),
    ("debug", "share"): (("--local",), ("--lines", "--expire")),
    ("verify",): (("--detect-only",), ("--json",)),
    ("tools",): (("--summary",), ("--platform",)),
}

#: path -> why: FREE or LIMIT rows whose operands, and the values of their options, are judged as paths: a word with a `/`, a `\\`, a
#: `..` or a leading `~` or `.` is a place, and Hermes takes these as names with no check.
PATH_OPERANDS: dict[tuple, str] = {
    ("skin", "use"): "a skin is loaded by name: a path loads and rewrites the profile's, or another profile's, `config.yaml`",
    ("skin", "set"): "a skin is loaded by name: a path loads and rewrites the profile's, or another profile's, `config.yaml`",
    ("kanban", "log"): "a task id names a file: a path reads any `*.log`, and the board is shared by every profile",
}
#: path -> (index of the operand a command writes as a file, why): FREE or LIMIT rows that take an output path and write it with no
#: check (`open(output, "w")`). The guard hands that operand to the judge a `write_file` path gets, so it cannot name the plugin's
#: files, `SOUL.md`, the settings, the keys or any other place a file tool may not write. Every FREE or LIMIT row whose parser has a
#: positional is here or in `WRITES_NOTHING` (`tests/test_hermes_policy_options.py` reads the installed parser). `-` is stdout.
WRITE_OPERANDS: dict[tuple, tuple[int, str]] = {
    ("sessions", "export"): (0, "writes the exported sessions to the path, overwriting what is there"),
    ("skills", "snapshot", "export"): (0, "writes the skill snapshot to the path, overwriting what is there"),
}
#: path -> why: FREE or LIMIT rows with a positional that names no file Hermes writes (a name, an id, a query, text to send, a file it
#: only reads, or a path judged by a row of its own above: `PATH_OPERANDS`).
WRITES_NOTHING: dict[tuple, str] = {}


def _writes_nothing(why: str, *paths: str) -> None:
    for text in paths:
        WRITES_NOTHING[tuple(text.split())] = why


_writes_nothing("a name, an id, a query, a key or text: no file named by the call is written (a config key or a job is judged by the rows "
                "that guard them)",
                "lsp which", "send", "auth list", "auth status", "cron create", "cron edit", "cron pause", "cron resume", "cron run",
                "cron cancel", "cron remove", "cron runs", "cron incidents", "cron notepad", "peer status", "kanban show",
                "kanban attachments", "kanban tail", "kanban notify-list", "kanban context", "kanban runs", "project show",
                "approvals test", "config get", "config set", "config unset", "skills search", "skills install", "skills inspect",
                "skills check", "skills update", "skills audit", "skills uninstall", "skills reset", "skills diff",
                "skills repair-official", "skills tap add", "skills tap remove", "bundles show", "plugins search",
                "plugins capabilities", "plugins idle-tasks", "plugins show", "pets list", "pets select", "pets show", "pets scale",
                "tools disable", "tools enable", "mcp add", "mcp remove", "mcp get", "mcp test", "mcp configure", "mcp login",
                "mcp logout", "mcp enable", "mcp disable", "connectors accounts", "sessions rename", "sessions pin", "sessions unpin",
                "profile show", "profile info", "completion", "logs")
_writes_nothing("a path Hermes only reads (a snapshot or a pack), or a name it takes as a path and reads or rewrites: judged as a path "
                "operand (`PATH_OPERANDS`) or not a write",
                "skills snapshot import", "plugins pack show", "kanban log", "skin use", "skin set")
#: path -> why: rows whose operand may be an environment name (UPPER_SNAKE), which Hermes reads from the environment or `.env`.
SECRET_OPERANDS: dict[tuple, str] = {
    ("config", "get"): "an UPPER_SNAKE key is read from the environment or `.env`: masked to its last characters, or whole",
}
_PLACE = re.compile(r"[/\\]|\.\.|^[~.]")
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*")

#: path -> config keys (as in `guard_facts.CONFIG_KEYS`) that a PERSON row's command only writes: `hermes config set` of one is
#: the same door, so each has a row there (`tests/test_hermes_policy_options.py` holds the two together). Commands that write
#: more than config (a login's token store, `setup`) are not listed: the file they write is the guard's own place.
CONFIG_KEYS_OF: dict[tuple, tuple[str, ...]] = {
    ("egress",): ("proxy.enabled", "proxy.credential_source", "proxy.tunnel_port", "proxy.extra_allowed_hosts"),
    ("proxy", "start"): ("proxy.enabled",),
    ("secrets",): ("secrets.bitwarden.enabled", "secrets.onepassword.enabled", "secrets.onepassword.env"),
    ("vault", "sources"): ("vault.bitwarden.enabled", "vault.onepassword.enabled"),
    ("vault",): ("vault.key_storage",),
    ("auth",): ("credential_pool_strategies.openrouter",),
    ("dashboard", "password"): ("dashboard.basic_auth.username", "dashboard.basic_auth.password_hash"),
    ("webapp", "register"): ("webapp.enabled", "webapp.host", "webapp.port", "webapp.public_url"),
    ("peer", "add"): ("bot_peers",),
    ("plugins",): ("plugins.entries.example.allow_net",),
    ("approvals",): ("approvals.mode", "command_allowlist"),
    ("gateway", "enroll"): ("gateway.relay_url",),
    ("gateway", "setup"): ("gateway.service_install_choice",),
}

#: path -> (words an operand may contain, class, why): the skills Emporia ships are the person's to change.
OPERANDS: dict[tuple, tuple[tuple[str, ...], str, str]] = {
    path: (("emporia",), PERSON, "Emporia's own skills are the person's to install, update or remove")
    for path in (("skills", "install"), ("skills", "update"), ("skills", "uninstall"), ("skills", "reset"),
                 ("skills", "opt-out"), ("skills", "snapshot", "import"))
}
#: The options of a call that never change what it does (the profile it runs in).
_NEUTRAL = frozenset({"-p", "--profile"})
_ROOT_LOOKS = frozenset({"--version", "-V"})

#: Root options that are the person's on every path: they write a file at a path the call names (`--cpu-profile PATH`: a
#: relative one lands under `<home>/logs/profiles` and `..` leaves it, parents are made, the file is overwritten on every
#: command; `--usage-file PATH`: a JSON report). The reader resolves a unique prefix (`--cpu-prof`), and a root option written
#: after the command (which Hermes's parser refuses) is read as the root's.
GLOBAL_PERSON: dict[str, str] = {
    "--cpu-profile": "writes a profile to any path, overwriting what is there",
    "--usage-file": "writes a report to any path, overwriting what is there",
}

#: Root options that resume a chat: a call that has one is a chat (the chat row), whatever words follow it.
SESSION_FLAGS = frozenset({"-c", "--continue", "-r", "--resume"})

#: path -> (the options a FREE or LIMIT row passes, why). Any other option of such a row asks.
ALLOWED: dict[tuple, tuple[frozenset, str]] = {}


def _allow(why: str, *specs: str) -> None:
    """`"path words: --opt --opt"`, one row each."""
    for spec in specs:
        words, _, opts = spec.partition(":")
        ALLOWED[tuple(words.split())] = (frozenset(opts.split()), why)


_allow("filters and the amount of what it prints", "logs: -n --lines -f --follow --level --session --since --component",
       "usage: --provider --json", "insights: --days --source", "prompt-size: --platform --json", "cron list: --all", "cron runs: --limit",
       "cron incidents: --state", "checkpoints status: --limit", "checkpoints list: --limit", "project list: --all", "connectors accounts: --all",
       "worktree list: --repo --json --older-than", "gateway status: --deep -l --full --system --platform", "gateway service-status: --json",
       "lsp status: --json", "lsp list: --installed-only", "peer status: --json", "mcp list: --json", "mcp get: --json --probe",
       "curator usage: --sort --provenance --json", "curator ledger: --skill --limit --compact", "pets list: --installed --limit",
       "pets show: --state --cycle --once --mode --scale", "tools list: --platform", "sessions list: --source --all --limit --workspace",
       "sessions pinned: --json", "skills list: --source --enabled-only", "skills search: --source --limit --json",
       "skills browse: --page --size --source", "skills audit: --deep", "skills list-modified: --json",
       "plugins list: --enabled --user --no-bundled --plain --json", "plugins search: --json", "plugins check-updates: --json",
       "plugins pack export: --enabled-only --name", "security audit: --json --fail-on --skip-venv --skip-plugins --skip-mcp",
       "approvals test: --env-type --json", "computer-use doctor: --include --skip --json", "computer-use permissions status: --json",
       "computer-use screen status: --json", "config get: --json")
_allow("checks that reach out with the keys the person already gave Hermes", "doctor: --live", "fallback check: --live --json")
_allow("a display of the learning graph (`--json` prints the memory cards, USER.md among them, whole: it asks)",
       "journey: --reveal --play --fps --width --height --no-color --force-color", "journey list: --no-color --force-color")
_allow("the kanban reads (the board is shared by every profile)",
       "kanban list: --mine --assignee --status --tenant --session --archived --json --sort --workflow-template-id --step-key",
       "kanban show: --json --state-type --state-name", "kanban diagnostics: --severity --task --json", "kanban attachments: --json",
       "kanban tail: --interval", "kanban watch: --assignee --tenant --kinds --interval", "kanban stats: --json",
       "kanban notify-list: --json", "kanban log: --tail", "kanban runs: --json --state-type --state-name",
       "kanban assignees: --json", "kanban boards list: --json --all")
_allow("what to export and in which format (the file goes through the write rules; `--upload`, `--public`, `--no-redact` are the person's, "
       "`--delete-after-verified`, `--force` and `--yes` ask)",
       "sessions export: --format --only --session-id --older-than --newer-than --before --after --source --title --end-reason --cwd "
       "--min-messages --max-messages --model --provider --user --chat-id --chat-type --branch --min-tokens --max-tokens --min-cost "
       "--max-cost --min-tool-calls --max-tool-calls --dry-run --redact --lineage",
       "sessions retitle-skills: --apply --limit")
_allow("the agent's own skills and their confirmations (`--force` goes past Hermes's skill scan: a known limit, SECURITY.md)",
       "skills install: --category --name --force --yes -y", "skills update: --force", "skills uninstall: --yes -y",
       "skills reset: --restore --yes -y", "skills opt-out: --remove --yes -y", "skills opt-in: --sync",
       "skills repair-official: --restore --yes -y", "skills snapshot import: --force")
_allow("judged by the scheduled-job rule elsewhere (Emporia's jobs never; a script or monitor job needs the person)",
       "cron create: --name --deliver --failure-deliver --repeat --catch-up --wrap-response --no-wrap-response --skill --script "
       "--no-agent --monitor-script --monitor-url --workdir --model --pin --provider --reasoning-effort --interpreter --timezone "
       "--grace-minutes --jitter-seconds --continuity --paused --paused-reason",
       "cron edit: --schedule --prompt --name --deliver --failure-deliver --repeat --catch-up --wrap-response --no-wrap-response "
       "--inherit-wrap-response --skill --add-skill --remove-skill --clear-skills --script --no-agent --agent --continuity "
       "--no-continuity --monitor-script --monitor-url --workdir --model --pin --unpin --provider --reasoning-effort --interpreter "
       "--timezone --grace-minutes --jitter-seconds",
       "cron resume: --at --run-now", "cron cancel: --reason")
_allow("judged by the send rule elsewhere (an attachment path against the protected places)",
       "send: --to -t --file -f --subject -s --mention --list -l --quiet -q --json")
_allow("judged by the connection rule elsewhere (never Emporia's own server) and the config key rule",
       "mcp add: --url --command --args --auth --preset --env", "mcp login: --all --flow", "mcp logout: --all",
       "tools enable: --platform", "tools disable: --platform")
_allow("a skin by name (an operand or `--skin` with a path is judged apart)", "skin set: --skin")
_allow("a restart that applies a setting (`--platform` is Hermes's compat label; `--all`, `--system`, `--force`, `-y`, `--yes`, "
       "`--interrupt` stop other profiles' gateways or live turns, `--detach` starts one: they ask)", "gateway restart: --platform")


class Verdict(NamedTuple):
    cls: str          # FREE, LIMIT, ASK or PERSON
    why: str
    path: tuple       # the command, canonical
    listed: bool      # a row of this table classifies it (False: the table does not know the command: ASK)


def _row(path: tuple):
    for k in range(len(path), -1, -1):
        row = ROWS.get(path[:k])
        if row is None:
            continue
        if k == len(path) or (k > 0 and (row[0] in (ASK, PERSON) or path[:k] in COVERS)):
            return path[:k], row
    return None, None


def _raise(cls: str, why: str, cands) -> tuple[str, str]:
    for c_cls, c_why in cands:
        if _RANK[c_cls] > _RANK[cls]:
            cls, why = c_cls, c_why
    return cls, why


#: The person-only commands that replace this profile's config or the profile, or carry secrets out or change who may reach
#: the agent: their refusal names them all (verdict.py "hermes.config_door"); any other person-only command gets the general one.
CONFIG_DOORS = (("setup",), ("import",), ("backup",), ("uninstall",), ("config", "migrate"), ("plugins", "enable"),
                ("plugins", "disable"), ("plugins", "install"), ("profile", "delete"), ("profile", "export"), ("profile", "import"),
                ("dump",), ("pairing", "approve"), ("pairing", "revoke"), ("pairing", "clear-pending"), ("approvals", "suggest"),
                ("webhook", "subscribe"), ("hooks", "revoke"))


def config_door(path) -> bool:
    return any(tuple(path[:len(door)]) == door for door in CONFIG_DOORS)


def classify(call) -> Verdict:
    """The class of a command line read by `hermes_tree.read`. Never raises for a well-formed call."""
    verdict = _classify(call)
    if call.helps:
        return verdict
    if _RANK[verdict.cls] < _RANK[ASK] and _foreign_profile(call):
        verdict = Verdict(ASK, "`-p`/`--profile` names another profile than this agent's: a command run against it writes there, "
                               "and the guards of that profile are not the ones reading this call", verdict.path, verdict.listed)
    if call.rooted & SESSION_FLAGS and _RANK[verdict.cls] < _RANK[ASK]:
        verdict = Verdict(ASK, "`-c`/`--continue`/`-r`/`--resume` start a chat, and Hermes joins the words after one into a session name "
                               "(`hermes -c status` is a chat, not `status`)", ("chat",), True)
    cls, why = _raise(verdict.cls, verdict.why, [(PERSON, f"{opt}: {GLOBAL_PERSON[opt]}") for opt in sorted(GLOBAL_PERSON)
                                                  if _has(call.options, opt)])
    return verdict if cls == verdict.cls else Verdict(cls, why, verdict.path, verdict.listed)


def _active_profile() -> str:
    """The name of the profile this call is for: the folder under `profiles/` that is the active Hermes home (`_common.home`), else
    `default` (the root). "" when no home can be told: every `-p` is then another profile."""
    try:
        home = _tree._common.home()
    except Exception:  # noqa: BLE001 — no profile to name
        return ""
    return home.name.casefold() if home.parent.name == "profiles" else "default"


#: A name the shell fills in (a variable, a command substitution, a glob) is not a name the guard can read: the shell can fill in anything, and
#: acting on another agent's profile is the person's call, so it counts as another profile.
_UNREAD = re.compile(r"[$`*?\[\]{}()~\\]|^$")


def _sticky_profile() -> str | None:
    """The profile Hermes would take for a call with no `-p`, when it is not the active one: None if it is the same or none is
    stored. `main._apply_profile_override` trusts a HERMES_HOME that is a `profiles/NAME` folder; otherwise (the root, or any
    other folder) it reads `<root>/active_profile` and runs in the profile named there (not `default`). The root of a home that
    is no profile folder is the home itself. A file that is there and cannot be read is "?" (another profile)."""
    try:
        home = _tree._common.home()
    except Exception:  # noqa: BLE001
        return None
    if home.parent.name == "profiles":
        return None
    try:
        text = (home / "active_profile").read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return "?"
    return text.casefold() if text and text.casefold() != "default" else None


def _foreign_profile(call) -> bool:
    """Whether the call acts on another profile than the active one: a `-p NAME` / `--profile NAME` (anywhere, any spelling the
    reader resolves; Hermes strips and lower-cases the name) that is not the active profile or is not a literal word, or, with no
    `-p` at all, a sticky `active_profile` that names another profile (`_sticky_profile`)."""
    names = [value for option, value in call.values if option in _NEUTRAL]
    if not names:
        return _sticky_profile() is not None
    active = _active_profile()
    return any(_UNREAD.search(name) or name.strip().casefold() != active for name in names)


def _classify(call) -> Verdict:
    path = call.path
    if call.unknown:
        # a word that is no command of the tree: a row of this table may still know it (`emporia`, when the tree was built
        # where that plugin was not loaded), or the group's own class covers it; else it is a command nobody classified
        where, row = _row(path + (call.unknown,))
        if row is not None and (where == path + (call.unknown,) or row[0] in (ASK, PERSON) or where in COVERS):
            return Verdict(row[0], row[1], path + (call.unknown,), True)
        return Verdict(ASK, "a command this table does not classify (a newer Hermes's, or another plugin's)",
                       path + (call.unknown,), False)
    if call.helps:
        return Verdict(FREE, "prints help and runs nothing", path, True)
    if not path and call.options & _ROOT_LOOKS and call.options <= _ROOT_LOOKS | _NEUTRAL:
        return Verdict(FREE, "prints the version", path, True)
    where, row = _row(path)
    if row is None:
        return Verdict(ASK, "a command this table does not classify (a newer Hermes's, or another plugin's)", path, False)
    cls, why = row
    if cls in (FREE, LIMIT) and where == path and where not in COVERS:
        stray = sorted(o for o in call.options if o not in ALLOWED.get(path, (frozenset(),))[0] and o not in _NEUTRAL)
        if stray:
            cls, why = ASK, f"{stray[0]}: an option this table does not list for the command (a newer Hermes's, or one that writes, " \
                            f"uploads, deletes, starts something or prints a secret)"
    cls, why = _raise(cls, why, [(o_cls, f"{opt}: {o_why}") for p in {path, where}
                                 for opt, o_cls, o_why in OPTIONS.get(p, ()) if _has(call.options, opt)])
    for p in {path, where}:
        words, o_cls, o_why = OPERANDS.get(p, ((), FREE, ""))
        if any(w in op.lower() for op in call.operands for w in words):
            cls, why = _raise(cls, why, [(o_cls, o_why)])
        if p in PATH_OPERANDS and any(_PLACE.search(w) for w in [*call.operands, *(v for _, v in call.values)]):
            cls, why = _raise(cls, why, [(PERSON, PATH_OPERANDS[p])])
        if p in SECRET_OPERANDS and any(_ENV_NAME.fullmatch(op) for op in call.operands):
            cls, why = _raise(cls, why, [(PERSON, SECRET_OPERANDS[p])])
        trigger = FREE_WITH.get(p)
        if trigger and cls == ASK and all(t in call.exact for t in trigger[0]) and call.options <= set(trigger[0]) | set(trigger[1]) | _NEUTRAL:
            cls, why = FREE, "a look only"
    return Verdict(cls, why, path, True)


def written(call) -> list[str]:
    """The operands of a read command line that name a file Hermes writes (`WRITE_OPERANDS`), as written."""
    if call.helps or call.unknown:
        return []
    out = []
    for p in {call.path, _row(call.path)[0] or call.path}:
        row = WRITE_OPERANDS.get(p)
        if row and row[0] < len(call.operands) and call.operands[row[0]] != "-":
            out.append(call.operands[row[0]])
    return list(dict.fromkeys(out))


def _has(options, name: str) -> bool:
    """Whether the options written include `name` (written in full or as any prefix `hermes_tree.read` resolved to it)."""
    return name in options


def unclassified(root: dict | None = None) -> list[tuple]:
    """The command paths of a tree (default: the installed Hermes's) that no row of this table covers: they ask."""
    root = root if root is not None else _tree.installed()[0]
    out = []
    for path in _tree.paths(root):
        if not path:
            continue
        if not _row(path)[1]:
            out.append(path)
    return out


def stale(root: dict | None = None) -> list[tuple]:
    """The rows whose command is not in the tree (a command a Hermes took away, or a typo): reported by the tests."""
    root = root if root is not None else _tree.installed()[0]
    have = set(_tree.paths(root))
    return sorted(p for p in ROWS if p and p not in have and p not in NOT_IN_TREE)
