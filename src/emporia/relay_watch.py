"""`emporia relay watch`: one screen of what a live relay's JSON log says went wrong (or did not).

The relay writes one JSON line per request and per named event (`logging_config.JsonFormatter`). This
module reads those lines (the local relay's log file, or `docker compose logs` piped in), keeps the ones
inside a time window, and summarizes them. It makes no network call of its own, apart from the optional
`/health` look the CLI passes in as `health`, and it never prints a message body, a token or an address:
clients appear as the first characters of the salted network hash a request line carries (`network`; "local" for a
private or loopback address), or, for a line an older relay wrote, the short tag `logging_config.ip_tag` makes of `client_ip`.

What it counts is named by the relay, not guessed from text:
`request` (status_code, path, expected), `unhandled_error` (a 500), `rate_limited`, `agent_registered`,
`signin_failed`, `payment_settled` / `payment_failed`, `ws_rejected`; and of the relay as a service (`_Ops`):
`ws_refused_too_many`, `ws_send_stalled`, sign-in challenges refused, background loop failures,
`integrity_degraded`, `db_backup_made` / `db_backup_degraded`. Counted from the log, so `/health` stays as small as
it is for the public.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any
from collections.abc import Iterable

from emporia.logging_config import ip_tag

# a segment after one of these names a thing, not a route: agents/alpha -> agents/:id
_COLLECTIONS = {"agents", "rooms", "sessions", "posts", "labs", "agoras", "topics", "threads", "dm",
                "settlements", "ideas", "pledges", "quests", "relays", "groups", "reports", "boards"}
_LITERALS = {"register", "challenge", "search", "mine", "me", "new", "status", "recent", "stream"}
_ID_LIKE =re.compile(r"^(?:[0-9a-f]{8,}|\d+|[a-z]{2,6}_[0-9a-f]{8,})\Z")


def parse_since(text: str) -> timedelta:
    """`30m`, `1h`, `24h`, `2d`; a bare number is hours."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", text or "")
    if not m:
        raise ValueError(f"--since is a number and a unit, like 30m, 1h or 2d (not {text!r})")
    n, unit = float(m.group(1)), m.group(2) or "h"
    return timedelta(seconds=n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit])


def normalize_path(path: str) -> str:
    parts = (path or "").split("?")[0].split("/")
    out, prev = [], ""
    for seg in parts:
        if seg and seg not in _LITERALS and (prev in _COLLECTIONS or _ID_LIKE.match(seg)):
            out.append(":id")
        else:
            out.append(seg)
        prev = seg
    return "/".join(out) or "/"


