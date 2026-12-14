"""One screen for an agent's own limits and behavior: `emporia agent settings NAME`.

These settings were spread over `agent playbook`, `wake`, `rounds`, `features` and a handful of
`.env` names with no command at all. This module lists them in one table (Activity, Money, Waking,
Tools, Playbook): the current value, whether it is the default, and one plain line on what it
changes. It holds no rule of its own beyond "a whole number, 0 or more": a value is checked by
the code the runtime reads it with (`playbook.resolve`, `wake.resolve`, `networks`, `rounds`), and
written by `cli.merge_env_file` (the profile_env route; nothing here opens a .env).

They are the person's settings, never the agent's: the key guard holds `agent settings` for the person.
Read-only rows (a constant, the mainnet unlock, the features, the playbook's detail) say which
command changes them.
"""

from __future__ import annotations

import re
from typing import Any

from emporia import turn_setting, wake      # its setting names: the gateway's, kept in one place (wake.py), never spelled here
from emporia.settings_registry import Setting
from emporia.spend_limits import DEFAULT_MAX_DAILY_CENTS, DEFAULT_MAX_PAYMENT_CENTS

#: Typed instead of a value, these put a setting back to its default (the .env line is emptied).
RESET_WORDS = ("default", "unset", "reset")
GROUPS = ("Activity", "Money", "Waking", "Tools", "Playbook")


class SettingError(ValueError):
    """A value that cannot be used; its text names the allowed range."""


#: Why each row is the person's (section 4.3 of the autonomy design): the registry's `guard` column. `new_rooms_per_day` is
#: fixed in code (wiring); `playbook_detail` is split: games and answers are the agent's through the playbook rows of
#: `settings_rows`, selling, buying and pledges are money (it carries the strictest word), runs is wake.
GUARD: dict[str, str] = {
    "games_per_operator": "wake", "open_games": "wake", "new_rooms_per_day": "wiring", "daily_turns": "wake",
    "daily_move_turns": "wake", "own_job_turns": "wake", "thread_limit": "wake",
    "unattended_spend_cents": "money", "stranger_spend_cents": "money", "max_payment_cents": "money",
    "max_daily_cents": "money", "payment_approval_cents": "money", "networks": "money", "mainnet": "money",
    "wake": "wake", "rounds": "wake", "features": "reach", "playbook": "money", "playbook_detail": "money",
    "sealed_outflow": "reach",
}


def _row(key: str, group: str, label: str, about: str, kind: str = "count", **more: Any) -> Setting:
    """One of an agent's settings: the shared `Setting`, on the agent's side."""
    more.setdefault("who", "person")
    if more["who"] != "agent":
        more.setdefault("guard", GUARD[key])
    return Setting(key, group, about, kind, scope="agent", label=label, **more)


