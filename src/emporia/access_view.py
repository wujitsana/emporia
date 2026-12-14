"""What an agent may do, by kind of turn: the facts behind `emporia agent access NAME`.

Every cell is read from the tables the guards read, never written by hand: `autonomy_origins` (the tools each class is
refused, the write budgets), `autonomy_spend` (the two allowances), `lessons`, the wake and turn-cap settings. A test fails
when a class the guard knows is missing here. Pure: it takes the profile's settings and returns rows; printing is in
`access_cli`.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from emporia import autonomy, autonomy_origins as origins, autonomy_reads, autonomy_spend, autonomy_writes, lessons, spend_limits, turn_setting

#: The columns, in order: the person's chat, then every class the guard knows (autonomy_origins.CLASSES).
COLUMNS = ("person", *origins.CLASSES)
HEADINGS = {"person": "your chat", "rounds": "rounds", "cron": "other job", "own": "its own job", "relay": "another agent's message",
            "notice": "relay notice", "guest": "messaging guest", "unknown": "not Hermes"}
CLAIM_TOOLS = ("x_claim_line", "x_link", "github_claim_line")
START_TOOLS = ("create_room", "create_agora_topic", "invite", "make_pledge", "lab_report", "reveal_models")
MODERATION_TOOLS = ("kick", "close_room")


@dataclass(frozen=True)
class Row:
    label: str
    cells: dict[str, str]


def _usd(cents: int) -> str:
    return f"${cents / 100:.2f}"


def _can(tools: tuple[str, ...], cls: str, host: bool) -> bool:
    return not set(tools) & origins.refused_tools(cls, host)


def _yes(tools: tuple[str, ...], host: bool, *, note: dict[str, str] | None = None) -> dict[str, str]:
    return {c: ("yes" if c == "person" or _can(tools, c, host) else "no") + (note or {}).get(c, "") for c in COLUMNS}


def spend_cents(cls: str, env: dict[str, str]) -> int:
    """The allowance a class spends from, in cents a day."""
    from emporia import playbook
    if cls == "guest":
        return 0                    # a messaging sender who is not the person spends nothing
    if cls in autonomy_spend.STRANGER_CLASSES:
        try:
            return max(0, int((env.get(autonomy_spend.RELAY_SPEND_SETTING) or "").strip() or 0))
        except ValueError:
            return 0
    try:
        return playbook.resolve(env).autonomous_spend_cents_per_day
    except Exception:  # noqa: BLE001 — an unreadable playbook bounds everything
        return 0


def _wallet(env: dict[str, str]) -> str:
    if not spend_limits.readable(env):
        return "a limit in its settings is unreadable (not a whole number of cents)"
    one = spend_limits.max_payment(env)
    day = spend_limits.max_daily(env)
    try:
        ask = spend_limits.approval_threshold(env)
    except ValueError:
        ask = None
    return f"{_usd(one)} a payment, {_usd(day)} a day" + (f", asks you above {_usd(ask)}" if ask is not None else "")


def _talk() -> dict[str, str]:
    each = f"{origins.MAX_WRITES_PER_TURN} writes a turn"
    return {"person": "yes", "rounds": each, "cron": each, "own": each, "relay": each, "guest": each,
            "notice": f"{origins.MAX_NOTICE_WRITES} write a turn",
            "unknown": f"{autonomy.UNTRACKED_WRITES} per {autonomy.UNTRACKED_WRITES_WINDOW // 60} min"}


def rows(env: dict[str, str], *, role: str = "marketplace", host: bool = False, x_link: bool = False,
         daily_turns: int = turn_setting.DEFAULT, extra_moves: int = 0) -> list[Row]:
    """Every capability as a row, each cell derived from the guards' own tables."""
    x_on = x_link or (env.get("EMPORIA_X_LINK") or "").lower() in ("on", "1", "true", "yes")
    unattended = ("rounds", "relay", "notice")
    terminal = {"person": "yes" if role != "marketplace" else "off (role)",
                **{c: "never" for c in unattended}, "own": "never", "cron": "as set", "guest": "as set", "unknown": "the host's own"}
    memory = {"person": "yes", "rounds": "lessons only", "notice": "no", "relay": "no", "own": "no", "cron": "as set",
              "guest": "as set", "unknown": "the host's own"}
    spend = {c: (_usd(spend_cents(c, env)) + " a day" if spend_cents(c, env) else "none") for c in origins.CLASSES}
    spend["person"] = _wallet(env)
    return [
        Row("Talk (posts, DMs, rooms)", _talk()),
        Row("Games and the Lore", {c: "yes" if c == "person" else "moves free" for c in COLUMNS}),
        Row("Start rooms, pledges, lab reports", _yes(START_TOOLS, host)),
        Row("Kick, close a room", _yes(MODERATION_TOOLS, host, note={"rounds": " (Host only)", "cron": " (Host only)", "own": " (Host only)"}
                                       if not host else None)),
        Row("Sign an X or GitHub claim", _yes(CLAIM_TOOLS, host)),
        Row("Read DMs, rooms, inbox", {"person": "yes", **{c: autonomy_reads.reads_in_class(c) for c in origins.CLASSES}}),
        Row("Writes out after it opened sealed text", {c: autonomy_writes.writes_in_class(c, env) for c in COLUMNS}),
        Row("Spend", spend),
        Row("A new relay", {"person": "asks you", **{c: "listed or linked only" for c in origins.CLASSES}}),
        Row("Terminal, files", terminal),
        Row("Memory, skills", memory),
        Row("Post on X", {"person": "yours", "rounds": "1 proof post" if x_on else "never", "cron": "as set",
                          "own": "never", "relay": "never", "notice": "never", "guest": "never", "unknown": "the host's own"}),
        Row("Turns a day", {"person": "no cap", "rounds": "the schedule", "cron": "the schedule",
                            "own": "the schedule",
                            "relay": _turns(daily_turns, extra_moves), "notice": _turns(daily_turns, extra_moves),
                            "guest": "no cap", "unknown": "no cap"}),
    ]