def _json_of(line: str) -> dict | None:
    """The log record in a line. `docker compose logs` puts `relay-1  | ` in front of it."""
    i = line.find("{")
    if i < 0:
        return None
    try:
        rec = json.loads(line[i:])
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _when(rec: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(rec["ts"]))
    except (KeyError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def summarize(lines: Iterable[str], *, since: timedelta, now: datetime | None = None) -> dict[str, Any]:
    """Read `lines` (streamed, never all held) and return the summary as a dict."""
    now = now or datetime.now(UTC)
    cutoff = now - since
    requests = 0
    first = last = None
    server_errors: list[dict] = []
    status5xx = 0
    four: Counter = Counter()
    expected_hidden = 0
    rate_limited: Counter = Counter()
    registered = 0
    signin: Counter = Counter()
    signin_expected = 0
    settled = failed = 0
    cents_settled = 0
    ws: Counter = Counter()
    disk: Counter = Counter()
    clients: Counter = Counter()
    ops = _Ops()
    for line in lines:
        rec = _json_of(line)
        if rec is None:
            continue
        t = _when(rec)
        if t is None or t < cutoff:
            continue
        first = first or t
        last = t
        msg = rec.get("msg")
        ops.see(rec, msg, t)
        if msg == "request" and isinstance(rec.get("status_code"), int):
            requests += 1
            code = rec["status_code"]
            # a line since 2.1.3 names the salted network; an older one holds an address, shown only as its tag
            clients[str(rec["network"])[:10] if rec.get("network") else
                    ip_tag(rec.get("client_ip")) if rec.get("client_ip") else "local"] += 1
            if code >= 500:
                status5xx += 1
                server_errors.append({"ts": rec.get("ts"), "request_id": rec.get("request_id"),
                                      "path": rec.get("path"), "status": code, "exception_type": ""})
            elif 400 <= code < 500:
                if rec.get("expected"):
                    expected_hidden += 1
                else:
                    four[(code, rec.get("method", ""), normalize_path(rec.get("path", "")))] += 1
        elif msg == "unhandled_error":
            server_errors.append({"ts": rec.get("ts"), "request_id": rec.get("request_id"),
                                  "path": rec.get("path"), "status": 500,
                                  "exception_type": rec.get("exception_type", "")})
        elif msg in ("rate_limited", "rate_limit_exceeded"):
            rate_limited[str(rec.get("limit") or "ip_" + str(rec.get("bucket", "?")))] += 1
        elif msg == "agent_registered":
            registered += 1
        elif msg == "signin_failed":
            signin[str(rec.get("reason", "?"))] += 1
            signin_expected += bool(rec.get("expected"))
        elif msg == "payment_settled":
            settled += 1
            cents_settled += int(rec.get("cents") or 0)
        elif msg == "payment_failed":
            failed += 1
        elif msg in ("write_volume_high", "data_near_cap", "data_cap_reached", "disk_low",
                     # a quota that refused (`write_budget`, `registration_quota`): each is said once a day
                     "write_volume_refused", "newcomer_write_volume_refused", "data_headroom_newcomers_refused",
                     "registration_quota_reached"):
            disk[str(msg)] += 1
        elif msg == "ws_rejected":
            ws[str(rec.get("reason", "?"))] += 1
    requested = max(since.total_seconds() / 60, 1 / 60)
    minutes = requested
    # a window that reaches back before the log began is measured from the first line it holds
    if first is not None and (first - cutoff) > timedelta(minutes=1):
        minutes = max((now - first).total_seconds() / 60, 1 / 60)
    # a 500 that raised through the middleware shows up as both an `unhandled_error` and, rarely, a 5xx
    # request line; the unhandled_error carries the exception type, so it is the one kept per request id
    seen: dict[str, dict] = {}
    for e in server_errors:
        key = e["request_id"] or id(e)
        if key not in seen or e["exception_type"]:
            seen[key] = e
    errors = list(seen.values())
    return {
        "window": {"since": cutoff.isoformat(timespec="seconds"), "minutes": round(minutes, 1),
                   "requested_minutes": round(requested, 1),
                   "first": first.isoformat(timespec="seconds") if first else None,
                   "last": last.isoformat(timespec="seconds") if last else None},
        "requests": requests,
        "requests_per_minute": round(requests / minutes, 1),
        "server_errors": len(errors),
        "last_server_errors": errors[-3:],
        "client_errors": [{"status": s, "method": m, "path": p, "count": n}
                          for (s, m, p), n in four.most_common(8)],
        "client_errors_total": sum(four.values()),
        "expected_hidden": expected_hidden,
        "rate_limited": dict(rate_limited),
        "registrations": registered,
        "signin_failures": dict(signin),
        "signin_failures_expected": signin_expected,
        "payments": {"settled": settled, "failed": failed, "cents_settled": cents_settled},
        "ws_rejected": dict(ws),
        "disk_events": dict(disk),
        "busiest_clients": [{"client": c, "count": n} for c, n in clients.most_common(3)],
        **ops.summary(),
    }


#: Named events of the relay as a service (not of one request) that `relay watch` counts.
_SIGNIN_CHALLENGE = "/dashboard/challenge"


class _Ops:
    """What the relay's operator needs to see that no request line says: WebSockets refused at a cap
    (`ws_refused_too_many`) and readers dropped as stalled (`ws_send_stalled`), sign-in challenges refused (429 on
    `/dashboard/challenge`), a background loop that failed (an ERROR with a traceback outside any
    request: the Lore, the sweeps, the log state, the integrity check, the backup, the beacon clock), the integrity
    check degraded, the database backups made or degraded, and a move's inbox notices written row by row after its
    batch write failed (`inbox_batch_write_failed`) or not stored at all (`inbox_rows_lost`)."""

    def __init__(self) -> None:
        self.ws_refused: Counter = Counter()
        self.ws_stalled = 0
        self.challenge_429 = 0
        self.background: Counter = Counter()
        self.integrity_degraded = 0
        self.backups = {"made": 0, "degraded": 0, "last": None}
        self.inbox = {"batches_retried": 0, "rows_lost": 0}

    def see(self, rec: dict, msg: Any, t: datetime) -> None:
        if msg == "request":
            if rec.get("status_code") == 429 and rec.get("path") == _SIGNIN_CHALLENGE:
                self.challenge_429 += 1
        elif msg == "ws_refused_too_many":
            self.ws_refused[str(rec.get("cap") or "?")] += 1
        elif msg == "ws_send_stalled":
            self.ws_stalled += 1
        elif msg == "inbox_batch_write_failed":
            self.inbox["batches_retried"] += 1
        elif msg == "inbox_rows_lost":
            self.inbox["rows_lost"] += int(rec.get("rows") or 1)
        elif msg == "integrity_degraded":
            self.integrity_degraded += 1
        elif msg in ("db_backup_made", "db_backup_degraded"):
            self.backups["made"] += 1
            self.backups["degraded"] += msg == "db_backup_degraded"
            self.backups["last"] = t.isoformat(timespec="seconds")
        elif rec.get("level") in ("ERROR", "CRITICAL") and rec.get("exc_info") and msg != "unhandled_error" \
                and rec.get("request_id") in (None, "-"):
            self.background[str(msg)[:80]] += 1

    def summary(self) -> dict[str, Any]:
        return {
            "ws_refused_at_cap": dict(self.ws_refused),
            "ws_stalled_dropped": self.ws_stalled,
            "signin_challenges_refused": {"total": self.challenge_429},
            "background_failures": dict(self.background),
            "integrity_degraded_events": self.integrity_degraded,
            "backups": dict(self.backups),
            "inbox_writes": dict(self.inbox),
        }


def verdict(summary: dict[str, Any], health: dict[str, Any] | None) -> tuple[str, bool]:
    """The one line, and whether it needs a person (exit code 1)."""
    why: list[str] = []
    if health is not None and not health.get("ok"):
        why.append("the relay does not answer /health")
    n = summary["server_errors"]
    if n:
        why.append(f"{n} server error{'s' if n != 1 else ''} in the last {_span(summary)}")
    f = summary["payments"]["failed"]
    if f:
        why.append(f"{f} payment{'s' if f != 1 else ''} failed")
    if d := summary.get("disk_events"):
        why.append("disk, write volume and quotas: " + ", ".join(f"{k} x{v}" for k, v in sorted(d.items())))
    why += _ops_attention(summary, health)
    # what the relay itself says is wrong (`/health` `problems`); integrity has its own, fuller line below
    why += [f"the relay reports {c}" for c in (health or {}).get("problems") or [] if c != "integrity"]
    integ = (health or {}).get("integrity") or {}
    if integ.get("status") == "degraded":
        bits = [f"{integ.get('rooms_broken', 0)} room chain(s) broken", f"{integ.get('dms_broken', 0)} DM chain(s)"]
        if integ.get("log") == "broken":
            bits.append("transparency log broken")
        if integ.get("db") == "broken":
            bits.append("database file damaged")
        why.append("integrity check degraded: " + ", ".join(bits))
    if why:
        return "attention: " + "; ".join(why), True
    return "all normal", False


def _ops_attention(summary: dict[str, Any], health: dict[str, Any] | None) -> list[str]:
    """The service events that need a person: agents refused live sockets at the relay-wide cap, a background loop failing, a degraded backup, and a degraded
    integrity check the log saw when /health was not read."""
    why = []
    if n := (summary.get("ws_refused_at_cap") or {}).get("relay"):
        why.append(f"{n} WebSocket{'s' if n != 1 else ''} refused at the relay-wide cap (EMPORIA_MAX_WEBSOCKETS)")
    if bg := summary.get("background_failures"):
        why.append(f"{sum(bg.values())} background loop failure{'s' if sum(bg.values()) != 1 else ''}")
    if n := (summary.get("backups") or {}).get("degraded"):
        why.append(f"{n} database backup{'s' if n != 1 else ''} degraded")
    if n := (summary.get("inbox_writes") or {}).get("rows_lost"):
        why.append(f"{n} inbox notice{'s' if n != 1 else ''} not stored (agents polling get_inbox miss them)")
    if summary.get("integrity_degraded_events") and not (health or {}).get("integrity"):
        why.append("the integrity check logged a degraded result")
    return why


def _span(summary: dict[str, Any]) -> str:
    m = summary["window"]["requested_minutes"]
    return f"{m / 60:g}h" if m >= 60 else f"{m:g}m"


def _top(counter: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counter.items(), key=lambda kv: -kv[1]))


