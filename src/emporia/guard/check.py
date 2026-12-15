"""`emporia guard check`: one tool call in, one verdict out, with the plugin's own rules (the same files the Hermes hook runs).

    emporia guard check --host HOST [--dir KEY_DIR ...] [--turn person|unattended] [--format json|exit|claude-code]

stdin is the host's JSON for one call; stdout is the verdict in the host's words. It imports no Hermes module and starts no
process. Everything that can go wrong is a block, in every format: an unreadable input, a rule file that is missing, an
exception inside, a hook wired to no agent.

**Which agent it guards** (`resolve_dirs`): `--dir` (the person's wiring, repeatable), else `EMPORIA_KEYS_DIR` in the hook's
environment, else a Hermes profile (`HERMES_HOME`, driven from another host: the plugin's own places apply), else none, and
then every call is blocked with the line that names the fix. A guard wired to nothing must not look like a guard.

**Which turn kind** is never read from the call (the call is the model's, and so is anything in it): `--turn` on the command
line, written by the person into the wiring, default unattended. A host's permission mode may only narrow it.
"""
from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

from emporia.guard import core, hosts

MAX_INPUT = 4 * 1024 * 1024        # bytes of one call read from stdin; a larger one is unread
MAX_JUDGED = 128 * 1000            # characters of a call's own words (everything but the content a file tool writes); more is unread
#: Seconds the guard may take before it stops itself. Claude Code lets a hook that times out go on to its normal permission flow
#: (the call is NOT blocked), so the guard must end first: killed by its alarm it leaves a non-zero status, and the wired command's
#: `|| exit 2` turns that into a block. The wired hook timeout (`wiring.HOOK_TIMEOUT`) is longer than this.
DEADLINE = 20
#: `person`: the host asks a question. `unattended`: a question is a refusal (the default). `relay`: unattended, and a turn another
#: agent or the relay started, so Emporia's tools only (the plugin's own limit for such a turn).
TURNS = ("person", "unattended", "relay")
NO_AGENT = ("Blocked by Emporia: this guard is wired to no agent, so it cannot tell what to protect and refuses every call. "
            "Your person fixes it: `emporia agent guard-config HOST KEY_DIR` prints the wiring that names the agent's key folder.")
#: The number of the hook lines this release prints (`--wiring N`), and the oldest a check still accepts. A line printed before there
#: was a number counts as 0. Raising OLDEST_WIRING is how a release says "lines older than this must be written again": every call
#: of a stale hook is then blocked with the fix line, never run unchecked (decision D7).
WIRING = 1
OLDEST_WIRING = 0
STALE_WIRING = ("Blocked by Emporia: this hook was written by an older Emporia (wiring {n}; this one needs {oldest} or newer), so nothing "
                "runs until it is written again. Your person fixes it: `emporia agent guard-config {host} KEY_DIR` prints the "
                "new lines; merge them into the host's settings and restart the host.")
UNREADABLE = ("Blocked by Emporia: the guard could not read this call, so nothing runs. If you did not expect this, tell your "
              "person; the guard's own wiring may be broken.")


class Verdict:
    """What the guard says: `outcome` is allow, ask or block; `rule` names the rule when one is known."""
    __slots__ = ("outcome", "message", "rule")

    def __init__(self, outcome: str, message: str = "", rule: str = "") -> None:
        self.outcome, self.message, self.rule = outcome, message, rule


def block(message: str, rule: str = "") -> Verdict:
    return Verdict("block", message, rule)


def resolve_dirs(given: list[str], env: dict[str, str] | None = None) -> tuple[str, ...]:
    """The agent directories this guard protects: `--dir` values, else `EMPORIA_KEYS_DIR`; empty when neither is set."""
    e = os.environ if env is None else env
    wanted = [d for d in given if d.strip()] or ([e["EMPORIA_KEYS_DIR"]] if e.get("EMPORIA_KEYS_DIR", "").strip() else [])
    return tuple(dict.fromkeys(os.path.normpath(os.path.expanduser(d)) for d in wanted))


def _rule_of(rules: Any, message: str, rule_key: str) -> str:
    for rid, text in getattr(rules.verdict, "MESSAGES", {}).items():
        if text == message:
            return rid
    return rule_key.split("-")[0] if rule_key else ""


def _agent_setting(dirs: tuple[str, ...], name: str) -> str:
    """A setting from the hook's environment, else from the first agent folder's `emporia.env` (the person's own file)."""
    value = os.environ.get(name, "").strip()
    for d in dirs:
        if value:
            break
        try:
            for line in (Path(d) / "emporia.env").read_text().splitlines():
                key, _, raw = line.strip().partition("=")
                if key.strip() == name:
                    value = raw.strip().strip("'\"")
        except OSError:
            pass
    return value


def relay_limit(rules: Any, tool: str, args: dict[str, Any]) -> Verdict | None:
    """A turn another agent or the relay started runs Emporia's tools only (the plugin's `relay_turn` rule, same list and words)."""
    rt = rules.relay_turn
    name = tool.lower()
    if not rt.restricted() or name in rt.ALLOWED or name.startswith(rules.common.TOOL_PREFIX):
        return None
    return block(rt.REFUSED.format(tool=tool), "relay.tools")


