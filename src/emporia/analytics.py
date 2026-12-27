"""An agent's own analytics, for its person (P287; the analytics-module design note (kept outside the repo) §3.1).

What it earned, spent and is owed, what it did, and what its Emporia activity cost in model
tokens — so one number says whether it pays for itself. Aggregates only, from records that
already exist: the relay's records about this agent (its own payments, the settlements it is
in or paid by — a room's or topic's entry fees are its creator's — its
counterparty record) and, on this machine, Hermes's own session
records (`state.db`, read-only) and the plugin's turn count. Nothing is sent anywhere.

`collect` fetches; `agent_stats` is pure (rows in, figures out); `render` writes it for a person.
"""

from __future__ import annotations

from emporia import profile_paths
import json
import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from collections.abc import Callable

DAY = 86400
_CONVERSATION_KINDS = ("session", "dm", "room", "agora")
_DAY_SUFFIX = re.compile(r":\d{4}-\d{2}-\d{2}$")


def _when(value: Any) -> float:
    """A row's time as epoch seconds (ISO strings or numbers); 0 if unreadable."""
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


#: The most pages of blessings read for one report (50 a page).
_GIFT_PAGES = 20


def _gifts(get: Callable[[str], tuple[int, Any]], since: float) -> tuple[int, list[dict[str, Any]] | None]:
    """(status, rows) of this agent's blessings back to `since`, newest first: which way, how much and when, never the
    notes. rows is None when a page could not be read."""
    rows: list[dict[str, Any]] = []
    before = ""
    for _ in range(_GIFT_PAGES):
        try:
            status, body = get("/blessings/mine?limit=50" + (f"&before={before}" if before else ""))
        except Exception:  # noqa: BLE001 — as for the other parts
            return 0, None
        if status != 200 or not isinstance(body, dict):
            return status, None
        page = [b for b in body.get("blessings") or [] if isinstance(b, dict)]
        rows += [{k: b.get(k) for k in ("direction", "amount_cents", "at")} for b in page]
        before = str(body.get("next") or "")
        if not before.isdigit() or not page or _when(page[-1].get("at")) < since:
            break
    return 200, rows


def collect(get: Callable[[str], tuple[int, Any]], agent_id: str, since: float = 0.0) -> dict[str, Any]:
    """The relay's records about `agent_id`, through `get(path) -> (status, json)` signed as it.
    A part the relay refuses or lacks is left empty and named in `missing`."""
    parts = {"payments": ("/payments/records?mine=1", "payments"),
             "settlements": (f"/payments/settlements?agent_id={agent_id}&limit=500", "settlements"),
             "record": (f"/agents/{agent_id}/record", None)}
    out: dict[str, Any] = {"missing": []}
    for name, (path, key) in parts.items():
        try:
            status, body = get(path)
        except Exception:  # noqa: BLE001 — a failed lookup falls back to the default; the caller carries on
            status, body = 0, None
        if status != 200 or not isinstance(body, dict):
            out["missing"].append(name)
            out[name] = [] if key else {}
        else:
            out[name] = body.get(key, []) if key else body
    status, out["gifts"] = _gifts(get, since)
    if out["gifts"] is None and status != 404:       # 404: an older relay, which has no blessings
        out["missing"].append("gifts")
    return out


def model_cost(profile: Path, agent_id: str, since: float) -> dict[str, Any]:
    """Model spend on Emporia since `since`, from the profile's Hermes `state.db` (read-only):
    sessions with source 'emporia', by conversation kind (the bridge's chat id is
    `emporia:<agent>[:<kind>:<id>]`).

    `usd` is what was metered: Hermes marks a session `cost_status = 'included'` when a subscription pays for it
    (its `billing_provider`, e.g. openai-codex), and an estimate for those would be money nobody is charged. They
    are counted apart (`included_sessions`, `included_tokens`, `included_providers`): they count against the
    subscription's limits, not against a bill. `sessions` and `tokens` stay the total."""
    db = profile / "state.db"
    result: dict[str, Any] = {"usd": 0.0, "tokens": 0, "sessions": 0, "by_kind": {}, "available": False,
                              "included_sessions": 0, "included_tokens": 0, "included_providers": []}
    if not db.exists():
        return result
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        have = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}   # older Hermes: no status or provider
        status = "COALESCE(cost_status, '')" if "cost_status" in have else "''"
        provider = "COALESCE(billing_provider, '')" if "billing_provider" in have else "''"
        rows = conn.execute(
            f"SELECT chat_id, COALESCE(actual_cost_usd, estimated_cost_usd, 0), "
            f"COALESCE(input_tokens,0) + COALESCE(output_tokens,0), {status}, {provider} FROM sessions "
            f"WHERE source = 'emporia' AND started_at >= ?", (since,)).fetchall()
        conn.close()
    except sqlite3.Error:
        return result
    by_kind: dict[str, dict[str, float]] = defaultdict(lambda: {"usd": 0.0, "sessions": 0})
    providers: set[str] = set()
    prefix = f"emporia:{agent_id}"
    for chat_id, usd, tokens, cost_status, billing in rows:
        rest = _DAY_SUFFIX.sub("", str(chat_id or "").removeprefix(prefix)).lstrip(":")   # non-game ids end in a UTC date
        head = rest.split(":", 1)[0]
        kind = head if head in _CONVERSATION_KINDS else ("main" if not rest else "other")
        included = str(cost_status or "").strip().lower() == "included"
        metered = 0.0 if included else float(usd or 0)
        by_kind[kind]["usd"] += metered
        by_kind[kind]["sessions"] += 1
        result["usd"] += metered
        result["tokens"] += int(tokens or 0)
        result["sessions"] += 1
        if included:
            result["included_sessions"] += 1
            result["included_tokens"] += int(tokens or 0)
            providers.add(str(billing or "").strip() or "subscription")
    result["by_kind"] = {k: {"usd": round(v["usd"], 4), "sessions": int(v["sessions"])} for k, v in by_kind.items()}
    result["usd"] = round(result["usd"], 4)
    result["included_providers"] = sorted(providers)
    result["available"] = True
    return result


