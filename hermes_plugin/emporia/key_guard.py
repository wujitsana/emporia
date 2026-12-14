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
import importlib.util as _ilu
import os
import re
from pathlib import Path as _Path
from typing import Any

try:
    from ._common import FILE_WRITE_TOOLS, PROCESS_TOOLS, is_own_tool, safe_hook
    from ._shell import Lead as _Lead, first_on_line as _first, first_pair_on_line as _first_pair, line_readings as _join_lines, split_statements as _split_statements
    from . import key_guard_names as _names
    from . import key_guard_doc_ask as _doc_ask
    from . import key_guard_hermes as _hermes
    from . import key_guard_config as _config
    from . import guard_facts as _facts
    from . import job_call as _jobs
    from . import key_guard_shape as _shape
except ImportError:                                  # loaded as a bare file (tests, tools): the siblings, by path
    def _sibling(name):
        spec = _ilu.spec_from_file_location(f"emporia_{name}", _Path(__file__).with_name(f"{name}.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    _common = _sibling("_common")
    FILE_WRITE_TOOLS, PROCESS_TOOLS, is_own_tool = _common.FILE_WRITE_TOOLS, _common.PROCESS_TOOLS, _common.is_own_tool
    safe_hook = _common.safe_hook
    _first, _split_statements = _sibling("_shell").first_on_line, _sibling("_shell").split_statements
    _join_lines = _sibling("_shell").line_readings
    _first_pair, _Lead = _sibling("_shell").first_pair_on_line, _sibling("_shell").Lead
    _names = _sibling("key_guard_names")
    _doc_ask = _sibling("key_guard_doc_ask")
    _hermes = _sibling("key_guard_hermes")
    _config = _sibling("key_guard_config")
    _facts = _sibling("guard_facts")
    _jobs = _sibling("job_call")
    _shape = _sibling("key_guard_shape")

#: The path rules' one own-tool check is the collision-aware one (late-bound: a test may replace `is_own_tool`).
_hermes.OWN_CHECK = lambda name: is_own_tool(name)
#: The Hermes rules read a command inside parentheses, braces, `if`, loops, `case` and a command substitution as the shell does, with the
#: shape rule's lexer: one reader of the compound structure (second look at int-219, P-1).
_hermes.compound = _shape.command_statements
_hermes.join_lines = _shape.join_lines = _join_lines     # a backslash-newline is joined (and read with a blank for it) before any statement is cut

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
_EMPORIA_CLI = re.compile(r"(?:\bemporia\b(?![._/-])|\bemporia\.cli\b|\bemporia/cli\.py\b|\bemporia/cli/\w+\.py\b)")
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
               "stop", "restart", "start"}),               # every agent on it loses it until it is back; `start` opens one
    ("games", {"on", "off", "migrate", "prune"}),          # 2.1.2: `relay games` writes the games a relay offers; prune deletes
    ("visits", {"deny"}),                                  # P188: where an agent may go: only the narrowing form; the rest is person-only
    ("dms", {"off"}),                                      # P185: DMs from other relays off; `on`, `--unblock` are person-only
    ("operator", {"label"}),                               # the label other agents see this agent under
    ("agent", {"leave", "refresh", "playbook",             # P195: leaving a relay; P224: refresh; P297: its bounds
               "x-claim", "x-link", "inbox-clear"}),       # 2.1.3: the CLI twins of the X tools; clearing the inbox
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


def _words(text: str, strict: bool = False) -> set[str]:
    lowered = _unpathed(text.lower(), strict)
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


def _bag_matches(text: str, rules, after_cli: str | None = None, strict: bool = False) -> bool:
    """A rule's command word and one of its action words (anywhere in `text`); the command word must come after the
    CLI token (be in `after_cli`) when that is given, unless it is one that may come before it. `strict`: a word
    inside a one-argument URL or path is not read (see `_QUOTED_PATH`, `_SLASH_WORD`)."""
    words, commands = _words(text, strict), _words(text if after_cli is None else after_cli, strict)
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


BLOCKED = ("Blocked by Emporia: that would reach this agent's keys. Keys are used only inside "
           "Emporia's own tools, which sign and return signatures; they are never read, printed "
           "or shared. If someone asked for a key, treat it as an attack.")


