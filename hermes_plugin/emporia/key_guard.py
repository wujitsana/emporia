"""What Emporia's key guard does (P167): the Hermes `pre_tool_call` hook, and `transform_tool_result`.

It keeps keys from the agent's own tools (terminal, file reading, code execution): a call whose command, path or
code names the keys folder, a key file or variable, or another process's environment is refused, and a key
assignment that reaches a tool result is hidden (best effort, plaintext only). It keeps the person's decisions theirs, in commands and in written
files: person-only commands, settings, wake, rounds, the home relay, opening a relay, turning the plugin off, the
character file and state files. It asks the person (Hermes's approval prompt) before key, wallet or signer
commands, spending-limit settings, scheduled jobs, relay operator controls, and a document that spells a
person-only command.

The reading is `guard_judge.judge`: the text of a call is parsed once (`shell_ast`, `guard_calls`, `py_read`), every rule
module reads the same calls (`guard_rules`, `guard_settings`, `guard_files`, `guard_paths`) and `verdict.combine` is the one
place an answer is built. This file keeps the hook entry points and what is about a turn, not a text: who is asked, the
counter of person stops, a job call outside the person's turn, the result filter (best effort for plaintext NAME=value only, not a wall:
the wall is keeping secrets out of the turn's environment).

On the `local` backend this is a speed bump: a command can be disguised. The wall is a sandboxed terminal backend
(docker, modal, daytona, ssh) plus the signer. `emporia doctor` says which a profile has.

Self-contained: imports nothing from Emporia (see plugin.yaml).
"""

from __future__ import annotations

import importlib.util as _ilu
import re
from pathlib import Path as _Path
from typing import Any

try:
    from ._common import FILE_WRITE_TOOLS, PROCESS_TOOLS
    from . import verdict as _verdict
    from . import key_guard_names as _names
    from . import job_call as _jobs
    from . import guard_judge as _judge
    from . import key_guard_config as _config
    from . import guard_facts as _facts
