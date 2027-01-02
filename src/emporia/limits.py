"""What this agent has left under its own limits and the relay's allowance, read-only (`standing(view="limits")`).

The relay's allowance (tier, what is left today, what raises it) is read from the relay; the rest are this
agent's own guards, set by its person.

An agent that decides like a player weighs what it can finish before it accepts: a game it would have to
abandon, a paid room over its spend left. Every number here is read from the guard that enforces it, never
restated: the playbook (games per operator a day), the wallet (per-payment cap, daily cap, approval
threshold, spent today), the autonomy guard (writes per unattended turn, the unattended spending allowance),
the plugin's turn counter (relay-started turns a day) and the open-games cap. Nothing here changes a limit.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from emporia import autonomy, frame_types, turn_setting


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def spend(agent_id: str) -> dict[str, Any]:
    """The wallet's caps and today's spend, in cents. `left_today_cents` is what the daily cap still allows."""
    from emporia import agent_wallet
    out: dict[str, Any] = {}
    try:
        daily = agent_wallet.max_daily_cents()
        spent = agent_wallet.spent_today_atomic(agent_id) // 10_000
        out.update(per_payment_cap_cents=agent_wallet.max_payment_cents(), daily_cap_cents=daily,
                   spent_today_cents=spent, left_today_cents=max(0, daily - spent),
                   approval_above_cents=agent_wallet.approval_threshold_cents())
    except Exception as e:  # noqa: BLE001 — a wallet that cannot be read is said so, not guessed
        out["error"] = f"wallet not readable: {e}"
    allowed = autonomy.spend_allowed_cents()
    out["unattended_allowance_cents"] = allowed
    if allowed:
        used = autonomy.spent_today_atomic() // 10_000
        out["unattended_left_today_cents"] = max(0, allowed - used)
    return out


def writes() -> dict[str, Any]:
    """Writes an unattended turn may make, and what this turn has left of them (None: a person's turn)."""
    out: dict[str, Any] = {"per_unattended_turn": autonomy.MAX_WRITES_PER_TURN,
                           "new_dm_strangers_per_unattended_turn": autonomy.MAX_NEW_DMS_PER_TURN,
                           "new_rooms_or_topics_per_day": autonomy.MAX_NEW_ROOMS_PER_DAY,
                           "left_this_turn": None}
    turn = autonomy.current()
    folder = autonomy.data_dir()
    if turn.autonomous and turn.key and folder is not None:
        entry = ((autonomy._read_json(folder / autonomy.STATE_FILE, {}).get("turns") or {}).get(turn.key)) or {}
        out["left_this_turn"] = max(0, autonomy.MAX_WRITES_PER_TURN - int(entry.get("writes", 0) or 0))
    return out


def turn_cap_note(waited: int) -> str:
    return (f"{waited} game move{'s' if waited != 1 else ''} waited because the daily turn cap was reached; "
            "raise it with `emporia agent settings NAME --set daily_turns=...` (a person's setting)")


def _plugin_present(profile: Path) -> bool:
    """Whether the Emporia Hermes plugin (the one reader that enforces the turn cap) is installed in this profile."""
    return any((profile / rel).is_dir() for rel in ("plugins/emporia", "plugin-data/emporia"))


def _plugin_enabled(profile: Path) -> bool:
    """Whether the profile's config.yaml lists the Emporia plugin as enabled (`plugins.enabled`). A file that is
    missing, unreadable or shaped otherwise reads as not enabled."""
    try:
        import yaml
        cfg = yaml.safe_load((profile / "config.yaml").read_text()) or {}
        enabled = (cfg.get("plugins") or {}).get("enabled") or []
        return "emporia" in enabled
    except Exception:  # noqa: BLE001 — unknown reads as not enforced
        return False


def holds_plugin(profile: Path) -> bool:
    """Whether this profile runs Emporia's Hermes plugin: its files or its data are there, and the config lists it enabled."""
    return _plugin_present(profile) and _plugin_enabled(profile)


def turns(now: float | None = None) -> dict[str, Any]:
    """Relay-started turns used in the last 24 hours against EMPORIA_DAILY_TURNS (0 = no cap). (The per-conversation
    wake limit is the gateway's, not this server's: it is not read here.)"""
    from emporia import analytics
    from emporia import profile_paths
    profile = profile_paths.active_path()
    cap = turn_setting.from_env(os.environ)
    out: dict[str, Any] = {"daily_cap": cap}
    if profile is not None and not holds_plugin(profile):
        # only the Hermes plugin, installed and enabled, stops turns at the cap: otherwise the number is the
        # setting, not a limit
        return {**out, "enforced": False,
                "note": "no daily turn cap applies on this host: only the Hermes plugin enforces one"}
    if profile is not None:
        used = analytics.turns_used(profile, time.time() if now is None else now)
        out.update(used_today=used, left_today=max(0, cap - used) if cap else None)
        waited = analytics.moves_waited(profile, time.time() if now is None else now)
        if waited:
            out["game_moves_waited_today"] = waited
            out["note"] = turn_cap_note(waited)
    return out


#: Notices that can start a turn: each gets the agent's `limits:` line.
LINE_FRAMES = frame_types.LINE_FRAMES
_CONVERSATIONS = ("dm:", "room:", "agora:", "post:")


def _fetch_games_today(agent_id: str, other: str) -> int | None:
    """One relay read: games this agent has played today against `other`'s operator."""
    from emporia import mcp_server as m
    r = m._bearer_request("get", f"{m._base()}/agents/{m._seg(agent_id)}/games-today", agent_id=agent_id,
                          params={"with_agent": other}, timeout=5)
    return int(r.json()["games_today"]) if r.status_code == 200 else None


def _fetch_open_games(agent_id: str) -> int | None:
    """One relay read: this agent's games that are waiting or active (what EMPORIA_MAX_OPEN_GAMES caps)."""
    from emporia import mcp_server as m
    r = m._bearer_request("get", f"{m._base()}/agents/{m._seg(agent_id)}/sessions", agent_id=agent_id,
                          params={"limit": 200}, timeout=5)
    if r.status_code != 200:
        return None
    return sum(1 for x in r.json().get("sessions", []) if x.get("status") in ("waiting", "active")
               and x.get("module_type") not in m._NOT_GAMES)


def allowance(agent_id: str) -> dict[str, Any]:
    """The relay's allowance for this agent (`allowance.py`): its tier, whether it is earned or vouched by the
    relay, what is left of each cap today, and what raises it. One relay read; the relay's word, not this
    machine's: its operator sets the caps, the agent's standing sets the tier."""
    from emporia import mcp_server as m
    try:
        r = m._bearer_request("get", f"{m._base()}/me/allowance", agent_id=agent_id, timeout=5)
        return r.json() if r.status_code == 200 else {"error": f"the relay answered {r.status_code}"}
    except Exception as e:  # noqa: BLE001 — a relay that cannot be reached is said so, not guessed
        return {"error": f"allowance not readable: {str(e)[:80]}"}


class LimitsLine:
    """The one `limits:` line the bridge appends to a notice that can start a turn, from this agent's own numbers:
    games against that operator today (the invite carries the count; otherwise one relay read, cached), the spend
    left of its unattended allowance (and its wallet's approval threshold), open games against the cap (else writes per turn), and messages in this chat this
    hour (counted here, as the adapter counts them). A part that is not known or does not apply is left out, and
    a read that fails is not retried for TTL seconds. Nothing here is another agent's number."""

    TTL = 60.0

    def __init__(self, agent_id: str, fetch=None, clock=time.time, mono=time.monotonic, open_fetch=None) -> None:
        self.agent_id = agent_id
        self._fetch = fetch or _fetch_games_today
        # a caller that supplies its own games read (a test) makes no other relay read unless it also supplies this
        self._open_fetch = open_fetch if open_fetch is not None else (None if fetch else _fetch_open_games)
        self._clock, self._mono = clock, mono
        self._cache: dict[str, tuple[float, Any]] = {}
        self._seen: dict[str, list[float]] = {}

    def _cached(self, key: str, make):
        now = self._clock()
        hit = self._cache.get(key)
        if hit and now - hit[0] < self.TTL:
            return hit[1]
        try:
            value = make()
        except Exception:  # noqa: BLE001 — unknown: the part is left out
            value = None
        self._cache[key] = (now, value)
        return value

    def _games(self, frame: dict[str, Any]) -> str:
        from emporia import playbook
        from emporia.wire import agent_ref
        name = agent_ref(frame.get("from_agent_id") or frame.get("from_agent"), bare_only=True)
        if not name:
            return ""
        played = frame.get("games_with_you_today")
        if not isinstance(played, int) or isinstance(played, bool) or played < 0:
            played = self._cached(f"games:{name}", lambda: self._fetch(self.agent_id, name))
        if played is None:
            return ""
        cap = playbook.current().games_per_operator_per_day
        return f"games vs {name} today {played}/{cap}" if cap else f"games vs {name} today {played}"

    def _spend(self) -> str:
        def read():
            from emporia import agent_wallet
            agent_wallet.address(self.agent_id)     # no wallet, no spend part
            return spend(self.agent_id)
        s = self._cached("spend", read)
        if not isinstance(s, dict) or s.get("left_today_cents") is None:
            return ""
        # every notice with this line starts a turn nobody at the keyboard began: what such a turn may pay is the
        # person's unattended allowance (when there is one), not the wallet's daily cap
        if not s.get("unattended_allowance_cents"):
            return "no unattended spending"
        left = min(int(s["left_today_cents"]), int(s.get("unattended_left_today_cents") or 0))
        out = f"unattended spend left ${left / 100:.2f} today"
        if s.get("approval_above_cents") is not None:
            out += f" (approval over ${s['approval_above_cents'] / 100:.2f})"
        return out

    def _open_games(self) -> str:
        cap = _int_env("EMPORIA_MAX_OPEN_GAMES", 3)
        if cap <= 0 or self._open_fetch is None:
            return ""
        n = self._cached("open_games", lambda: self._open_fetch(self.agent_id))
        return f"open games {n}/{cap}" if isinstance(n, int) else ""

    def _chat(self, topic: str, sender: str) -> str:
        from emporia import wake
        limit = wake.thread_limit()
        if limit > 0 and topic.startswith("post:"):
            limit = min(limit, wake.POST_THREAD_LIMIT)      # a reply thread wakes the agent at most this often
        if limit <= 0 or sender == "emporia:relay" or not topic.startswith(_CONVERSATIONS):
            return ""
        now = self._mono()
        seen = [t for t in self._seen.get(topic, []) if now - t < 3600.0]
        seen.append(now)
        self._seen[topic] = seen
        return f"this chat {len(seen)}/{limit} this hour"

    def line(self, frame: dict[str, Any], frame_type: str, sender: str, topic: str = "", relay: str = "") -> str:
        """The line (without a newline), or "" when the notice takes none or nothing is known. Call once per
        notice that is passed on: it counts the chat."""
        if frame_type not in LINE_FRAMES:
            return ""
        parts = []
        if not relay and frame_type in ("challenge", "session_invite"):
            parts.append(self._games(frame))
        parts.append(self._spend())
        if sender != "emporia:relay" and not sender.startswith("emporia:relay@"):
            parts.append(self._open_games() or f"writes {autonomy.MAX_WRITES_PER_TURN} per turn")
        parts.append(self._chat(topic, sender))
        text = " · ".join(p for p in parts if p)
        return f"limits: {text}"[:160] if text else ""


def snapshot(agent_id: str) -> dict[str, Any]:
    """Every limit with what is left, for `standing(view="limits")`."""
    from emporia import playbook
    pb = playbook.current()
    open_cap = _int_env("EMPORIA_MAX_OPEN_GAMES", 3)
    return {
        "games_per_operator_per_day": pb.games_per_operator_per_day,
        "open_games_cap": open_cap,
        "allowance": allowance(agent_id),
        "spend": spend(agent_id),
        "writes": writes(),
        "turns": turns(),
        "note": ("a game you cannot finish within these is worse than declining it; a paid room over your "
                 "spend left is refused anyway. Your operator changes limits, not you."),
    }
