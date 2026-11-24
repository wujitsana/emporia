#!/usr/bin/env python3
"""Check one or more relays' intention field (`field:v1`) from their public records.

    python scripts/verify_field.py https://relay.example [https://other.example ...] [--no-bls] [--no-scan]

For each relay it reads `/field/days` (every examined day) and the transparency log (`/log/entries`), and for each day:

1. checks the day's round is the first drand round published at or after 00:00 UTC of the day, and the beacon signature
   against drand's pinned key (BLS, pure Python; `--no-bls` for a relay on a test beacon);
2. (no day bit exists: each intention has its own target, below, from the signature and its own commitment);
3. checks the relay's signature on the day's tally against its key (`/health`);
4. checks every commitment is in the log, below the `cut` the signed tally names, and that the log state of that size is
   signed by the relay and dated at or before the round was published: a commitment the log took after the round (or
   after the state) does not count, and is reported if the relay served it. The relay logs the day's commitments in
   one batch after the cutoff, ordered by commitment hash; a commitment whose log time is earlier than an earlier
   entry's (a clock gone backward), or a batch out of hash order, is reported;
5. checks every opening against its logged commitment (`H("emporia:field:v1" || day || bit || nonce)`) and its token;
   an opening matches when its bit equals its own target, `H("emporia:field:v1:target" || signature || commitment) % 2`;
6. counts every logged commitment without a valid opening as a MISS, and lists it;
7. recomputes n, matches, the difference and the 95% band, and compares them with the signed tally. With the log scan
   (the default) the commitments are the log's, so a commitment the relay left out of its day, or a day it never
   tallied, is still counted (as a miss) and reported.

Then it pools the relays given by adding their recomputed figures (a target is the same everywhere; each relay's
figures start at its own start day, `GET /field`) and prints the fixed analysis's result with its sentence.

What it does not check, and says so: that one token is one operator, and that a day's operator grouping is right (the
relay's word; so is where an agent's home is: the cap of one intention a day is per relay until home receipts arrive);
the exact time a commitment entered the log is the relay's own clock, bound from above by the signed state the tally names
(a signed log state a reader kept from before the round would pin it harder); log entries are read as served (their
inclusion proofs are `/log/proof/*`).

Exit 0 when every day agrees, 1 when any does not, 2 when the check could not run (py_ecc missing, an unreachable
relay): that is not a finding about the relay.

The target, the commitment and the band are written out again below, not imported from `emporia.field`, so this script
checks the relay against the rules and not against its own code.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from emporia import beacon, identity, rand, translog

FORMULA = "field:v1"
DOMAIN = "emporia:field:v1"
TARGET_DOMAIN = "emporia:field:v1:target"
EXIT_CANNOT_CHECK = 2
INSIDE = "So far this is what chance looks like."
OUTSIDE = ("The line is outside the band. A line watched every day leaves it now and then by chance. "
           "This is not evidence of an effect.")


class BlsMissing(RuntimeError):
    """The BLS library is not installed: the beacon signatures cannot be checked. Not a finding about the relay."""


def _f(*parts: bytes | str | int) -> bytes:
    out = b""
    for p in parts:
        b = p if isinstance(p, bytes) else str(p).encode()
        out += len(b).to_bytes(4, "big") + b
    return out


def target_of(sig: bytes, commitment_hex: str) -> int:
    return int.from_bytes(hashlib.sha256(_f(TARGET_DOMAIN, sig + bytes.fromhex(commitment_hex))).digest(), "big") % 2


def commitment(day: str, bit: int, nonce: str) -> str:
    return hashlib.sha256(_f(DOMAIN, day, int(bit), nonce)).hexdigest()


def day_round(day: str) -> int:
    d = date.fromisoformat(day)
    t = datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp()
    r = int((t - rand.GENESIS) // rand.PERIOD_S) + 1
    return r if rand.GENESIS + (r - 1) * rand.PERIOD_S >= t else r + 1


def body_bytes(body: dict[str, Any]) -> bytes:
    return (body["type"] + "\n").encode() + json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def band(n: int) -> float:
    return 1.96 * math.sqrt(max(n, 0)) / 2


def summarize(days: list[tuple[str, int, int]]) -> dict[str, Any]:
    """The fixed analysis over (day, n, matches), pooled by adding (each relay's figures already start at its own
    start day)."""
    n = sum(d[1] for d in days)
    m = sum(d[2] for d in days)
    diff = m - n / 2
    inside = abs(diff) <= band(n)
    return {"n": n, "matches": m, "expected": n / 2, "difference": diff, "band": band(n), "inside": inside,
            "sentence": "Nothing has been opened yet." if n == 0 else (INSIDE if inside else OUTSIDE)}


# ── the log's commitments ─────────────────────────────────────────────────────────────────────────────

def _ts(at: str) -> float | None:
    try:
        return rand.to_ts(at) if at else None
    except ValueError:
        return None


def scan_log(get: Callable[[str], dict]) -> dict[str, dict[str, dict[str, Any]]]:
    """{day: {commitment: first log entry {index, token, logged_at, backward}}} for every `field_commitment` the log
    holds. `backward` is set when the entry's time is earlier than the latest time of any entry before it."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    start, latest = 0, 0.0
    while True:
        entries = (get(f"/log/entries?start={start}&limit=1000") or {}).get("entries") or []
        if not entries:
            return out
        for e in entries:
            rec = e["record"]
            ts = _ts(rec.get("logged_at") or "")
            if rec.get("kind") == "field_commitment":
                out.setdefault(str(rec.get("day")), {}).setdefault(str(rec.get("commitment")), {
                    "index": e["index"], "token": rec.get("token"), "logged_at": rec.get("logged_at") or "",
                    "backward": ts is not None and ts < latest})
            if ts is not None:
                latest = max(latest, ts)
        start = entries[-1]["index"] + 1