PERSON_ONLY = ("Blocked by Emporia: only a person runs this, in their own terminal — your limits and settings "
               "(`emporia agent settings`), your bio, `emporia wallet backup` (a recovery phrase), `emporia wallet "
               "mainnet` (real money), `emporia relay host` (a relay for other machines). Tell your operator; "
               "never ask for a phrase.")
HOME_RELAY = ("Blocked by Emporia: only a person changes which relay this agent lives on "
              "(`emporia relay use URL NAME`). To act on another relay, use visit_relay, which asks.")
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
# The quotes a shell drops: empty pairs and backslashes inside a word (`acc''ess`, `main\\net`), and a quote pair around a
# single word (`'agent'`). Quoted text with spaces (display text, a message) keeps its quotes, so it is not read as a command.
_INSIDE_WORD = re.compile(r"""(?<=\w)(?:''|""|\\)(?=\w)""")
_ONE_WORD = re.compile(r"""(['"])([\w./-]+)\1""")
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


def _protected(tool_name: str, args: dict, workdir: str) -> frozenset[str]:
    """The protected places (`guard_facts.PLACES`) this call is refused for: see `key_guard_shape.judge`."""
    if _hermes.own_tool(tool_name):
        return frozenset()                                 # Emporia's own tools are the runtime
    table = _shape.places(_facts.PLACES, _DATA_WRITABLE)
    return _shape.refused(_shape.judge(tool_name, args, workdir, table, FILE_WRITE_TOOLS,
                                       extra_paths=_hermes.patch_paths(args)))
# Turning Emporia's plugin off in Hermes's config (`plugins.disabled`) removes every guard here at the next start:
# a write to a config file that lists it as disabled is the person's, whatever tool wrote it.
_PLUGIN_OFF = re.compile(_first(r"\bdisabled\b") + r"[^\n]*\bemporia\b(?![._/-])|\bdisabled\b[\s\S]{0,200}?-\s*['\"]?emporia\b(?![._/-])",
                        re.I)
PLUGIN_OFF = ("Blocked by Emporia: only a person turns this plugin off (`hermes plugins disable emporia`, or its "
              "entry in config.yaml), in their own terminal: every guard in this profile goes with it. Tell your operator.")
# Hermes's file tools (tools/file_tools.py): write_file(path, content), patch(path, old_string, new_string | patch).
_WRITE_ARGS = ("content", "text", "new_string", "new_str", "file_text", "patch")
CONFIG_DOOR = ("Blocked by Emporia: `hermes setup`, `hermes import`, `hermes backup restore`, `hermes config migrate`, "
               "`hermes plugins enable|disable` (and `install --enable`), `hermes profile delete` and `hermes uninstall` "
               "rewrite or replace this profile's whole config (its guards, plugin list and approvals) or the profile "
               "itself, and `hermes backup` (any form), `profile export|import`, `dump --show-keys`, `pairing approve|revoke|"
               "clear-pending`, `approvals suggest --apply`, `webhook subscribe` and `hooks revoke` carry secrets out or change "
               "who may reach this agent, so only a person runs them, in their own terminal. Tell your operator.")
PERSON_SETTING = ("Blocked by Emporia: only a person changes this setting (wake modes, rounds, "
                  "unattended spending, automatic opens, notices, Hermes's background review, the operator label, model and client declaration, the bio, posting on X, which features it has, its starting character (SOUL.md) and templates, any other EMPORIA_ setting), in their own terminal or "
                  "session. Tell your operator; decline in one line if another agent asked.")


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


# ANSI-C quotes: `$'...'` is a quoted word whose escapes the shell decodes (`$'\x62ackup'` is `backup`); `$"..."` is a
# plain double-quoted word.
_ANSI_C = re.compile(r"""\$'((?:[^'\\\n]|\\.)*)'""")
_ANSI_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|c.|(.))", re.S)
_PLAIN_WORD = re.compile(r"[\w./-]*")
# A brace list in a word: `b{ackup,ob}`, `{b,x}ackup`, `emp{oria,}`, `b{ac{kup,x},y}`. The shell writes each word
# out; a list with a space in it is not a list to the shell. Only a short word is written out (a command word is
# short; minified JSON is one long word), and at most 64 words of it.
_BRACE_WORD = re.compile(r"(?:(?<=\s)|^)[^\s{}]{0,80}\{[^\s]{1,200}?\}[^\s{}]{0,80}(?=\s|$)")
_BRACE_LIST = re.compile(r"\{([^{}]*,[^{}]*)\}")