except ImportError:                                  # loaded as a bare file (tests, tools): the siblings, by path
    def _sibling(name):
        spec = _ilu.spec_from_file_location(f"emporia_{name}", _Path(__file__).with_name(f"{name}.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    _common = _sibling("_common")
    FILE_WRITE_TOOLS, PROCESS_TOOLS = _common.FILE_WRITE_TOOLS, _common.PROCESS_TOOLS
    _verdict = _sibling("verdict")
    _names = _sibling("key_guard_names")
    _jobs = _sibling("job_call")
    _judge = _sibling("guard_judge")
    _config = _sibling("key_guard_config")
    _facts = _sibling("guard_facts")

safe_hook = _verdict.safe_hook


# A rule fires on the words of ONE statement, not of a whole text: a README, a renderer's on-screen text or a
# 300-line script that merely mentions `emporia`, `home` and `visit` somewhere is not a command. (The splitter
# itself is in `_shell.py`.)


_SECRET_NAME = (r"(EMPORIA_(?:IDENTITY|ENCRYPTION|X402_EVM|X402_SOLANA|OPERATOR)_PRIVATE_KEY"
                r"|EMPORIA_LINKED_(?:IDENTITY|ENCRYPTION|EVM|SOLANA)_KEY|EMPORIA_LINKED_PHRASE_SECRET"
                r"|EMPORIA_X402_PHRASE_SECRET|OP_SERVICE_ACCOUNT_TOKEN|OP_CONNECT_TOKEN|BW_SESSION"
                r"|VAULT_TOKEN|DOPPLER_TOKEN|INFISICAL_TOKEN|AZURE_CLIENT_SECRET|EMPORIA_SIGNER_TOKEN"
                r"|MM_CLI_TOKEN|MM_MNEMONIC|MM_PASSWORD)")
# NAME=value, NAME: value, and the quoted forms a dict, a repr or JSON prints
# ('NAME': 'value', "NAME": "word word …"). P173: quoted values were missed.
_ASSIGNMENT = re.compile(
    r"\b" + _SECRET_NAME + r"(['\"]?)\s*[=:]\s*"
    r"(?:'[^']*'|\"[^\"]*\"|[^\s\"',}]+(?:[ \t]+[a-z]+){0,23})")


BLOCKED = (_verdict.text("keys.read"))


_CONFIG_NAME = re.compile(r"(?:^|[/\s'\"])(?:config\.ya?ml|\.env)\b")
_HERMES_WORD = re.compile(r"\bhermes\b")
_CONFIG_WORD = re.compile(r"\bconfig\b")


class _ConfigFile:
    """A text that names a profile's config file, or a `hermes` and then `config` on one line (searched once a line: the first `hermes`)."""

    @staticmethod
    def search(text: str) -> bool:
        if _CONFIG_NAME.search(text):
            return True
        for line in text.split("\n"):
            first = _HERMES_WORD.search(line)
            if first and _CONFIG_WORD.search(line, first.end()):
                return True
        return False


_CONFIG_FILE = _ConfigFile()


#: The place rows the guard judges by, for a host that is not Hermes (the neutral guard entry sets them: an agent directory's own
#: rows, with absolute paths). Unset (Hermes's own hook), `guard_facts.PLACES`.
PLACE_ROWS: Any = None


UNATTENDED_CONFIG = (_verdict.text("unattended.config"))


def edits_config(tool_name: str, args: Any) -> bool:
    """Whether this call edits the profile's .env or config.yaml in place, by any means (a file tool, a patch, a command
    that rewrites or redirects, `config set`). Used for turns nobody at the keyboard started, which edit neither."""
    if not isinstance(args, dict):
        return False
    if tool_name in FILE_WRITE_TOOLS:
        return (any(_CONFIG_FILE.search(t) for key in ("path", "file_path") for t in _strings(args.get(key)))
                or any(_CONFIG_FILE.search(p) for p in _judge.patch_paths(args)))
    texts = [t for key in ("command", "cmd", "code", "script") for t in _strings(args.get(key))]
    return any(_CONFIG_FILE.search(t) and (_names.DELETE_VERB.search(t) or _names.CHARACTER_WRITE.search(t)
                                           or re.search(r"\bconfig\s+(?:un)?set\b", t)) for t in texts)


# The block the CLI prints around a recovery phrase (cli.PHRASE_BEGIN / PHRASE_END).
_PHRASE_BLOCK = re.compile(r"──── RECOVERY PHRASE ────.*?(?:──── END OF RECOVERY PHRASE ────|\Z)", re.S)


def _strings(value: Any):
    """Every string of a value, to the depth cap."""
    return _judge.strings(value)


def _job(tool_name: str, args: Any) -> dict | None:
    """The one reading of a job call (`job_call.job_call`): the tool form, or the text of a terminal call."""
    return _jobs.job_call(tool_name, args)

# -- The messages of the rules, by name: what other code and the tests compare an answer with (the one text of each is `verdict.MESSAGES`) --
PERSON_ONLY = (_verdict.text("emporia.person_only"))
DOC_COMMAND = (_verdict.text("doc.command_write"))
CLI_GLOB = (_verdict.text("cli.glob"))
STARTUP_FILE = (_verdict.text("startup.file"))
HOME_WALK = (_verdict.text("code.home_walk"))
HOME_RELAY = (_verdict.text("relay.home"))
PLUGIN_OFF = (_verdict.text("plugin.off"))
CONFIG_DOOR = (_verdict.text("hermes.config_door"))
PERSON_SETTING = (_verdict.text("setting.person"))
WAKE_SETTING = (_verdict.text("setting.wake"))
ROUNDS_SETTING = (_verdict.text("setting.rounds"))
TURN_TOOLS = (_verdict.text("setting.turn_tools"))
RELAY_OPEN = (_verdict.text("relay.open"))
JOBS_FILE = (_verdict.text("place.jobs_file"))
APPROVE_JOB = (_verdict.text("job.change"))
APPROVE_DISPATCH = (_verdict.text("code.dispatch"))
APPROVE = (_verdict.text("emporia.sensitive"))
RELAY_CONTROL = (_verdict.text("emporia.relay_control"))
RUNTIME_IN_TURN = (_verdict.text("runtime.in_turn"))
SECRETS = (_verdict.text("secrets.read"))
PLUGIN_FILES = (_verdict.text("plugin.files"))
EMPORIA_SERVER = (_verdict.text("hermes.own_server"))
YOLO = (_verdict.text("hermes.yolo"))
APPROVE_CHILD = (_verdict.text("hermes.child_turn"))
APPROVE_UNKNOWN = (_verdict.text("hermes.unknown_call"))
PERSON_COMMAND = (_verdict.text("hermes.person_command"))
ASK_COMMAND = (_verdict.text("hermes.ask_command"))
ASK_UNCLASSIFIED = (_verdict.text("hermes.unclassified_command"))
HOST_PERSON_COMMAND = (_verdict.text("host.person_command"))
HOST_CHILD_TURN = (_verdict.text("host.child_turn"))
KEYS = (_verdict.text("keys.read"))
CRON_SCRIPTS = (_verdict.text("cron.scripts"))
DATA_FOLDER = (_verdict.text("place.data"))
CONFIG_EDITOR = (_verdict.text("hermes.config_editor"))
CONFIG_UNCHECKED = (_verdict.text("config.unchecked"))


JOB_OUTSIDE = (_verdict.text("job.outside"))
_JOB_TOOL_RULE = "emporia-jobtool-"


NOT_ASKED = (_verdict.text("not_asked"))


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


def _decide(tool_name: str, args: dict | None, task_id: str = "") -> dict | None:
    """The verdict on one call: the whole pipeline (`guard_judge.judge`): read every text of the call, every rule's findings, one combiner."""
    return _judge.judge(tool_name, args, task_id, PLACE_ROWS)


@safe_hook()
def transform_tool_result(result: Any = None, **_: Any) -> str | None:
    """Hide a key assignment's value, or a shown recovery phrase, if one
    reaches a tool result. Best effort, for plaintext NAME=value only: the same value base64'd, reversed, split or otherwise
    encoded passes. This is not a wall; the wall is keeping secrets out of the turn's environment."""
    if not isinstance(result, str):
        return None
    out = _PHRASE_BLOCK.sub("[recovery phrase hidden by Emporia]", result)
    if _ASSIGNMENT.search(out):
        out = _ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}: [hidden by Emporia]"
                              if m.group(2) else f"{m.group(1)}=[hidden by Emporia]", out)
    return out if out != result else None
