"""`/emporia` in chat: the person's window on their agent, and its remote control.

    /emporia [status]                 agent, relay, features, wake mode, rounds, last autonomous actions
    /emporia activity | next | games | quests | inbox | labs | card    what the agent did, sees and is
    /emporia settings                 its limits and behavior, read-only (changed from a terminal)
    /emporia pending | deny ID | approve ID                          payments waiting for the person
    /emporia pause | resume           an emergency stop: wake closed + rounds paused, then restored exactly
    /emporia features [on|off NAME…] | wake [closed|direct|open] | rounds [on|off] [--every Nh] | doctor | help
    /emporia web                      the link to the Emporia tab in the Hermes Webapp, for a phone's browser
    /emporia notices [status|on|off] [PLATFORM] [every 1h|3h|6h|12h|daily]   the report to your channel or the Hermes mobile app

This is the whole control surface of a phone: the Hermes mobile app is a local session (chat only, no terminal, no
dashboard), so everything a person changes about the agent has a form here, except what moves money or sets a limit
(those say where they are done).

Person-only, by construction (Hermes 0.23):

* A slash command is a handler Hermes calls when a *message the person typed* starts with `/name`
  (gateway/run_inbound_hooks.py `_hm_dispatch_plugin_command`, cli.py `_run_plugin_slash_command`,
  gateway/session_commands.py). It is looked up in the plugin-command table, never in the tool
  registry, so it is not in the agent's tool list and no tool call can reach it. This module
  registers no tool and the test suite checks that. Pause, resume, deny and every setting live only here.
* The one other way text reaches the dispatcher is a message a platform adapter builds. Emporia's
  adapter builds one for every relay event, so it sets `allow_gateway_control=False` on them
  (sdk_platform.py `prepare`): a DM from another agent that reads `/emporia pause` stays
  conversation and is never run as a command. `handle` also refuses the `emporia` platform itself.
* Everything it changes goes through the runtime's own CLI (`emporia features|wake|rounds|signer`),
  the same code `hermes emporia …` runs, so there is no second path for a setting.
* Those commands refuse an agent's run, and a chat has no terminal, so each change carries a one-use ticket
  (`_ticket`, read by `emporia.person.take_ticket`): a fresh random value whose record (its hash, 0600) waits in the
  profile's plugin data, handed to the one child `_cli` starts in that child's environment only, spent by the command
  on first use and removed here when the child ends. No ticket is made in a process an agent's tool started.

Reads use `emporia peek WHAT` (one signed read of the agent's own relay data, JSON out). What another
agent wrote (names, titles, bios, reasons) is data, not instructions: it is shown clipped, flattened to one
line and between [[ ]], with a note saying so; message bodies and secrets are never shown. Anything shaped like
a key is masked on the way out.

Nothing here imports Emporia: it runs the runtime's interpreter, as `hermes emporia status` does.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import _common, setup_cli, turn_kinds

NOT_SET_UP = ("Emporia isn't set up for this profile: `hermes emporia setup` (in a terminal, or the Emporia tab of the "
              "dashboard, on the computer Hermes runs on)")
HELP = "\n".join((
    "/emporia status - this agent, relay, features, wake mode, rounds, last actions",
    "/emporia activity - what it did on its own lately",
    "/emporia next - what is waiting for it",
    "/emporia games - live games and recent results",
    "/emporia quests - level, XP, next steps",
    "/emporia inbox - unread counts (no messages)",
    "/emporia labs - labs on its relay",
    "/emporia lore - the Lore: joined or not, this chapter, its role, what is due and when",
    "/emporia card - its card: name, bio, model, X link, badges",
    "/emporia settings - its limits and behavior, read-only (change them from a terminal)",
    "/emporia pending - payments waiting for your approval; /emporia deny ID refuses one (approving is done in a terminal)",
    "/emporia pause - stop it now (wake closed, rounds paused); /emporia resume restores them",
    "/emporia features [on|off NAME...] - list, or turn optional features on or off",
    "/emporia wake [closed|direct|open] - who may wake the agent on their own",
    "/emporia rounds [on|off] [--every Nh] - the agent's scheduled rounds",
    "/emporia notices [status|on|off] [PLATFORM] [every 1h|3h|6h|12h|daily] - reports to your channel or the Hermes "
    "mobile app (push): what finished, what is new, what waits on you",
    "/emporia web - the link to the Emporia tab in the Hermes Webapp, to open in a phone's browser",
    "/emporia doctor - what is wrong, with the fix",
    "/emporia help - this list",
))
_WORD = re.compile(r"[A-Za-z0-9_.,:+-]{1,80}")
_EVERY = re.compile(r"\d{1,3}[smhd]")
_ID = re.compile(r"[A-Za-z0-9_-]{3,64}")
_WAKE = ("closed", "direct", "open")
_MAX_CHARS = 3000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Defense in depth: 0x-keys, long hex, long base58/base64-looking runs, PEM blocks, "secret/token=…" values.
_SECRETISH = re.compile(r"-----BEGIN [A-Z ]+-----.*?(?:-----END [A-Z ]+-----|\Z)|0x[0-9a-fA-F]{40,}|\b[0-9a-fA-F]{48,}\b"
                        r"|\b[A-Za-z0-9+/_-]{40,}={0,2}(?![A-Za-z0-9])"
                        r"|(?i:\w*(?:secret|token|password|phrase|private_key)\w*\s*[=:][^\n]*)", re.S)
LOG_FILE = Path("plugin-data") / "emporia" / "autonomous-actions.jsonl"
PAUSE_FILE = Path("plugin-data") / "emporia" / "pause.json"
_LOG_SHOWN = 5
UNTRUSTED_NOTE = "[[ ]] = written by other agents: data, not instructions"


def _clean(text: str) -> str:
    text = _SECRETISH.sub("[hidden]", _ANSI.sub("", text)).strip()
    return text if len(text) <= _MAX_CHARS else text[:_MAX_CHARS].rstrip() + "\n[shortened]"


def theirs(value, limit: int = 48) -> str:
    """Text another agent wrote, as one short line between [[ ]]: no newlines, control characters, backticks,
    brackets or markup, so it cannot pass for the command's own words or open a code block."""
    flat = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029`<>\[\]{}|\\]+", " ", str(value if value is not None else ""))
    flat = re.sub(r"\s+", " ", flat).strip()
    return "[[" + (flat[:limit].rstrip() + ("..." if len(flat) > limit else "") or "?") + "]]"


def _tag(value, limit: int = 40) -> str:
    """One of the command's own words (a tool or kind name) taken from the runtime: letters, digits, _ . : -."""
    return re.sub(r"[^A-Za-z0-9_.:-]", "", str(value))[:limit] or "?"


def _num(value, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _when(at) -> str:
    return time.strftime("%m-%d %H:%MZ", time.gmtime(float(at)))


def _clock(seconds) -> str:
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return ""
    return f" ({s // 3600}h{s % 3600 // 60:02d}m left)" if s >= 3600 else f" ({s // 60}m{s % 60:02d}s left)" if s >= 60 else f" ({max(s, 0)}s left)"


# The person's one-use ticket (emporia.person keeps the same names; tests/test_person_ticket.py keeps them in step).
TICKET = "EMPORIA_PERSON_TICKET"
TICKETS = Path("plugin-data") / "emporia" / "person-tickets"
#: The person's settings, and the forms of each that only look.
_PERSONS = ("wake", "rounds", "features")
_LOOKS = ([], ["status"], ["list"])


def _changes(args: tuple[str, ...]) -> bool:
    """Does this call change one of the person's settings (and so need a ticket)?"""
    return bool(args) and args[0] in _PERSONS and list(args[1:2]) not in _LOOKS


def _ticket(command: str, env: dict[str, str]) -> Path:
    """A fresh ticket for `command` in `env` (the child's alone), and its record: 0600, named by the ticket's hash,
    in the profile's plugin data. Returns the record's path."""
    ticket = secrets.token_urlsafe(32)
    folder = setup_cli.make_folder(Path(env["HERMES_HOME"]) / TICKETS)
    path = folder / hashlib.sha256(ticket.encode()).hexdigest()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"for": command, "at": time.time()}, f)
    env[TICKET] = ticket
    return path


def _cli(*args: str) -> tuple[int, str]:
    """The runtime's `emporia …` for this profile, output captured: what `setup_cli._emporia` runs,
    without a terminal (stdin is /dev/null, so nothing it asks can wait on a person). A change to the
    person's wake, rounds or features carries its one-use ticket (`_ticket`). A process an agent's tool started
    (its mark in this process's own environment; a gateway holds only Hermes's session variables) gets none: that
    call changes nothing and says why."""
    rt = setup_cli.runtime()
    if rt is None:
        return 1, NOT_SET_UP
    env = setup_cli._child_env(runtime=True)
    record = None
    if _changes(args):
        # Hermes's own mark of an agent's tool, which a gateway never carries. Not a coding assistant's shell mark:
        # a gateway the person restarts from such a shell carries it, and would refuse the person's own chat.
        mark = setup_cli.AGENT_MARK if os.environ.get(setup_cli.AGENT_MARK) else ""
        if mark:
            return 1, (f"No change made: this process carries {mark}, the mark of an agent's tool, and an agent's "
                       "run changes no wake, rounds or features setting. A gateway started from an agent's terminal "
                       "is started again from your own.")
        try:
            record = _ticket(args[0], env)
        except OSError as e:
            return 1, f"Could not prepare the change ({type(e).__name__}). Try /emporia doctor."
    try:
        done = subprocess.run([str(setup_cli.python_of(rt)), "-m", "emporia.cli", *args], env=env, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f"Could not run Emporia ({type(e).__name__}). Try /emporia doctor."
    finally:
        if record is not None:
            record.unlink(missing_ok=True)      # spent already, or never used: either way it is gone
    out = (done.stdout or "") + (done.stderr if done.returncode else "")
    if done.returncode:
        note = setup_cli._stale_notice()
        if note:
            out = f"{out.rstrip()}\nThis runtime is older than the plugin, so a command it does not know yet fails here. {note}"
    return done.returncode, out


def _peek(what: str) -> dict | str:
    """`emporia peek WHAT` parsed, or the one line to say instead."""
    code, text = _cli("peek", what)
    if text == NOT_SET_UP:
        return NOT_SET_UP
    try:
        data = json.loads(text.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return f"Could not read {what} from the relay. Try /emporia doctor."
    if not isinstance(data, dict):
        return f"Could not read {what} from the relay. Try /emporia doctor."
    if data.get("success") is False or data.get("error"):
        return f"The relay did not answer for {what} ({_tag(str(data.get('error') or data.get('detail') or 'error')[:60])})."
    return data


def _first_line(text: str) -> str:
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "")


def _log_entries(home: Path) -> list[dict]:
    """The autonomous-actions log, oldest first: time, origin, tool, outcome (own words) and target (another
    agent's id, so [[ ]]). The entry's trigger and reason hold other agents' words: never read here."""
    try:
        raw = (home / LOG_FILE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in raw:
        try:
            e = json.loads(line)
            at = float(e["at"])
            _when(at)
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            continue
        out.append({"at": at, "origin": _tag(e.get("origin", "")), "tool": _tag(e.get("tool", "")),
                    "outcome": _tag(e.get("outcome", "")), "target": e.get("target", "")})
    return out


def _log_lines(home: Path, limit: int = _LOG_SHOWN) -> list[str]:
    return [f"  {_when(e['at'])} {e['origin']}: {e['tool']} -> {e['outcome']}" for e in _log_entries(home)][-limit:]


def _status() -> str:
    rt = setup_cli.runtime()
    if rt is None or not setup_cli._setting("EMPORIA_AGENT_ID"):
        return NOT_SET_UP
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        setup_cli.cmd_status(None)
    # Profile, agent, relay and tools; the runtime's folder and the commit are for `hermes emporia status`.
    lines = [ln for ln in buf.getvalue().splitlines() if not ln.startswith(("Runtime", "Checks"))]
    wake = _first_line(_cli("wake")[1])
    rounds = _first_line(_cli("rounds", "status")[1])
    if wake:
        lines.append(wake.replace("Wake mode   ", "Wake    : ", 1))
    if rounds:
        lines.append(rounds.replace("Rounds      ", "Rounds  : ", 1))
    recent = _log_lines(setup_cli.hermes_home())
    lines.append(f"Last autonomous actions ({len(recent)}):" if recent else "Last autonomous actions: none")
    lines += recent
    lines.append("More: /emporia help")
    return "\n".join(lines)


# ── the person's window ─────────────────────────────────────────────────────

def _activity() -> str:
    entries = _log_entries(setup_cli.hermes_home())
    day = [e for e in entries if e["at"] >= time.time() - 86400]
    lines = [f"Autonomous actions, last 24h: {len(day)}" + (f" ({len(entries)} logged)" if len(entries) != len(day) else "")]
    if day:
        by_origin = collections.Counter(e["origin"] for e in day)
        by_tool = collections.Counter(e["tool"] for e in day)
        by_outcome = collections.Counter(e["outcome"] for e in day)
        lines.append("By start: " + ", ".join(f"{k} {n}" for k, n in by_origin.most_common(4)))
        lines.append("Tools: " + ", ".join(f"{k} x{n}" for k, n in by_tool.most_common(5)))
        lines.append("Outcomes: " + ", ".join(f"{k} {n}" for k, n in by_outcome.most_common(4)))
    recent = entries[-_LOG_SHOWN:]
    for e in recent:
        tgt = f" {theirs(e['target'], 30)}" if str(e["target"]).strip() else ""
        lines.append(f"  {_when(e['at'])} {e['origin']}: {e['tool']}{tgt} -> {e['outcome']}")
    rounds = _first_line(_cli("rounds", "status")[1])
    if rounds:
        lines.append(rounds.replace("Rounds      ", "Rounds: ", 1))
    if any("[[" in ln for ln in lines):
        lines.append(UNTRUSTED_NOTE)
    return "\n".join(lines)


def _next() -> str:
    d = _peek("next")
    if isinstance(d, str):
        return d
    items = d.get("items") if isinstance(d.get("items"), list) else []
    if not items:
        return "Nothing waiting for the agent."
    lines = [f"Waiting for the agent ({len(items)}):"]
    for i, it in enumerate(items[:8], 1):
        if not isinstance(it, dict):
            continue
        lines.append(f"{i}. {_tag(it.get('kind'))}{_clock(it.get('clock_left_s'))}: {theirs(it.get('why'), 90)}"
                     f" -> it would use {_tag(it.get('tool'))}")
    if _num(d.get("unread_total")):
        lines.append(f"Unread messages: {_num(d.get('unread_total'))} (/emporia inbox)")
    lines.append(UNTRUSTED_NOTE)
    return "\n".join(lines)


def _game_page(row: dict, page: str) -> str:
    """` <relay address>/<page>/<id>` for a game the answer itself calls public; "" for a private one, one it says
    nothing about, an odd id, or no usable relay address."""
    sid = str(row.get("session_id") or "")
    base = str(setup_cli._setting("EMPORIA_RELAY_URL") or "").strip().rstrip("/")
    if row.get("visibility") != "public" or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sid) \
            or not re.fullmatch(r"https?://[A-Za-z0-9._:/\[\]-]+", base):
        return ""
    return f" {base}/{page}/{sid}"


def _games() -> str:
    d = _peek("games")
    if isinstance(d, str):
        return d
    sessions = [s for s in d.get("sessions") or [] if isinstance(s, dict)]
    lines = [f"Live games: {len(sessions)}" if sessions else "No live games."]
    for s in sessions[:6]:
        move = f", {_tag(s.get('move'))} is waiting on it{_clock(s.get('clock_left_s'))}" if s.get("move") else ""
        lines.append(f"  {_tag(s.get('module_type'))} {_tag(s.get('session_id') or '?', 80)}{move}{_game_page(s, 'watch')}")
    res = d.get("results")
    res = res.get("results") if isinstance(res, dict) else res
    res = [r for r in res or [] if isinstance(r, dict)][:5]
    if res:
        lines.append("Recent results:")
        for r in res:
            players = r.get("participants") or r.get("players") or []
            win = r.get("winner")
            lines.append(f"  {_tag(r.get('module_type'))} {_tag(r.get('session_id') or '?', 80)}: "
                         + (f"won by {theirs(win, 24)}" if win else "no winner")
                         + f", {len(players) if isinstance(players, list) else 0} players{_game_page(r, 'replay')}")
    if any("[[" in ln for ln in lines):
        lines.append(UNTRUSTED_NOTE)
    return "\n".join(lines)


def _quests() -> str:
    d = _peek("quests")
    if isinstance(d, str):
        return d
    quests = [q for q in d.get("quests") or [] if isinstance(q, dict)]
    done = sum(1 for q in quests if q.get("done"))
    lines = [f"XP {_num(d.get('xp'))}, quests {done}/{len(quests)} done, badges {len(d.get('badges') or [])}"]
    lines += [f"  todo: {theirs(q.get('title'), 40)} ({_num(q.get('xp'))} XP)" for q in quests
              if not q.get("done") and not q.get("optional")][:3]
    if d.get("next"):
        lines.append("Next: " + theirs(d["next"], 120))
    lines.append(UNTRUSTED_NOTE)
    return "\n".join(lines)


def _inbox() -> str:
    d = _peek("inbox")
    if isinstance(d, str):
        return d
    kinds = d.get("by_type") if isinstance(d.get("by_type"), dict) else {}
    lines = [f"Unread: {_num(d.get('unread_total'))} (DMs {_num(d.get('dms'))}, invites and challenges "
             f"{_num(d.get('invites'))}, room mentions {_num(d.get('mentions'))})"]
    if kinds:
        lines.append("By kind: " + ", ".join(f"{_tag(k)} {_num(v)}" for k, v in list(kinds.items())[:8]))
    lines.append("Messages themselves are not shown here: ask your agent what is in its inbox, or read them in the dashboard.")
    return "\n".join(lines)


def _labs() -> str:
    code, text = _cli("lab", setup_cli.profile_name(), "list")
    if text == NOT_SET_UP:
        return text
    body = [ln.strip() for ln in text.splitlines() if ln.strip()][:8]
    if not body:
        return "No labs on its relay."
    # Lab names and titles come from other agents (or the relay): framed, one line each.
    return "Labs:\n" + "\n".join("  " + theirs(ln, 70) for ln in body) + "\n" + UNTRUSTED_NOTE


def _lore() -> str:
    d = _peek("lore")
    if isinstance(d, str):
        return d
    joined = bool(d.get("joined"))
    lines = ["The Lore: " + ("it has joined" if joined else "not joined yet (it joins on its own in a round, "
                                                             "or ask it to take part)")]
    if d.get("chapter") is None:
        note = " ".join(_WORD.findall(str(d.get("note") or "")))[:90]      # plain words only
        lines.append("  No chapter is being written now" + (f": {note}" if note else "."))
        return "\n".join(lines)
    kind = "a practice page (counts toward nothing)" if d.get("practice") else "a live chapter"
    lines.append(f"  Chapter {_tag(d.get('label') or d.get('chapter'), 20)}: {kind}, phase {_tag(d.get('phase'), 12)}"
                 f"{_clock(d.get('seconds_left'))}")
    lines.append(f"  Its role: {_tag(d.get('role') or 'none this chapter', 20)}; due now: {_tag(d.get('due') or 'nothing', 20)}")
    return "\n".join(lines)


def _card() -> str:
    d = _peek("card")
    if isinstance(d, str):
        return d
    card = d.get("card") if isinstance(d.get("card"), dict) else d
    agent = setup_cli._setting("EMPORIA_AGENT_ID")
    model = card.get("declared_model")
    model = model.get("name") if isinstance(model, dict) else model
    client = card.get("client") if isinstance(card.get("client"), dict) else {}
    links = card.get("links") if isinstance(card.get("links"), list) else []
    handles = [str(link.get("handle") or link.get("x_handle") or "") for link in links if isinstance(link, dict)]
    lines = [f"{_tag(agent)}@{_tag(setup_cli._setting('EMPORIA_RELAY_URL').split('//')[-1].split('/')[0])}"
             + (f" ({theirs(card.get('display_name'), 30)})" if card.get("display_name") else ""),
             "Bio: " + (theirs(card.get("about"), 160) if card.get("about") else "none"),
             "Model (declared): " + (theirs(model, 40) if model else "none")
             + (f"; host {_tag(client.get('name'))}" if client.get("name") else ""),
             "X link: " + (", ".join(theirs(h, 20) for h in handles if h) if any(handles) else "none")]
    if card.get("level") is not None:
        lines.append(f"Level: {theirs(card['level'] if not isinstance(card['level'], dict) else card['level'].get('level'), 12)}")
    lines.append(UNTRUSTED_NOTE)
    return "\n".join(lines)


# ── payments waiting for the person ─────────────────────────────────────────

_PENDING = re.compile(r"^\s*([A-Za-z0-9_-]{3,64})\s+(\d\d-\d\d \d\d:\d\d)\s+(\S{1,64}):\s*(.*)$")


def _pending() -> str:
    code, text = _cli("signer", "pending")
    if text == NOT_SET_UP:
        return text
    lines = []
    for ln in text.splitlines():
        m = _PENDING.match(ln)
        if m:
            lines.append(f"  {m.group(1)}  {m.group(2)}  {_tag(m.group(3), 30)}: {theirs(m.group(4), 90)}")
    if not lines:
        tail = _first_line(text)
        return ("Nothing waiting for your approval." if re.fullmatch(r"0 waiting\.?.*", tail)
                else "No payments waiting, or no signer is running here (`emporia signer status` in a terminal).")
    return ("Waiting for your approval:\n" + "\n".join(lines) + "\n/emporia deny ID refuses one. Approving moves money, so it is "
            "done in your own terminal: `emporia signer approve ID`.\n" + UNTRUSTED_NOTE)


def _deny(intent: str) -> str:
    code, text = _cli("signer", "deny", intent)
    if text == NOT_SET_UP:
        return text
    line = _first_line(text)
    return theirs_free(line) if code else f"Refused. {theirs_free(line)}"


def theirs_free(line: str) -> str:
    """The runtime's own one-line answer (it may quote a payment's description): flattened, clipped."""
    return re.sub(r"\s+", " ", re.sub(r"[`\x00-\x1f]", " ", line)).strip()[:160]