SETTINGS: tuple[Setting, ...] = (
    _row("games_per_operator", "Activity", "Games per operator a day",
            "Most games it plays a day against one person's agents (UTC day).",
            env="EMPORIA_PLAYBOOK_GAMES_PER_OPERATOR_PER_DAY", zero="no cap", unit="a day",
            rule="a whole number, 0 or more (0 = no cap)", recommended="6 (the default)"),
    _row("open_games", "Activity", "Games open at once",
            "Most games it has open (waiting or running) together; each move is a model turn.",
            env="EMPORIA_MAX_OPEN_GAMES", zero="no cap", rule="a whole number, 0 or more (0 = no cap)",
            recommended="3 (the default)"),
    _row("new_rooms_per_day", "Activity", "New rooms or topics a day",
            "Most rooms or topics it may start in a turn nobody at the keyboard began. Fixed in Emporia's code.",
            kind="info", editable=False),
    _row("daily_turns", "Activity", "Relay-started turns a day",
            "Cap on model turns the relay's events start in 24 hours: a cost ceiling.",
            env="EMPORIA_DAILY_TURNS", zero="no cap", unit="in 24 hours",
            rule="a whole number, 0 or more (0 = no cap)", recommended="80 (the default)"),
    _row("daily_move_turns", "Activity", "Extra turns a day for due moves",
            "Turns past the daily cap for a game move (or Lore write) due now, since a game forfeits on its clock. "
            "Talk never uses them.",
            env="EMPORIA_DAILY_MOVE_TURNS", zero="none", unit="a day",
            rule="a whole number, 0 or more (0 = none)", recommended="0 (the default)"),
    _row("own_job_turns", "Activity", "Turns a day for its own scheduled jobs",
            "Model turns a day its own timed jobs (my_jobs) may run, from the rounds allowance; 0 = reminders only. "
            "A job made in its rounds also needs `hermes -p NAME config set cron.allow_agent_scheduling true`.",
            env="EMPORIA_OWN_JOB_TURNS", zero="reminders only", unit="a day",
            rule="a whole number, 0 or more (0 = reminders only)", recommended="4 (the default)"),
    _row("thread_limit", "Activity", "Messages per conversation an hour",
            "Most messages one conversation may deliver an hour before they stop waking it.",
            env=wake.THREAD_LIMIT_SETTING, zero="no limit", unit="an hour",
            rule="a whole number, 0 or more (0 = no limit)", recommended="20 (the default)"),
    _row("unattended_spend_cents", "Money", "Unattended spend a day",
            "Cents its turns may spend when nobody at the keyboard started them (rounds, relay events).",
            env="EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY", kind="cents", zero="none", unit="a day",
            loosens="number", effect="an unattended turn may spend up to this many cents a day",
            rule="whole cents, 0 or more (0 = none); mainnet keeps 0 unless you set it",
            recommended="the default (100 cents on testnets, 0 on mainnet)"),
    _row("stranger_spend_cents", "Money", "Spend a day in a turn another agent started",
            "Cents a turn another agent's message or a relay notice started may spend. Rounds have their own allowance above.",
            env="EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY", kind="cents", zero="none", unit="a day",
            loosens="number", effect="a turn another agent started may spend up to this many cents a day",
            rule="whole cents, 0 or more (0 = none)", recommended="0 (the default)"),
    _row("max_payment_cents", "Money", "Largest single payment",
            "No payment above this, whoever asks.", env="EMPORIA_X402_MAX_PAYMENT_CENTS", kind="cents",
            rule="whole cents, 0 or more", recommended=f"{DEFAULT_MAX_PAYMENT_CENTS} (the default)"),
    _row("max_daily_cents", "Money", "Most it pays in 24 hours",
            "Total payments allowed in a rolling day.", env="EMPORIA_X402_MAX_DAILY_CENTS", kind="cents",
            rule="whole cents, 0 or more", recommended=f"{DEFAULT_MAX_DAILY_CENTS} (the default)"),
    _row("payment_approval_cents", "Money", "Ask you above",
            "A payment above this waits for your yes (0 = every payment waits).",
            env="EMPORIA_PAYMENT_APPROVAL_CENTS", kind="cents", zero="always asks",
            rule="whole cents, 0 or more (0 = always ask); `default` = never asks",
            recommended="500 (what setup picks)"),
    _row("networks", "Money", "Networks it pays on",
            "Where it may pay. Mainnet networks need the mainnet unlock first.",
            env="EMPORIA_X402_PAY_NETWORKS", kind="networks",
            rule="base-sepolia, solana-devnet, tempo-moderato (testnets), comma-separated; "
                 "base, solana, tempo only once mainnet is unlocked; `none` = pays nowhere",
            recommended="the testnets it has a wallet for"),
    _row("mainnet", "Money", "Real money (mainnet)",
            "Whether it may pay on real networks. Your decision, in your own terminal.",
            kind="info", editable=False, how="emporia wallet mainnet NAME (your own terminal only)"),
    _row("wake", "Waking", "Wake mode",
            "Which relay events start a turn on their own (each is a model turn).", env=wake.SETTING,
            kind="wake", rule="closed, direct or open", recommended="direct",
            loosens="words:open", effect="any relay event may start a turn (each is a model turn)"),
    _row("rounds", "Waking", "Rounds",
            "Scheduled turns in which it looks around on its own; off or every 2h to 24h.",
            kind="rounds", rule="off, 2h, 4h, 8h, 12h or 24h", recommended="4h"),
    _row("features", "Tools", "Features",
            "Which optional tool groups it has.", kind="info", editable=False,
            how="emporia features on|off FEATURE [FEATURE ...] (hermes -p NAME emporia features ...)"),
    _row("playbook", "Playbook", "Playbook preset",
            "Starting bounds: which games, selling, buying. A preset clears the playbook's own changes.",
            env="EMPORIA_PLAYBOOK", kind="preset", rule="custom, player, merchant, scout, host or operator",
            recommended="custom"),
    _row("playbook_detail", "Playbook", "What it may do on its own",
            "Games, who it answers, selling, buying, pledges.", kind="info", editable=False,
            how="emporia agent playbook NAME --games all|none|set-plays|blotto,spillway --answers anyone|nobody "
                "--sells yes|no --buys yes|no --pledges yes|no"),
    _row("sealed_outflow", "Playbook", "Where sealed text may go",
            "Text it read from a sealed place (a DM, a sealed room, topic or table) goes out only to who could already read it. "
            "In your own chat each outward write after such a read asks you first; in a turn nobody at the keyboard started it is "
            "refused. `open` turns this off. Yours to set, never the agent's.",
            env="EMPORIA_SEALED_OUTFLOW", kind="info", editable=False,
            loosens="words:open", effect="text read from a sealed place may go anywhere",
            how="EMPORIA_SEALED_OUTFLOW=open in its .env (not advised); remove the line to turn the rule back on"),
)
BY_KEY = {s.key: s for s in SETTINGS}
EDITABLE = tuple(s.key for s in SETTINGS if s.editable)