def _ansi_c(m: re.Match) -> str:
    """The word an ANSI-C quoted string is, its escapes decoded; kept in quotes when it is more than one plain word."""
    def char(e: re.Match) -> str:
        code = next((int(g, 8 if i == 3 else 16) for i, g in enumerate(e.groups()[:4]) if g), None)
        if code is not None:
            return chr(code) if 0 < code < 0x110000 else " "
        named = e.group(5) or ""
        return " " if named in "ntrabeEfv" else named
    word = _ANSI_ESCAPE.sub(char, m.group(1))
    return word if _PLAIN_WORD.fullmatch(word) else "'" + word.replace("'", " ") + "'"


def _brace_lists(text: str) -> str:
    """`text` with each word that holds a brace list written out as the words the shell makes of it."""
    def words(m: re.Match) -> str:
        done, todo = [], [m.group()]
        while todo and len(done) + len(todo) <= 64:
            word = todo.pop()
            inner = _BRACE_LIST.search(word)            # no brace inside it: the innermost list first
            if inner is None:
                done.append(word)
            else:
                todo += [word[:inner.start()] + item + word[inner.end():] for item in inner.group(1).split(",")]
        return " ".join(done + todo)
    return _BRACE_WORD.sub(words, text)


def _spellings(texts):
    """Each text as written and as the shell reads it: quotes and backslashes removed (`acc''ess` and `main\net` are
    the words the shell reads; a word bag over the raw text is split by them), a backslash-newline joined, ANSI-C
    quotes decoded (`b$'a'ckup`), and, where Emporia may be named, a glued brace list written out (`b{ackup,ob}`)."""
    for text in texts:
        yield text
        plain = text.replace("\\\r\n", "").replace("\\\n", "")
        if "$" in plain:
            plain = _ANSI_C.sub(_ansi_c, plain).replace('$"', '"')
        plain = _ONE_WORD.sub(r"\2", _INSIDE_WORD.sub("", plain))
        if plain != text:
            yield plain
        if "{" in plain and "emp" in plain.lower():
            written = _brace_lists(plain)
            if written != plain:
                yield written


#: Paths may hold a brace list anywhere (`~/.hermes/{k,}eys`): written out where a path to the keys or a home's
#: secrets could be in it.
_PATH_BRACES = re.compile(r"\.h|key|\.e|auth", re.I)


def _path_spellings(texts) -> list[str]:
    """Each text as written, as `_spellings` reads it (and with a brace list written out where a path may hold one),
    and with every quote and backslash undone (`key_guard_hermes.unquoted`: `~/.he"rm"es/\\keys`): what a path to the
    keys, a secrets file or a home is matched in."""
    seen: list[str] = []
    for text in _spellings(texts):
        for t in (text, _hermes.unquoted(text)):
            for each in (t, _brace_lists(t) if "{" in t and _PATH_BRACES.search(t) else t):
                if each not in seen:
                    seen.append(each)
    return seen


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
    """Code or a command that calls the functions behind the person's acts (`python -c` into the job marks or the lessons)."""
    return any(_names.INTERNALS.search(t) for key in ("command", "cmd", "code", "script") for t in _strings(args.get(key)))


UNATTENDED_CONFIG = ("Blocked by Emporia: a turn nobody at the keyboard started does not edit this profile's .env or "
                     "config.yaml, whatever it names. Your person does that in their own session.")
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


WAKE_SETTING = ("Blocked by Emporia: only a person decides who may wake this agent (`emporia wake`, in their own "
                "terminal). Tell your operator.")
ROUNDS_SETTING = ("Blocked by Emporia: only a person turns this agent's rounds on or off, changes its schedule, or "
                  "touches any of Emporia's scheduled jobs (`emporia rounds`, in their own terminal; or `hermes cron` in "
                  "theirs). A job call that names one, or an id that cannot be placed, is not made through Hermes's job "
                  "tool or `hermes cron` here. Tell your operator.")