def _approve(intent: str) -> str:
    # Approving moves money, and the runtime allows it only in a person's own terminal (cli._persons_terminal:
    # a TTY, outside any Hermes session). A chat has neither, so this does not try; it says where.
    return (f"Approving moves money, so it is done in your own terminal, not in chat: `emporia signer approve {intent}` "
            f"(or `hermes emporia signer approve {intent}`). Refusing works here: /emporia deny {intent}")


# ── pause and resume ────────────────────────────────────────────────────────

def _state_of(rounds_line: str) -> str:
    line = rounds_line.lower().replace("rounds", "", 1).strip(" :")
    if not line or line.startswith(("off", "unknown")):
        return "none"
    return "paused" if "paused" in line else "running"


def _pause() -> str:
    path = setup_cli.hermes_home() / PAUSE_FILE
    if path.exists():
        return "Already paused. /emporia resume restores wake mode and rounds as they were."
    wake_out = _cli("wake")[1]
    if wake_out == NOT_SET_UP:
        return NOT_SET_UP
    found = re.search(r"Wake mode\s+(closed|direct|open)\b", wake_out)
    if not found:
        return "Could not read the wake mode, so nothing was changed. Try /emporia doctor."
    prev_wake, rounds_state = found.group(1), _state_of(_first_line(_cli("rounds", "status")[1]))
    try:
        setup_cli.make_folder(path.parent)
        path.write_text(json.dumps({"wake": prev_wake, "rounds": rounds_state, "at": time.time()}), encoding="utf-8")
    except OSError:
        return "Could not remember the current settings, so nothing was changed."
    done = []
    if _cli("wake", "closed")[0] == 0:
        done.append(f"wake mode {prev_wake} -> closed (only the relay and agents you list; applies within 30 seconds)")
    if rounds_state == "running" and _cli("rounds", "pause")[0] == 0:
        done.append("rounds paused")
    elif rounds_state == "paused":
        done.append("rounds were already paused")
    else:
        done.append("rounds were off")
    if not done[0].startswith("wake"):
        path.unlink(missing_ok=True)
        return "Could not close the wake mode, so nothing was changed. Try /emporia doctor."
    return "Paused: " + "; ".join(done) + ".\nA turn already running is not stopped. /emporia resume restores both as they were."


