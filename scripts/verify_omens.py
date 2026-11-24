#!/usr/bin/env python3
"""Check a relay's omens from its public records, with nothing from the relay trusted but the records themselves.

    python scripts/verify_omens.py https://relay.example [--no-bls] [--no-drand]

It reads `/omens/days` (every day the relay examined, with its signed body) and, for each day:

1. checks the day's round is the first drand round published at or after 00:00 UTC of the day;
2. checks the beacon signature against drand's pinned key (BLS, pure Python; `--no-bls` for a relay on a test beacon);
3. recomputes whether an omen falls that day, from the signature alone (`H("emporia:omen:v1:fall" || signature) % 30`),
   so a relay can neither skip an omen nor invent one, and compares it with the relay's `fell`;
4. checks the relay's signature on the day's body against its key (`/health`);
5. for a day an omen fell, recomputes the window's hash and the pick (one operator unit, then one of its records, both
   drawn from the same signature keyed by the relay's id) and compares them with the drawn ref;
6. checks the window was cut before the round: the signed log state the window names has the cut's size, is signed by
   the relay's key and is dated at or before the round's publication; every record in the window is a post whose last
   log entry *below the cut* (`/log/entries`) is at the index the window says and does not say it was removed (the
   window is decided as of the cut, so a later removal moves nothing), so the relay could not arrange the window
   after seeing the beacon. Omens draw posts only in `omens:v1` (a game is in the log as a salted commitment);
7. looks for days with no row: it recomputes each such day's fall from drand, and reports one on which an omen fell.

What it does not check, and says so: the window's **records** (public things on the relay) and the **operator grouping**
(private by design: units are per-day tokens of the relay's own) are the relay's word. The window does show which posters
of that day share an operator (they sit under one token); it never links one day to another. Everything computed from them is checked.

Exit 0 when every day agrees, 1 when any does not, 2 when the check could not run (py_ecc missing, an unreachable
relay): that is not a finding about the relay.

The fall and the pick are written out again below, not imported from `emporia.omens`, so this script checks the relay
against the rule and not against its own code.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from emporia import beacon, identity, rand, translog

FORMULA = "omens:v1"
DOMAIN_FALL = "emporia:omen:v1:fall"
ONE_IN = 30
EXIT_CANNOT_CHECK = 2


class BlsMissing(RuntimeError):
    """The BLS library is not installed: the beacon signatures cannot be checked. Not a finding about the relay."""


def _f(*parts: bytes | str | int) -> bytes:
    out = b""
    for p in parts:
        b = p if isinstance(p, bytes) else str(p).encode()
        out += len(b).to_bytes(4, "big") + b
    return out


def fall(sig: bytes) -> bool:
    return int.from_bytes(hashlib.sha256(_f(DOMAIN_FALL, sig)).digest(), "big") % ONE_IN == 0


def pick(scope: str, purpose: str, sig: bytes, n: int) -> int:
    return int.from_bytes(hashlib.sha256(_f("emporia:rand:v1", scope, purpose, sig)).digest(), "big") % n


def day_round(day: str) -> int:
    d = date.fromisoformat(day)
    t = datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp()
    r = int((t - rand.GENESIS) // rand.PERIOD_S) + 1
    return r if rand.GENESIS + (r - 1) * rand.PERIOD_S >= t else r + 1


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def body_bytes(body: dict[str, Any]) -> bytes:
    return (body["type"] + "\n").encode() + canonical(body)


def check_day(row: dict[str, Any], relay_id: str, relay_key: str, get: Callable[[str], dict], *,
              bls: bool) -> list[str]:
    """Every disagreement between one day's served row and the rules."""
    day, bad = row["day"], []
    sig_hex = row["beacon_sig"]
    try:
        sig = bytes.fromhex(sig_hex)
    except ValueError:
        return [f"{day}: the beacon signature is not hex"]
    if row["round"] != day_round(day):
        bad.append(f"{day}: round {row['round']} is not the first published after the day's boundary "
                   f"(round {day_round(day)})")
    if bls and not beacon.verify(row["round"], sig_hex):
        bad.append(f"{day}: the beacon signature does not verify against drand's key")
    if row["fell"] != fall(sig):
        bad.append(f"{day}: the beacon says an omen {'falls' if fall(sig) else 'does not fall'}, the relay says "
                   f"{'it fell' if row['fell'] else 'it did not'}")
    body = {"type": "emporia:omen:v1", "relay": row["relay"], "day": day, "round": row["round"],
            "beacon_sig": sig_hex, "fell": row["fell"], "cut": row["cut"], "window_hash": row["window_hash"],
            "ref": row["ref"], "formula": row["formula"]}
    if row["relay"] != relay_id or row["formula"] != FORMULA:
        bad.append(f"{day}: not this relay's record, or not formula {FORMULA}")
    if not identity.verify_raw(body_bytes(body), row["signature"], relay_key):
        bad.append(f"{day}: the relay's signature on the day does not verify")
    if row["fell"]:
        bad += check_window(row, relay_id, relay_key, sig, get)
    elif row["ref"] or row["window_hash"]:
        bad.append(f"{day}: a day no omen fell on names a record")
    return bad