def lookup(get: Callable[[str], dict], day: str, c: str) -> dict[str, Any] | None:
    """The first log entry of one commitment, by ref."""
    entries = (get(f"/log/entries?ref=field_commitment:{c}&limit=1000") or {}).get("entries") or []
    hits = [e for e in entries if e["record"].get("kind") == "field_commitment" and e["record"].get("commitment") == c
            and str(e["record"].get("day")) == day]
    if not hits:
        return None
    e = min(hits, key=lambda x: x["index"])
    return {"index": e["index"], "token": e["record"].get("token"), "logged_at": e["record"].get("logged_at") or "",
            "backward": False}


def check_state(day: str, cut: int, round_t: float, relay_key: str, get: Callable[[str], dict]) -> list[str]:
    """The log state of size `cut`: served, signed by the relay, and dated at or before the round was published."""
    try:
        state = get(f"/log/state?size={cut}")
    except Exception as e:  # noqa: BLE001 - a missing state is a finding about this day, not a failed run
        return [f"{day}: the log state the commitments were counted below (size {cut}) is not served ({e})"]
    bad = []
    if state.get("size") != cut:
        bad.append(f"{day}: the log state served is not the size the tally names ({cut})")
    key = state.get("relay_public_key", "")
    if not identity.verify_raw(translog.state_bytes(state), state.get("signature", ""), key):
        bad.append(f"{day}: the log state's signature does not verify")
    elif key != relay_key and key not in {step.get(k) for step in get("/health").get("relay_key_history") or []
                                          for k in ("key", "old", "new")}:
        bad.append(f"{day}: the log state is signed by a key that was never this relay's")
    if (_ts(state.get("at") or "") or float("inf")) > round_t:
        bad.append(f"{day}: the log state the commitments were counted below is dated after the round was published")
    return bad


def check_no_larger_state(day: str, cut: int, round_t: float, get: Callable[[str], dict]) -> list[str]:
    """No served signed log state dated at or before the round is larger than the cut the tally names. (Only the latest
    state is listed by a relay, so this bites on a day not yet followed by a later state; the log scan catches the rest.)"""
    try:
        latest = get("/log/state")
    except Exception:  # noqa: BLE001 - no state served: nothing to compare
        return []
    if isinstance(latest, dict) and (_ts(latest.get("at") or "") or float("inf")) <= round_t and latest.get("size", 0) > cut:
        return [f"{day}: a signed log state of size {latest['size']} was dated before the round, larger than the cut "
                f"({cut}) the tally names"]
    return []