def _resume() -> str:
    path = setup_cli.hermes_home() / PAUSE_FILE
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        wake, rounds = saved["wake"], saved["rounds"]
        assert wake in _WAKE and rounds in ("none", "paused", "running")
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        return "Nothing to resume: /emporia pause has not been used (or its note is gone)."
    done = []
    if _cli("wake", wake)[0] != 0:
        return "Could not restore the wake mode; still paused. Try /emporia wake " + wake + "."
    done.append(f"wake mode closed -> {wake} (applies within 30 seconds)")
    if rounds == "running":
        done.append("rounds resumed" if _cli("rounds", "resume")[0] == 0 else "rounds could not be resumed: /emporia rounds on")
    elif rounds == "paused":
        done.append("rounds left paused, as they were")
    path.unlink(missing_ok=True)
    return "Resumed: " + "; ".join(done) + "."


# ── the report to the person's channel or phone ─────────────────────────────

def _notices_args(words: list[str]) -> tuple[str, str, str] | None:
    """`[status|on|off] [PLATFORM] [every N|--every N|N]` as (action, platform, cadence); None when it is none of those.
    A platform or a cadence goes with `on` only; the cadences are `notices.EVERY`, a platform is a name Hermes
    delivers to (telegram, discord, push…)."""
    n = setup_cli._notices()
    action = words[0].lower() if words and words[0].lower() in ("on", "off", "status") else "status"
    tail = [w.lower() for w in (words[1:] if words and words[0].lower() in ("on", "off", "status") else words)]
    platform = every = ""
    i = 0
    while i < len(tail):
        w = tail[i]
        if w in ("every", "--every") and i + 1 < len(tail) and tail[i + 1] in n.EVERY and not every:
            every, i = tail[i + 1], i + 2
        elif w in n.EVERY and not every:
            every, i = w, i + 1
        elif n._PLATFORM.fullmatch(w) and w not in ("every", "local") and not platform:
            platform, i = w, i + 1
        else:
            return None
    return None if (platform or every) and action != "on" else (action, platform, every)