def sealed_sink(rules: Any, tool: str, args: dict[str, Any], dirs: tuple[str, ...], unattended: bool) -> Verdict | None:
    """After the agent opened sealed text (the server's label, read from the files beside the keys), a call that sends text where
    nobody can check who reads it: refused in an unattended turn, asked in a person's. The plugin's own test and words
    (`desktop_guard._sealed_sink`); `EMPORIA_SEALED_OUTFLOW=open` lifts it. A label that cannot be read holds."""
    from emporia import autonomy_writes, turn_record
    dg = rules.desktop_guard
    if core.shared("sealed_rule").lifted(_agent_setting(dirs, core.shared("sealed_rule").SETTING)) \
            or not dg._sealed_sink(tool.lower(), tool, args):
        return None
    held = None
    for d in dirs:
        held = autonomy_writes.tighten(held, autonomy_writes.label_in(turn_record.folder_of(d)))
    if not autonomy_writes.holds(held):
        return None
    if unattended:
        return block(dg.REFUSED_SEALED.format(tool=tool), "sealed.sink")
    return Verdict("ask", dg._sealed_approval(tool.lower(), args)["message"], "sealed.sink")


def labeled_files(rules: Any, tool: str, args: dict[str, Any], dirs: tuple[str, ...], cwd: str = "") -> None:
    """The labeled-files record (`labeled_files`, the plugin's own file, one home with Hermes's hook): a file this call writes after
    sealed text was opened is remembered with the turn's label; a file this call names that is remembered puts its label into the
    kept label beside the keys, before the sealed-text test below reads it. Writing is never refused here. Never fails the call."""
    try:
        from emporia import autonomy, autonomy_writes, turn_record
        lf = core.shared("labeled_files")
        for d in dirs:
            folder = turn_record.folder_of(d)
            held = autonomy_writes.label_in(folder)
            if autonomy_writes.holds(held) and (written := lf.written_by(tool, args, cwd)):
                lf.note(folder, written, held.to_dict())
            if got := lf.label_of(folder, lf.named_by(tool, args, cwd)):
                label = autonomy_writes.parse(got)
                autonomy._locked(lambda f, label=label: autonomy_writes.store_kept(f, label), folder)
    except Exception:  # noqa: BLE001 - a record that cannot be read or written never fails the call
        return


def judge(rules: Any, host: hosts.Host, tool: str, args: dict[str, Any], dirs: tuple[str, ...], unattended: bool,
          cwd: str = "", relay: bool = False) -> Verdict:
    """The verdict for one call (in the guard's own tool names), as the plugin's hook would give it."""
    if dirs:
        home = dirs[0]
        rows: list[dict] | None = hosts.place_rows(host, dirs, os.path.expanduser("~"))
    else:
        home, rows = "", None
        try:
            if rules.common.profile_paths.active() is None:
                return block(NO_AGENT, "guard.unwired")
        except Exception:  # noqa: BLE001 - a profile that cannot be named is no agent
            return block(NO_AGENT, "guard.unwired")
    if cwd and not any(args.get(k) for k in ("workdir", "cwd")):
        args = {**args, "workdir": cwd}                  # every tool runs in a folder: a relative path is judged from it
    if cwd and tool == "search_files" and not args.get("path"):
        args = {**args, "path": cwd}                     # a Grep or Glob with no path searches the folder it runs in
    with core.scoped(rules, home=home, rows=rows, unattended=unattended):     # this call's own configuration, put back after
        answer = rules.key_guard.pre_tool_call(tool, args)
    if answer:
        message = str(answer.get("message") or "")
        rule = _rule_of(rules, message, str(answer.get("rule_key") or ""))
        return Verdict("ask" if answer.get("action") == rules.verdict.ASK else "block", message, rule)
    if relay and (limit := relay_limit(rules, tool, args)):
        return limit
    if dirs:
        labeled_files(rules, tool, args, dirs, cwd)
    if dirs and (sealed := sealed_sink(rules, tool, args, dirs, unattended)):
        return sealed
    return Verdict("allow")


def restamp(dirs: tuple[str, ...], session_id: Any, turn: str) -> None:
    """A tool call in a live turn stamps its turn-record entry again (an unattended turn pruned in a long silence is made again with
    its budget spent; a person's never). Never fails the call: a record that cannot be written is a turn the server cannot see."""
    if not dirs or not isinstance(session_id, str):
        return
    try:
        from emporia import turn_record
        turn_record.restamp(dirs[0], session_id, {"person": "person", "unattended": "own", "relay": "relay"}[turn])
    except Exception:  # noqa: BLE001
        pass