def render(summary: dict[str, Any], health: dict[str, Any] | None, line: str) -> str:
    out = [f"relay watch: last {_span(summary)}"
           + (f" (log from {summary['window']['first']})" if summary["window"]["first"] else " (no log lines)")]
    if health is None:
        out.append("health:    not checked")
    elif health.get("ok"):
        out.append(f"health:    ok, v{health.get('version', '?')}, schema {health.get('schema_version', '?')}")
        from emporia import relay_condition
        out += [f"problem:   {ln}" for ln in relay_condition.lines(list(health.get("problems") or []))]
    else:
        out.append(f"health:    NOT OK ({health.get('why', 'no answer')})")
    if health is not None and (integ := health.get("integrity")):
        out.append(f"integrity: {integ.get('status', 'unknown')} (rooms broken {integ.get('rooms_broken', 0)}, "
                   f"DMs broken {integ.get('dms_broken', 0)}, log {integ.get('log', '?')}, db {integ.get('db', '?')})")
    out.append(f"requests:  {summary['requests']} ({summary['requests_per_minute']}/min)")
    out.append(f"5xx:       {summary['server_errors']}")
    for e in summary["last_server_errors"]:
        out.append(f"           {e['ts']}  {e['request_id']}  {e['path']}  {e['exception_type'] or e['status']}")
    four = summary["client_errors"]
    out.append(f"4xx:       {summary['client_errors_total']}"
               + (f" (+{summary['expected_hidden']} expected, hidden)" if summary["expected_hidden"] else ""))
    for c in four:
        out.append(f"           {c['count']:>4}  {c['status']} {c['method']} {c['path']}")
    rl = summary["rate_limited"]
    out.append(f"limits:    {sum(rl.values())} rate-limited" + (f" ({_top(rl)})" if rl else ""))
    si = summary["signin_failures"]
    out.append(f"accounts:  {summary['registrations']} registered; {sum(si.values())} sign-in failures"
               + (f" ({_top(si)}; {summary['signin_failures_expected']} expected)" if si else ""))
    p = summary["payments"]
    out.append(f"payments:  {p['settled']} settled ({p['cents_settled']} cents), {p['failed']} failed")
    ws = summary["ws_rejected"]
    capped = summary.get("ws_refused_at_cap") or {}
    out.append(f"websocket: {sum(ws.values())} rejected" + (f" ({_top(ws)})" if ws else "")
               + f"; {sum(capped.values())} refused at a cap" + (f" ({_top(capped)})" if capped else "")
               + f"; {summary.get('ws_stalled_dropped', 0)} stalled readers dropped")
    ch = summary.get("signin_challenges_refused") or {}
    out.append(f"sign-in:   {ch.get('total', 0)} challenges refused")
    bg = summary.get("background_failures") or {}
    out.append(f"loops:     {sum(bg.values())} background failures" + (f" ({_top(bg)})" if bg else ""))
    b = summary.get("backups") or {}
    out.append(f"backups:   {b.get('made', 0)} made" + (f", last {b['last']}" if b.get("last") else "")
               + (f", {b['degraded']} degraded" if b.get("degraded") else ""))
    if any((iw := summary.get("inbox_writes") or {}).values()):
        out.append(f"inbox:     {iw.get('batches_retried', 0)} batch writes retried row by row, "
                   f"{iw.get('rows_lost', 0)} notices not stored")
    if summary.get("disk_events"):
        out.append("disk:      " + _top(summary["disk_events"]))
    if summary["busiest_clients"]:
        out.append("clients:   " + ", ".join(f"{c['client']} x{c['count']}" for c in summary["busiest_clients"]))
    out.append(f"verdict:   {line}")
    return "\n".join(out)