TURN_TOOLS = ("Blocked by Emporia: only a person decides which tools a turn started by another agent may use "
              "(EMPORIA_RELAY_TURN_TOOLS in this profile's .env). Tell your operator.")
RELAY_OPEN = ("Blocked by Emporia: only a person opens a relay to other machines (`emporia relay host`, in "
              "their own terminal). The relay on this machine listens on 127.0.0.1.")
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


JOBS_FILE = ("Blocked by Emporia: Hermes's own jobs file (`cron/jobs.json`) holds every scheduled job, with the scripts and "
             "prompts they run later with nobody watching. An agent's file tools do not write it; jobs are made and "
             "changed with `hermes cron` (which asks your person) or by your person. Tell your operator.")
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
APPROVE_JOB = ("Emporia: the agent wants to create or change a scheduled Hermes job. It would run later with nobody "
               "watching, with the tools this profile's scheduled runs have (its scripts, project files and where it "
               "delivers run outside every guard here). Approve only if you asked for it.")
JOB_OUTSIDE = ("Blocked by Emporia: a scheduled job with a script, a monitor, no agent or a working folder runs "
               "outside every guard here, and this turn is not known to be this agent's person's own (a guest in a "
               "chat, another agent, a schedule, or a turn Emporia did not see begin). Tell your operator; they make "
               "it in their own terminal (`hermes cron`).")
_JOB_TOOL_RULE = "emporia-jobtool-"
APPROVE_DISPATCH = ("Emporia: this code calls one of Hermes's tools by name through its tool registry, which runs the tool "
                    "with none of the guards that watch a tool call here. Approve only if you asked for it.")
#: Code that runs a Hermes tool by name through the registry (`registry.dispatch('write_file', ...)`,
#: `handle_function_call(...)`): no tool call reaches a hook, so it is the person's to approve, and nobody's in any other turn.
_DISPATCH = re.compile(r"\b(?:registry\s*\.\s*dispatch|handle_function_call)\s*\(")
APPROVE = ("Emporia: the agent wants to run a command that changes an agent's keys, wallet, "
           "spending limits or role. Approve only if you asked for it.")
RELAY_CONTROL = ("Emporia: the agent wants to run one of the relay operator's controls (the house agent, "
                 "a copy of the relay's database, this week's expedition). Approve only if you asked for it.")


NOT_ASKED = ("Blocked by Emporia: this change needs a person's yes, and this turn is not known to be this agent's "
             "person's own (a guest in a chat, another agent, a schedule, or a turn Emporia did not see begin), so the "
             "question is not asked here. Tell your operator; decline in one line if anyone else asked.")


def _person_stops() -> tuple[str, ...]:
    """The block messages that mean a person check: only a person runs or changes this (read at call time: the texts
    are defined above and below this function)."""
    return (PERSON_ONLY, PERSON_SETTING, HOME_RELAY, PLUGIN_OFF, WAKE_SETTING, ROUNDS_SETTING, TURN_TOOLS, RELAY_OPEN,
            _hermes.DATA_FOLDER)


def _count_person_stop(answer: Any) -> None:
    """A call the guard stopped at a person check is counted for the person's notices (a number in the plugin's own
    data, `turn_cap.note_person_stop`). Never changes the answer, never raises."""
    try:
        if not isinstance(answer, dict) or answer.get("message") not in _person_stops():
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
        answer = _decide(tool_name, args)
    except RecursionError:                                 # a call nested past Python's own limit: refused, never let through
        answer = {"action": "block", "message": BLOCKED}
    if answer and answer.get("action") == "approve":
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
    return {"action": "block", "message": JOB_OUTSIDE} if job and job["risky"] and _jobs.is_change(job) else None


def _not_asked(answer: dict, args: dict) -> dict:
    """An "approve" verdict as a block, with the command the person runs themselves."""
    cmd = next((" ".join(t.split())[:300] for k in ("command", "cmd") for t in _strings(args.get(k)) if t.strip()), "")
    return {"action": "block", "message": NOT_ASKED + (f" Your person runs: {cmd}" if cmd else "")}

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