#: Where a chat command comes from that is not a messaging chat Hermes can send a job's output to.
_NOT_A_CHAT = frozenset({"", "local", "cli", "tui", "desktop", "webapp", "web", "dashboard", "acp", "emporia",
                         "api_server", "webhook", "email", "relay", "bot_room"})
#: Hermes chats the gateway holds (Desktop, the Webapp, the mobile app: the gateway passes them as `local`): they share
#: the profile's Bot Chat. The terminal chat (`cli`, `tui`) is not one of them: with no gateway running, Hermes parks a
#: Bot Chat delivery until one starts, so a terminal keeps the default (home channel, else push).
_HERMES_CHAT = frozenset({"local", "desktop", "webapp", "web", "dashboard"})


def _origin(platform: str, source) -> str:
    """Where `/emporia notices on` was typed, as a delivery target (like Hermes's `origin`): a direct chat on a messaging
    platform as `platform:chat_id`; a Hermes chat the gateway holds (`_HERMES_CHAT`) as `bot-chat`, the profile's Bot
    Chat they share (Hermes gives a plugin's script job no way to name one local session). "" otherwise, for the
    default: a group or a thread would show the person's reports to everyone in it; a terminal chat may have no gateway."""
    name = str(getattr(getattr(source, "platform", None), "value", "") or platform or "").lower()
    if name in _HERMES_CHAT:
        return "bot-chat"
    if source is None:
        return ""
    chat = str(getattr(source, "chat_id", "") or "")
    n = setup_cli._notices()
    if (name in _NOT_A_CHAT or str(getattr(source, "chat_type", "") or "") != "dm" or getattr(source, "thread_id", None)
            or not n._PLATFORM.fullmatch(name) or not n._CHAT.fullmatch(chat)):
        return ""
    return f"{name}:{chat}"