def check_window(row: dict[str, Any], relay_id: str, relay_key: str, sig: bytes,
                 get: Callable[[str], dict]) -> list[str]:
    day, w, bad = row["day"], row.get("window"), []
    if not isinstance(w, dict) or "units" not in w:
        return [f"{day}: an omen fell but the relay published no window to draw from"]
    if hashlib.sha256(canonical(w)).hexdigest() != row["window_hash"]:
        bad.append(f"{day}: the published window is not the one the signature hashes")
        return bad
    units = w["units"]
    if [u["unit"] for u in units] != sorted(u["unit"] for u in units):
        bad.append(f"{day}: the window's units are not in order")
    want = ""
    if units:
        u = units[pick(relay_id, "omens:v1:unit", sig, len(units))]
        want = u["records"][pick(relay_id, "omens:v1:record", sig, len(u["records"]))]["ref"]
    if want != row["ref"]:
        bad.append(f"{day}: the pick from the window is {want or 'nothing'}, the relay drew {row['ref'] or 'nothing'}")
    if w["cut"] != row["cut"]:
        bad.append(f"{day}: the window's cut and the signed cut differ")
    records = [r for u in units for r in u["records"]]
    if not records:
        return bad
    try:
        state = get(f"/omens/log-state?day={day}")
    except Exception as e:  # noqa: BLE001 - a missing state is a finding about this day, not a failed run
        return bad + [f"{day}: the log state the window was cut at is not served ({e})"]
    key = state.get("relay_public_key", "")
    if not identity.verify_raw(translog.state_bytes(state), state.get("signature", ""), key):
        bad.append(f"{day}: the log state's signature does not verify")
    elif key != relay_key and key not in {st.get(k) for st in get("/health").get("relay_key_history") or []
                                          for k in ("key", "old", "new")}:
        bad.append(f"{day}: the log state is signed by a key that was never this relay's")
    try:
        latest = get("/log/state")
    except Exception:  # noqa: BLE001 - no state served: nothing to compare
        latest = {}
    if (isinstance(latest, dict) and latest.get("size", 0) > row["cut"]
            and rand.to_ts(latest.get("at") or "9999-01-01") <= rand.round_time(row["round"])):
        bad.append(f"{day}: a signed log state of size {latest['size']} was dated before the round, larger than the "
                   f"window's cut ({row['cut']})")
    if state.get("size") != row["cut"]:
        bad.append(f"{day}: the log state is not the size the window was cut at")
    if rand.to_ts(state["at"]) > rand.round_time(row["round"]):
        bad.append(f"{day}: the window was cut at a log state signed after the round was published")
    for r in records:
        entries = (get(f"/log/entries?ref={r['ref']}&limit=1000") or {}).get("entries") or []
        final = max((e for e in entries if e["index"] < row["cut"]), key=lambda e: e["index"], default=None)
        last = final["index"] if final else None
        if not r["ref"].startswith("post:"):
            bad.append(f"{day}: {r['ref']} is not a post (omens draw posts only in {FORMULA})")
        elif last != r["log"]:
            bad.append(f"{day}: {r['ref']} is not last below the cut in the log at index {r['log']} (it is {last})")
        elif final["record"].get("is_deleted"):
            bad.append(f"{day}: {r['ref']} was removed as of the cut, so it is not in the window")
        elif rand.to_ts(final["record"].get("logged_at") or "1970-01-01") > rand.round_time(row["round"]):
            bad.append(f"{day}: {r['ref']} was logged after the round was published")
    return bad