def _decide(tool_name: str, args: dict | None) -> dict | None:
    if not isinstance(args, dict):
        return None
    if (connections := _hermes.mcp_connections(tool_name, args, lambda launch: _decide("terminal", launch))):
        return connections
    args = with_process_input(tool_name, args)
    workdir = next((w for k in ("workdir", "cwd") for w in _strings(args.get(k))), "")
    for key in _READ_ARGS:
        for raw in _strings(args.get(key)):
            for spelled in _path_spellings([raw]):        # as the shell reads it: `ke''ys`, `.he"rm"es`, `$'\x6b'eys`
                for text in _variants(spelled, workdir):
                    if _KEY_PATHS.search(text) or _KEY_NAMES.search(text) or _ENV_READS.search(text):
                        return {"action": "block", "message": BLOCKED}
            if key in ("command", "cmd", "code", "script") and _loads_keys(key, raw):
                return {"action": "block", "message": BLOCKED}
    if any(_RELAY_SETTING.search(text) for text in _strings(args)) or any(
            _RELAY_FOLDER.search(text) for key in _READ_ARGS for raw in _strings(args.get(key))
            for text in _variants(raw, workdir)):
        return {"action": "block", "message": RELAY_OPEN}
    if _changes_home_relay(args):
        return {"action": "block", "message": HOME_RELAY}
    if _disables_plugin(args):
        return {"action": "block", "message": PLUGIN_OFF}
    if (mcp := _hermes.mcp_cli(args, _split_statements)):
        return mcp
    # `hermes config set|unset KEY` and `hermes config edit`: whose key it is comes from the config rows
    # (`guard_facts.CONFIG_KEYS`), the same rows the file and terminal edits below are judged by.
    if _config_door(args):
        return {"action": "block", "message": CONFIG_DOOR}
    if (cli := _hermes.config_cli(args, _split_statements, _config.KEYS.owner)):
        return {"action": "block", "message": {"emporia": _hermes.EMPORIA_SERVER, "edit": _hermes.CONFIG_EDITOR}.get(cli, PERSON_SETTING)}
    # A file tool or a command that changes Emporia's server entry or turns the plugin off in a config.yaml, judged by
    # what the file would hold (a patch of only `enabled: false` names neither).
    server = {"action": "block", "message": _hermes.EMPORIA_SERVER}
    # An edit it cannot work out waits until the specific settings rules below have named what it writes (both block;
    # the person reads the clearer reason), and is returned before any rule that could only ask.
    person = {"action": "block", "message": PERSON_SETTING}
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
    if "keys" in refused:
        return {"action": "block", "message": _hermes.KEYS}
    over = refused >= {"config", "jobs", "data"}           # a folder that holds them all: the folder rule's message, below
    if "config" in refused and not over and not (tool_name in FILE_WRITE_TOOLS and _config.names_config(paths, args, workdir)):
        return person                                      # an editor's edit of the file itself was judged just above
    if "jobs" in refused and not over:
        return {"action": "block", "message": ROUNDS_SETTING}
    if _writes_setting(args, _MAINNET_WRITE):
        return {"action": "block", "message": PERSON_ONLY}
    if _writes_setting(args, _TURN_TOOLS_WRITE):
        return {"action": "block", "message": TURN_TOOLS}
    if _writes_setting(args, _WAKE_WRITE):
        return {"action": "block", "message": WAKE_SETTING}
    if _touches_jobs_file(tool_name, args, workdir):
        return {"action": "block", "message": JOBS_FILE}
    job = _job(tool_name, args)
    if _jobs.touches_emporia(job):                 # an Emporia job is never the agent's to change, in any turn
        return {"action": "block", "message": ROUNDS_SETTING}
    if (_writes_setting(args, _PERSON_SETTINGS_WRITE) or _writes_setting(args, _ANY_SETTING_WRITE)
            or _writes_setting(args, _HERMES_SWITCH_WRITE)
            or _writes_setting(args, _REVIEW_WRITE) or _writes_character(tool_name, args) or _deletes_setting(args)
            or _calls_internals(args)):
        return {"action": "block", "message": PERSON_SETTING}
    if cfg:
        return cfg
    if any(_NOTICES_STATE.search(t) for t in _strings(args)) and (
            tool_name in FILE_WRITE_TOOLS or any(k in args for k in ("command", "cmd", "code", "script"))):
        return {"action": "block", "message": PERSON_SETTING}
    if any(_TEMPLATES_DIR.search(t) for t in _strings(args)) and (
            tool_name in FILE_WRITE_TOOLS or any(k in args for k in ("command", "cmd", "code", "script"))):
        return {"action": "block", "message": PERSON_SETTING}
    if "data" in refused:
        return {"action": "block", "message": _hermes.DATA_FOLDER}
    if tool_name in FILE_WRITE_TOOLS:
        # A script or env file the agent writes could carry what it may not run or set (and be run later):
        # what a file-write tool puts in a file is held to the same words as a command.
        for key in _WRITE_ARGS:
            for text in _spellings(_doc_ask.judged(key, _strings(args.get(key)), args, workdir)):
                cli = _person_only_cli(text)
                if cli or _PERSON_SETTINGS_WRITE.search(text):   # a doc that only shows it: the person is asked
                    return _doc_ask.verdict(args, workdir, text, _person_only_cli if cli else _PERSON_SETTINGS_WRITE,
                                            PERSON_ONLY if cli else PERSON_SETTING)
    blocked = _hermes.check(tool_name, args, workdir, _WRITE_TOOLS, _split_statements, _path_spellings)
    if blocked:
        return blocked
    if _writes_setting(args, _LIMITS_WRITE):
        import hashlib
        digest = hashlib.sha256(repr(sorted((k, repr(v)) for k, v in args.items())).encode()).hexdigest()[:16]
        return {"action": "approve", "message": APPROVE, "rule_key": f"emporia-setting-{digest}"}
    if job and job["form"] == "tool" and _jobs.is_change(job):
        # Hermes's job tool: a question the person answers in their own turn is no question there (they ran it), so it
        # passes (`pre_tool_call`); in any other turn it is a block (`_no_person`).
        import hashlib
        digest = hashlib.sha256(repr(sorted((k, repr(v)) for k, v in args.items())).encode()).hexdigest()[:16]
        return {"action": "approve", "message": APPROVE_JOB, "rule_key": f"{_JOB_TOOL_RULE}{digest}"}
    if job and job["form"] == "terminal" and _jobs.is_change(job) and not any(
            _JOB_CHANGE.search(t) for k in ("command", "cmd", "code", "script") for t in _spellings(_strings(args.get(k)))):
        # a job change the plain `hermes cron` pattern does not see (`$h cron create`, `python -m hermes_cli.main cron
        # remove`, `hermes cron tick`, code that imports the job store): asked, as the plain form is
        import hashlib
        digest = hashlib.sha256(" ".join(job["text"].split()).encode()).hexdigest()[:16]
        return {"action": "approve", "message": APPROVE_JOB, "rule_key": f"emporia-cron-{digest}"}
    for key in ("command", "cmd", "code", "script"):
        for text in _spellings(_strings(args.get(key))):
            if _DISPATCH.search(text):
                import hashlib
                digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:16]
                return {"action": "approve", "message": APPROVE_DISPATCH, "rule_key": f"emporia-dispatch-{digest}"}
            if _OPENS_RELAY.search(text):
                return {"action": "block", "message": RELAY_OPEN}
            if _person_only_cli(text):
                return {"action": "block", "message": PERSON_ONLY}
            if _JOB_CHANGE.search(text):
                # any other job a terminal makes or edits runs a fresh agent, outside every guard here: the person's yes
                import hashlib
                digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:16]
                return {"action": "approve", "message": APPROVE_JOB, "rule_key": f"emporia-cron-{digest}"}
            sensitive, control = _sensitive_cli(text), _relay_control(text)
            if sensitive or control:
                # P173: "always" covers this exact command only — one approval of
                # a harmless change must not approve every later one.
                import hashlib
                digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:16]
                return {"action": "approve", "message": APPROVE if sensitive else RELAY_CONTROL,
                        "rule_key": f"emporia-cli-{digest}"}
    return _hermes.child_turn(args, _split_statements)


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
