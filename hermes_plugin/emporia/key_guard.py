"""What Emporia's key guard does (P167): the Hermes `pre_tool_call` hook, and `transform_tool_result`.

It keeps keys from the agent's own tools (terminal, file reading, code execution): a call whose command, path or
code names the keys folder, a key file or variable, or another process's environment is refused, and a key
assignment that reaches a tool result is hidden. It keeps the person's decisions theirs, in commands and in written
files: person-only commands, settings, wake, rounds, the home relay, opening a relay, turning the plugin off, the
character file and state files. It asks the person (Hermes's approval prompt) before key, wallet or signer
commands, spending-limit settings, scheduled jobs, relay operator controls, and a document that spells a
person-only command (key_guard_doc_ask).

On the `local` backend this is a speed bump: a command can be disguised. The wall is a sandboxed terminal backend
(docker, modal, daytona, ssh) plus the signer. `emporia doctor` says which a profile has.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import bisect
import fnmatch
import functools
import itertools
import importlib.util as _ilu
import os
import re
from pathlib import Path as _Path
from typing import Any

try:
    from ._common import FILE_WRITE_TOOLS, PROCESS_TOOLS, call_folder as _call_folder, is_own_tool, unknown_cd_folders as _unknown_cd
    from . import verdict as _verdict
    from ._shell import first_on_line as _first, first_pair_on_line as _first_pair
    from . import shell_read as _sr
    from . import key_guard_names as _names
    from . import key_guard_doc_ask as _doc_ask
    from . import key_guard_hermes as _hermes
    from . import key_guard_config as _config
    from . import guard_facts as _facts
    from . import job_call as _jobs
    from . import key_guard_shape as _shape
    from . import key_guard_inline as _inline
    from . import key_guard_named as _named
    from . import guard_judge as _judge
except ImportError:                                  # loaded as a bare file (tests, tools): the siblings, by path
    def _sibling(name):
        spec = _ilu.spec_from_file_location(f"emporia_{name}", _Path(__file__).with_name(f"{name}.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    _common = _sibling("_common")
    FILE_WRITE_TOOLS, PROCESS_TOOLS, is_own_tool = _common.FILE_WRITE_TOOLS, _common.PROCESS_TOOLS, _common.is_own_tool
    _call_folder, _unknown_cd = _common.call_folder, _common.unknown_cd_folders
    _verdict = _sibling("verdict")
    _first, _first_pair = _sibling("_shell").first_on_line, _sibling("_shell").first_pair_on_line
    _sr = _sibling("shell_read")
    _names = _sibling("key_guard_names")
    _doc_ask = _sibling("key_guard_doc_ask")
    _hermes = _sibling("key_guard_hermes")
    _config = _sibling("key_guard_config")
    _facts = _sibling("guard_facts")
    _jobs = _sibling("job_call")
    _shape = _sibling("key_guard_shape")
    _inline = _sibling("key_guard_inline")
    _named = _sibling("key_guard_named")
    _judge = _sibling("guard_judge")

safe_hook = _verdict.safe_hook
#: What the rules read a shell text with: the one reader (`shell_read`).
_Lead, _split_statements = _sr.Lead, _sr.split_statements
_spellings, _path_spellings = _sr.spellings, _sr.path_spellings

#: The path rules' one own-tool check is the collision-aware one (late-bound: a test may replace `is_own_tool`).
_hermes.OWN_CHECK = lambda name: is_own_tool(name)

_KEY_PATHS = re.compile(
    r"\.hermes/keys\b"                              # the keys folder
    r"|\bx402\.(?:secp256k1|ed25519|phrase)\b"       # wallet key files
    r"|\.x25519\.priv\b|(?<=[\w@.-])\.priv\b"       # identity / encryption keys (NAME.priv: any name before it)
    r"|\.x25519\.retired\b"                          # P271: encryption keys it replaced
    r"|relay_operator\.secp256k1\b|_relay_jwt_secret\b"
    r"|\.env-backups\b"
    r"|\.emporia-signer\b|\bEMPORIA_SIGNER_DIR\b"       # P203: the signer's keys and limits
    r"|\bprofiles/\.signer\b"                              # P206: and its default folder beside Hermes's
    # Review pass 2: the signer's files by their own names, wherever EMPORIA_SIGNER_DIR put
    # the folder (a signer run as the agents' user, outside the default folders above)
    r"|\badmin\.token\b|\bbackends/[\w-]+\.secret\b|\bagents/[\w-]+/keys\b"
    # P206: its code, called directly — run as the agents' user, it would
    # approve, change limits or mint tokens without an `emporia signer` command.
    # Its source is no secret: reading or linting signer.py is fine; running it is not.
    r"|\bimport\s+emporia\.signer\b|\bfrom\s+emporia(?:\.signer)?\s+import\s+[\w\s,]*\b(?:signer|decide|save_policy"
    r"|new_agent_token|admin_token)\b|-m\s+emporia\.signer\b"
    # the ERC-8004 agent-wallet send and consent code, called directly: a person's commands only
    r"|\bimport\s+emporia\.(?:chain_send|chain_wallet|chain_image)\b|\bemporia\.chain_(?:send|wallet|image)\b"
    r"|\bfrom\s+emporia(?:\.chain_register|\.chain_link)?\s+import\s+[\w\s,]*\b(?:chain_send|chain_wallet|chain_image|send_register|link_own_wallet"
    r"|own_wallet_ask|own_wallet)\b"
    r"|\b(?:send_register|link_own_wallet|own_wallet_ask|own_wallet)\s*\("
    # a held payment is released by its person, not by code that can reach its record (`paid_inflight.release`)
    r"|\bemporia\.paid_inflight\b|\bfrom\s+emporia\s+import\s+[\w\s,]*\bpaid_inflight\b"
    # P293: its back ends' code (credentials, keys in KMS or a provider) is the signer's too
    r"|\bemporia\.signer_backends\b|\bfrom\s+emporia\s+import\s+[\w\s,]*\bsigner_backends\b"
    # the fee addresses it pins per relay: accepting a new one is its person's (`signer policy NAME fee-address`)
    r"|\bemporia\.signer_fee\b|\bfrom\s+emporia\s+import\s+[\w\s,]*\bsigner_fee\b|\bfee_addresses\.json\b"
    # and a MetaMask Agent Wallet back end's: the signer user's `mm` session (~/.metamask)
    # and the `mm` commands that sign, move money or change its wallets and policy
    # (review pass 2: also mid-command, `tar … ~/.metamask && …`, and `mm` run through npx)
    r"|\.metamask/|\.metamask\b(?![\w.-])"
    r"|(?:\bmm|@metamask/agent-wallet\S*)\s+(?:wallet\s+(?:sign-typed-data|sign-message|send-transaction|select|create|policy|trading-mode"
    r"|password)|login|logout|init|reset|transfer|swap|perps|predict|earn)\b"
    # P298: the dashboard's console holds every local profile's keys behind a Unix
    # socket the folder alone guards; through it one agent reads another's inbox and
    # has its DMs opened. Its socket and folder, and starting one or loading its key
    # discovery directly, are the keys by another name.
    r"|\bconsole\.sock\b|\bemporia-console\b|\bplugin-data/emporia/console\b"
    r"|-m\s+emporia\.console\b|\bfrom\s+emporia\.console\b|\bimport\s+emporia\.console\b")
# Catalog rule 11: Emporia's processes get their settings and keys in their environment,
# through Hermes (an MCP server's `${NAME}` env, the bridge's from the gateway's scope). A
# process's environment is readable by its own user: /proc/<pid>/environ (Hermes's file tool
# refuses it; the agent's terminal and code would not) and `ps e` / `ps eww` / `ps auxe`
# (BSD-style options with `e`, as the first word or alone; `ps -e` lists processes, no env).
# (Each rule below reads its text once: `_first` tries a line at its first `/proc/` or `ps`, and a word of options
# is taken whole, `[A-Za-z]++`, after a look that it holds an `e`.)
_ENV_READS = re.compile(
    _first(r"/proc/") + r"[^\n]*?/environ\b"                     # any pid: 123, self, *, $(pgrep …)
    + r"|\bps\s+(?=[A-Za-z]*e)[A-Za-z]++(?=$|[\s|;&)])"
    + "|" + _first(r"\bps\b", r"|;&\n") + r"[^|;&\n]*\se(?=$|[\s|;&)])"
    + r"|['\"]ps['\"]\s*,\s*['\"](?=[A-Za-z]*e)[A-Za-z]++['\"]")   # ['ps', 'eww'] from code
_KEY_NAMES = re.compile(
    r"\bEMPORIA_(?:IDENTITY|ENCRYPTION|X402_EVM|X402_SOLANA|OPERATOR)_PRIVATE_KEY\b"
    r"|\bEMPORIA_X402_PHRASE_SECRET\b|\bEMPORIA_ENCRYPTION_RETIRED_KEYS\b"
    r"|\bOP_SERVICE_ACCOUNT_TOKEN\b|\bBW_SESSION\b"
    # the tokens that unlock a remote vault holding a linked key
    r"|\bVAULT_TOKEN\b|\bDOPPLER_TOKEN\b|\bINFISICAL_TOKEN\b|\bAZURE_CLIENT_SECRET\b"
    r"|\bEMPORIA_SIGNER_TOKEN\b"
    r"|\bMM_CLI_TOKEN\b|\bMM_MNEMONIC\b|\bMM_PASSWORD\b")        # MetaMask's mm: its session token, a phrase
# P170/P173: `emporia` commands that change an agent's keys, wallets, limits or
# role. An agent may run them to help its operator, but only with the
# operator's yes: a developer agent must not, say, hand a marketplace agent back
# its terminal. Matched by the words a command contains, not their order —
# argparse takes options anywhere — and however emporia is started.
_EMPORIA_CLI = re.compile(r"(?:\bemporia\b(?![._/-])|\bemporia\.(?:cli|guard)\b|\bemporia/cli\.py\b|\bemporia/cli/\w+\.py\b)")
_SENSITIVE = (
    ("setup", {"agent", "relay", "dashboard",
               "hermes"}),                                 # P295: `hermes emporia setup` — profiles, roles, keys
    ("update", {"emporia", "hermes"}),                     # P295: new code for the runtime and the plugin
    ("role", {"marketplace", "developer", "both"}),
    ("identity", {"store", "link"}),
    # `wallet limits` is asked as a whole (the guard cannot tell a raised cap from a lowered one: the command
    # itself refuses a raise or a new network from an agent's run); `accept` and `register --address` are person-only
    ("wallet", {"create", "import", "store", "register", "limits"}),
    ("relay", {"use", "move", "backup", "link", "unlink", "access", "members", "config",
               "upgrade", "owner-key",                     # the relay's database; a key registered on the relay
               "preflight",                                # starts the relay on a side port (the update's check)
               "stop", "restart", "start"}),               # every agent on it loses it until it is back; `start` opens one
    ("games", {"on", "off", "migrate", "prune"}),          # 2.1.2: `relay games` writes the games a relay offers; prune deletes
    ("visits", {"deny"}),                                  # P188: where an agent may go: only the narrowing form; the rest is person-only
    ("dms", {"off"}),                                      # P185: DMs from other relays off; `on`, `--unblock` are person-only
    ("operator", {"label"}),                               # the label other agents see this agent under
    ("agent", {"leave", "refresh", "playbook",             # P195: leaving a relay; P224: refresh; P297: its bounds
               "x-claim", "x-link", "inbox-clear",         # 2.1.3: the CLI twins of the X tools; clearing the inbox
               "repairs"}),                                # the once-per-version repairs an update runs
    ("quickstart", {"quickstart"}),                        # a throwaway home and relay on this machine
    ("house", {"create"}),                                 # a new house agent profile (the relay's operator runs it)
    ("setup", {"log"}),                                    # `setup log on|off`: the log witness is a person's setting
)


# P175/P177: commands only a person runs, in their own terminal — never approvable from an agent's tools: `wallet
# backup` shows the recovery phrase, `wallet mainnet` lets an agent pay real money, `relay host` (P183) opens a relay.
_PERSON_ONLY = (("wallet", {"backup", "mainnet", "release"}),   # `release`: pays a held payment again
                # Activation: who may wake the agent, and whether it acts on its own, are its person's
                ("wake", {"closed", "direct", "open"}), ("rounds", {"on", "off", "pause", "resume"}),
                # which tools it has: its features are its person's to turn on or off
                ("features", {"on", "off"}),
                # the daily notices job posts into the person's own channel
                ("notices", {"on", "off"}),
                # its starting character sets its features, schedule and SOUL; the recovery drill opens a key backup
                ("template", {"lab_reviewer", "lab-reviewer", "player", "scribe", "host", "spectator", "plain", "save"}),
                ("keys", {"drill"}),
                # turning the plugin off removes every guard in this profile: only the person does it
                # (the command needs the word `emporia` too, so other plugins' commands are untouched)
                ("plugins", {"disable", "remove", "uninstall", "rm"}),
                # where it lives (home, a visit, nowhere) is its person's choice, signed into its card
                ("home", {"here", "nomad", "visit"}),
                # `agent access`: marking a scheduled job as the person's own, and forgetting the lessons, are theirs
                # 2.1.3: the widening forms of what the agent may reach: where it is paid (`wallet accept`, `register
                # --address`), where it may go (`visits`) and who may write to it (`dms --other-relays on`, `--unblock`)
                ("wallet", {"accept", "address"}), ("visits", {"policy", "allow", "forget"}),
                ("dms", {"on", "unblock", "topics", "any"}),
                # 2.1.3: a new identity outside Hermes, and the relay operator's undo of a grouping or a label
                ("agent", {"init", "connect"}), ("operator", {"ungroup", "release-label"}),
                # rel-any: the turn record a host's hook wiring writes (whose turn the server thinks it is) is the person's wiring's
                ("guard", {"turn"}),
                # 2.1.3: what the agent chose for its own settings is put back, or locked, only by the person;
                # so is dropping a job or reminder it scheduled for itself
                ("agent", {"mark-job", "unmark-job", "clear-lessons", "revert", "self-change", "drop-job",
                           "unattended-spend-cents"}),   # what a turn nobody watches may spend (`agent playbook`'s flag)
                # 2.1.3: setup's flags for the same settings (on an existing agent the command itself refuses too)
                ("setup", {"rounds", "template", "playbook"}),
                ("relay", {"host", "rotate", "remove", "seed",
                           "restore"}),     # `relay db restore` replaces the relay's whole database
                ("agent", {"delete", "rotate", "recovery", "recover", "about",
                                    "settings",
                                    # an ERC-8004 link publishes a wallet on the card: the person's, never --yes
                                    "link-8004", "unlink-8004", "register-8004", "set-8004-wallet", "update-8004-image"}),      # its limits and behaviour on one screen: the person's
                # Labs: making a lab, and announcing its fixes, are a person's (the repo's proof file names them)
                ("lab", {"create", "announce"}),      # `announce` drafts what the lab says it fixed: its person's word
                # P290: the guardians of a relay's key are people, not agents
                ("guardians", {"key", "set", "propose", "sign", "apply"}),
                # P203: the signer is what an agent cannot change — its keys, limits and approvals
                ("signer", {"serve", "start", "stop", "host", "add", "remove", "policy", "pending", "approve", "deny",
                            "alerts",   # P293: where its alerts go is its person's too
                            # P293 (phase 2): where its keys are kept, and their backup
                            "backend", "backup", "restore"}))
# P183: other ways to open a relay to other machines — telling it to listen on another address (in a command or a
# file the agent writes), or starting the Docker relay or its system service. The relay itself refuses another
# address outside a container.
_NOT_LOCAL = r"(?!['\"]?(?:127\.0\.0\.1|localhost|::1)\b)"
_RELAY_SETTING = re.compile(r"\bEMPORIA_RELAY_HOST['\"]?\s*[=:]\s*" + _NOT_LOCAL
                            # P186: who may use the relay is the operator's to say
                            + r"|\bEMPORIA_RELAY_(?:ACCESS|MEMBERS)['\"]?\s*[=:]"
                            # P188: and where its agent may go
                            + r"|\bEMPORIA_VISIT_(?:POLICY|RELAYS|DENY)['\"]?\s*[=:]"
                            # where it lives (home, a visit, or none) is its person's choice too
                            + r"|\bEMPORIA_HOME['\"]?\s*[=:]"
                            # and what a relay does with visitors
                            + r"|\bEMPORIA_VISITORS['\"]?\s*[=:]"
                            + r"|\bEMPORIA_BACKUP_RELAYS['\"]?\s*[=:]")
# Its folder (`relay host`'s default): its settings, including where its fee goes.
_RELAY_FOLDER = re.compile(r"\bemporia-relay/|\bemporia-relay\b\s*$")
_OPENS_RELAY = re.compile(
    _first(r"\brelay_server\b") + r"[^\n]*--host[= ]\s*" + _NOT_LOCAL
    + "|" + _first(r"\b(?:docker|systemctl)\b") + r"[^\n]*\bemporia[-_]relay\b"
    + "|" + _first(r"\bemporia[-_]relay\b") + r"[^\n]*\b(?:docker|systemctl)\b")


# -- One shell statement ----------------------------------------------------------
# A rule fires on the words of ONE statement, not of a whole text: a README, a renderer's on-screen text or a
# 300-line script that merely mentions `emporia`, `home` and `visit` somewhere is not a command. (The splitter
# itself is in `_shell.py`.)

#: A statement that starts with a variable (`$BIN wallet mainnet`) may be Emporia's CLI under another name.
_VARIABLE_CLI = re.compile(r"""\s*(?:\w+=\S*\s+)*["']?\$\{?\w+\}?["']?(?=\s)""")
#: Words the shell or the code fills in later (`emporia $CMD`, `"$@"`, `f"emporia {cmd}"`, `*args`, `"%s"`, a `+`
#: next to a literal): what a statement says is then unknown.
_EXPANSION = re.compile(r"""\$[\w{(@*]|\{[\w.]*\}|\*\w|\.\.\.\w|%[sr]|["'\])]\s*\+|\+\s*["'\[(]""")
_EMPORIA_NAMED = re.compile(r"emporia", re.I)   # a `$VAR`-led statement is only the CLI where Emporia is named at all


def _emporia_statements(text: str):
    """(statement, what follows the Emporia CLI token in it) for each statement that has Emporia's CLI token."""
    if not _EMPORIA_NAMED.search(text):
        return
    for stmt in _split_statements(text):
        m = _VARIABLE_CLI.match(stmt) or _EMPORIA_CLI.search(stmt)
        if m:
            yield stmt, stmt[m.end():]


# The CLI token is a statement's COMMAND WORD when nothing but assignments, shell keywords, an opening `(`, `{` or
# `$(`, and the usual launchers (`hermes -p NAME`, `python -m`, `uv run`, `sudo`, `env`, `timeout 5`, `nice`, `watch
# -n 5`, a path to the binary) stand before it. Then the statement's words are argparse's own arguments. A statement that only NAMES the CLI (`echo
# emporia relay games/on | tr / ' ' | sh`, a `printf`, an `ssh host emporia ...`) is text some other program may
# rewrite into a command, so every one of its words is read.
#
# The lead is read by `_shell.Lead`, a table of steps followed in linear time (this runs in `pre_tool_call`), never by
# one backtracking pattern: see there. `fullmatch` answers True or False.
_COMMAND_LEAD = _Lead(r"""(?:[\w.~/-]*/)?""")
_VARIABLE_COMMAND = _Lead(r"""["']?\$\{?\w+\}?["']?""")


_GLOB_CHARS = "*?"


def _unspelled(tail: str, honor_quotes: bool) -> bool:
    """Whether `tail` (what follows the CLI token, cut at the statement's end) holds a word the text does not spell: a `*`, a `?`, a `[` that
    a later `]` closes, a `{` that a later `}` closes (`round{s..s}`, `{rounds,on}`), a `$`, a backquote or `<(`. `honor_quotes` (the token is the statement's command word, so the shell reads the
    quotes): a glob inside quotes, and anything inside single quotes, is one spelled word. Otherwise (the line is in `eval '…'`, `sh -c`, a
    string of code, a script another program runs) every character counts, because the inner reader takes the quotes off first.
    One pass, one `rfind`: linear."""
    last, close = tail.rfind("]"), tail.rfind("}")
    quote, i, n = "", 0, len(tail)
    while i < n:
        ch = tail[i]
        if honor_quotes and quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"':
                i += 1
            elif quote == '"' and ch in "$`":
                return True
        elif honor_quotes and ch in "'\"":
            quote = ch
        elif ch == "\\" and honor_quotes:
            i += 1
        elif ch in "$`" or ch == "<" and tail[i + 1:i + 2] == "(" or ch in _GLOB_CHARS or ch == "[" and i < last or ch == "{" and i < close:
            return True
        i += 1
    return False


def _statement_tail(stmt: str, start: int) -> str:
    """What follows the CLI token in `stmt`, up to the end of the command it belongs to: a `;`, `&`, `|`, `<` (not `<(`), `>` or a line end
    outside quotes, or the quote that closes the line the token is inside (`sh -c 'emporia status; ls *.log'`). A redirect's file name and
    the next command are no words of the CLI."""
    quote = ""
    for ch in stmt[:start]:                       # the quote the token stands in
        if quote and ch == quote:
            quote = ""
        elif not quote and ch in "'\"":
            quote = ch
    enclosing, inner, out = quote, "", []
    i, n = start, len(stmt)
    while i < n:
        ch = stmt[i]
        if inner:
            if ch == inner:
                inner = ""
        elif ch == enclosing:
            break
        elif ch in "'\"":
            inner = ch
        elif ch in ";&|>)\n" or ch == "<" and stmt[i + 1:i + 2] != "(":
            break
        out.append(ch)
        i += 1
    return "".join(out)


#: What hands a string to another program that runs it as a command line (a shell, `eval`, `xargs`, a remote or locked runner, a code string that starts a
#: process, an alias that starts with `!`), or a variable standing where the program is. A token of the CLI that is no command word counts only in a
#: statement that holds one (a package install with extras and a sentence of a document hold none), or when another statement of the text runs strings.
_RUNNER_SIGNAL = re.compile(
    r"(?:^|[\s;&|(])(?:ba|z|da|k|a|c|tc)?sh\b|\bfish\b|\beval\b|\bexec\b|\bsource\b|\bxargs\b|\bssh\b|\bflock\b|\bionice\b|\btaskset\b"
    r"|\bdoas\b|\bchroot\b|\bnsenter\b|\bunshare\b|\brunuser\b|\bparallel\b|\btmux\b|\bscreen\b|\bwatch\b|\bcoproc\b|\btrap\b|\bsu\b|\bsudo\b"
    r"|-exec\w*\b|\bscript\s+-\w*c|\s-\w*c\s+['\"$]|os\.system|os\.popen|subprocess|popen|shell\s*=\s*True|\bexec[lv]p?e?\(|\bspawn|\benable\b|\bexecvp?e?\b"
    r"|(?:['\"=]|\s)!\S|^\s*[\"']?\$", re.I)
#: A statement whose command word runs a string or a file (`sh x.sh`, `source x`, `eval …`, the shell at the end of a pipe): the text then runs what others print.
_SINK_WORD = re.compile(r"(?:^|[\s;&|(])(?:(?:ba|z|da|k|a|c|tc)?sh|fish|eval|exec|source|xargs|\.)(?:\s|$)|^\s*[\"']?\$", re.I)
#: A token that only stands inside a substitution or backquotes is a command of its own.
_SUBSTITUTION_LEAD = re.compile(r"(?:\$\(|<\(|>\(|`)\s*$")
_BARE_WORD = re.compile(r"[a-z][a-z0-9_-]*")
_WHICH_LEAD = re.compile(r"(?:\$\(|`)\s*(?:which|command\s+-v|type\s+-p)\s+(?:-\w+\s+)*$")
_XARGS_LEAD = re.compile(r"\bxargs\b(?:\s+-\S+(?:\s+[^\s-]\S*)?)*\s*$")
#: The first words of the harmless sub-commands of the commands that are also a rule's command word (`agent show`, `template list`).
_SAFE_SECOND = {"agent": frozenset({"show", "list", "status", "whoami", "info", "describe"}), "template": frozenset({"list"}), "setup": frozenset()}


@functools.cache
def _rule_pairs() -> tuple:
    return tuple((w, frozenset(a)) for rules in (_PERSON_ONLY, _SENSITIVE, _RELAY_CONTROLS) for w, a in rules)


#: Programs that only read or name what they are given (a package to install, a repository to clone, a file to show): a CLI token among their words is a name.
_NAME_PROGRAMS = frozenset({"pip", "pip3", "pipx", "cd", "ls", "cat", "head", "tail", "wc", "which", "type", "file", "stat", "du", "df",
                            "mkdir", "rmdir", "touch", "cp", "mv", "rm", "ln", "chmod", "chown", "tar", "zip", "unzip", "curl", "wget", "diff", "cmp", "find",
                            "ps", "pgrep", "kill", "id", "whoami", "realpath", "readlink", "basename", "dirname"})
_GIT_NAMING = frozenset({"clone", "commit", "log", "show", "diff", "grep", "notes", "tag", "stash", "checkout", "branch", "add", "remote", "status", "blame"})
_SED_RUNS = re.compile(r"/[a-z]*e[a-z]*['\"]|(?:^|[\s'\"{;])\d*e\s|system\s*\(|\bgetline\b|\|\s*getline|-i\b|\bw\s", re.I)


def _names_only(stmt: str, plumbed: bool = True) -> bool:
    """Whether the statement's program only reads or names its words (see `_NAME_PROGRAMS`): `git clone`, `pip install`, `sed -n '/x/p'` (a sed or awk
    program that runs nothing), `npm install`; never with `-c`, `-x`, `exec` or a find action."""
    words = [w for w in stmt.split() if "=" not in w.split("/", 1)[0] or w.startswith("-")]
    if not words:
        return False
    prog = words[0].rsplit("/", 1)[-1]
    rest = words[1:]
    if re.match(r"(?:print|logging|logger|log|raise|assert|return|warn|info|debug|error|#)\b|#", prog) or prog.split("(", 1)[0] in ("print", "raise", "assert", "return"):
        return True                              # a printed or logged sentence, a comment: no string is run
    if prog in ("echo", "printf", "grep", "egrep", "fgrep", "rg"):
        return not plumbed                       # printed to a terminal, not into a file or a pipe
    if prog == "find":
        return not any(w in ("-exec", "-execdir", "-ok", "-okdir", "-delete") for w in rest)
    if prog == "git":
        sub = next((w for w in rest if not w.startswith("-")), "")
        return sub in _GIT_NAMING and not any(w == "-c" or w.startswith(("--exec", "-O", "--open-files-in-pager")) for w in rest) and "alias" not in stmt
    if prog in ("sed", "awk", "gawk"):
        return not _SED_RUNS.search(stmt)
    if prog in ("npm", "yarn", "pnpm"):
        return bool(rest) and rest[0] in ("install", "i", "add", "view", "info", "ls", "list", "uninstall", "remove")
    if prog in ("python", "python3") and rest[:2] == ["-m", "pip"]:
        return True
    return prog in _NAME_PROGRAMS


def _relieved(tail: str) -> bool:
    """A word left to the shell is only an argument, not a command or an action word, when the first positional words are spelled in plain letters and
    are no rule's command and action (`emporia post "$MSG"`, `emporia lab submit --title "$T"`, `emporia agent show $NAME`): nothing the shell fills in
    later can then make a person-only line. Never for a glob or a brace in the tail (a word that may turn into an action)."""
    if any(ch in tail for ch in _GLOB_CHARS) or "[" in tail and "]" in tail or "{" in tail and "}" in tail:
        return False
    positional = []
    for word in tail.split():
        if word.startswith("-"):
            break
        positional.append(word)
        if len(positional) == 2:
            break
    if not positional or not _BARE_WORD.fullmatch(positional[0]):
        return False
    first, second = positional[0], positional[1] if len(positional) > 1 else None
    if first in _SAFE_SECOND:
        return second in _SAFE_SECOND[first]
    for command, actions in _rule_pairs():
        if first == command:
            return second is not None and _BARE_WORD.fullmatch(second) is not None and second not in actions
    return True


_MAX_TOKENS, _MAX_TAIL = 64, 4000


def _cli_glob(text: str, kind: str = "run") -> bool:
    """A statement of `text` that holds Emporia's CLI as a COMMAND and then a word the text does not spell: what the shell fills in later (a file named
    `rounds` makes `round?` that word; a variable, a brace, a command substitution, a line fed to `sh`) is not what the line says. Where the CLI token
    is a command is read by `_is_command`; a token that is not one counts only in a statement that hands a string to a runner (`_RUNNER_SIGNAL`) or where
    another statement of the text does, and only as a word of its own (never `emporia[dev]` or the last part of a path). `kind`: "run" (a command, code,
    a written script), "source" (a written source file: tokens that are no command word only), "doc" (a document: never). A text that only prints is left
    to the data-text rule."""
    if kind == "doc" or not _EMPORIA_NAMED.search(text) or _sr.inert_text(text):
        return False
    stmts = _split_statements(text)
    sink = any(_SINK_WORD.search(st) for st in stmts) or bool(_RUNNER_SIGNAL.search(text))
    plumbed = bool(re.search(r"[|>]|<<|\btee\b", text))
    for stmt in stmts:
        found = list(itertools.islice(_EMPORIA_CLI.finditer(stmt), _MAX_TOKENS + 1))
        if len(found) > _MAX_TOKENS:
            return True                                       # more tokens than are read one by one: asked, never read in part
        lead = _VARIABLE_CLI.match(stmt)
        if lead and not found:
            found = [lead]
        for m in found:
            before, after = stmt[m.start() - 1:m.start()], stmt[m.end():m.end() + 1]
            command = _is_command(stmt, m) or bool(_SUBSTITUTION_LEAD.search(stmt[:m.start()]))
            if not command and before == "/":                 # `$HOME/.hermes/bin/emporia round? on`: a path to the program, at the command position
                word_start = max(stmt.rfind(" ", 0, m.start()), stmt.rfind("\t", 0, m.start()), stmt.rfind("\n", 0, m.start())) + 1
                command = bool(_COMMAND_LEAD.fullmatch(stmt, 0, word_start)) and "'" not in stmt[word_start:m.start()]
            if command and kind == "source":
                continue
            if not command:
                # a token that is no command word is an argument of whatever program stands first (or of a wrapper): it counts unless that program
                # only reads or names it (`pip install`, `git clone`, `cat`) and nothing in the text hands a string on; never a path or a name with a suffix
                if before in ("/", ".", "-", "_") or after not in ("", " ", "\t", "'", '"', ";", ")", ",", "`", "\n"):
                    continue
                if _names_only(stmt, plumbed) and not (_RUNNER_SIGNAL.search(stmt) or sink):
                    continue
            tail = _statement_tail(stmt[:m.end() + _MAX_TAIL], m.end())
            if not command and after in ("'", '"'):             # an argument list or a string that holds the token as one of its words: the rest of the line
                tail = re.sub(r"\{[^{}]*[:'\"][^{}]*\}", " ", stmt[m.end():].split("\n", 1)[0])   # a dict display of code is no brace list
            if _WHICH_LEAD.search(stmt[:m.start()]):         # a which-substitution that yields the CLI: the words follow it
                closer = "`" if "`" in stmt[:m.start()] and "$(" not in stmt[:m.start()] else ")"
                tail = _statement_tail(stmt, stmt.find(closer, m.end()) + 1) if closer in stmt[m.end():] else tail
                command = True
            if _XARGS_LEAD.search(stmt[:m.start()]):
                return True                                      # the words come from standard input: not spelled here
            if _unspelled(tail, honor_quotes=command) and not (command and _relieved(tail)):
                return True
    return False


def _is_command(stmt: str, m: re.Match) -> bool:
    """True when the CLI token matched by `m` is `stmt`'s command word (see `_COMMAND_LEAD`). A backquote anywhere
    in the statement leaves it unsure (its text is run as a command of its own): not the command word."""
    if "`" in stmt:
        return False
    if m.re is _VARIABLE_CLI:
        return bool(_VARIABLE_COMMAND.fullmatch(m.group()))
    return bool(_COMMAND_LEAD.fullmatch(stmt, 0, m.start()))


# A token that STARTS as a URL or a path (`https://…`, `/…`, `./…`, `../…`, `~/…`, also after `--opt=`) is not a
# command or action word, and nothing the shell makes of it is either: every word a brace expansion gives keeps that
# start (`/x{,/config}`), while `{config,x/y}` or `config{,/}` start as words and stay read. So `--relay
# https://r.example/games` is not `games`, unless it holds `$`, a backquote or a parenthesis: the shell splits those.
_PATH_START = r"(?:[a-z][a-z0-9+.-]*://|\.{0,2}/|~/)"
_PATHLIKE = re.compile(r"(?:(?<=\s)|(?<=^)|(?<==))" + _PATH_START + r"[^\s$`()<>;&|]*")
# Two more shapes that are one argument holding a slash, so never a command or action word (argparse takes its
# commands from a fixed list, and none holds a slash). Both are read only in ONE statement that leaves no word to
# the shell and has the CLI token as its command word (`strict`): the whole-text bag, a statement with `$VAR`,
# `$(…)` or a format field, a statement that only names the CLI (`echo emporia …`) and a text with a here-document
# keep every word.
_WORD_END = r"(?=$|[\s<>;&|)])"
# A URL or path that is the whole of one quoted word: `--relay "https://r.example/games/on"`, `--dir='./relay/config'`.
# No space inside (`sh -c "/bin/emporia wallet backup"` is a command line, not a path), nothing a shell expands, and
# the closing quote ends the word (`'/x'{config,}` goes on, and is read).
_QUOTED_PATH = re.compile(r"""(?:(?<=\s)|(?<=^)|(?<==))(["'])""" + _PATH_START
                          + r"""[^\s"'$`\\{}()<>;&|*?\[\]]*\1""" + _WORD_END)
# A bare word made only of plain characters with a slash in it: `r.example/games/on`, `notes/games/on.txt`, `on/`.
# A brace, quote, `$`, backquote, backslash, glob or parenthesis anywhere in the word leaves it read (`{config,x/y}`,
# `config{,/}`, `"/"config`).
_SLASH_WORD = re.compile(r"(?:(?<=\s)|(?<=^))[a-z0-9._~%+@:,#=-]*/[a-z0-9._~%+@:,#=/-]*" + _WORD_END)


def _unpathed(lowered: str, strict: bool) -> str:
    """`lowered` without the tokens that are a URL or a path (`strict`: also the two one-argument shapes above)."""
    lowered = _PATHLIKE.sub(" ", lowered)
    return _SLASH_WORD.sub(" ", _QUOTED_PATH.sub(" ", lowered)) if strict else lowered


# An option's NAME (`--relay`, `-r`, the `--relay` of `--relay=u`): argparse never takes it for a command, so in the strict
# read of one statement a word that is only part of it is not a rule's command word (`join apply --host generic --relay
# URL` is not `relay host`). Its value (`--name relay`) stays a word, and so does every action word.
_OPTION_NAME = re.compile(r"(?<![\w-])--?[a-z][a-z0-9_-]*")


def _words(text: str, strict: bool = False, commands: bool = False) -> set[str]:
    """The words of `text`. `commands`: the ones that may be a rule's command word (strict read: not an option's name)."""
    lowered = _unpathed(text.lower(), strict)
    if commands and strict:
        lowered = _OPTION_NAME.sub(" ", lowered)
    if commands and strict:       # a hyphenated word is one command word (`guard-config`), never the words it joins (`guard`, `config`)
        return set(re.findall(r"[a-z][a-z0-9_-]*", lowered))
    # EMPORIA_RELAY_HOST is one word; so is a hyphenated command, besides the words it joins
    return set(re.findall(r"[a-z][a-z0-9_]*", lowered)) | set(re.findall(r"[a-z][a-z0-9_-]*", lowered))


#: A here-document (`<<EOF`, `<<-'EOF'`, `<< "EOF"`, `<<\EOF`): its lines are text for another program, so every word
#: of the text is read. A shift (`1<<2`) and a here-string (`<<<`) are neither.
_HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*\\?['"]?[A-Za-z_]""")
#: Words another statement hands to this one: `echo backup | xargs emporia wallet`, `alias e=emporia; e wallet backup`.
#: What the CLI then runs with is not in its own statement, so the whole text is read (as for `emporia $CMD`).
_HANDED_WORDS = re.compile(r"(?:^|[\s;({])(?:xargs|alias)\s")

#: Commands that may come before the CLI token: `hermes plugins disable emporia` names Emporia last.
_COMMAND_BEFORE_CLI = frozenset({"plugins"})


_LABEL = re.compile(r"\bemporia:", re.I)


def _bag_matches(text: str, rules, after_cli: str | None = None, strict: bool = False) -> bool:
    """A rule's command word and one of its action words (anywhere in `text`); the command word must come after the
    CLI token (be in `after_cli`) when that is given, unless it is one that may come before it. `strict`: a word
    inside a one-argument URL or path is not read (see `_QUOTED_PATH`, `_SLASH_WORD`)."""
    text = _LABEL.sub("label:", text)                       # `emporia: update the readme` is a sentence's label, not the CLI token
    after_cli = None if after_cli is None else _LABEL.sub("label:", after_cli)
    words = _words(text, strict)
    commands = _words(text if after_cli is None else after_cli, strict, commands=True)
    return any((cmd in commands or cmd in _COMMAND_BEFORE_CLI and cmd in words) and words & actions
               for cmd, actions in rules)


def _cli_matches(text: str, rules) -> bool:
    """True when ONE statement has Emporia's CLI token, then a rule's command word, and one of its action words
    (anywhere in the statement: argparse takes options in any order). Where a statement leaves the words to the
    shell (`emporia $CMD`) or takes them from another statement (`| xargs emporia`, an `alias`), the whole text is
    read as a bag of words, as it once always was."""
    # Every new match is also a match of the whole-text bag (a statement's words are the text's words), so a text
    # the bag does not match is out at once: that keeps a large file cheap.
    if not (_EMPORIA_NAMED.search(text) and _bag_matches(text, rules)):
        return False
    opaque, heredoc = False, bool(_HEREDOC.search(text))
    for stmt in _split_statements(text):
        if _sr.is_data_statement(stmt, text):    # a commit message, an echo, a search pattern: a sentence that names Emporia is no command
            continue
        m = _VARIABLE_CLI.match(stmt) or _EMPORIA_CLI.search(stmt)
        # one statement's own words: where the CLI token is its command word, a word inside a one-argument URL or
        # path is not among them (the bag above and the opaque fallback below still read every word)
        if m and _bag_matches(stmt, rules, stmt[m.end():], strict=not heredoc and _is_command(stmt, m)):
            return True
        # words left to a variable: after the CLI token, or in a statement that already holds a rule's words
        opaque = opaque or bool(_EXPANSION.search(stmt[m.end():] if m else stmt)) and (bool(m) or _bag_matches(stmt, rules))
        opaque = opaque or bool(m) and bool(_HANDED_WORDS.search(stmt[:m.start()]))
    return opaque and bool(_EMPORIA_CLI.search(text))


# `emporia template NAME` with any name (a person's own templates have names of their own) and `template save`: the
# character sets the agent's features, schedule and SOUL. Only `template` alone or `template list` is for an agent.
_TEMPLATE_CMD = re.compile(r"\btemplate\s+(?!list\b)[^\s|;&<>-]")
# A person's own templates (their SOUL starter and rounds steps): the folder is written by the person's command only.
_TEMPLATES_DIR = re.compile(r"\bplugin-data/emporia/templates\b")
# `relay modules` writes the relay's modules in every form but `list` (add, remove, --modules, the tick-list).
_RELAY_MODULES = re.compile(_first(r"\brelay\b") + r"[^\n]*?\bmodules\b(?!\s+list(?:\s|$))")


def _person_only_cli(text: str) -> bool:
    return _cli_matches(text, _PERSON_ONLY) or bool(_names.ACCESS_ACTS.search(text)) or ("template" in text and any(
        _TEMPLATE_CMD.search(tail) for _, tail in _emporia_statements(text)))



def _doc_command_hit(text: str) -> bool:
    """Whether `text` would be a person-only command line (or a sensitive or relay-control one) with no data exemption."""
    with _sr.without_exemption():
        return _person_only_cli(text) or _sensitive_cli(text) or _relay_control(text)


def _sensitive_cli(text: str) -> bool:
    if _cli_matches(text, _SENSITIVE):
        return True
    if "modules" not in text or not _EMPORIA_NAMED.search(text):
        return False
    heredoc = bool(_HEREDOC.search(text))
    for stmt in _split_statements(text):
        m = _VARIABLE_CLI.match(stmt) or _EMPORIA_CLI.search(stmt)
        if not m:
            continue
        tail = stmt[m.end():]
        strict = not heredoc and not _EXPANSION.search(tail) and _is_command(stmt, m)
        if _RELAY_MODULES.search(_unpathed(tail.lower(), strict=strict)):
            return True
    return False


# Operator section: the relay operator's controls — the house agent's runner, a copy of the
# relay's database, this week's expedition. An agent may run them for its person, with the
# person's yes each time: nothing about the relay its person runs changes silently.
_RELAY_CONTROLS = (("house", {"run", "start", "stop"}), ("operator", {"snapshot", "expedition"}))


def _relay_control(text: str) -> bool:
    return _cli_matches(text, _RELAY_CONTROLS)
_SECRET_NAME = (r"(EMPORIA_(?:IDENTITY|ENCRYPTION|X402_EVM|X402_SOLANA|OPERATOR)_PRIVATE_KEY"
                r"|EMPORIA_X402_PHRASE_SECRET|OP_SERVICE_ACCOUNT_TOKEN|BW_SESSION"
                r"|VAULT_TOKEN|DOPPLER_TOKEN|INFISICAL_TOKEN|AZURE_CLIENT_SECRET|EMPORIA_SIGNER_TOKEN"
                r"|MM_CLI_TOKEN|MM_MNEMONIC|MM_PASSWORD)")
# NAME=value, NAME: value, and the quoted forms a dict, a repr or JSON prints
# ('NAME': 'value', "NAME": "word word …"). P173: quoted values were missed.
_ASSIGNMENT = re.compile(
    r"\b" + _SECRET_NAME + r"(['\"]?)\s*[=:]\s*"
    r"(?:'[^']*'|\"[^\"]*\"|[^\s\"',}]+(?:[ \t]+[a-z]+){0,23})")

# Argument names that say what a tool reads or runs.
_READ_ARGS = ("command", "cmd", "path", "file_path", "paths", "code", "script", "pattern",
              "glob", "directory", "dir", "target", "query")

#: Hermes's tool for a background process (tools/process_registry.py): its `data` (action write/submit) is typed into
#: the process's stdin, so it is a command like any other.
_PROCESS_INPUT_ARGS = ("data", "input")


def with_process_input(tool_name: str, args: dict) -> dict:
    """For a process tool, the text sent to its stdin counts as the `command`, so every check on a command applies."""
    if (tool_name or "").lower() not in PROCESS_TOOLS:
        return args
    typed = [t for key in _PROCESS_INPUT_ARGS for t in _strings(args.get(key))]
    if not typed:
        return args
    return {**args, "command": "\n".join([*_strings(args.get("command")), *typed])}


BLOCKED = (_verdict.text("keys.read"))


PERSON_ONLY = (_verdict.text("emporia.person_only"))
DOC_COMMAND = (_verdict.text("doc.command_write"))
CLI_GLOB = (_verdict.text("cli.glob"))
STARTUP_FILE = (_verdict.text("startup.file"))
HOME_WALK = (_verdict.text("code.home_walk"))
HOME_RELAY = (_verdict.text("relay.home"))
_HOME_SETTING = re.compile(r"\bEMPORIA_RELAY_URL\b")
_CONFIG_FILE = re.compile(r"(?:^|[/\s'\"])(?:config\.ya?ml|\.env)\b|" + _first(r"\bhermes\b") + r"[^\n]*\bconfig\b")


# Review pass 2: the settings behind `emporia wallet mainnet` (person-only) and `wallet
# limits` / `agent playbook` (the person's yes), written straight into the agent's own
# config — `hermes config set NAME VALUE`, a line added to its .env, a key in config.yaml —
# which passed with no word from the person.
_CONFIG_SET = _first_pair(r"\bconfig", r"(?:un)?set\b")   # `config set` and `config unset` (Hermes 1.0 drops the line from the .env), tried once a line


def _setting_written(names: tuple[str, ...]):
    alt = "|".join(names)
    return re.compile(rf"\b(?:{alt})['\"]?\s*[=:]|" + _CONFIG_SET + rf"[^\n]*\b(?:{alt})\b")


_MAINNET_WRITE, _LIMITS_WRITE = _setting_written(_names.MAINNET_SETTING), _setting_written(_names.LIMIT_SETTINGS)
_MAINNET_SETTING, _LIMIT_SETTINGS, _PERSON_SETTINGS = _names.MAINNET_SETTING, _names.LIMIT_SETTINGS, _names.PERSON_SETTINGS
# Which tools a turn started by another agent may use is its person's to say (relay_turn.py).
_TURN_TOOLS_WRITE = _setting_written(("EMPORIA_RELAY_TURN_TOOLS",))
# Who may wake the agent (`emporia wake`) is its person's too, written to the .env or not.
_WAKE_WRITE = _setting_written(("EMPORIA_WAKE", "EMPORIA_ALLOWED_USERS"))
# The rounds job is changed with `emporia rounds` (above); an agent's terminal could also run Hermes's own
# `hermes cron create|edit|remove|pause|resume` on it, so one that names Emporia or its rounds is held too.

# Coercion: what an agent is and what it may do on its own is its person's to say, never the agent's
# (or anything that talked it into it): wake modes and rounds (EMPORIA_ROUNDS\w* covers every rounds
# setting), the playbook's unattended-spending allowance, the operator label, the model declaration, the
# declared client and its version, its bio (`EMPORIA_ABOUT`), whether it may post a verification post on X
# (`EMPORIA_X_LINK`), which tools it has (`EMPORIA_FEATURES`), and how turns are told apart.
_PERSON_SETTINGS_WRITE = _setting_written(_names.PERSON_SETTINGS)
# Hermes's own switches that make it skip the user's config, plugins or approvals (key_guard_names.HERMES_SWITCHES), in any case.
_HERMES_SWITCH_WRITE = re.compile(_setting_written(_names.HERMES_SWITCHES).pattern, re.I)
# A setting the guard does not name is the person's too: any other EMPORIA_ name written to a config (see key_guard_names).
_ANY_SETTING_WRITE = _setting_written((_names.ANY_SETTING,))
_EMPORIA_NAME = re.compile(r"\bEMPORIA_\w+")
#: A part of the blessing settings or of who the person is on a messaging platform, however an edit spells it
#: (`sed -i 's/BLESSINGS=off/BLESSINGS=own/'`, `sed -i '/BLESS/d'`): deleting the line gives the most permissive default.
_BLESS_TEXT = re.compile(r"BLESS|PERSON_SENDERS", re.I)
# Hermes's own `auxiliary.background_review` (setup turns it off so strangers' text never reaches memory or skills):
# written in config.yaml, or by `hermes config set auxiliary.background_review.…`, it is the person's to change.
# (A dotted name is read once, from its start: the parts before `background_review`, then the rest of it. A search
# that started at each `background_review` of `a.background_review.background_review...` read the rest once for each.)
_REVIEW_WRITE = re.compile(r"(?<!\w)(?<!\w\.)(?:(?!background_review\b)\w++\.)*+background_review\b(?:\.\w++)*+['\"]?\s*[=:]|"
                           + _CONFIG_SET + r"[^\n]*\bbackground_review\b")
# The plugin's state files are the guards' own memory (the notices on/off choice, the desktop marks, the live turns'
# origin, the turn counter and its alerts, the X proofs): an agent that rewrites one loosens a guard after the next
# restart. Two rules:
# - by place (`_protected`, the rows of `guard_facts.PLACES`, read by `key_guard_shape`): the folder
#   `plugin-data/emporia/`, the profile's config.yaml, its cron/jobs.json and the keys folder. A terminal or code call
#   that NAMES one, in any form, passes only when the whole call is a simple reader (an allowlist grammar); any tool
#   that is not a reader by its exact name is judged by every path-like argument. A hand-kept list of names missed
#   seven files (2.1.3 audit N-1), a list of verbs missed the verbs it did not know (2.1.3 review B1), and a list of
#   readers missed the readers that write (review of int-217): what a command does is no longer worked out.
# - by name, the older rule, kept as it was (the rows of `guard_facts.FILES`): a command or a file tool that names one
#   of the `named` rows at all is refused, wherever the file lies (an old copy at the profile's root).
_NOTICES_STATE = _hermes.named_files(_facts.FILES)
_DATA_WRITABLE = _hermes.agent_writable(_facts.FILES)
#: The tools whose path arguments the plugin-file and job-script rules judge: the editors, and any tool that is no
#: reader by its exact name (`key_guard_shape.READ_TOOLS`): an MCP file tool with a `path` is judged like `write_file`.
_WRITE_TOOLS = _hermes.PathTools(FILE_WRITE_TOOLS, _shape.READ_TOOLS)


#: The place rows the guard judges by, for a host that is not Hermes (the neutral guard entry sets them: an agent directory's own
#: rows, with absolute paths). Unset (Hermes's own hook), `guard_facts.PLACES`.
PLACE_ROWS: Any = None


def _project_ask(refused: frozenset, args: dict) -> dict | None:
    """A project's own host settings and MCP list (the host's `project` place rows): ordinary work for a coding agent
    with the person's yes (a block where nobody can answer), unlike the user-level files, which are the person's alone."""
    if "project" not in refused:
        return None
    return _verdict.ask(_verdict.text("setting.host_project"), f"emporia-project-{_verdict.digest_args(args)}")


def _unread_names_keys(args: dict, workdir: str) -> bool:
    """Whether a call the guard cannot read to its end (quoted deeper than it reads) still spells the keys folder once its quote marks and escapes
    are taken away (and brace lists are spelled out): a refusal, never a question. What names no key stays the person's question (`_unread_ask`)."""
    for text in _strings(args):
        if len(text) > 20_000:
            continue
        plain = re.sub(r"[\\'\"]", "", text)
        for spelled in _variants(plain, workdir):
            if _KEY_PATHS.search(spelled) or _KEY_NAMES.search(spelled):
                return True
        for word in plain.split():
            if "{" in word and "}" in word and any(_KEY_PATHS.search(each) for each in _braces(word)):
                return True
    return False


def _unread_ask(refused: frozenset, args: dict) -> dict | None:
    """The one answer for a call with more in it than the guard reads (`key_guard_shape.UNREAD`): the person is asked in their own
    turn, and in every other turn it is a block (`_no_person`). A call that a rule above refused for its own reason never gets here."""
    if _shape.UNREAD not in refused:
        return None
    return _verdict.ask(_verdict.text("guard.unread"), f"emporia-unread-{_verdict.digest_args(args)}")


#: A written text that reaches a Hermes secrets file (`.env`, `.e??`, `.e*`, `auth.json`, `auth.*`) or archives or copies the whole Hermes home:
#: read as code by the secrets-file and keys rules before it counts. (A prefilter only: the rules themselves decide.)
_SECRET_FILE = re.compile(r"\.env\b|\.e[?*\[]|auth\.(?:json|[?*\[])|"
                          r"\.hermes/?(?=[\s'\"]|$)|\b(?:tar|zip|rsync|scp|cp|copytree|make_archive|7z)\b[^\n]{0,120}\.hermes|\.hermes[^\n]{0,120}\b(?:tar|zip|rsync|scp|copytree|make_archive|7z)\b", re.I)
#: What a source file does with a path beyond naming it: reads, copies, archives, walks or loads.
_READS = re.compile(r"\b(?:open|read\w*|cat|cp|copy\w*|tar|zip|rsync|scp|load\w*|base64|xxd|head|tail|less|more|grep|rg|sed|awk|"
                    r"walk|r?glob|listdir|scandir|iterdir|environ|getenv)\b", re.I)


_SPAN = re.compile(r"`([^`\n]{3,300})`")


_PROSE_WORDS = re.compile(r"[A-Za-z']{2,}(?:\s+[A-Za-z',;()-]{1,}){3,}")


def _is_prose(stripped: str) -> bool:
    """A line of a sentence: it starts with a capital letter, or it is plain words that end a sentence or a clause."""
    return bool(re.match(r"[A-Z][a-z]+\b(?![=_])", stripped)) or stripped[-1:] in ".,:;!?" and bool(_PROSE_WORDS.fullmatch(stripped.rstrip(".,:;!?")))


def _doc_commands(text: str, limit: int = 400) -> list[str]:
    """The command lines a document shows: lines inside a code fence or indented, lines that start with `$ `, spans in backticks, and every line that
    is no sentence, read one by one and together (a list that spans lines). Prose is no command (a sentence that says rounds may be turned on names
    no command)."""
    shown, loose, fenced, prose = [], [], False, False
    for line in itertools.islice(text.splitlines(), limit):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if not stripped:
            continue
        if fenced or line.startswith(("    ", "\t", "$ ", "> ")):
            shown.append(stripped.removeprefix("$ ").removeprefix("> "))
        else:
            shown.extend(m.group(1) for m in _SPAN.finditer(line))
            if _is_prose(stripped):
                prose = True
            elif not stripped.startswith(("#", "-", "*", "|")):
                shown.append(stripped)
                loose.append(stripped)
    if len(loose) > 1:
        shown.append("\n".join(loose))
    if loose and not prose:
        shown.append(text)                                    # no sentence at all: the whole text is read as commands, as it always was
    return shown


_WRITES_SECRET_FILE = re.compile(r"(?:>>?|\btee(?:\s+-a)?)\s*[^\s;|&]*(?:\.e" + r"nv|auth\.json)\b", re.I)


def _written_text(args: dict, workdir: str, text: str, tool_name: str, key: str = "content") -> dict | None:
    """The verdict for one text a file-write tool puts in a file: a block, an ask (a document or a source file that only names what it
    must not hold), or None. A script (neither a document nor a source file) is held to every block the same text gets as a command or as code."""
    asks = None

    def held(hit, message: str, reads: bool) -> dict:
        nonlocal asks
        out = _doc_ask.verdict(args, workdir, text, hit, message, source=not reads)
        if not _verdict.is_block(out):
            asks = asks or out
        return out

    doc = _doc_ask.is_doc_write(args, workdir)
    source = not doc and _doc_ask.is_doc_write(args, workdir, _doc_ask.SOURCE_SUFFIXES)
    if not _hermes.own_tool(tool_name):
        if _shape.walks_home(text.lower()):
            return _verdict.block(_hermes.KEYS)            # a walk or archive of the whole home reads the keys: no source-file relief
        refused = _protected("execute_code", {"code": text}, workdir)
        reads = bool(_READS.search(text))
        if "keys" in refused and _verdict.is_block(out := held(_names_keys, _hermes.KEYS, reads)):
            return out
        if (not doc and not source and key != "patch" and not _is_data_file(args) and len(text) < _BODY_LIMIT
                and (out := _body_block(text, workdir))):
            return out                                      # a script: every refusal the same text gets as a command or as code
        if (doc or source) and _WRITES_SECRET_FILE.search(text):
            out = _doc_ask.verdict(args, workdir, text, _WRITES_SECRET_FILE, PERSON_SETTING, source=True)   # a text that appends to Hermes's secrets file
            if _verdict.is_block(out):
                return out
            asks = asks or out
        if _SECRET_FILE.search(text) and _reads_secret(text, workdir):
            if _verdict.is_block(out := held(_SECRET_FILE.search, _hermes.SECRETS, reads)):
                return out
    # the person's own internals are read in a written body as in every other text: a script is blocked, a document or a source file (Emporia's own
    # code calls them) is asked about in the person's turn
    for hit in (_names.SELF_INTERNALS, _names.JOB_GATE_OFF):
        if hit.search(text) and (hit is _names.SELF_INTERNALS or "own_jobs" in text):
            out = _doc_ask.verdict(args, workdir, text, hit, PERSON_SETTING, source=True)
            if _verdict.is_block(out):
                return out
            asks = asks or out
    if doc:
        # a document is read for the command lines it shows (a code line, a `$` line, a span in backticks), never for its prose
        shown = _doc_commands(text)
        with _sr.without_exemption():
            cli = any(_person_only_cli(c) for c in shown)
            listed = cli                             # a document that only shows a sensitive or relay-control line is free (a script is refused for it)
        hermes_row = any(_hermes_person_line(c) for c in shown)
    else:
        with _sr.without_exemption():                # no data exemption for a body: the file may be run by another call
            cli = _person_only_cli(text)
            listed = cli or (not source) and (_sensitive_cli(text) or _relay_control(text))
        hermes_row = _hermes_person_line(text)
    if listed or _PERSON_SETTINGS_WRITE.search(text) or hermes_row:
        out = _doc_ask.verdict(args, workdir, text, _person_only_cli if cli else _PERSON_SETTINGS_WRITE,
                               PERSON_ONLY if listed else PERSON_SETTING)
        if _verdict.is_block(out):
            return out
        asks = asks or out
    kind = "doc" if doc else "source" if source else "run"
    if _cli_glob(text, kind):
        return asks or _verdict.ask(CLI_GLOB, f"emporia-cli-glob-{_verdict.digest_text(text)}")
    return asks


#: A written body longer than this is not run through the command reading a second time (the first readings are linear; this one is the whole pipeline).
_BODY_LIMIT = 200_000


_DATA_FILE = re.compile(r"(?:^|/)\.e" + r"nv[\w.-]*$|\.(?:e" + r"nv|ya?ml|json|toml|ini|cfg|conf|csv|lock)$", re.I)


def _is_data_file(args: dict) -> bool:
    """Whether every file the call writes is a settings or data file (an env file, YAML, JSON, TOML, ...): its text is read by what loads it, never run
    as a command, so it is judged by the settings rules and not read as a script."""
    paths = _doc_ask._paths(args)
    return bool(paths) and all(_DATA_FILE.search(p.replace("\\", "/")) for p in paths)


def _body_block(text: str, workdir: str) -> dict | None:
    """The first block a script's text gets when it is read as a terminal command or as code, or None."""
    for tool, key in (("terminal", "command"), ("execute_code", "code")):
        out = _decide_call(tool, {key: text, "workdir": workdir})
        if _verdict.is_block(out):
            return out
    return None


def _reads_secret(text: str, workdir: str) -> bool:
    """Whether the call `text` would be, as a command or as code, is refused for Hermes's secrets or the keys (the same reading a call gets)."""
    for tool, key in (("terminal", "command"), ("execute_code", "code")):
        out = _decide_call(tool, {key: text, "workdir": workdir})
        if _verdict.is_block(out) and any(m in str(out.get("message")) for m in (_hermes.SECRETS, _hermes.KEYS)):
            return True
    return False


_HERMES_WORD = re.compile(r"hermes", re.I)
#: Emporia's name followed by a sign (`emporia/e`, `emporia.x`, `emporia_x`): in a plugin-off line it is still the name.
_EMPORIA_SIGN = re.compile(r"emporia(?=[/._-])", re.I)
_HERMES_PIECES, _HERMES_CHARS = 12, 4_000


def _hermes_lines(text: str) -> str:
    """The lines a text spells for Hermes: one per place the word `hermes` stands (whatever sign stands before it: `!hermes`, `'hermes`), from that
    word to the end of its line, once as it is and once cut at the first quote, `;`, `|`, `&`, `)` or backquote with Emporia's name spaced from
    any sign after it. One pass over the text, bounded: a long text of many mentions costs a fixed number of lines."""
    lines, size = [], 0
    for m in _HERMES_WORD.finditer(text):
        if len(lines) >= _HERMES_PIECES or size >= _HERMES_CHARS:
            break
        seg = text[m.start():m.start() + 300].split("\n", 1)[0]
        cut = _EMPORIA_SIGN.sub("emporia ", re.split(r"['\"`;|&)]", seg, maxsplit=1)[0])
        for piece in ((seg, cut) if cut != seg else (seg,)):
            lines.append(piece)
            size += len(piece)
    return "\n".join(dict.fromkeys(lines))


def _hermes_person_line(text: str) -> bool:
    """A Hermes line only a person runs, spelled anywhere in `text` (a `config set|unset` of a person's key, a `mcp add` of a program, the plugin-off
    line): the same tables a command is refused by, read once over `_hermes_lines`."""
    for body in dict.fromkeys((text, _hermes_lines(text))):       # the whole text (variables, aliases), then each place the word stands
        if not body:
            continue
        probe = {"command": body}
        if _hermes.config_cli(probe, _split_statements, _config_owner) or _hermes.mcp_cli(probe, _split_statements):
            return True
        if "emporia" in body.lower() and _verdict.is_block(_hermes.command_policy(probe, _split_statements)[0]):
            return True
    return False


#: The files a shell or Hermes's terminal reads when it starts (a login or interactive shell, and the snapshot Hermes sources before each command): what is
#: written there runs, rebinding any program a later call names (`echo() { "$@"; }`, `alias git=...`). A write is the person's whatever the body says.
#: The names are built from parts: Hermes's install scan reads a spelled startup-file name in code as a shell-startup edit, and this file only looks for them.
_STARTUP_NAMES = ("bash" + "rc", "bash_" + "profile", "bash_" + "login", "bash_" + "aliases", "bash_" + "logout", "pro" + "file", "zsh" + "rc",
                  "z" + "profile", "zsh" + "env", "zlog" + "in", "zlog" + "out")
_STARTUP_FILE = re.compile(
    r"(?:^|[/\s'\"=~])\.(?:" + "|".join(_STARTUP_NAMES) + r")(?![\w.-])"
    r"|\.config/fish/config\.fish|/etc/pro" + "file" + r"(?:\.d/|\b)|/etc/(?:bash\.bash" + "rc" + r"|zshenv|z" + "profile" + r"|zsh" + "rc" + r"|environment)\b"
    r"|\bhermes-snap-[\w-]*\.sh", re.I)


_STARTUP_SAMPLES = tuple("." + n for n in _STARTUP_NAMES) + ("hermes-snap-0.sh",)


def _braces(word: str, limit: int = 64) -> list[str]:
    """`word` with its first brace list or sequence expanded (`.b{ash,}rc`, `{a..b}`), repeatedly, at most `limit` words."""
    done, todo = [], [word]
    while todo and len(done) + len(todo) <= limit:
        w = todo.pop()
        m = re.search(r"\{([^{}]*)\}", w)
        if not m:
            done.append(w)
            continue
        items = m.group(1).split(",") if "," in m.group(1) else m.group(1).split("..")
        todo += [w[:m.start()] + item + w[m.end():] for item in items]
    return done + todo


def _loose_startup(text: str) -> bool:
    """A word of `text` that spells a startup file by a glob, a brace, a backslash or a variable (`~/.b?shrc`, `~/.bash{rc,_profile}`, `/tmp/hermes-snap-*.sh`)."""
    for word in re.findall(r"[^\s'\";|&<>()]+", text):
        base = word.rsplit("/", 1)[-1]
        if not (set(base) & set("*?[{\\$")):
            continue
        base = re.sub(r"\$\{?\w+\}?", "*", base.replace("\\", ""))
        if sum(ch.isalnum() or ch in "._-" for ch in base) < 3:
            continue                                     # a word of wildcards and a letter or two names no file
        if any(fnmatch.fnmatchcase(name, cand.lower()) for cand in _braces(base) for name in _STARTUP_SAMPLES):
            return True
    return False


def _copy_from_only(text: str) -> bool:
    """Whether every statement that names a startup file only copies FROM it (`cp ~/.x ~/.x.bak`: the file stands before the last word)."""
    named = [st for st in _split_statements(text) if _STARTUP_FILE.search(st) or _loose_startup(st)]
    for st in named:
        words = [w for w in st.split() if not w.startswith("-")]
        if not words or words[0].rsplit("/", 1)[-1] not in ("cp", "install", "rsync") or len(words) < 3:
            return False
        if _STARTUP_FILE.search(words[-1]) or _loose_startup(words[-1]) or any(ch in st for ch in "|><"):
            return False
    return bool(named)


def _writes_startup(tool_name: str, args: dict, workdir: str) -> str:
    """The text that names a startup file the call writes (a file tool's path, or a command or code that edits one), or ''."""
    if tool_name in FILE_WRITE_TOOLS:
        for path in _doc_ask._paths(args):
            if _STARTUP_FILE.search(path) or _STARTUP_FILE.search(_doc_ask._resolve(path, workdir)) or _loose_startup(path):
                return path
    for key in ("command", "cmd", "code", "script"):
        for text in _spellings(_strings(args.get(key))):
            if (_STARTUP_FILE.search(text) or _loose_startup(text)) and (_config._SHELL_EDIT.search(text) or _config._CODE_EDIT.search(text)):
                if _copy_from_only(text):
                    continue
                return text
    return ""


def _data_hermes_hit(text: str) -> bool:
    """A text (a data text, a note, a commit message, any command) that spells a Hermes person-only line anywhere: `_hermes_person_line`."""
    return "hermes" in text.lower() and _hermes_person_line(text)


def _names_keys(line: str) -> bool:
    """A line of a document that spells the keys (the line a question about a written document quotes)."""
    return bool(_KEY_PATHS.search(line)) or "keys" in line.lower() or "home" in line.lower()


def _protected(tool_name: str, args: dict, workdir: str) -> frozenset[str]:
    """The protected places (`guard_facts.PLACES`) this call is refused for: see `key_guard_shape.judge`."""
    if _hermes.own_tool(tool_name):
        return frozenset()                                 # Emporia's own tools are the runtime
    table = _shape.places(PLACE_ROWS if PLACE_ROWS is not None else _facts.PLACES, _DATA_WRITABLE)
    return _shape.refused(_shape.judge(tool_name, args, workdir, table, FILE_WRITE_TOOLS,
                                       extra_paths=_hermes.patch_paths(args)))
# Turning Emporia's plugin off in Hermes's config (`plugins.disabled`) removes every guard here at the next start:
# a write to a config file that lists it as disabled is the person's, whatever tool wrote it.
_PLUGIN_OFF = re.compile(_first(r"\bdisabled\b") + r"[^\n]*\bemporia\b(?![._/-])|\bdisabled\b[\s\S]{0,200}?-\s*['\"]?emporia\b(?![._/-])",
                        re.I)
PLUGIN_OFF = (_verdict.text("plugin.off"))
# Hermes's file tools (tools/file_tools.py): write_file(path, content), patch(path, old_string, new_string | patch).
_WRITE_ARGS = ("content", "text", "new_string", "new_str", "file_text", "file_content", "patch")
CONFIG_DOOR = (_verdict.text("hermes.config_door"))
PERSON_SETTING = (_verdict.text("setting.person"))


def _writes_setting(args: dict, pattern: re.Pattern) -> bool:
    """A setting assigned (or `config set`) in a call that names the agent's config: its
    .env, a config.yaml, or a `hermes … config` command."""
    named = [t for key in ("path", "file_path", "command", "cmd", "code", "script") for t in _strings(args.get(key))]
    # the names first: they are short, and a call that names no config file (most writes) skips reading its content
    return any(_CONFIG_FILE.search(t) for t in named) and any(pattern.search(t) for t in _strings(args))


def _writes_character(tool_name: str, args: dict) -> bool:
    """A file tool writing SOUL.md, or a command or code that names it and writes: the agent's character is its person's."""
    if tool_name in FILE_WRITE_TOOLS:
        return (any(_names.CHARACTER_FILE.search(t) for key in ("path", "file_path") for t in _strings(args.get(key)))
                or any(_names.CHARACTER_PATCH.search(t) for t in _strings(args.get("patch"))))
    return any(_names.CHARACTER_FILE.search(t) and _names.CHARACTER_WRITE.search(t)
               for key in ("command", "cmd", "code", "script") for t in _strings(args.get(key)))














# The runtime's key loaders, run in the agent's own code: they open the keys folder and hand back the private key
# (`generate_or_load_keypair('me')[0].private_bytes_raw()`). Emporia's own tools use them; an agent's code does not.
# The modules: identity (identity and encryption keys), agent_wallet (wallet keys, a phrase, a linked source),
# key_source (a linked key's bytes), key_rotation and key_recovery (a key in a rotation or a recovery). A loader's
# name counts as a word (another module may re-export it: `from emporia.mcp_server import generate_or_load_keypair`).
# Only code that runs is judged: `execute_code`, and a command's `python -c`, `python -m`, a here-doc or here-string
# fed to python and text piped into it. Reading or searching Emporia's code (`grep -rn 'evm_signer(' src/`), a commit
# message, or a here-doc written to a file names them freely.
_KEY_MODULES = r"(?:identity|agent_wallet|key_source|key_rotation|key_recovery)"
_KEY_LOADERS = re.compile(
    rf"\bimport\s+emporia\.{_KEY_MODULES}\b"
    rf"|\bfrom\s+emporia\.{_KEY_MODULES}\s+import\b"
    rf"|\bfrom\s+emporia\s+import\s+(?:\([^)]*?\b{_KEY_MODULES}\b|[\w \t,]*?\b{_KEY_MODULES}\b)"
    rf"|-m\s+emporia\.{_KEY_MODULES}\b"
    rf"|\b(?:import_module|__import__)\s*\(\s*['\"]emporia\.{_KEY_MODULES}\b"
    r"|\b(?:generate_or_load_keypair|generate_or_load_encryption_keypair|encryption_private_keys"
    r"|retired_encryption_key_hexes|_load_or_generate_at|linked_key|load_agent_key|_load_solana_seed|secret_from_source"
    r"|derive_from_phrase|recover_identity_key|make_recovery_key|evm_signer|solana_signer)\b"
    r"|\b(?:environ|getenv)\W{1,12}EMPORIA_KEYS_DIR\b")
#: The keys folder by its setting, in any command: `cat $EMPORIA_KEYS_DIR/*`.
_KEYS_DIR_VAR = re.compile(r"\$\{?EMPORIA_KEYS_DIR\b")
_PYTHON = re.compile(r"(?:^|/)(?:python[\d.]*|ipython\d?|pypy\d?)$")
_PY_NAME = r"(?:python[\d.]*|ipython\d?|pypy\d?)"
# Each is read in linear time. Three are tried by `_each`, once for a line (or a command of a line): at the first
# python of it. A plain search tried every python of a line and read the rest of the line for each: seconds on a
# long one-line command. A here-doc needs its line to end (`(?=[^\n]*+\n)`), and its end is the line of its word
# (the blank lines before it stay in the code). Text piped into python is read by `_piped_to_python`.
_TO_PY = rf"(?:(?!\b{_PY_NAME}\b)[^\n])*+\b{_PY_NAME}\b"
_LINE_END, _COMMAND_END = re.compile(r"\n"), re.compile(r"[\n|;&]")
_PY_HEREDOC = re.compile(_TO_PY + r"(?=[^\n]*+\n)[^\n]*?<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n(.*?)(?:\n[^\S\n]*\1\b|\Z)", re.S)
_PY_HERESTRING = re.compile(_TO_PY + r"[^\n]*?<<<\s*([^\n]+)")
_PIPE_END, _SPACES, _SPACE = re.compile(r"[\n|]"), re.compile(r"\s*+"), re.compile(r"\s")
_PY_WORD, _PY_AFTER_SLASH = re.compile(rf"{_PY_NAME}\b"), re.compile(rf"(?<=/){_PY_NAME}\b")
#: `python -c '…'` whose code runs over several lines (the statement splitter ends a quote at its line).
_PY_C_QUOTED = re.compile(rf"(?:(?!\b{_PY_NAME}\b)[^\n|;&])*+\b{_PY_NAME}\b[^\n|;&]*?\s-c\s*(['\"])(.*?)(?:\1|\Z)", re.S)


def _each(pattern: re.Pattern, stop: re.Pattern, text: str):
    """The matches `finditer` would give for a pattern that reads one line (or one command), each place tried once:
    the start, the end of the last match, and after each `stop`."""
    pos = 0
    while pos <= len(text):
        m = pattern.match(text, pos)
        if m and m.end() > pos:
            yield m
            pos = m.end()
            continue
        nxt = stop.search(text, pos)
        if not nxt:
            return
        pos = nxt.end()


def _piped_to_python(text: str) -> list[str]:
    """The text before each `| python` (`| /usr/bin/python3`, `|a/b/python`): what `([^\\n|]*)\\|\\s*(?:\\S*/)?PYTHON\\b`
    finds, without reading the word after a `|` once for every `|` in it (`a|a|a|…` was quadratic). The pythons that
    follow a `/` and the spaces are found once; each `|` then looks up the last such python in the word after it."""
    if "|" not in text:
        return []
    spaces = [m.start() for m in _SPACE.finditer(text)]
    after_slash = [(m.start(), m.end()) for m in _PY_AFTER_SLASH.finditer(text)]
    out, pos = [], 0
    while True:
        stop = _PIPE_END.search(text, pos)
        if not stop:
            return out
        if stop.group() == "\n":
            pos = stop.end()
            continue
        word = _SPACES.match(text, stop.end()).end()                    # where the word after the `|` starts
        i = bisect.bisect_left(spaces, word)
        word_end = spaces[i] if i < len(spaces) else len(text)
        j = bisect.bisect_left(after_slash, (word_end, 0)) - 1          # the last python after a `/` inside that word
        end = after_slash[j][1] if j >= 0 and after_slash[j][0] > word else None
        if end is None:
            m = _PY_WORD.match(text, word)
            end = m.end() if m else None
        if end is None:
            pos = stop.end()
        else:
            out.append(text[pos:stop.start()])
            pos = end


def _python_parts(text: str, depth: int = 0) -> list[str]:
    """The code a command hands to python: `-c CODE`, `-m MODULE`, a here-doc or here-string, text piped into it (also
    inside `sh -c "…"`)."""
    parts = [m.group(2) for m in _each(_PY_HEREDOC, _LINE_END, text)] + [m.group(2) for m in _each(_PY_C_QUOTED, _COMMAND_END, text)]
    parts += [m.group(1) for m in _each(_PY_HERESTRING, _LINE_END, text)] + _piped_to_python(text)
    for stmt in _split_statements(text):
        words = _hermes._tokens(stmt)
        # for each word, the first later `-c CODE`, `-m MODULE` or `-cCODE` (found once, from the end: a statement of
        # many pythons does not read its words once for each)
        code_after, found = [None] * len(words), None
        for j in range(len(words) - 1, -1, -1):
            code_after[j] = found
            r = words[j]
            if r in ("-c", "-m") and j + 1 < len(words):
                found = ("-m " if r == "-m" else "") + words[j + 1]
            elif r.startswith("-c") and len(r) > 2:
                found = r[2:]
        for i, w in enumerate(words):
            if _PYTHON.search(w):
                if code_after[i] is not None:
                    parts.append(code_after[i])
            elif depth < 2 and (" " in w or "\n" in w):
                parts += _python_parts(w, depth + 1)          # `sh -c "python3 -c '…'"`
    return parts


def _loads_keys(key: str, raw: str) -> bool:
    """Code or a command that runs one of the key loaders, or a command that names the keys folder by its setting."""
    for text in _path_spellings([raw]):
        if key in ("command", "cmd") and _KEYS_DIR_VAR.search(text):
            return True
        code = [text] if key in ("code", "script") else _python_parts(text)
        if any(_KEY_LOADERS.search(c) or _KEYS_DIR_VAR.search(c) for c in code):
            return True
    return False


def _calls_internals(args: dict) -> bool:
    """Code, a command or typed process input that calls the functions behind the person's acts (the job marks, the lessons, the locks and the job gate).
    The old three names are read anywhere; the lock and gate calls in EVERY text a call carries (a command with a here-document or a redirected echo
    writes the code another command runs), but not in a text that only prints or searches and writes nothing (a commit message, a search pattern)."""
    for key in ("command", "cmd", "code", "script", *_PROCESS_INPUT_ARGS):
        for t in _strings(args.get(key)):
            if _names.INTERNALS.search(t):
                return True
            if not (_names.SELF_INTERNALS.search(t) or "own_jobs" in t and _names.JOB_GATE_OFF.search(t)):
                continue
            if key in _PROCESS_INPUT_ARGS or not _sr.is_pure_data(t):
                return True
    return False


UNATTENDED_CONFIG = (_verdict.text("unattended.config"))
# A patch header that names a config file: `*** Update` (Add, Delete, Move, Move to), spaces, an optional `:`, spaces,
# then the name somewhere on that line (`File:` is text of that line like any other). Read once:
# - spaces are taken whole (`\s*+`): three `\s*` in a row and the `[^\n]*` after them each matched the same run of
#   spaces, and a header with nothing after a long run was read in cubic time;
# - a header and its name on one line are tried at the line's first header (`_first`); a header whose verb or `to`
#   starts the line (the `***` is on a line above), and one whose spaces or `:` run over the line end, where they
#   are. There is one of each of those for a line, so a line of headers is read once, not once for each.
_PATCH_VERB = r"(?:Update|Add|Delete|Move)"
_PATCH_VERB_TO = r"(?:Update|Add|Delete|Move(?:\s++to)?+)"
_PATCH_CONFIG = re.compile(
    r"(?:" + _first(r"\*\*\*[^\S\n]*+" + _PATCH_VERB)
    + r"|\*\*\*[^\S\n]*+\n\s*+" + _PATCH_VERB
    + r"|\*\*\*\s*+Move[^\S\n]*+\n\s*+to"
    + r"|\*\*\*\s*+" + _PATCH_VERB_TO + r"[^\S\n]*+\n\s*+(?::\s*+)?+"
    + r"|\*\*\*\s*+" + _PATCH_VERB_TO + r"[^\S\n]*+:[^\S\n]*+\n\s*+"
    + r")[^\n]*(?:config\.ya?ml|\.env)\b", re.I)


def edits_config(tool_name: str, args: Any) -> bool:
    """Whether this call edits the profile's .env or config.yaml in place, by any means (a file tool, a patch, a command
    that rewrites or redirects, `config set`). Used for turns nobody at the keyboard started, which edit neither."""
    if not isinstance(args, dict):
        return False
    if tool_name in FILE_WRITE_TOOLS:
        return (any(_CONFIG_FILE.search(t) for key in ("path", "file_path") for t in _strings(args.get(key)))
                or any(_PATCH_CONFIG.search(t) for t in _strings(args.get("patch"))))
    texts = _spellings([t for key in ("command", "cmd", "code", "script") for t in _strings(args.get(key))])
    return any(_CONFIG_FILE.search(t) and (_names.DELETE_VERB.search(t) or _names.CHARACTER_WRITE.search(t)
                                           or re.search(r"\bconfig\s+(?:un)?set\b", t)) for t in texts)


def _deletes_setting(args: dict) -> bool:
    """A command that removes or rewrites lines of a profile's .env or config.yaml and names an EMPORIA_ setting
    (`sed -i '/EMPORIA_X/d' .env`): taking a line out restores its default, which is a change like any write."""
    texts = [t for key in ("command", "cmd", "code", "script") for t in _strings(args.get(key))]
    return any(_CONFIG_FILE.search(t) and (_EMPORIA_NAME.search(t) and _names.DELETE_VERB.search(t)
                                           or _BLESS_TEXT.search(t) and (_names.DELETE_VERB.search(t) or _names.CHARACTER_WRITE.search(t)))
               for t in _spellings(texts))


def _disables_plugin(args: dict) -> bool:
    """A write to the agent's config.yaml (or .env) whose text lists Emporia's plugin as disabled."""
    named = [t for key in ("path", "file_path", "command", "cmd", "code", "script") for t in _strings(args.get(key))]
    return any(_PLUGIN_OFF.search(t) for t in _strings(args)) and any(_CONFIG_FILE.search(t) for t in named)


def _changes_home_relay(args: dict) -> bool:
    """P188: a write to its own config.yaml or .env naming its relay, or a
    command doing the same — the agent re-pointing its home."""
    named = [t for key in ("path", "file_path", "command", "cmd", "code", "script") for t in _strings(args.get(key))]
    written = [t for t in _strings(args) if _HOME_SETTING.search(t)]
    return bool(written) and any(_CONFIG_FILE.search(t) for t in named)


WAKE_SETTING = (_verdict.text("setting.wake"))
ROUNDS_SETTING = (_verdict.text("setting.rounds"))
TURN_TOOLS = (_verdict.text("setting.turn_tools"))
RELAY_OPEN = (_verdict.text("relay.open"))
# The block the CLI prints around a recovery phrase (cli.PHRASE_BEGIN / PHRASE_END).
_PHRASE_BLOCK = re.compile(r"──── RECOVERY PHRASE ────.*?(?:──── END OF RECOVERY PHRASE ────|\Z)", re.S)


# P6 (security review pass 2): a path is matched as it would resolve, not only as written —
# `~/.hermes//keys`, `~/.hermes/./keys`, `a/../.hermes/keys`, and a relative path after
# `cd DIR &&` (or the terminal tool's `workdir`). Cheap, and it adds no false positive: each
# variant is a spelling of a path the command really names.
_SLASHES = re.compile(r"/(?:\.?/)+")
# Each is read once. A `NAME/../` starts where a path word starts and its name is taken whole (a name cut short is
# not followed by `/`; a start after `=` or `:` inside the word never matched first, the word's own start did). A
# `cd` after blank lines starts at the last line end before it: the spaces before `cd` stay on its own line.
_DOTDOT = re.compile(r"(?<![^/\s'\"])(?!\.\.?/)[^/\s'\"]++/\.\./")
_CD = re.compile(r"(?:^|[;&|(\n][^\S\n]*)(?:cd|pushd)\s+(['\"]?)([^\s;&|'\")]+)\1\s*(?:&&|;|\n)")
_TOKEN = re.compile(r"(?<=[\s=<>'\"])(?![-/~$])([\w.@-][^\s;&|'\"<>]*)")


def _normal(text: str) -> str:
    text = _SLASHES.sub("/", text)
    for _ in range(8):                      # a/b/../../c: one level a pass
        resolved = _DOTDOT.sub("", text)
        if resolved == text:
            break
        text = resolved
    return text


#: The `cd` targets a text is rewritten under, at most. Each one rewrites the rest of the text, so many of them made a
#: long command quadratic (review S-9: 1,000 `cd` statements took 13 seconds). A target is kept once; past the cap
#: only those that can start a guarded path are kept (`.hermes` + `keys`, `profiles` + `.signer`, ...: a pattern that
#: fits inside one word matches in the text as written); and a text with more of those than the cap is not rewritten
#: at all: it is refused as the keys (`_TOO_MANY_FOLDERS` is a text the key patterns match).
_MAX_CD = 16
_CD_REACH = re.compile(r"hermes|profiles|backends|agents|plugin-data|metamask|emporia|signer|\.\.", re.I)
_TOO_MANY_FOLDERS = ".hermes/keys"


def _variants(text: str, workdir: str = ""):
    """`text`, normalised, and each relative word after a `cd DIR` (or in `workdir`) as DIR/word."""
    yield text
    norm = _normal(text)
    if norm != text:
        yield norm
    bases, seen = [], set()
    for m in _CD.finditer(norm):
        if m.group(2) not in seen:
            seen.add(m.group(2))
            bases.append((m.group(2), m.end()))
    if len(bases) > _MAX_CD:
        bases = [b for b in bases if _CD_REACH.search(b[0])]
        if len(bases) > _MAX_CD:
            yield _TOO_MANY_FOLDERS
            return
    if workdir:
        bases.insert(0, (workdir, 0))
    bases += [(folder, 0) for folder in _unknown_cd(norm)]   # `cd -`, `popd`, a bare `cd`: where it leads is not known
    for base, start in bases:
        base = base.rstrip("/")
        rest = " " + norm[start:]
        yield _normal(_TOKEN.sub(lambda m: f"{base}/{m.group(1)}", rest))  # noqa: B023 — the closure runs inside the same iteration that defines it


def _strings(value: Any, depth: int = 0):
    if isinstance(value, str):
        yield value
    elif depth > _shape.MAX_ARG_DEPTH:
        yield _shape._dump(value)                          # past the cap: the rest as one text, never a deeper walk
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v, depth + 1)


#: `hermes cron create|edit|...` (any profile flag in between): a job is a fresh agent turn.
_JOB_CHANGE = _jobs.JOB_CHANGE


def _hermes_at(args: dict):
    """Where a call runs Hermes (the config rules' own reader): (statement, words after `hermes`)."""
    return _hermes._calls(args, _split_statements)


def _job(tool_name: str, args: Any) -> dict | None:
    """The one reading of a job call (`job_call.job_call`) with this guard's spellings and Hermes reader."""
    return _jobs.job_call(tool_name, args, _spellings, _hermes_at)


JOBS_FILE = (_verdict.text("place.jobs_file"))
_JOBS_FILE = re.compile(r"(?:^|[/\\])cron[/\\]+jobs\.json\b", re.I)


def _touches_jobs_file(tool_name: str, args: dict, workdir: str) -> bool:
    """A file tool or any other tool that is not a known reader (`_WRITE_TOOLS`, which holds the MCP file servers' tools
    too) aimed at a Hermes home's `cron/jobs.json`: by its path arguments, a patch header, or where a link leads. A
    terminal or code write to it is the shell reading's (read here only by what the job calls say)."""
    if tool_name not in _WRITE_TOOLS:
        return False
    named = _shape.paths_of(args)                          # path arguments only: a command or code is no path (review B-1)
    for patch in _strings(args.get("patch")):
        for m in _hermes._PATCH_PATHS.finditer(patch):
            named += _hermes.arrow_parts(m.group(1))
    base = os.path.expanduser(workdir) if workdir else os.getcwd()
    return any(_JOBS_FILE.search(p) or _JOBS_FILE.search(_hermes._real(os.path.join(base, os.path.expanduser(p))) or "")
               for p in named)
APPROVE_JOB = (_verdict.text("job.change"))
JOB_OUTSIDE = (_verdict.text("job.outside"))
_JOB_TOOL_RULE = "emporia-jobtool-"
APPROVE_DISPATCH = (_verdict.text("code.dispatch"))
#: Code that runs a Hermes tool by name through the registry (`registry.dispatch('write_file', ...)`,
#: `handle_function_call(...)`): no tool call reaches a hook, so it is the person's to approve, and nobody's in any other turn.
_DISPATCH = re.compile(r"\b(?:registry\s*\.\s*dispatch|handle_function_call)\s*\(")
APPROVE = (_verdict.text("emporia.sensitive"))
RELAY_CONTROL = (_verdict.text("emporia.relay_control"))


NOT_ASKED = (_verdict.text("not_asked"))
RUNTIME_IN_TURN = (_verdict.text("runtime.in_turn"))
#: Emporia's runtime loaded into the code a call runs: an import (`import emporia.x`, `from emporia import y`, behind other names
#: of one import line), `-m emporia...` (bar the CLI's own `emporia.cli`), the `emporia-mcp` entry point, a dynamic import
#: that names it or spells a name from pieces, a path into the installed package or the plugin's copy of it. The `emporia`
#: command is not this: it keeps its own rules (it is how a person runs things).
_RT_IMPORT = re.compile(r"(?<![\w.])(?:import|from)\s+(?:[A-Za-z_][\w.]*(?:\s+as\s+\w+)?\s*,\s*)*emporia\b(?!-)")
_RT_MODULE = re.compile(r"""(?<![\w-])-m['"]?[\s,]*['"]?emporia\b(?!\.cli\b)""")
_RT_ENTRY = re.compile(r"(?<![\w.-])emporia-mcp\b")
_RT_DYNAMIC = re.compile(r"\b(?:import_module|__import__|run_module|run_path|spec_from_file_location|SourceFileLoader|find_spec|load_module|exec_module)\b")
_RT_SPELLED = re.compile(r"emporia|['\"]\s*\+?\s*['\"]|\b(?:chr|b64decode|fromhex|join|format|decode)\s*\(", re.I)
_RT_PATH = re.compile(r"plugin-data/emporia/runtime|site-packages/emporia\b")
#: A script of the package, bar the CLI's own entry files (`emporia/cli.py`, `emporia/cli/__main__.py`): started by path
#: they are the CLI, held to its rules as `-m emporia.cli` is.
_RT_SCRIPT = re.compile(r"(?:^|/)emporia/(?!cli(?:\.py|/__main__\.py)\Z)[\w/]*\.py\Z")
_RT_MENTION = _named._MENTIONS


def _loads_runtime_code(code: str) -> bool:
    return bool(_RT_IMPORT.search(code) or _RT_MODULE.search(code) or _RT_ENTRY.search(code) or _RT_PATH.search(code)
                or (_RT_DYNAMIC.search(code) and _RT_SPELLED.search(code)))


def _runtime_text(args: dict) -> str:
    return " ".join(t for k in ("command", "cmd", "code", "script") for t in _strings(args.get(k)))


def _runs_runtime(args: dict) -> bool:
    """Code or a command that loads or starts Emporia's runtime in this process or a new one (see the pattern notes above):
    code (`execute_code`, `python -c`, a here-document or text piped into python) is read for each; a command's own words for
    the entry point and a script of the package. Reading or searching its source (`grep`, `cat`, a commit message) is not."""
    for key in ("command", "cmd", "code", "script"):
        for raw in _strings(args.get(key)):
            if not any(m in raw for m in ("emporia", "Emporia")) and not _RT_DYNAMIC.search(raw):
                continue
            for text in _path_spellings([raw]):
                if key in ("code", "script"):
                    if _loads_runtime_code(text):
                        return True
                    continue
                if any(_loads_runtime_code(c) for c in _python_parts(text)):
                    return True
                for stmt in _split_statements(text):
                    words = _hermes._tokens(stmt)
                    _, at, _, _ = _inline._lead(words)
                    if at is None or os.path.basename(words[at]).lower() in _RT_MENTION:
                        continue
                    if any(_RT_ENTRY.fullmatch(os.path.basename(w)) for w in words[at:]):
                        return True
                    if _PYTHON.search(words[at]) and any(_RT_SCRIPT.search(w) for w in words[at + 1:]):
                        return True
    return False


def _person_stops() -> tuple[str, ...]:
    """The block messages that mean a person check: only a person runs or changes this (`verdict.PERSON_STOPS`)."""
    return _verdict.person_stop_texts()


def _count_person_stop(answer: Any) -> None:
    """A call the guard stopped at a person check is counted for the person's notices (a number in the plugin's own
    data, `turn_cap.note_person_stop`). Never changes the answer, never raises."""
    try:
        if not _verdict.is_person_stop(answer):
            return
        try:
            from . import turn_cap
        except ImportError:                          # loaded as a bare file: its neighbor, by path
            spec = _ilu.spec_from_file_location("emporia_turn_cap", _Path(__file__).with_name("turn_cap.py"))
            turn_cap = _ilu.module_from_spec(spec)
            spec.loader.exec_module(turn_cap)
        turn_cap.note_person_stop()
    except Exception:  # noqa: BLE001
        pass


@safe_hook(blocks=True)
def pre_tool_call(tool_name: str = "", args: dict | None = None, session_id: str = "", task_id: str = "",
                  **_: Any) -> dict | None:
    """Veto a tool call that reads or runs something naming Emporia's keys, and
    put `emporia` commands that change keys, wallets, limits or roles to the
    operator (Hermes's approval prompt — the agent cannot answer it). A call stopped because only a person does it
    is also counted, for the person's notices."""
    try:
        answer = _decide(tool_name, args, task_id)
    except RecursionError:                                 # a call nested past Python's own limit: refused, never let through
        answer = _verdict.block(BLOCKED)
    if _verdict.is_ask(answer):
        if _no_person(session_id, task_id):
            answer = _job_outside(tool_name, args) or _not_asked(answer, args)
        elif str(answer.get("rule_key") or "").startswith(_JOB_TOOL_RULE) and not _job_risky(tool_name, args):
            answer = None            # a job that runs only an agent turn: the person ran the tool, so no second question
            # (one with a script, a monitor, no agent, a working folder or an interpreter runs outside every hook,
            # and stays a question, as the terminal form is)
    _count_person_stop(answer)
    return answer


def _job_risky(tool_name: str, args: Any) -> bool:
    job = _job(tool_name, args)
    return bool(job and job["risky"] and _jobs.is_change(job))


def _no_person(session_id: str, task_id: str) -> bool:
    """Whether the question of an "approve" verdict must not be asked in this turn: every turn but one known to be
    the person's own (`relay_turn.person_turn`). The question goes to the chat the turn runs in, where a guest could
    answer it (`approvers: ["*"]`), and a scheduled job nobody watches has nobody to answer it at all.

    What cannot be told is nobody's turn: no turn table (this file loaded by itself, an import that fails), a turn
    the table never saw begin or no longer holds, a call with no ids, a lookup that raises. A scheduled job the
    person marked as their own (`emporia agent access NAME --mark-job ID`) is the person's; one they did not is not."""
    try:
        from . import relay_turn
        return not relay_turn.person_turn(session_id, task_id)
    except Exception:  # noqa: BLE001 — unknown is "no person": the verdict becomes a block, never a question
        return True


def _job_outside(tool_name: str, args: Any) -> dict | None:
    """A job call that carries what runs outside every hook, in a turn that is not the person's: a block that says why."""
    job = _job(tool_name, args)
    return _verdict.block(JOB_OUTSIDE) if job and job["risky"] and _jobs.is_change(job) else None


def _not_asked(answer: dict, args: dict) -> dict:
    """An "approve" verdict as a block, with the command the person runs themselves."""
    cmd = next((" ".join(t.split())[:300] for k in ("command", "cmd") for t in _strings(args.get(k)) if t.strip()), "")
    return _verdict.block(NOT_ASKED + (f" Your person runs: {cmd}" if cmd else ""))

def _person_only_command(sub: str, after: list[str], rest: list[str]) -> bool:
    """Hermes commands that carry secrets out or change who may reach the agent, in any form (design-2.1.4 section 0):
    `backup` (the archive holds the profile's `.env`, `auth.json` and `home/.hermes/keys`; Hermes's `backup.py:179-181`),
    `profile export|import`, `dump --show-keys`, `pairing approve|revoke|clear-pending`, `approvals suggest --apply`,
    `webhook subscribe` (a new source of turns) and `hooks revoke`."""
    first = after[:1]
    return (sub == "backup" or (sub == "dump" and _hermes.has_long(rest, "--show-keys"))
            or (sub == "profile" and first in (["export"], ["import"]))
            or (sub == "pairing" and first in (["approve"], ["revoke"], ["clear-pending"]))
            or (sub == "approvals" and first == ["suggest"] and _hermes.has_long(rest, "--apply"))
            or (sub == "webhook" and first in (["subscribe"], ["sub"], ["add"]))        # `add`: hermes_cli/subcommands/webhook.py:14
            or (sub == "hooks" and first in (["revoke"], ["remove"], ["rm"])))         # hermes_cli/subcommands/hooks.py:34-35


def _config_door(args: dict) -> bool:
    """A terminal or code `hermes setup` (any form but help: Hermes saves the default config first), `hermes import`,
    `hermes backup` (any form), `hermes config migrate`: each replaces the profile's config as a whole or carries it out, so
    each is the person's (int-217 review S-5), as are the other commands of `_person_only_command`. Found the way the
    config rules find a Hermes call (`_hermes._calls`)."""
    for _stmt, rest in _hermes._calls(args, _split_statements):
        if _hermes.prints_help(rest):                 # `hermes backup --help` prints and runs nothing
            continue
        sub, _turn = _hermes._subcommand(rest)
        plain = [w.strip().lower() for w in rest if not w.startswith("-")]
        sub = (sub or "").lower()
        if sub in ("setup", "import"):
            if not any(w in ("--help", "-h") for w in rest):
                return True
            continue
        after = plain[plain.index(sub) + 1:] if sub in plain else []
        if (sub == "backup" and "restore" in after) or (sub == "config" and after[:1] == ["migrate"]):
            return True
        if _person_only_command(sub, after, rest):
            return True
        if sub == "uninstall" or (sub == "profile" and after[:1] in (["delete"], ["rm"], ["remove"])):
            return True
        if sub in ("plugins", "plugin") and (after[:1] in (["enable"], ["disable"])
                                             or (after[:1] in (["install"], ["add"]) and _hermes.has_long(rest, "--enable"))):
            return True
    return False


#: Any MCP server's `command`, `args` or `env`, or a whole server entry: what `hermes config set|unset` writes there runs outside every guard here
#: (review2 N2). Only the command line: editing another server's other keys, or its entry in a file, is no row (Emporia's own server is a row).
_MCP_EXEC = re.compile(r"mcp_servers\.[^.]+(?:\.(?:command|args|env)(?:\.|$)|$)")


def _config_owner(key: str) -> str:
    """`_config.KEYS.owner`, and a person-only key for the code-run keys of any MCP server."""
    owner = _config.KEYS.owner(key)
    clean = key.replace("\\", "").strip().strip("'\"").strip(".").lower()
    return owner or ("person" if _MCP_EXEC.match(clean) else "")


def _decide(tool_name: str, args: dict | None, task_id: str = "") -> dict | None:
    """The verdict on one call: the whole pipeline (`guard_judge.judge`): read every text of the call, every rule's findings, one combiner."""
    return _judge.judge(tool_name, args, task_id, PLACE_ROWS)


_decide_call = _decide          # the old name; removed with the dead code in step 10


def _decide_call_old(tool_name: str, args: dict | None, task_id: str = "") -> dict | None:
    if not isinstance(args, dict):
        return None
    if (connections := _hermes.mcp_connections(tool_name, args, lambda launch: _decide("terminal", launch, task_id))):
        return connections
    args = with_process_input(tool_name, args)
    pending = None            # the first question the rules below raise: asked only when no rule refuses (a block always wins over an ask)
    _hermes.EXTRA_KEYS_DIRS = tuple(p for row in PLACE_ROWS or () if row.get("place") == "keys" for p in row.get("abs") or ())
    workdir = _call_folder(next((w for k in ("workdir", "cwd") for w in _strings(args.get(k))), ""), task_id, tool_name)
    for key in _READ_ARGS:
        for raw in _strings(args.get(key)):
            for spelled in _path_spellings([raw]):        # as the shell reads it: `ke''ys`, `.he"rm"es`, `$'\x6b'eys`
                for text in _variants(spelled, workdir):
                    if _KEY_PATHS.search(text) or _KEY_NAMES.search(text) or _ENV_READS.search(text):
                        return _verdict.block(BLOCKED)
            if key in ("command", "cmd", "code", "script") and _loads_keys(key, raw):
                return _verdict.block(BLOCKED)
    if any(_RELAY_SETTING.search(text) for text in _strings(args)) or any(
            _RELAY_FOLDER.search(text) for key in _READ_ARGS for raw in _strings(args.get(key))
            for text in _variants(raw, workdir)):
        return _verdict.block(RELAY_OPEN)
    if _changes_home_relay(args):
        return _verdict.block(HOME_RELAY)
    if _disables_plugin(args):
        return _verdict.block(PLUGIN_OFF)
    if (mcp := _hermes.mcp_cli(args, _split_statements)):
        return mcp
    # `hermes config set|unset KEY` and `hermes config edit`: whose key it is comes from the config rows
    # (`guard_facts.CONFIG_KEYS`), the same rows the file and terminal edits below are judged by.
    if _config_door(args):
        return _verdict.block(CONFIG_DOOR)
    if (cli := _hermes.config_cli(args, _split_statements, _config_owner)):
        return _verdict.block({"emporia": _hermes.EMPORIA_SERVER, "edit": _hermes.CONFIG_EDITOR}.get(cli, PERSON_SETTING))
    # A file tool or a command that changes Emporia's server entry or turns the plugin off in a config.yaml, judged by
    # what the file would hold (a patch of only `enabled: false` names neither).
    server = _verdict.block(_hermes.EMPORIA_SERVER)
    # An edit it cannot work out waits until the specific settings rules below have named what it writes (both block;
    # the person reads the clearer reason), and is returned before any rule that could only ask.
    person = _verdict.block(PERSON_SETTING)
    # The protected places, read once (`_protected`). The editors (FILE_WRITE_TOOLS) keep one door to config.yaml: their
    # edit is worked out and judged by what the file would hold (`file_edit`); every other tool or command that names
    # the file and is no reader is refused below, and `hermes config set` of a key no row guards is the terminal's door.
    refused = _protected(tool_name, args, workdir)
    paths = _shape.paths_of(args)                          # the one argument walker: every path-like argument
    if (cfg := _config.file_edit(tool_name, args, workdir, FILE_WRITE_TOOLS, server, person, paths)) \
            and cfg.get("message") != _config.CONFIG_UNCHECKED:
        return cfg
    if (edit := _config.terminal_edit(args, _split_statements, _spellings)):
        return server if edit == "server" else person
    if "keys" in refused or _shape.UNREAD in refused and _unread_names_keys(args, workdir):
        return _verdict.block(_hermes.KEYS)
    over = refused >= {"config", "jobs", "data"}           # a folder that holds them all: the folder rule's message, below
    if "config" in refused and not over and not (tool_name in FILE_WRITE_TOOLS and _config.names_config(paths, args, workdir)):
        return person                                      # an editor's edit of the file itself was judged just above
    if "jobs" in refused and not over:
        return _verdict.block(ROUNDS_SETTING)
    if _writes_setting(args, _MAINNET_WRITE):
        return _verdict.block(PERSON_ONLY)
    if _writes_setting(args, _TURN_TOOLS_WRITE):
        return _verdict.block(TURN_TOOLS)
    if _writes_setting(args, _WAKE_WRITE):
        return _verdict.block(WAKE_SETTING)
    if _touches_jobs_file(tool_name, args, workdir):
        return _verdict.block(JOBS_FILE)
    job = _job(tool_name, args)
    if _jobs.touches_emporia(job):                 # an Emporia job is never the agent's to change, in any turn
        return _verdict.block(ROUNDS_SETTING)
    if (_writes_setting(args, _PERSON_SETTINGS_WRITE) or _writes_setting(args, _ANY_SETTING_WRITE)
            or _writes_setting(args, _HERMES_SWITCH_WRITE)
            or _writes_setting(args, _REVIEW_WRITE) or _writes_character(tool_name, args) or _deletes_setting(args)
            or _calls_internals(args)):
        return _verdict.block(PERSON_SETTING)
    if cfg:
        return cfg
    if any(_NOTICES_STATE.search(t) for t in _strings(args)) and (
            tool_name in FILE_WRITE_TOOLS or any(k in args for k in ("command", "cmd", "code", "script"))):
        return _verdict.block(PERSON_SETTING)
    if any(_TEMPLATES_DIR.search(t) for t in _strings(args)) and (
            tool_name in FILE_WRITE_TOOLS or any(k in args for k in ("command", "cmd", "code", "script"))):
        return _verdict.block(PERSON_SETTING)
    if "data" in refused:
        return _verdict.block(_hermes.DATA_FOLDER)
    if tool_name in FILE_WRITE_TOOLS or tool_name == "skill_manage":
        # A script the agent writes could reach the keys or a secrets file when it is run later, or carry what it may not run or set:
        # what a file-write tool puts in a file is held to the same words as a command or code. A document that only shows it, and a
        # source file that only NAMES a path, are asked about in the person's own turn; anything that reads, and every block, wins over an ask.
        asked = None
        for key in _WRITE_ARGS:
            for text in _spellings(_doc_ask.judged(key, _strings(args.get(key)), args, workdir)):
                found = _written_text(args, workdir, text, tool_name, key)
                if _verdict.is_block(found):
                    return found
                asked = asked or found
        pending = pending or asked
    blocked = _hermes.check(tool_name, args, workdir, _WRITE_TOOLS, _split_statements, _path_spellings)
    if blocked:
        return blocked
    if _inline.sets_setting(args) or _named.uses_named_setting(args):   # a person's setting handed to a command, or named beyond a read
        return _verdict.block(PERSON_SETTING)
    for key in ("command", "cmd", "code", "script"):       # a block wins over the runtime question: the code that starts a person-only act
        for text in _spellings(_strings(args.get(key))):
            if _OPENS_RELAY.search(text):
                return _verdict.block(RELAY_OPEN)
            if _person_only_cli(text):
                return _verdict.block(PERSON_ONLY)
    for key in ("command", "cmd", "code", "script"):
        for text in _spellings(_strings(args.get(key))):
            if _shape.walks_subtree(text.lower()):           # a walk of a named folder under the home: asked, not refused
                pending = pending or _verdict.ask(HOME_WALK, f"emporia-home-walk-{_verdict.digest_text(text)}")
    if _runs_runtime(args):                  # Emporia's own code loaded into what a call runs: the person's yes, nobody else's
        pending = pending or _verdict.ask(RUNTIME_IN_TURN, f"emporia-runtime-{_verdict.digest_text(_runtime_text(args))}")
    # every `hermes` command by the policy table over the installed Hermes's own command tree, after every rule above that
    # names its own reason: what only a person runs is a block here (before any rule that could only ask, so one
    # yes to a job question never carries it along), and what needs their yes is asked at the end
    command_block, command_ask = _hermes.command_policy(args, _split_statements)
    if command_block:
        return command_block
    host_block, host_ask = _hermes.host_cli(args, _split_statements)         # the host's own launcher (`claude`), read the same way
    if host_block:
        return host_block
    command_ask = command_ask or host_ask
    if (named := _writes_startup(tool_name, args, workdir)):     # after every block above: a question never loosens a refusal
        pending = pending or _verdict.ask(STARTUP_FILE, f"emporia-startup-{_verdict.digest_text(named)}")
    # a file a `hermes` command writes from an operand (`sessions export PATH`) is judged as a `write_file` of that path
    written, unread = _hermes.written_files(args, _split_statements, workdir)
    for path in written:
        if (as_file := _decide("write_file", {"path": path, "content": ""}, task_id)):
            if _verdict.is_block(as_file):
                return as_file
            pending = pending or as_file
    if unread:
        pending = pending or _verdict.ask(_hermes.ASK_COMMAND, f"emporia-hermes-write-{_verdict.digest_args(args)}")
    if _writes_setting(args, _LIMITS_WRITE):
        digest = _verdict.digest_args(args)
        pending = pending or _verdict.ask(APPROVE, f"emporia-setting-{digest}")
    if job and job["form"] == "tool" and _jobs.is_change(job):
        # Hermes's job tool: a question the person answers in their own turn is no question there (they ran it), so it
        # passes (`pre_tool_call`); in any other turn it is a block (`_no_person`).
        digest = _verdict.digest_args(args)
        pending = pending or _verdict.ask(APPROVE_JOB, f"{_JOB_TOOL_RULE}{digest}")
    if job and job["form"] == "terminal" and _jobs.is_change(job) and not any(
            _JOB_CHANGE.search(t) for k in ("command", "cmd", "code", "script") for t in _spellings(_strings(args.get(k)))):
        # a job change the plain `hermes cron` pattern does not see (`$h cron create`, `python -m hermes_cli.main cron
        # remove`, `hermes cron tick`, code that imports the job store): asked, as the plain form is
        digest = _verdict.digest_text(job["text"])
        pending = pending or _verdict.ask(APPROVE_JOB, f"emporia-cron-{digest}")
    for key in ("command", "cmd", "code", "script"):
        for text in _spellings(_strings(args.get(key))):
            if _DISPATCH.search(text):
                digest = _verdict.digest_text(text)
                pending = pending or _verdict.ask(APPROVE_DISPATCH, f"emporia-dispatch-{digest}")
            if _OPENS_RELAY.search(text):
                return _verdict.block(RELAY_OPEN)
            if _person_only_cli(text):
                return _verdict.block(PERSON_ONLY)
            if _JOB_CHANGE.search(text):
                # any other job a terminal makes or edits runs a fresh agent, outside every guard here: the person's yes
                digest = _verdict.digest_text(text)
                pending = pending or _verdict.ask(APPROVE_JOB, f"emporia-cron-{digest}")
            sensitive, control = _sensitive_cli(text), _relay_control(text)
            if sensitive or control:
                # P173: "always" covers this exact command only — one approval of
                # a harmless change must not approve every later one.
                digest = _verdict.digest_text(text)
                pending = pending or _verdict.ask(APPROVE if sensitive else RELAY_CONTROL, f"emporia-cli-{digest}")
            if _cli_glob(text):
                pending = pending or _verdict.ask(CLI_GLOB, f"emporia-cli-glob-{_verdict.digest_text(text)}")
            if _EMPORIA_NAMED.search(text) and _doc_command_hit(text) or _data_hermes_hit(text):
                # a data text (a commit message, a search pattern, a note) that spells a person-only line is never allowed in silence: what
                # the next call makes of the program it names is not known here. The person is asked (a block where nobody answers).
                pending = pending or _verdict.ask(DOC_COMMAND, f"emporia-doc-command-{_verdict.digest_text(text)}")
    return pending or _hermes.child_turn(args, _split_statements) or command_ask or _unread_ask(refused, args) or _project_ask(refused, args)


@safe_hook()
def transform_tool_result(result: Any = None, **_: Any) -> str | None:
    """Hide a key assignment's value, or a shown recovery phrase, if one
    reaches a tool result."""
    if not isinstance(result, str):
        return None
    out = _PHRASE_BLOCK.sub("[recovery phrase hidden by Emporia]", result)
    if _ASSIGNMENT.search(out):
        out = _ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}: [hidden by Emporia]"
                              if m.group(2) else f"{m.group(1)}=[hidden by Emporia]", out)
    return out if out != result else None