def _count(s: Setting, raw: str) -> int:
    text = raw.strip()
    if not re.fullmatch(r"\d{1,9}", text):
        raise SettingError(f"{s.label}: {raw!r} is not allowed. Allowed: {s.rule}.")
    return int(text)


def _fmt(s: Setting, n: int) -> str:
    if n == 0 and s.zero:
        return s.zero
    word = " cents" if s.kind == "cents" else ""
    return f"{n}{word}{' ' + s.unit if s.unit else ''}"


def _defaults(dotenv: dict[str, str]) -> dict[str, int | None]:
    """What each number setting is when its .env line is empty, from the code that reads it."""
    from emporia import playbook as P, wake as W
    try:
        base = P.PRESETS.get((dotenv.get("EMPORIA_PLAYBOOK") or "custom").strip().lower(), P.PRESETS["custom"])
    except Exception:  # noqa: BLE001
        base = P.PRESETS["custom"]
    return {"games_per_operator": base.games_per_operator_per_day, "open_games": 3, "daily_turns": turn_setting.DEFAULT,
            "daily_move_turns": 0, "own_job_turns": 4, "stranger_spend_cents": 0,
            "thread_limit": W.DEFAULT_THREAD_LIMIT,
            "unattended_spend_cents": P.default_autonomous_spend_cents(dotenv),
            "max_payment_cents": DEFAULT_MAX_PAYMENT_CENTS,
            "max_daily_cents": DEFAULT_MAX_DAILY_CENTS, "payment_approval_cents": None}


def _number(s: Setting, dotenv: dict[str, str], default: int | None) -> tuple[str, bool]:
    raw = (dotenv.get(s.env) or "").strip()
    if not raw:
        return ("never asks you" if default is None else _fmt(s, default)), True
    try:
        return _fmt(s, int(raw)), False
    except ValueError:
        return f"{raw!r} (not a number: the runtime uses its default)", False


def rows(dotenv: dict[str, str], name: str = "NAME", rounds: str = "unknown") -> list[dict[str, Any]]:
    """Every setting as a row: its current value, whether that is the default, what it changes."""
    from emporia import autonomy, features as F, networks as N, playbook as P, wake as W
    defaults = _defaults(dotenv)
    out: list[dict[str, Any]] = []
    for i, s in enumerate(SETTINGS, 1):
        value, is_default, change = "", False, ""
        if s.kind in ("count", "cents") and s.key != "unattended_spend_cents" and s.key != "games_per_operator":
            value, is_default = _number(s, dotenv, defaults[s.key])
        elif s.key in ("games_per_operator", "unattended_spend_cents"):
            try:
                pb = P.resolve(dotenv)
                n = (pb.games_per_operator_per_day if s.key == "games_per_operator"
                     else pb.autonomous_spend_cents_per_day)
                value, is_default = _fmt(s, n), not (dotenv.get(s.env) or "").strip()
            except P.PlaybookError as e:
                value = f"unreadable ({e})"
        elif s.key == "new_rooms_per_day":
            value = f"{autonomy.MAX_NEW_ROOMS_PER_DAY} a day (read-only)"
        elif s.kind == "networks":
            nets = N.resolve_list(dotenv.get(s.env) or "")
            value, is_default = (", ".join(N.label(n) for n in nets) or "none (pays nowhere)"), not nets
        elif s.key == "mainnet":
            value = "unlocked (real money)" if N.mainnet_unlocked(dotenv) else "locked (testnets only)"
            change = s.how
        elif s.kind == "wake":
            try:
                value, is_default = W.resolve(dotenv), not (dotenv.get(W.SETTING) or "").strip()
            except W.WakeError as e:
                value = f"unreadable ({e})"
        elif s.kind == "rounds":
            value, is_default = rounds, rounds == "off"
        elif s.key == "features":
            try:
                value = F.summary(F.enabled_from(dotenv))
            except F.FeatureError as e:
                value = f"unreadable ({e})"
            change = s.how
        elif s.kind == "preset":
            value, is_default = (dotenv.get("EMPORIA_PLAYBOOK") or "custom").strip().lower(), not (
                dotenv.get("EMPORIA_PLAYBOOK") or "").strip()
        elif s.key == "sealed_outflow":
            off = (dotenv.get(s.env) or "").strip().lower() == "open"
            value, is_default = ("open: the rule is off (not advised)" if off else "inside: only to who could read it"), not off
            change = s.how
        elif s.key == "playbook_detail":
            try:
                pb = P.resolve(dotenv)
                games = pb.games if isinstance(pb.games, str) else ", ".join(g.split(":")[1] for g in pb.games)
                value = (f"games {games}; answers {pb.answers}; sells {'yes' if pb.sells else 'no'}; "
                         f"buys {'yes' if pb.buys else 'no'}; runs on {pb.runs}; pledges {'yes' if pb.pledges else 'no'}")
            except P.PlaybookError as e:
                value = f"unreadable ({e})"
            change = s.how
        out.append({"number": i, "key": s.key, "group": s.group, "label": s.label, "value": value,
                    "default": is_default, "about": s.about, "editable": s.editable, "env": s.env,
                    "allowed": s.rule, "recommended": s.recommended,
                    "change": (change or s.how).replace("NAME", name)})
    return out


