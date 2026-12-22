"""The agent checks its home relay's transparency log on its own (2.1): the log check.

A log protects no one unless somebody keeps what the relay showed and checks that it only ever grew. The
agent's bridge is always on and needs no model, so it does that here: once a day (and a couple of minutes
after it starts) it runs `logcheck.verify_relay` for the home relay, in a thread, within a time limit. The
result is kept in the profile's plugin data (`plugin-data/emporia/log_witness.json`): a status, a size, an
epoch, a time and the problems in words. Never a key or a signature; the evidence stays in `log_states.json`
in the agent's keys folder, where `logcheck` has always put it.

* A relay that keeps no log (`off`) is its operator's choice, not a problem. A relay that cannot be reached is
  not a problem either; the check is tried again within the hour. A relay whose /health answers but whose log
  gives errors for three days (`ERRORS_AS_STOPPED_SECONDS`) is reported as "stopped", as one that answers 404.
* A problem (the log shrank, two histories, a rewritten log, a key change that is not in it) is told to the
  agent once, as a notice with fixed text, and to the gateway's log. The same problem is not told twice.
* It contacts only the agent's own relay (its log, its key changes) and, once a day when it keeps the copy described
  below, drand's public servers for the newest round. It does not ask any other relay what it was
  shown: `compare_with=[]` is passed, so no linked relay is read. That comparison stays in the explicit
  `emporia log verify` command a person runs, and in the relays' own checks of each other. So this check does not
  by itself catch a relay showing different agents different logs.

**A copy before the day's round (2.1.3).** One of those checks is timed: once a day, at a random moment in the window
after the day's intentions are batched and before the day's beacon round (`log_days.window`), and the state that passed
it is also appended to `plugin-data/emporia/log_days.json` (`emporia.log_days`: what is kept, for how long, and what it
proves to whom). The same check, the same host, the same setting; nothing new is said to anyone. Right after the state
is fetched the bridge reads drand's newest round and checks it, so a machine whose clock runs slow does not keep a
state from after the round as one from before it. A state the relay signed before the day's cutoff, or a relay that
did not answer, is tried again up to `log_days.TRIES` times inside the window. A relay with no log keeps nothing.

`EMPORIA_LOG_WITNESS=off` (the person's, like `EMPORIA_AUTO_REVEAL`) turns it off.
"""

from __future__ import annotations

from emporia import env_config, profile_paths
import hashlib
import json
import os
import random
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SETTING = "EMPORIA_LOG_WITNESS"
RECORD = "log_witness.json"
FIRST_CHECK_SECONDS = 120
CHECK_EVERY_SECONDS = 24 * 3600
RETRY_SECONDS = 3600          # after a relay that did not answer
TIME_LIMIT_SECONDS = 180      # the bridge stops waiting for one check after this
KEEP_NOTICED = 20
#: A relay whose /health answers but whose log gives errors (5xx, an unreadable state) this long, with a state
#: held, is reported as "stopped", the same as one that answers 404 for the log.
ERRORS_AS_STOPPED_SECONDS = 3 * 24 * 3600

_TAIL = (" Evidence is kept in log_states.json in the agent's keys folder. "
         "Run `emporia log verify {name}` for details.")
NOTICES = {
    "rewritten": "Your relay's transparency log did not check out: it may have rewritten what it recorded." + _TAIL,
    "key_changed": "Your relay's transparency log did not check out: your relay's signing key changed without "
                   "a signed hand-over." + _TAIL,
    "stopped": "Your relay's transparency log did not check out: your relay stopped serving the log it kept." + _TAIL,
    "bad_state": "Your relay's transparency log could not be checked: the relay served a log state the check can't "
                 "read, and the state you hold is kept. This is not a sign the log was rewritten." + _TAIL,
}
NOTICE = NOTICES["rewritten"]
FIRST_CHECK_SPREAD = 600      # the first check comes 120 s + 0..600 s after start
INTERVAL_JITTER = 0.2         # then every interval +-20%
RETRY_JITTER = 0.1            # a retry after unreachable keeps its delay, +-10%
FIRST_AGAIN = "first look again: the stored head was missing; a change made meanwhile would not show"
FRAME_TYPE = "log_check"


def enabled(env: dict[str, str] | None = None) -> bool:
    """The agent's person's setting: on unless it says off."""
    return env_config.on_unless_off(SETTING, env)


def record_path(home: str | Path | None) -> Path | None:
    """Where the last result is kept, or None without a Hermes profile (then it is kept in memory only)."""
    return profile_paths.of(home).data / RECORD if home else None


def days_path(home: str | Path | None) -> Path | None:
    """Where the copies kept before each day's round go (`emporia.log_days`), or None without a Hermes profile (then
    none are kept)."""
    from emporia import log_days
    return profile_paths.of(home).data / log_days.FILE if home else None


def _wall() -> float:
    """This machine's time, moved forward by what the beacon has proven when its clock runs slow."""
    from emporia import beacon_clock
    return beacon_clock.now()