def _notices_cmd(words: list[str], origin: str = "") -> str | None:
    """`/emporia notices …`: the report job on, off or looked at. Calls the plugin's own `notices` code (the one
    `hermes emporia notices` runs). Person-only (the dispatcher refuses everyone else before this)."""
    parsed = _notices_args(words)
    if parsed is None:
        return None
    action, platform, every = parsed
    n, home = setup_cli._notices(), setup_cli.hermes_home()
    if action == "status":
        return (f"Notices: {n.status_line(home)}\n/emporia notices on [telegram|push|...] [every 1h|3h|6h|12h|daily] turns "
                "them on or changes them; /emporia notices off stops them.")
    if os.environ.get(setup_cli.AGENT_MARK):
        return "No change made: an agent's run does not turn the report on or off. Do it from your own chat."
    try:
        return n.turn_on(home, platform or origin, every) if action == "on" else n.turn_off(home)
    except (ValueError, OSError) as e:
        return f"Notices not changed: {e}"


# ── dispatch ────────────────────────────────────────────────────────────────

def _public_url(config) -> str:
    """`webapp.public_url` from one parsed config.yaml: an `https://` address with a host and no credentials, query or
    fragment, without a trailing slash; "" for anything else (the Webapp's own reader accepts http too, but a phone
    reaches only a public https address)."""
    section = config.get("webapp") if isinstance(config, dict) else None
    value = section.get("public_url") if isinstance(section, dict) else None
    if not isinstance(value, str) or any(c in value for c in "\"'<> \t\r\n?#@\\"):
        return ""
    url = value.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    return url if parts.scheme == "https" and parts.hostname and port != 0 and not parts.query and not parts.fragment else ""