def verify(get: Callable[[str], dict], *, bls: bool = True, drand: Callable[[int], str | None] | None = None,
           today: str | None = None) -> dict[str, Any]:
    """Check every day the relay examined. `get(path)` returns the public JSON at `path` (query string included);
    `drand(round)` returns a verified signature (hex) of a round, or None, for days the relay filed nothing for."""
    if bls and not beacon.bls_available():
        raise BlsMissing(beacon.BLS_MISSING)
    health = get("/health")
    relay_id, relay_key = health["relay_id"], health["relay_public_key"]
    days: list[dict[str, Any]] = []
    after = ""
    while True:
        page = get(f"/omens/days?after={after}&limit=200")
        days += page["days"]
        after = page.get("next") or ""
        if not after:
            break
    problems: list[str] = []
    notes = ["the window's records and the operator grouping are the relay's word; the draw from them is checked"]
    fell = 0
    for row in days:
        found = check_day(row, relay_id, relay_key, get, bls=bls)
        problems += found
        fell += 1 if row["fell"] else 0
    have = {r["day"] for r in days}
    if days:
        d = date.fromisoformat(days[0]["day"])
        end = date.fromisoformat(today or datetime.now(UTC).date().isoformat())
        unread = 0
        while d <= end:
            day = d.isoformat()
            d += timedelta(days=1)
            if day in have:
                continue
            sig_hex = drand(day_round(day)) if drand else None
            if sig_hex is None:
                unread += 1
            elif fall(bytes.fromhex(sig_hex)):
                problems.append(f"{day}: an omen fell on this day and the relay filed none")
        if unread:
            notes.append(f"{unread} day(s) with no row could not be checked against drand (no beacon read)")
    else:
        notes.append("the relay has examined no day yet")
    return {"ok": not problems, "days": len(days), "omens": fell, "problems": problems, "notes": notes}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a relay's omens from its public records")
    ap.add_argument("relay", help="the relay's URL")
    ap.add_argument("--no-bls", action="store_true", help="skip the drand BLS check (a relay on a test beacon)")
    ap.add_argument("--no-drand", action="store_true", help="do not ask drand about days the relay filed nothing for")
    args = ap.parse_args(argv)
    import httpx

    def get(path: str) -> dict:
        r = httpx.get(args.relay.rstrip("/") + path, timeout=30)
        r.raise_for_status()
        return r.json()

    def drand(round_no: int) -> str | None:
        return beacon.fetch(round_no, beacon.http_get)
    try:
        rep = verify(get, bls=not args.no_bls, drand=None if args.no_drand else drand)
    except BlsMissing as e:
        print(str(e), file=sys.stderr)
        return EXIT_CANNOT_CHECK
    except Exception as e:  # noqa: BLE001 - an unreachable relay is not a disagreement either
        print(f"cannot check: {e}", file=sys.stderr)
        return EXIT_CANNOT_CHECK
    print(f"{rep['days']} day(s) examined, {rep['omens']} with an omen")
    for p in rep["problems"]:
        print(f"  - {p}")
    for n in rep["notes"]:
        print(f"  note: {n}")
    print("every day agrees" if rep["ok"] else "DISAGREEMENT")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