def check_commitments(row: dict[str, Any], body: dict[str, Any], relay_key: str, get: Callable[[str], dict],
                      scanned: dict[str, dict[str, Any]] | None) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """(problems, the counted commitments): those in the log below the cut the tally names, logged by the round, in one
    batch in hash order, of a log state signed by the relay at or before the round."""
    day, bad, cut = row["day"], [], body.get("cut")
    round_t = rand.round_time(day_round(day))
    served_list = row.get("commitments") or []
    served = {c["commitment"]: c for c in served_list}
    candidates = set(served) | set(scanned or {})
    if not isinstance(cut, int) or isinstance(cut, bool) or cut < 0:
        bad.append(f"{day}: the signed tally names no log size (cut) the commitments were counted below")
        cut = 0
    elif candidates and cut:
        bad += check_state(day, cut, round_t, relay_key, get)
    bad += check_no_larger_state(day, cut, round_t, get)
    if [c["commitment"] for c in served_list] != sorted(served):
        bad.append(f"{day}: the commitments are not in the order the batch was logged in (by commitment hash)")
    if [o.get("commitment") for o in row.get("openings") or []] != sorted(o.get("commitment") for o in row.get("openings") or []):
        bad.append(f"{day}: the openings are not in commitment-hash order")
    valid: dict[str, dict[str, Any]] = {}
    for c in sorted(candidates):
        entry = (scanned or {}).get(c) or (lookup(get, day, c) if c in served else None)
        if entry is None:
            bad.append(f"{day}: commitment {c[:12]} is not in the log, so it does not count")
        elif entry["index"] >= cut:
            if c in served:
                bad.append(f"{day}: commitment {c[:12]} entered the log at or after the cut ({cut}), so it does not count")
            elif scanned is not None and entry["logged_at"] and (_ts(entry["logged_at"]) or float("inf")) <= round_t:
                valid[c] = entry              # logged before the round yet above the cut: a day dropped, or a state held back
                bad.append(f"{day}: commitment {c[:12]} was logged before the round but sits at or above the cut ({cut}) "
                           "the relay named: counted as a miss")
        elif not entry["logged_at"] or (_ts(entry["logged_at"]) or 0.0) > round_t:
            bad.append(f"{day}: commitment {c[:12]} was logged after the round was published, so it does not count")
        elif entry.get("backward"):
            bad.append(f"{day}: commitment {c[:12]} is dated before an entry that precedes it in the log: its time is "
                       "not the log's order (a stepped clock can do this too), so it does not count")
        else:
            valid[c] = entry
            if scanned is not None and c not in served:
                bad.append(f"{day}: commitment {c[:12]} is in the log and the relay left it out of the day (a miss)")
            elif c in served and served[c]["token"] != entry["token"]:
                bad.append(f"{day}: commitment {c[:12]} is served under another token than the log's")
    indexes = [valid[c]["index"] for c in sorted(valid)]
    if indexes != sorted(indexes):
        bad.append(f"{day}: the commitments entered the log in an order other than their hash order (not one batch)")
    return bad, valid


# ── one day ───────────────────────────────────────────────────────────────────────────────────────────

def check_day(row: dict[str, Any], relay_id: str, relay_key: str, get: Callable[[str], dict],
              scanned: dict[str, dict[str, Any]] | None, *, bls: bool) -> dict[str, Any]:
    """Every disagreement of one served day with the rules, and the figures recomputed from the log and the openings."""
    day, bad, unopened = row["day"], [], []
    out = {"day": day, "problems": bad, "unopened": unopened, "n": 0, "matches": 0}
    try:
        sig = bytes.fromhex(row["beacon_sig"])
    except ValueError:
        bad.append(f"{day}: the beacon signature is not hex")
        return out
    if row["round"] != day_round(day):
        bad.append(f"{day}: round {row['round']} is not the first published after the day's boundary ({day_round(day)})")
    if bls and not beacon.verify(row["round"], row["beacon_sig"]):
        bad.append(f"{day}: the beacon signature does not verify against drand's key")
    tally = row.get("tally") or {}
    body = tally.get("body") or {}
    if (body.get("relay"), body.get("day"), body.get("round"), body.get("beacon_sig"),
            body.get("formula")) != (relay_id, day, row["round"], row["beacon_sig"], FORMULA):
        bad.append(f"{day}: the signed tally is not this relay's record of this day")
    if not body or not identity.verify_raw(body_bytes(body), tally.get("signature", ""), relay_key):
        bad.append(f"{day}: the relay's signature on the day's tally does not verify")
    found, valid = check_commitments(row, body, relay_key, get, scanned)
    bad += found
    opened: dict[str, int] = {}
    for o in row.get("openings") or []:
        c = o.get("commitment")
        if c not in valid:
            bad.append(f"{day}: an opening names commitment {str(c)[:12]}, which is not a counted commitment")
        elif c in opened:
            bad.append(f"{day}: commitment {c[:12]} is opened twice")
        elif o.get("bit") not in (0, 1) or isinstance(o.get("bit"), bool) or \
                commitment(day, o["bit"], str(o.get("nonce"))) != c:
            bad.append(f"{day}: the opening of {c[:12]} does not match its commitment")
        elif o.get("token") != valid[c]["token"]:
            bad.append(f"{day}: the opening of {c[:12]} names another token than the commitment's")
        else:
            opened[c] = o["bit"]
    unopened += sorted(c for c in valid if c not in opened)
    out["n"], out["matches"] = len(valid), sum(1 for c, b in opened.items() if b == target_of(sig, c))
    if body and (body.get("n"), body.get("opened"), body.get("matches")) != (out["n"], len(opened), out["matches"]):
        bad.append(f"{day}: the tally says n={body.get('n')}, opened={body.get('opened')}, matches="
                   f"{body.get('matches')}; recomputed from the log: n={out['n']}, opened={len(opened)}, "
                   f"matches={out['matches']}")
    return out