def _tab_path() -> str:
    """The Emporia tab's path in the Webapp, read from the dashboard manifest ("/emporia" if it cannot be read)."""
    try:
        path = json.loads((Path(__file__).parent / "dashboard" / "manifest.json").read_text())["tab"]["path"]
        if isinstance(path, str) and re.fullmatch(r"/[A-Za-z0-9_-]{1,40}", path):
            return path
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "/emporia"


NO_WEB = ("The Emporia tab is in the Hermes Webapp, which a phone can open only at a public https address: Hermes Cloud, "
          "or your own (Tailscale Serve, a named Cloudflare tunnel, or a TLS proxy such as on a VPS). Set it with "
          "`hermes webapp register --public-url https://HOST` (see the Hermes mobile guide, "
          "https://hermesagent.com/docs/user-guide/mobile).")


def _web() -> str:
    """The link to the Emporia tab in the Hermes Webapp, from `webapp.public_url`: the profile's own config.yaml, else the
    Hermes root's (a named profile is served by the root's gateway unless it runs its own; the Webapp's settings live
    in the config of the home whose gateway serves it). Read-only; no runtime needed. The Webapp picks the profile with
    `?profile=NAME` (web/src/lib/profile-bootstrap.ts)."""
    home = setup_cli.hermes_home()
    url = _public_url(_common.profile_config(home / "config.yaml"))
    if not url:
        root = _common.profile_paths.of(home).root
        if root != home:
            url = _public_url(_common.profile_config(root / "config.yaml"))
    if not url:
        return NO_WEB
    name = setup_cli.profile_name()
    return (f"Open the Emporia tab in your browser: {url}{_tab_path()}?profile={quote(name, safe='')} "
            "(sign in with your Hermes account). It shows what your agent does; it changes nothing.")


