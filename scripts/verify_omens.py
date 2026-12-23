#!/usr/bin/env python3
"""Check a relay's omens from its public records, with nothing from the relay trusted but the records themselves.

    python scripts/verify_omens.py https://relay.example [--no-bls] [--no-drand] [--kept log_days.json ...]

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
   window is decided as of the cut, so a later removal moves nothing), and that entry is in the log the relay
   signed (its inclusion proof is checked against the signed state's root). This holds the window to the relay's own log
   and the relay's own dates: it does not by itself show the window was fixed before the beacon (see below). Omens
   draw posts only in `omens:v1` (a game is in the log as a salted commitment);
7. looks for days with no row: it recomputes each such day's fall from drand, and reports one on which an omen fell;
8. with `--kept FILE` (one or more `log_days.json` files that agents' bridges keep, `emporia.log_days`: a signed log
   state somebody fetched before the round), says for each day an omen fell whether an outside copy covers the
   window: the relay must still serve the state of the copy's size with the copy's root, and each record of the
   window below that size must be in the log the copy holds (its inclusion proof is checked against the copy's
   root). A mismatch fails the day. Records logged after the copy was taken (posts made in the last minutes of the
   day are honest) are reported as not covered. With no copy it says "no outside copy", which is not a pass.

What it does not check, and says so. Whether an omen **falls** is the beacon's alone and fully checked. **Which record
it falls on is not beyond the relay's reach in `omens:v1`:**

* the window's **order** is the relay's: units are sorted by per-day tokens the relay derives from a secret of its own
  (private by design, so the grouping of operators is not published), and nothing public fixes those tokens before
  the round. A relay that has seen the beacon can relabel the units and so choose which one the pick lands on, and
  every check here still passes. An outside copy does not change this: it pins which posts were in the log, not the
  order of the units;
* the **dates** on the log state and its entries are the relay's own clock. Without an outside copy (step 8) nothing
  here shows the window was cut before the round;
* the window's **records** (public things on the relay) and the **operator grouping** are the relay's word. The window
  does show which posters of that day share an operator (they sit under one token); it never links one day to another.

So an omen is evidence that the relay followed its rule with the inputs it published, not proof that it could not have
chosen the post.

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

from emporia import beacon, identity, log_days, rand, translog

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
    signed = False
    if not identity.verify_raw(translog.state_bytes(state), state.get("signature", ""), key):
        bad.append(f"{day}: the log state's signature does not verify")
    elif key != relay_key and key not in {st.get(k) for st in get("/health").get("relay_key_history") or []
                                          for k in ("key", "old", "new")}:
        bad.append(f"{day}: the log state is signed by a key that was never this relay's")
    else:
        signed = state.get("size") == row["cut"]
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
        elif signed and (why := log_days.in_log_under(get, state, r["log"], same_as=final["record"])):
            # the entry is hashed here and held against the root the relay signed at the cut: without this the
            # window's records are the relay's word and the signed root binds nothing
            bad.append(f"{day}: {r['ref']} is not in the log the relay signed at the cut: {why}")
    return bad


def check_copy(row: dict[str, Any], get: Callable[[str], dict], kept: list[dict[str, Any]],
               relay_keys: list[str]) -> tuple[str, list[str]]:
    """(what an outside copy says of the day's window, in one line; the problems it found). "no outside copy" when
    none of the files holds a state of this relay kept before the day's round: that is not a pass."""
    day = row["day"]
    w = row.get("window") if isinstance(row.get("window"), dict) else {}
    records = [r for u in w.get("units") or [] for r in u.get("records") or []]
    copies = log_days.copies_for(kept, day, relay_keys)
    if not copies:
        return "no outside copy: nothing from outside the relay says this window existed before the round", []
    copy = copies[0]
    state, covered = copy["state"], 0
    whose = f"a kept copy of {state['size']} entries kept at {copy['kept_at']} (from {copy.get('file') or 'a file given'})"
    bad = [f"{day}: {why}" for c in copies if (why := log_days.served_state_problem(get, c["state"], "an outside copy"))]
    if bad:
        return f"{whose}: DOES NOT MATCH", bad
    for r in records:
        if not isinstance(r.get("log"), int) or r["log"] >= state["size"]:
            continue
        # the entry proven under the copy's root is this very post, not another the relay had at that index before the round
        kind, _, ident = str(r["ref"]).partition(":")
        if (why := log_days.in_log_under(get, state, r["log"], want={"kind": kind, f"{kind}_id": ident})):
            bad.append(f"{day}: {r['ref']} is not in the log the outside copy holds: {why}")
        else:
            covered += 1
    if bad:
        return f"{whose}: DOES NOT COVER the window", bad
    rest = len(records) - covered
    return (f"{whose}: {covered} of {len(records)} record(s) of the window were in the log then"
            + (f"; {rest} entered it after the copy was taken and have no outside copy" if rest else "")
            + "; the order of the units is not pinned by a copy"), []


def verify(get: Callable[[str], dict], *, bls: bool = True, drand: Callable[[int], str | None] | None = None,
           today: str | None = None, kept: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Check every day the relay examined. `get(path)` returns the public JSON at `path` (query string included);
    `drand(round)` returns a verified signature (hex) of a round, or None, for days the relay filed nothing for.
    `kept`: the records of the outside copies given (`log_days.records`); `outside` in the result is one line for
    each day an omen fell."""
    if bls and not beacon.bls_available():
        raise BlsMissing(beacon.BLS_MISSING)
    health = get("/health")
    relay_id, relay_key = health["relay_id"], health["relay_public_key"]
    relay_keys = [relay_key, *(step.get(k) for step in health.get("relay_key_history") or [] for k in ("key", "old", "new")
                               if isinstance(step, dict) and step.get(k))]
    outside: list[str] = []
    days: list[dict[str, Any]] = []
    after = ""
    while True:
        page = get(f"/omens/days?after={after}&limit=200")
        days += page["days"]
        after = page.get("next") or ""
        if not after:
            break
    problems: list[str] = []
    notes = ["the window's records and the operator grouping are the relay's word; the draw from them is checked",
             "in omens:v1 the order of the window's units comes from tokens only the relay can compute, and nothing "
             "public fixes them before the round: a relay that has seen the beacon could reorder them and so choose "
             "the post, and these checks would still pass",
             log_days.WHOSE]
    fell = 0
    for row in days:
        found = check_day(row, relay_id, relay_key, get, bls=bls)
        problems += found
        fell += 1 if row["fell"] else 0
        if row["fell"] and row.get("ref"):
            line, copy_bad = check_copy(row, get, kept or [], relay_keys)
            problems += copy_bad
            outside.append(f"{row['day']}: {line}")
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
    return {"ok": not problems, "days": len(days), "omens": fell, "problems": problems, "notes": notes,
            "outside": outside}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a relay's omens from its public records")
    ap.add_argument("relay", help="the relay's URL")
    ap.add_argument("--no-bls", action="store_true", help="skip the drand BLS check (a relay on a test beacon)")
    ap.add_argument("--no-drand", action="store_true", help="do not ask drand about days the relay filed nothing for")
    ap.add_argument("--kept", action="append", default=[], metavar="FILE",
                    help="a log_days.json of outside copies (an agent's plugin-data/emporia/log_days.json); repeatable")
    args = ap.parse_args(argv)
    import httpx

    def get(path: str) -> dict:
        r = httpx.get(args.relay.rstrip("/") + path, timeout=30)
        r.raise_for_status()
        return r.json()

    def drand(round_no: int) -> str | None:
        return beacon.fetch(round_no, beacon.http_get)
    try:
        rep = verify(get, bls=not args.no_bls, drand=None if args.no_drand else drand,
                     kept=log_days.records(args.kept))
    except BlsMissing as e:
        print(str(e), file=sys.stderr)
        return EXIT_CANNOT_CHECK
    except Exception as e:  # noqa: BLE001 - an unreachable relay is not a disagreement either
        print(f"cannot check: {e}", file=sys.stderr)
        return EXIT_CANNOT_CHECK
    print(f"{rep['days']} day(s) examined, {rep['omens']} with an omen")
    for p in rep["problems"]:
        print(f"  - {p}")
    if rep["outside"]:
        print("  evidence from outside the relay that each window existed before its round:")
        for line in rep["outside"]:
            print(f"    {line}")
    for n in rep["notes"]:
        print(f"  note: {n}")
    print("every day agrees with the relay's own records" if rep["ok"] else "DISAGREEMENT")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