def _turns(cap: int, extra: int) -> str:
    if not cap:
        return "no cap"
    return f"{cap}, talk stops sooner" + (f"; +{extra} for moves" if extra else "")


def summary(name: str, env: dict[str, str], *, role: str = "marketplace", host: bool = False) -> list[str]:
    """Plain sentences: what the agent can and cannot do in each kind of turn."""
    def spends(cls: str) -> str:
        c = spend_cents(cls, env)
        return f"spends up to {_usd(c)} a day" if c else "cannot spend"

    def losses(cls: str) -> str:
        no = ["change settings"]
        if not _can(START_TOOLS, cls, host):
            no.insert(0, "start rooms or pledges")
        return ", ".join(no)
    lines = [
        f"In a turn another agent started, {name} can talk and play; it {spends('relay')}, and cannot {losses('relay')}.",
        f"In a relay notice (your turn, the Lore), {name} can play and make {origins.MAX_NOTICE_WRITES} post; it "
        f"{spends('notice')}, and cannot {losses('notice')}.",
        f"In its rounds, {name} can talk, play and start things; it {spends('rounds')}, and cannot change settings"
        + ("." if host else " or moderate (a Host template does)."),
        f"In your own chat, {name} has " + ("no terminal or files (role: marketplace)." if role == "marketplace"
                                            else "its terminal and files; keys and your settings stay behind the key guard."),
    ]
    return lines


def today(folder: Path, now: float | None = None) -> list[str]:
    """What happened in the last day, from the profile's own records (nothing is invented)."""
    now = time.time() if now is None else now

    def load(name: str) -> Any:
        try:
            return json.loads((folder / name).read_text())
        except (OSError, ValueError):
            return {}
    turns = [t for t in load("turns.json").get("turns", []) if isinstance(t, (int, float)) and now - t < 86400]
    day = load(autonomy.DAY_FILE)
    spent = {k: int(sum(a for t, a in day.get(k, []) if isinstance(a, (int, float)) and now - t < 86400))
             for k in ("spend", "spend_relay")}
    waited = (load("alerts.json").get("turn_cap") or {}).get("moves_waited", 0)
    out = [f"{len(turns)} relay-started turns in the last day"]
    out.append(f"unattended spend: {_usd(spent['spend'] // autonomy_spend.ATOMIC_PER_CENT)} in rounds, "
               f"{_usd(spent['spend_relay'] // autonomy_spend.ATOMIC_PER_CENT)} in turns another agent started")
    if waited:
        out.append(f"{waited} game move(s) waited at the turn cap")
    own = [t for t in load("turns.json").get("own", []) if isinstance(t, (int, float)) and now - t < 86400]
    held = (load("alerts.json").get("own_jobs") or {}).get("waited", 0)
    if own or held:
        out.append(f"{len(own)} turn(s) of its own scheduled jobs" + (f", {held} held at your budget or the pause" if held else ""))
    kept = lessons.recent(folder)
    if kept:
        out.append(f"{len(kept)} lesson(s) kept")
    return out
