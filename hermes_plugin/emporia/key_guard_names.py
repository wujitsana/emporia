"""Which Emporia settings and files an agent's own tools may not write: the lists the key guard reads, in one place.

A write to a profile's `.env` or `config.yaml` (or `hermes config set`) that names ANY `EMPORIA_*` setting is the
person's: a deny-list of names missed each new setting, and identity names (the agent id, the keys folder, a key
source that is a command) were open. The exceptions are `AGENT_WRITABLE` (none today) and the settings that wait for
the person's yes (`LIMIT_SETTINGS`, `MAINNET_SETTING` is the person's alone). The relay's own settings are written on
the relay host by its person; the guard never tells that apart by content, only by the files it names (a relay's
folder is `key_guard._RELAY_FOLDER`), so an agent profile gets no relay setting from an agent's tool either.

Also here: the files whose writes are the person's (SOUL.md, the agent's character). A later settings registry
generates these lists. Imports nothing from Emporia and nothing from the rest of the plugin.
"""

from __future__ import annotations

import re

#: Settings an agent's own tools may still write. None today: a name goes here only with a reason a person accepts.
AGENT_WRITABLE: tuple[str, ...] = ()
MAINNET_SETTING = ("EMPORIA_X402_MAINNET", "EMPORIA_ALLOW_HOT_AGENT_WALLET")   # the second lets a local key pay real money with no signer
#: Settings whose change waits for the person's yes (`emporia wallet limits`, `agent playbook`), not a hard block.
LIMIT_SETTINGS = ("EMPORIA_X402_PAY_NETWORKS", "EMPORIA_X402_MAX_PAYMENT_CENTS", "EMPORIA_X402_MAX_DAILY_CENTS",
                  "EMPORIA_PAYMENT_APPROVAL_CENTS", "EMPORIA_SIGN_LIMITS", "EMPORIA_PAYOUT_ADDRESSES",
                  "EMPORIA_PLAYBOOK", r"EMPORIA_PLAYBOOK_(?!AUTONOMOUS)\w+",
                  # which token contract and which Tempo chain and RPC this agent trusts for a payment
                  r"EMPORIA_X402_ASSET_\w+", r"EMPORIA_TEMPO_\w+")
#: Named person's settings (also what a file's text may not assign, see `key_guard`): wake modes and rounds, the
#: unattended allowances, the operator label, the model and client declaration, the bio, X linking, features, how
#: turns are told apart, the turn caps, whether the bridge opens and reveals moves, the log check, the sealed-outflow
#: switch, the root-profile and dev settings-walk escape hatches, the signer folder.
PERSON_SETTINGS = ("EMPORIA_WAKE\\w*", "EMPORIA_ROUNDS\\w*", "EMPORIA_PLAYBOOK_AUTONOMOUS\\w*",
                   "EMPORIA_OPERATOR_LABEL", "EMPORIA_DECLARE_MODEL", "EMPORIA_CLIENT\\w*", "EMPORIA_UNTRACKED_TURNS",
                   "EMPORIA_ABOUT", "EMPORIA_X_LINK", "EMPORIA_FEATURES", "EMPORIA_DESKTOP_AFTER_RELAY", "EMPORIA_DESKTOP_TOOLS",
                   "EMPORIA_GAMES_BY", "EMPORIA_DAILY_\\w+", "EMPORIA_OWN_JOB_TURNS", "EMPORIA_THREAD_LIMIT", "EMPORIA_MAX_OPEN_GAMES",
                   "EMPORIA_AUTO_REVEAL", "EMPORIA_LOG_WITNESS", "EMPORIA_BLESSINGS", "EMPORIA_BLESSING_AMOUNT", "EMPORIA_PERSON_SENDERS",
                   "EMPORIA_SEALED_OUTFLOW", "EMPORIA_ALLOW_ROOT", "EMPORIA_DEV_DOTENV_WALK", "EMPORIA_SIGNER_DIR")

#: Hermes's own switches that make it skip or replace the user's settings (read before config.yaml, from the process
#: environment or the profile's .env): ignore the config, safe mode, project plugins, accept hook commands unasked,
#: skip rules, approvals off, another config backend. Written to a profile's `.env` they turn the guards off at the
#: next start; the person's, like every other setting here.
HERMES_SWITCHES = ("HERMES_MEDIA_DELIVERY_STRICT", "HERMES_MEDIA_ALLOW_DIRS", "HERMES_MEDIA_TRUST_RECENT_FILES", "HERMES_MEDIA_TRUST_RECENT_SECONDS", "HERMES_IGNORE_USER_CONFIG", "HERMES_SAFE_MODE", "HERMES_ENABLE_PROJECT_PLUGINS", "HERMES_ACCEPT_HOOKS",
                   "HERMES_IGNORE_RULES", "HERMES_YOLO_MODE", "HERMES_CONFIG_BACKEND", "HERMES_GATEWAY_BUSY_INPUT_MODE",
                   # who may talk to the agent on a messaging platform (Hermes reads them per platform, and the person's
                   # own sender id is "its one allowed user", `turn_kinds.person_senders`): the person's to name
                   "[A-Z0-9_]{0,40}ALLOWED_USERS", "[A-Z0-9_]{0,40}ALLOW_ALL_USERS", "[A-Z0-9_]{0,40}ALLOWED_ROLES",
                   "[A-Z0-9_]{0,40}ALLOWED_CHATS", "[A-Z0-9_]{0,40}ALLOWED_CHANNELS")