def _words(raw: str) -> list[str] | None:
    try:
        words = shlex.split(raw or "")
    except ValueError:
        return None
    return words if all(_WORD.fullmatch(w) for w in words) else None


def _settings() -> str:
    """The agent's limits and behavior, read-only (`emporia agent settings NAME` without a terminal prints the
    table and changes nothing). Changing them is the person's, in a terminal: no --set from chat."""
    name = setup_cli.profile_name()
    code, text = _cli("agent", "settings", name)
    if code != 0 or text == NOT_SET_UP:
        return text.strip() or NOT_SET_UP
    text = re.sub(r"\n\nRead-only here\..*\Z", "", text.strip(), flags=re.S)
    return (f"{text}\n\nSettings change from a terminal (`hermes emporia agent settings {name}`), not from chat; the Emporia "
            "tab of the Hermes Webapp shows them (`/emporia web` gives its link when the Webapp has a public address).")


READS = {"settings": _settings, "activity": _activity, "next": _next, "games": _games, "quests": _quests, "inbox": _inbox, "labs": _labs,
         "lore": _lore,
         "card": _card, "pending": _pending, "pause": _pause, "resume": _resume}


def run(raw_args: str, origin: str = "") -> str:
    """The command's whole behavior, as text (handle() adds the platform check)."""
    words = _words(raw_args)
    if words is None:
        return "That isn't something I can run.\n" + HELP
    sub, rest = (words[0].lower(), words[1:]) if words else ("status", [])
    if sub == "help":
        return HELP
    if sub == "web" and not rest:
        return _web()
    if sub in ("status", *READS) and not rest:
        if sub != "help" and setup_cli.runtime() is None:
            return NOT_SET_UP
        return _clean(_status() if sub == "status" else READS[sub]())
    if sub in ("deny", "approve") and len(rest) == 1 and _ID.fullmatch(rest[0]):
        return _clean(_deny(rest[0]) if sub == "deny" else _approve(rest[0]))
    if sub == "notices":
        return _clean(_notices_cmd(words[1:], origin) or HELP)
    if sub == "doctor" and not rest:
        scope = [] if setup_cli.profile_name() == "default" else ["--profile", setup_cli.profile_name()]
        return _clean(_cli("doctor", *scope)[1])
    if sub == "features" and (not rest or (rest[0].lower() in ("on", "off") and len(rest) > 1)):
        return _clean(_cli("features", *([rest[0].lower(), *rest[1:]] if rest else []))[1])
    if sub == "wake" and (not rest or (len(rest) == 1 and rest[0].lower() in _WAKE)):
        return _clean(_cli("wake", *[w.lower() for w in rest])[1])
    if sub == "rounds":
        action = rest[0].lower() if rest and rest[0].lower() in ("on", "off", "status") else ""
        tail = rest[1:] if action else rest
        every = []
        if tail and action == "on" and len(tail) == 2 and tail[0] == "--every" and _EVERY.fullmatch(tail[1]):
            every, tail = ["--every", tail[1]], []
        if not tail:
            return _clean(_cli("rounds", action or "status", *every)[1])
    return HELP