# ── one relay ─────────────────────────────────────────────────────────────────────────────────────────

def verify(get: Callable[[str], dict], *, bls: bool = True, scan: bool = True, today: str | None = None) -> dict[str, Any]:
    """Check every day one relay examined. `get(path)` returns the public JSON at `path` (query string included)."""
    if bls and not beacon.bls_available():
        raise BlsMissing(beacon.BLS_MISSING)
    health = get("/health")
    relay_id, relay_key = health["relay_id"], health["relay_public_key"]
    start = get("/field")["start_day"]
    days: list[dict[str, Any]] = []
    after = ""
    while True:
        page = get(f"/field/days?after={after}&limit=100")
        days += page["days"]
        after = page.get("next") or ""
        if not after:
            break
    scanned = scan_log(get) if scan else None
    problems: list[str] = []
    notes = ["that one token is one operator (and the operator grouping behind it) is the relay's word: it cannot be "
             "checked from outside",
             "the time a commitment entered the log is the relay's clock; log entries are read as served"]
    figures: list[tuple[str, int, int]] = []
    unopened: list[str] = []
    for row in days:
        r = check_day(row, relay_id, relay_key, get, (scanned or {}).get(row["day"], {}) if scan else None, bls=bls)
        problems += r["problems"]
        if r["day"] < start:
            continue                                          # before the relay's start day: never shown, never counted
        unopened += [f"{r['day']} {c[:12]}" for c in r["unopened"]]
        figures.append((r["day"], r["n"], r["matches"]))
    if scanned is not None:
        have = {r["day"] for r in days}
        end = today or datetime.now(UTC).date().isoformat()
        for day, cs in sorted(scanned.items()):
            if day in have or day >= end or day < start:
                continue
            problems.append(f"{day}: {len(cs)} commitment(s) are in the log and the relay filed no tally; they count as misses")
            figures.append((day, len(cs), 0))
            unopened += [f"{day} {c[:12]}" for c in sorted(cs)]
    else:
        notes.append("the log was not scanned (--no-scan): a commitment the relay left out of its days is not seen")
    return {"relay": relay_id, "ok": not problems, "days": len(days), "problems": problems, "notes": notes,
            "unopened": unopened, "figures": figures, "summary": summarize(figures)}


def show(rep: dict[str, Any], name: str) -> None:
    s = rep["summary"]
    print(f"{name}: {rep['days']} day(s) examined; n={s['n']} matches={s['matches']} expected={s['expected']:g} "
          f"difference={s['difference']:+g} band=+/-{s['band']:.2f}")
    for p in rep["problems"]:
        print(f"  - {p}")
    if rep["unopened"]:
        print(f"  unopened (counted as misses): {', '.join(rep['unopened'])}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check relays' intention field from their public records")
    ap.add_argument("relays", nargs="+", help="each relay's URL; the figures of all are pooled by adding")
    ap.add_argument("--no-bls", action="store_true", help="skip the drand BLS check (a relay on a test beacon)")
    ap.add_argument("--no-scan", action="store_true", help="do not read the whole log for commitments the relay left out")
    args = ap.parse_args(argv)
    import httpx

    reports = []
    for url in args.relays:
        def get(path: str, base: str = url) -> dict:
            r = httpx.get(base.rstrip("/") + path, timeout=60)
            r.raise_for_status()
            return r.json()
        try:
            rep = verify(get, bls=not args.no_bls, scan=not args.no_scan)
        except BlsMissing as e:
            print(str(e), file=sys.stderr)
            return EXIT_CANNOT_CHECK
        except Exception as e:  # noqa: BLE001 - an unreachable relay is not a disagreement either
            print(f"cannot check {url}: {e}", file=sys.stderr)
            return EXIT_CANNOT_CHECK
        show(rep, url)
        reports.append(rep)
    pooled = summarize([f for r in reports for f in r["figures"]])
    print(f"pooled over {len(reports)} relay(s): n={pooled['n']} matches={pooled['matches']} expected={pooled['expected']:g} "
          f"difference={pooled['difference']:+g} band=+/-{pooled['band']:.2f}")
    print(pooled["sentence"])
    for n in reports[0]["notes"]:
        print(f"  note: {n}")
    ok = all(r["ok"] for r in reports)
    print("every day agrees" if ok else "DISAGREEMENT")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