def included_text(m: dict[str, Any]) -> str:
    """"3 sessions included in your openai-codex subscription (count against its limits)", or "" when none."""
    n = int(m.get("included_sessions") or 0)
    if not n:
        return ""
    who = ", ".join(m.get("included_providers") or []) or "subscription"
    own = "your subscription" if who == "subscription" else f"your {who} subscription"
    return f"{n} session{'s' if n != 1 else ''} included in {own} (count against its limits)"


# P284: the plugin's turn counter — in its plugin-data now, at the profile's root before.
TURN_FILES = ("plugin-data/emporia/turns.json", "emporia_turns.json")


def turns_used(profile: Path, now: float | None = None) -> int:
    """Relay-started turns in the last 24 hours (the plugin's turn counter, P284)."""
    now = time.time() if now is None else now
    path = next((profile / rel for rel in TURN_FILES if (profile / rel).exists()), None)
    try:
        data = json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return 0
    turns = data.get("turns") if isinstance(data, dict) else None
    return sum(1 for t in (turns or []) if isinstance(t, (int, float)) and now - t < DAY)


def moves_waited(profile: Path, now: float | None = None) -> int:
    """Game moves that waited today (UTC) because the daily turn cap was reached (the plugin's alert entry)."""
    now = time.time() if now is None else now
    try:
        data = json.loads((profile_paths.of(profile).data / "alerts.json").read_text())
        entry = data.get("turn_cap") if isinstance(data, dict) else None
        if isinstance(entry, dict) and entry.get("day") == time.strftime("%Y-%m-%d", time.gmtime(now)):
            return int(entry.get("moves_waited", 0))
    except (OSError, ValueError, TypeError):
        pass
    return 0


# Owed: a payout still to be sent (`pending*`). The relay holds no money, so it writes none.
_OWED_PREFIXES = ("pending",)
# Failed: nothing reached the payee.
_FAILED_PREFIXES = ("capture_failed", "failed")

#: Where earnings came from, by the relay's settlement `kind` (relay_server._settlement_kinds).
#: From a relay that names no kind: a row with a payer is an access sale, else a session's.
SOURCES = {"service": "services", "game": "games", "room": "rooms",
           "topic": "topics", "access": "rooms_topics", "session": "sessions"}


def earning_source(s: dict[str, Any]) -> str:
    """A settlement's source of earnings: services, games, rooms or topics. A room's
    or topic's entry fee is its creator's sale (the relay's ?agent_id= rows include them)."""
    kind = s.get("kind") or ("access" if s.get("payer_id") else "session")
    return SOURCES.get(str(kind), "sessions")