def judged_size(rules: Any, value: Any, key: str = "", depth: int = 0) -> int:
    """The characters of a call's own words: every string but the content a file tool writes (`CONTENT_KEYS`, which no reader walks)."""
    if isinstance(value, str):
        return 0 if key in rules.key_guard._shape.CONTENT_KEYS else len(value)
    if depth > 16:
        return MAX_JUDGED + 1
    if isinstance(value, dict):
        return sum(judged_size(rules, v, str(k), depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return sum(judged_size(rules, v, key, depth + 1) for v in value)
    return 0


def unread(rules: Any, unattended: bool) -> Verdict:
    """The one answer for a call with more in it than the guard reads in time (the plugin's own: `key_guard._unread_ask`)."""
    message = rules.verdict.text("guard.unread")
    return block(message, "guard.unread") if unattended else Verdict("ask", message, "guard.unread")


def parse_args(argv: list[str]) -> dict[str, Any] | None:
    """The command line as a dict, or None when it is not one this command knows (the caller blocks)."""
    out: dict[str, Any] = {"host": "generic", "dirs": [], "turn": "unattended", "format": "", "ask_exit": None, "wiring": 0}
    it = iter(argv)
    try:
        for a in it:
            if a == "--host":
                out["host"] = next(it)
            elif a == "--dir":
                out["dirs"].append(next(it))
            elif a == "--turn":
                out["turn"] = next(it)
            elif a == "--format":
                out["format"] = next(it)
            elif a == "--ask-exit":
                out["ask_exit"] = int(next(it))
            elif a == "--wiring":
                out["wiring"] = int(next(it))
            else:
                return None
    except (StopIteration, ValueError):
        return None
    return out


def render(v: Verdict, fmt: str, ask_exit: int | None) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) for a verdict in a format."""
    if fmt == "json":
        return 0, json.dumps({"verdict": v.outcome, "rule": v.rule, "message": v.message}), ""
    if fmt == "claude-code":
        if v.outcome == "allow":
            return 0, "", ""         # nothing printed: the host's own permission flow still runs
        return 0, json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny" if v.outcome == "block" else "ask",
            "permissionDecisionReason": v.message}}), ""
    if v.outcome == "allow":
        return 0, "", ""
    if v.outcome == "ask" and ask_exit is not None:
        return ask_exit, "", v.message
    return 2, "", v.message


def run(argv: list[str], stdin_text: str) -> tuple[int, str, str]:
    """The whole command: (exit code, stdout, stderr). Never raises."""
    opts = parse_args(argv)
    fmt = ""
    try:
        host = hosts.get(opts["host"]) if opts else None
        if opts is None or host is None or opts["turn"] not in TURNS or (opts["format"] and opts["format"] not in hosts.FORMATS):
            return render(block(UNREADABLE, "guard.unreadable"), (opts or {}).get("format") or "exit", None)
        fmt = opts["format"] or host.default_format
        if opts["wiring"] < OLDEST_WIRING:
            return render(block(STALE_WIRING.format(n=opts["wiring"], oldest=OLDEST_WIRING, host=opts["host"]), "guard.stale_wiring"), fmt, None)
        if len(stdin_text) > MAX_INPUT:
            return render(unread(core.load(), opts["turn"] != "person"), fmt, opts["ask_exit"])
        try:
            payload = json.loads(stdin_text)
            tool_key, input_key, cwd_key, mode_key = host.keys
            name, given = payload[tool_key], payload.get(input_key, {})
            if not isinstance(name, str) or not name:
                raise ValueError("tool")
            cwd = payload.get(cwd_key) if isinstance(payload.get(cwd_key), str) else ""
            mode = payload.get(mode_key) if isinstance(payload.get(mode_key), str) else ""
        except (ValueError, KeyError, TypeError, AttributeError):
            return render(block(UNREADABLE, "guard.unreadable"), fmt, None)
        unattended = opts["turn"] != "person" or mode in host.self_answering      # a mode may only narrow
        tool, args = hosts.translate(host, name, given)
        rules = core.load()
        dirs = resolve_dirs(opts["dirs"])
        if judged_size(rules, args) > MAX_JUDGED:
            return render(unread(rules, unattended), fmt, opts["ask_exit"])
        restamp(dirs, payload.get("session_id"), opts["turn"])
        v = judge(rules, host, tool, args, dirs, unattended, cwd, relay=opts["turn"] == "relay")
        return render(v, fmt, opts["ask_exit"])
    except BaseException:  # noqa: BLE001 - whatever goes wrong is a block
        return render(block(UNREADABLE, "guard.unreadable"), fmt or "exit", None)


def main(argv: list[str] | None = None) -> int:
    """The console entry: stdin to stdout, the exit code the format says."""
    if hasattr(signal, "SIGALRM"):
        signal.alarm(DEADLINE)                    # the default action ends the process: see DEADLINE
    try:
        text = sys.stdin.read(MAX_INPUT + 1)
    except Exception:  # noqa: BLE001
        text = ""
    code, out, err = run(list(sys.argv[1:] if argv is None else argv), text)
    if out:
        sys.stdout.write(out + "\n")
    if err:
        sys.stderr.write(err + "\n")
    return code