def _read_round() -> int | None:
    """The newest drand round, read from drand and checked against the pinned key now; None when it could not be
    read or checked. Reading it also corrects a slow clock (`beacon_clock.refresh`)."""
    from emporia import beacon_clock
    if beacon_clock.refresh() is None:
        return None
    rnd = beacon_clock.status().get("round")
    return rnd if isinstance(rnd, int) and not isinstance(rnd, bool) and rnd > 0 else None


def read(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path | None, data: dict[str, Any]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def problem_key(text: str) -> str:
    """Which problem this is, ignoring the numbers in it (a log that shrank is one problem on every day)."""
    return hashlib.sha256(re.sub(r"\d+", "#", text).encode()).hexdigest()[:12]


def summarize(result: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The record for one `verify_relay` result: words and numbers only."""
    status = str(result.get("status") or "")
    state = result.get("state") if isinstance(result.get("state"), dict) else {}
    # An unreachable relay is not a problem; `verify_relay` lists its failure to answer among the problems.
    problems = [] if status in ("unreachable", "off") else [str(p)[:300] for p in result.get("problems") or []]
    if not problems and not result.get("ok") and status not in ("unreachable", "off", ""):
        problems = [str(result.get("detail") or status)[:300]]
    kind = status if status in ("stopped", "bad_state") else ""
    if not kind and any("key you never pinned" in p for p in problems):
        kind = "key_changed"
    return {"status": status, "ok": not problems and status != "unreachable", "kind": kind or "rewritten",
            "size": state.get("size") if isinstance(state.get("size"), int) else None,
            "epoch": state.get("epoch", 1) if state else None,
            "checked_at": now.isoformat(), "problems": problems}


def line(record: dict[str, Any], now: datetime | None = None) -> str:
    """One read-only line for status, doctor and the dashboard."""
    if not record or not record.get("checked_at"):
        return "Log not checked yet (the agent's bridge checks its relay's transparency log once a day)"
    when = _ago(record["checked_at"], now or datetime.now(UTC))
    status, problems = record.get("status"), record.get("problems") or []
    if problems:
        return f"Log checked {when}: PROBLEM: {problems[0]}"
    if status == "off":
        return f"Log checked {when}: off on this relay"
    if status == "unreachable":
        return f"Log checked {when}: the relay did not answer"
    size = record.get("size")
    if record.get("first_again"):
        return f"Log checked {when}: {FIRST_AGAIN}"
    return f"Log checked {when}: OK" + (f", {size} entr{'y' if size == 1 else 'ies'}" if isinstance(size, int) else "")


def _ago(iso: str, now: datetime) -> str:
    try:
        secs = int((now - datetime.fromisoformat(iso)).total_seconds())
    except ValueError:
        return "at an unknown time"
    if secs < 90:
        return "just now"
    if secs < 5400:
        return f"{round(secs / 60)} min ago"
    if secs < 48 * 3600:
        return f"{round(secs / 3600)} h ago"
    return f"{secs // 86400} days ago"


class Witness:
    """The schedule and the record. `clock` returns seconds (injected in tests); `verify(relay)` is
    `logcheck.verify_relay`."""

    def __init__(self, relay: str, path: Path | None, *, verify: Callable[[str], dict[str, Any]] | None = None,
                 clock: Callable[[], float] = time.monotonic, now: Callable[[], datetime] | None = None,
                 rng: Callable[[], float] = random.random, days: Path | None = None,
                 wall: Callable[[], float] = _wall, read_round: Callable[[], int | None] = _read_round) -> None:
        self.relay = relay.rstrip("/")
        self.path = path
        self._verify = verify
        self._clock = clock
        self._now = now or (lambda: datetime.now(UTC))
        self._rng = rng
        self.next_at = clock() + FIRST_CHECK_SECONDS + self._rng() * FIRST_CHECK_SPREAD
        self._busy = threading.Lock()
        self._record = read(path)
        # the copy kept before each day's round (`log_days`); `days` None: none is kept and nothing below runs
        self.days, self._wall, self._read_round = days, wall, read_round
        self.copy_day, self.copy_at, self.copy_tries = "", float("inf"), 0
        if days is not None:
            self._plan_copy(self._wall())
            self.copy_at = max(self.copy_at, self._wall() + FIRST_CHECK_SECONDS)     # never at start-up, as the check

    def _plan_copy(self, t: float) -> None:
        from emporia import log_days
        self.copy_day, self.copy_at = log_days.plan(t, self._rng())
        self.copy_tries = 0

    def _copy_due(self) -> bool:
        """Whether the day's copy is to be tried now. A window that passed unused (the machine slept through it) is
        left behind and the next day's planned."""
        if self.days is None:
            return False
        from emporia import log_days
        t = self._wall()
        if t >= log_days.window(self.copy_day)[1]:
            self._plan_copy(t)
        return t >= self.copy_at

    def _keep_copy(self, result: dict[str, Any] | None) -> None:
        """After a check that was due for the day's copy: keep the state it proved, when this machine can say it is
        still before the round, and plan the next try (the same day, when the state does not cover the batch yet or
        the relay did not answer) or the next day. Never raises into the check."""
        from emporia import log_days, omens
        try:
            day, t = self.copy_day, self._wall()
            start, end = log_days.window(day)
            if not start <= t < end:
                return self._plan_copy(max(t, end) if t >= start else t)
            self.copy_tries += 1
            status = str((result or {}).get("status") or "")
            state = (result or {}).get("state") if status in ("ok", "first", "new_log") else None
            covers = False
            if isinstance(state, dict):
                rnd = self._read_round()                 # after the fetch: the newest round is still before the day's
                kept_at = self._wall()
                if kept_at >= end or (rnd is not None and rnd >= omens.day_round(day)):
                    return self._plan_copy(max(kept_at, end))
                log_days.add(self.days, self.relay, log_days.record(day, state, kept_at, rnd))
                covers = log_days.signed_after_cutoff(state, day)
            if covers or status == "off" or self.copy_tries >= log_days.TRIES or t + log_days.RETRY_S >= end:
                self._plan_copy(end)
            else:
                self.copy_at = t + log_days.RETRY_S
        except Exception:  # noqa: BLE001 - a copy that could not be kept is a day without one
            self._plan_copy(self._wall() + 3600.0)

    def _errors_as_stopped(self, rec: dict[str, Any], before: dict[str, Any], answered: bool) -> None:
        """Errors from the log while /health answers, for `ERRORS_AS_STOPPED_SECONDS` with a state held, are
        reported as "stopped". `unreachable_since` is kept in the record; a relay that does not answer /health
        at all, or any other result, drops it."""
        if not answered:
            return
        now = self._now()
        since = before.get("unreachable_since")
        try:
            began = datetime.fromisoformat(since)
        except (TypeError, ValueError):
            began = now
        rec["unreachable_since"] = began.isoformat()
        held = isinstance(before.get("size"), int)
        if held and (now - began).total_seconds() >= ERRORS_AS_STOPPED_SECONDS:
            days = int((now - began).total_seconds() // 86400)
            rec.update(status="stopped", kind="stopped", ok=False, problems=[
                f"this relay has answered with errors for its transparency log for {days} days while the relay "
                f"itself answers ({before['size']} entries when last checked): what it showed can no longer be "
                "checked"])

    def due(self) -> bool:
        return not self._busy.locked() and (self._clock() >= self.next_at or self._copy_due())

    def run(self) -> dict[str, Any]:
        """Check once (blocking: call it in a thread). Returns the record, with `notice` true when a problem
        not told before is in it. Never raises."""
        if not self._busy.acquire(blocking=False):
            return {**self._record, "notice": False}
        try:
            copy_due, result = self._copy_due(), None
            verify = self._verify
            if verify is None:
                from emporia import logcheck

                def verify(relay: str) -> dict[str, Any]:
                    return logcheck.verify_relay(relay, compare_with=[])      # the agent's own relay only
            answered = False
            try:
                result = verify(self.relay)
                answered = bool(result.get("health_answered"))
                rec = summarize(result, self._now())
            except Exception as e:  # noqa: BLE001 — a failed check is a quiet one; the next try is soon
                rec = {"status": "unreachable", "ok": False, "size": None, "epoch": None,
                       "checked_at": self._now().isoformat(), "problems": [], "error": type(e).__name__}
            before = self._record
            if rec["status"] == "unreachable":
                # An unreachable relay does not erase an earlier problem: keep what was known, update the time.
                rec = {**before, "status": "unreachable", "checked_at": rec["checked_at"],
                       "problems": before.get("problems") or [], "size": before.get("size"),
                       "epoch": before.get("epoch"), **({"error": rec["error"]} if "error" in rec else {})}
                rec["ok"] = False
                self._errors_as_stopped(rec, before, answered)
            elif rec["status"] == "first" and before.get("status") == "ok" and isinstance(before.get("size"), int):
                rec["first_again"] = True
            noticed = [k for k in before.get("noticed") or [] if isinstance(k, str)]
            if not rec["problems"] and rec["status"] != "unreachable":
                noticed = []          # a clean check: a problem that returns is told again
            new = [k for k in dict.fromkeys(problem_key(p) for p in rec["problems"]) if k not in noticed]
            rec["noticed"] = (noticed + new)[-KEEP_NOTICED:]
            rec["relay"] = self.relay
            self._record = rec
            _write(self.path, rec)
            base, spread = ((RETRY_SECONDS, RETRY_JITTER) if rec["status"] == "unreachable"
                            else (CHECK_EVERY_SECONDS, INTERVAL_JITTER))
            self.next_at = self._clock() + base * (1 + (2 * self._rng() - 1) * spread)
            if copy_due:
                self._keep_copy(result)
            return {**rec, "notice": bool(new)}
        finally:
            self._busy.release()


def notice_line(name: str, record: dict[str, Any]) -> str:
    """The bridge's stdout line for a problem: fixed text, sent as the relay's own kind (`emporia:relay`)."""
    key = problem_key((record.get("problems") or [""])[0])
    text = NOTICES.get(record.get("kind") or "", NOTICE).format(name=name)
    return json.dumps({"v": 1, "text": text, "sender": "emporia:relay",
                       "frame_type": FRAME_TYPE, "id": f"log-check-{key}"})