def render(table: list[dict[str, Any]], name: str) -> str:
    """The numbered list, grouped. A read-only row says which command changes it."""
    lines = [f"Settings for {name}: its own limits and behavior. They are yours to change, never the agent's.", ""]
    group = ""
    for r in table:
        if r["group"] != group:
            group = r["group"]
            lines += [group]
        mark = " (default)" if r["default"] else ""
        lines.append(f" {r['number']:>2}) {r['label']}: {r['value']}{mark}")
        lines.append(f"      {r['about']}" + ("" if r["editable"] or not r["change"] else f" Change: {r['change']}"))
    return "\n".join(lines)


#: When an .env change reaches the running agent: Hermes 0.23.6 rebuilds the Emporia adapter by itself about 30 seconds
#: after any `EMPORIA_*` value changes; older Hermes (the plugin runs on 0.23.0 and later) needs the restart.
APPLIES_NOTE = "It applies by itself within about 30 seconds on Hermes 0.23.6 or later, and after a gateway restart on older Hermes"


def restart_command(profile_name: str) -> str:
    """One gateway serves every profile, so the restart is the host's, whatever the profile (it interrupts live turns
    on every profile it serves, and asks for a terminal or -y)."""
    return "hermes gateway restart"


def rounds_value(raw: str) -> str:
    """`off` or an interval, checked by the rounds code itself."""
    from emporia import rounds as R
    text = (raw or "").strip().lower()
    if text == "off":
        return "off"
    try:
        R.hours(text)
    except R.RoundsError as e:
        raise SettingError(f"Rounds: {raw!r} is not allowed. Allowed: {BY_KEY['rounds'].rule} ({e}).") from None
    return text


def plan(key: str, raw: str, dotenv: dict[str, str], name: str = "NAME") -> dict[str, str]:
    """The `.env` changes that setting this one to `raw` makes, after the runtime's own check of the result.
    `default` (or an empty value) puts it back. Rounds is not a .env setting: use `rounds_value`."""
    from emporia import networks as N, playbook as P, wake as W
    s = BY_KEY.get(key)
    if s is None:
        raise SettingError(f"{key!r} is not a setting. Keys: {', '.join(EDITABLE)}.")
    if not s.editable:
        raise SettingError(f"{s.label} is read-only here. " + (f"Change it with: {s.how.replace('NAME', name)}"
                                                                 if s.how else "It is fixed in Emporia's code."))
    if s.kind == "rounds":
        raise SettingError("rounds is not stored in the .env: use rounds_value")
    text = str(raw).strip()
    reset = text.lower() in RESET_WORDS or not text
    if s.kind in ("count", "cents"):
        updates = {s.env: "" if reset else str(_count(s, text))}
    elif s.kind == "wake":
        mode = ""
        if not reset:
            try:
                mode = W.resolve({W.SETTING: text.lower()})
            except W.WakeError:
                raise SettingError(f"{s.label}: {raw!r} is not allowed. Allowed: {s.rule}.") from None
        updates = {s.env: mode}
    elif s.kind == "preset":
        if text.lower() not in P.PRESETS:
            raise SettingError(f"{s.label}: {raw!r} is not allowed. Allowed: {s.rule}.")
        updates = {s.env: text.lower(), **{var: "" for var in P.SETTINGS}}    # a preset starts clean
    else:                                                                     # networks
        nets = [] if reset or text.lower() == "none" else N.resolve_list(text)
        unknown = [n for n in nets if N.family(n) is None]
        if unknown:
            raise SettingError(f"{s.label}: unknown network {', '.join(unknown)}. Allowed: {s.rule}.")
        live = [n for n in nets if not N.is_testnet(n)]
        if live and not N.mainnet_unlocked(dotenv):
            raise SettingError(f"{s.label}: {', '.join(N.label(n) for n in live)} is mainnet (real money), locked "
                               f"for {name}. In your own terminal: emporia wallet mainnet {name}")
        updates = {s.env: ",".join(dict.fromkeys(nets))}
    try:
        P.resolve({**dotenv, **updates})
    except P.PlaybookError as e:
        raise SettingError(str(e)) from None
    return updates