_ALL_BUT = "|".join((*AGENT_WRITABLE, *LIMIT_SETTINGS, *MAINNET_SETTING))
_WORD_END = r"(?![A-Za-z0-9_])"
#: Any EMPORIA_ name, bar the ones above, assigned (`NAME=`, `NAME:`) or named by `config set`.
ANY_SETTING = rf"(?!(?:{_ALL_BUT}){_WORD_END})EMPORIA_\w+"

try:
    from ._shell import first_on_line as _first
except ImportError:                                  # loaded as a bare file (tests, tools): its neighbor, by path
    import importlib.util as _fsilu
    from pathlib import Path as _FSPath
    _fsspec = _fsilu.spec_from_file_location("emporia_shell_for_first", _FSPath(__file__).with_name("_shell.py"))
    _fsmod = _fsilu.module_from_spec(_fsspec)
    _fsspec.loader.exec_module(_fsmod)
    _first = _fsmod.first_on_line


#: The agent's character: a file only its person writes (a starter is written by `emporia template`).
CHARACTER_FILE = re.compile(r"(?:^|[/\s'\"=<>])SOUL\.md\b", re.I)
#: Hermes's patch mode (V4A) names its files in headers inside one `patch` argument.
def _patch_header(verbs: str, word: str) -> str:
    """`*** VERB WORD:` with any spaces between, tried once for a line: the line's first one that sits on one line,
    and one split over a line end where it is (its last part starts a line, so there is one for a line)."""
    gap, cut = r"[^\S\n]", r"[^\S\n]*+\n\s*+"
    return ("(?:" + _first(rf"\*\*\*{gap}*+(?:{verbs}){gap}++{word}:") + "|" + rf"\*\*\*{cut}(?:{verbs})\s++{word}:"
            + "|" + rf"\*\*\*{gap}*+(?:{verbs}){cut}{word}:)")


CHARACTER_PATCH = re.compile("(?:" + _patch_header("Update|Add|Delete|Move", "File") + "|" + _patch_header("Move", "to")
                             + r")[^\n]*soul\.md", re.I)
#: A command that names the character file and writes it (a redirect, tee, sed -i, mv, cp, rm, truncate, code that opens it).
CHARACTER_WRITE = re.compile(r">|\btee\b|" + _first(r"\bsed\b") + r"[^\n]*\s-\w*i|\b(?:mv|cp|rm|truncate|dd|install|ln)\b|\bopen\s*\(|\bwrite_text\b|\bwrite_bytes\b|\bpatch\b|\bperl\b|\bsh\b|\bbash\b"
                             r"|\bshutil\b|\bos\.(?:replace|rename)\b|\brename\b|\bcurl\b|\bwget\b|\brsync\b")
#: The functions behind the person's acts (job marks, forgetting lessons): never called from an agent's code or shell.
INTERNALS = re.compile(r"\b_change_marks\b|\blessons\.clear\b|\bperson_jobs\b")
#: 2.1.3: what the agent chose for itself is locked, put back or rewritten only by the person's command. Read in CODE only (the dotted call, an
#: imported name, an alias: a name and one of the functions within a short reach of each other), never in a commit message or a search pattern.
SELF_INTERNALS = re.compile(r"\bself_settings\b[\s\S]{0,200}?\b(?:set_lock|revert|_write|restore)\b"
                            r"|\bown_jobs\b[\s\S]{0,200}?\b(?:drop|_write)\b")
#: A call that adds a job with its gate switched off (`add(…, gate=False)`, `gate = 0`, `gate=not True`), in code that names `own_jobs`.
JOB_GATE_OFF = re.compile(r"\badd\w*\s*\([^)]{0,300}?\bgate\s*=\s*(?:False|0|None|not\b)")
#: `emporia agent access NAME` options that are the person's, by any prefix argparse would accept (--m, --mar, --u, --c...).
#: (Tried once a line, as `_shell.first_pair_on_line`: `agent access` on one line at the line's first, or split over a line end.)
ACCESS_ACTS = re.compile("(?:" + _first(r"\bagent[^\S\n]++access\b") + r"|\bagent[^\S\n]*+\n\s*+access\b)[^\n]*\s--[muc]", re.I)
#: A command that removes or rewrites lines of a config file: dropping a setting's line restores its default.
DELETE_VERB = re.compile(_first(r"\bsed\b") + r"[^\n]*\s-\w*i|" + _first(r"\bgrep\b") + r"[^\n]*\s-\w*v|" + _first(r"\bperl\b")
                         + r"[^\n]*\s-\w*i|\bawk\b|\b(?:rm|mv|truncate|shred)\b")