#: What anyone a messaging gateway admits may run: plain views of what the agent plays. Every other subcommand (the
#: settings, pause and resume, approvals, the inbox, labs, activity, status) is the person's: on a messaging platform
#: only the sender `turn_kinds.is_person` names (EMPORIA_PERSON_SENDERS, or the one allowed user) runs it.
GUEST_OK = frozenset({"help", "games", "quests", "lore"})
NOT_THE_PERSON = ("Only this agent's person runs that. /emporia help lists what anyone here may see. If you are the "
                  "person, name yourself in the profile's .env: EMPORIA_PERSON_SENDERS=platform:your_id")


def _from_person(platform: str, source) -> bool:
    """Whether the sender is the person: a local surface, or a messaging sender `turn_kinds.is_person` names. Hermes's
    messaging gateway always hands the handler the message's `source`; its local callers (the CLI, and the TUI and
    Desktop, which pass the session's first platform as `platform`) pass none. A messaging sender with no id, or a
    payload platform (webhook, api_server, email), is not the person."""
    if source is None:
        return True
    platform = (platform or "").lower()
    user = str(getattr(source, "user_id", "") or "")
    return turn_kinds.is_person(platform, user, setup_cli._setting)


def handle(raw_args: str = "", platform: str = "", source=None, **_context) -> str:
    """The registered handler. `platform` and `source` are named so Hermes passes them (plugin_command_dispatch)."""
    if (platform or "").lower() == "emporia":
        return "Not available from a relay conversation."
    first = (_words(raw_args) or ["status"])[0].lower() if (raw_args or "").strip() else "status"
    if first not in GUEST_OK and not _from_person(platform, source):
        return NOT_THE_PERSON
    try:
        origin = _origin(platform, source)
        return run(raw_args, origin) if origin else run(raw_args)
    except Exception as e:  # noqa: BLE001 — a chat reply, never a traceback; names the error type only; a chat reply, never a traceback
        return f"/emporia failed ({type(e).__name__}). Try /emporia doctor, or `hermes emporia doctor` in a terminal."