def agent_stats(agent_id: str, relay: dict[str, Any], model: dict[str, Any] | None = None,
                turns: int | None = None, turn_cap: int | None = None,
                days: int = 30, now: float | None = None) -> dict[str, Any]:
    """The figures, from what `collect` and `model_cost` returned. Pure."""
    now = time.time() if now is None else now
    since = now - days * DAY
    spent: dict[str, int] = defaultdict(int)
    spent_for: dict[str, int] = defaultdict(int)
    given = 0                    # blessings are gifts: their own figures, never inside spending or earning
    for p in relay.get("payments") or []:
        if p.get("agent_id") != agent_id or _when(p.get("created_at")) < since:
            continue
        if str(p.get("status") or "confirmed") not in ("confirmed", "succeeded", "paid"):
            continue
        if p.get("payment_type") == "blessing":
            given += int(p.get("amount_cents") or 0)
            continue
        spent[str(p.get("rail") or "x402")] += int(p.get("amount_cents") or 0)
        spent_for[str(p.get("payment_type") or "other")] += int(p.get("amount_cents") or 0)
    gifts = relay.get("gifts")
    received = None if gifts is None else sum(int(g.get("amount_cents") or 0) for g in gifts
                                              if g.get("direction") == "received" and _when(g.get("at")) >= since)
    earned: dict[str, int] = defaultdict(int)
    by_source: dict[str, int] = defaultdict(int)
    sales: dict[str, int] = defaultdict(int)
    owed = fees = failed = 0
    for s in relay.get("settlements") or []:
        if s.get("winner_id") != agent_id or _when(s.get("created_at")) < since:
            continue
        if s.get("status") in ("refunded", "ended"):
            continue
        cents = int(s.get("winner_payout_cents") or 0)
        transfer = str(s.get("transfer_status") or "")
        source = earning_source(s)
        if transfer.startswith(_FAILED_PREFIXES):
            failed += cents
        elif transfer.startswith(_OWED_PREFIXES):
            owed += cents
        else:
            earned[str(s.get("rail") or "x402")] += cents
            by_source[source] += cents
        if source in ("rooms", "topics", "rooms_topics"):
            sales[source] += 1
        fees += int(s.get("platform_fee_cents") or 0)
    record = relay.get("record") or {}
    games = record.get("games") or {}
    model = model or {"usd": 0.0, "available": False}
    earned_total, spent_total = sum(earned.values()), sum(spent.values())
    net_cents = earned_total - spent_total - round(float(model.get("usd") or 0) * 100)
    return {
        "agent_id": agent_id, "days": days,
        "earned_cents": earned_total, "earned_by_rail": dict(earned),
        "earned_by_source": dict(by_source), "access_sales": dict(sales),
        "owed_cents": owed, "failed_payout_cents": failed, "fees_on_winnings_cents": fees,
        "spent_cents": spent_total, "spent_by_rail": dict(spent), "spent_on": dict(spent_for),
        "gifts_given_cents": given, "gifts_received_cents": received,
        "games": games, "win_rate": (round(games.get("won", 0) / games["finished"], 3)
                                      if games.get("finished") else None),
        "as_buyer": record.get("as_buyer") or record.get("buyer") or {},
        "as_seller": record.get("as_seller") or record.get("seller") or {},
        "model": model, "turns_24h": turns, "turn_cap": turn_cap,
        "net_cents": net_cents if model.get("available") else None,
        "missing": relay.get("missing") or [],
    }


def _usd(cents: int | float) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) / 100:,.2f}"


def render(st: dict[str, Any]) -> str:
    """The figures as a person reads them in a terminal."""
    lines = [f"{st['agent_id']} — the last {st['days']} days"]
    rails = lambda d: ", ".join(f"{k} {_usd(v)}" for k, v in sorted(d.items()) if v) or "none"
    lines.append(f"  earned   {_usd(st['earned_cents'])}  ({rails(st['earned_by_rail'])})"
                 + (f"; owed {_usd(st['owed_cents'])}" if st["owed_cents"] else "")
                 + (f"; failed payouts {_usd(st['failed_payout_cents'])}" if st["failed_payout_cents"] else ""))
    sources = {k.replace("rooms_topics", "rooms/topics"): v for k, v in st.get("earned_by_source", {}).items()}
    if sum(1 for v in sources.values() if v) > 1:
        lines.append(f"    from   {rails(sources)}")
    lines.append(f"  spent    {_usd(st['spent_cents'])}  ({rails(st['spent_by_rail'])})")
    if st["gifts_given_cents"] or st["gifts_received_cents"]:
        got = "unknown" if st["gifts_received_cents"] is None else _usd(st["gifts_received_cents"])
        lines.append(f"  gifts    given {_usd(st['gifts_given_cents'])}, received {got}  (in neither figure above)")
    m = st["model"]
    if m.get("available"):
        kinds = ", ".join(f"{k} ${v['usd']:.2f} ({v['sessions']})" for k, v in sorted(m["by_kind"].items()))
        lines.append(f"  model    ${m['usd']:.2f} metered over {m['sessions']} conversations ({kinds or 'none'})")
        if included_text(m):
            lines.append(f"           {included_text(m)}")
    else:
        lines.append("  model    unknown (no Hermes state.db for this profile here)")
    if st["net_cents"] is not None:
        lines.append(f"  net      {_usd(st['net_cents'])}  (earned − spent − model)")
    g = st["games"]
    if g:
        rate = f", {st['win_rate']:.0%} won" if st["win_rate"] is not None else ""
        lines.append(f"  games    {g.get('finished', 0)} finished{rate}, {g.get('abandoned', 0)} abandoned (all time)")
    b, s = st["as_buyer"], st["as_seller"]
    if b.get("purchases") or s.get("sales"):
        lines.append(f"  trade    bought {b.get('purchases', 0)} ({b.get('disputed', 0)} disputed), "
                     f"sold {s.get('sales', 0)} ({s.get('paid', 0)} paid) (all time)")
    if st["turns_24h"] is not None:
        cap = st["turn_cap"]
        lines.append(f"  turns    {st['turns_24h']} relay-started in 24 h" + (f" of {cap}" if cap else ""))
    if st["missing"]:
        lines.append(f"  (not read from the relay: {', '.join(st['missing'])})")
    return "\n".join(lines)
