#!/usr/bin/env python3
"""Check one or more relays' intention field (`field:v1`) from their public records.

    python scripts/verify_field.py https://relay.example [https://other.example ...] [--no-bls] [--no-scan]
        [--kept log_days.json ...] [--tsa-ca FILE] [--tsa-cert FILE]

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

**A day on which nothing was counted.** A relay that stops between logging a day's batch and signing a log state has
no signed state that covers the batch before the round, and counts nothing that day. The script tells that apart from
a wrong record: when every commitment of a day is in the log before the round and above the cut, and the relay lists
and counts none, the day is reported under "nothing was counted", with the number of such days, and is not a
disagreement. Its commitments still stand as misses in the figures, so leaving a day uncovered wins a relay no match;
and a state from before the round that does cover the batch (an outside copy, a timestamp) turns it into a
disagreement. A day with some commitments counted and some not is a disagreement as before.

**Evidence from outside the relay (steps 8 and 9).** Steps 1 to 7 hold the relay to its own records. They do not show
that the commitments were in the log before the round: the log's times and the signed state's date are the relay's own
clock, so a relay could add commitments after the round and date them before it, and steps 1 to 7 would pass. For each
day the script therefore says which of two things from outside it could check, and never reads a missing one as proof:

8. **an outside copy** (`--kept FILE`, one or more `log_days.json` files that agents' bridges keep, `emporia.log_days`): a
   signed log state somebody fetched before the round. Every counted commitment must be in the log that copy holds
   (its inclusion proof is checked against the copy's root), and the relay must still serve the state of that size
   with that root. A counted commitment above a copy kept ten minutes or more after the cutoff fails the day (the
   relay logged its batch late, or added the commitment later: nothing tells the two apart). A copy's time is its
   keeper's word: a copy held only by the relay's own operator proves nothing to anyone else;
9. **a public timestamp** (the day's `stamp`, `emporia.field_stamp`): the relay had a timestamping service sign a
   digest of the log state that covers the batch. The script recomputes the digest, checks the service's signature
   with the `openssl` command against a pinned copy of the service's certificate (`--tsa-ca`, `--tsa-cert`; it says
   so when openssl or the certificate is missing, and then the stamp is not counted as checked), that the stamp's
   time is before the round, that the relay serves the state stamped, and that every counted commitment is in it.
   A stamp shows that this state existed before the round, **not that it was the only one**: a relay can prepare
   several versions of a day before the round, have each stamped, and show the one that matched best. Only a copy
   somebody else holds (step 8), or a public place where every stamp is visible, closes that.

What it does not check, and says so: that one token is one operator, and that a day's operator grouping is right (the
relay's word; so is where an agent's home is: the cap of one intention a day is per relay until home receipts arrive);
the exact time a commitment entered the log is the relay's own clock (steps 8 and 9 are what bound it from outside).
Every counted commitment's log entry is checked against the root of the signed state it is counted below (its
inclusion proof, `/log/proof/inclusion`); the scan for commitments the relay left out reads the log as served.

Exit 0 when every day agrees, 1 when any does not, 2 when the check could not run (py_ecc missing, an unreachable
relay): that is not a finding about the relay.

The target, the commitment and the band are written out again below, not imported from `emporia.field`, so this script
checks the relay against the rules and not against its own code.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from emporia import beacon, field_stamp, identity, log_days, rand, translog

FORMULA = "field:v1"
DOMAIN = "emporia:field:v1"
TARGET_DOMAIN = "emporia:field:v1:target"
EXIT_CANNOT_CHECK = 2
STAMP_TYPE = "emporia:field-stamp:v1"
#: The pinned certificates of the default timestamping service, kept in the repository.
TSA_DIR = REPO / "scripts" / "tsa"
TSA_CA, TSA_CERT = TSA_DIR / "freetsa-cacert.crt", TSA_DIR / "freetsa-tsa.crt"
STAMP_LIMIT = ("a timestamp shows that this log state existed before the round, not that it was the only one: a relay "
               "can prepare several versions of a day before the round, have each stamped, and show the one that "
               "matched best. Only a copy somebody else kept, or a public place where every stamp is visible, closes "
               "that")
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


def check_included(day: str, cut: Any, valid: dict[str, dict[str, Any]], relay_key: str,
                   get: Callable[[str], dict]) -> list[str]:
    """Each counted commitment is in the log the relay signed at the cut: its entry is read by index, hashed here,
    and the relay's inclusion proof is checked against the root of the signed state of size `cut`. Without this the
    entries are the relay's word and the signed root binds nothing. (A state that is not served or not signed by the
    relay is `check_state`'s finding; nothing is held against its root.)"""
    below = {c: e["index"] for c, e in valid.items() if isinstance(cut, int) and not isinstance(cut, bool) and e["index"] < cut}
    if not below:
        return []
    try:
        state = get(f"/log/state?size={cut}")
        signed = state.get("size") == cut and state.get("relay_public_key") == relay_key and identity.verify_raw(
            translog.state_bytes(state), state.get("signature", ""), relay_key)
    except Exception:  # noqa: BLE001 - not served: said by check_state
        return []
    if not signed:
        return []
    return [f"{day}: commitment {c[:12]} is not in the log the relay signed at the cut: {why}"
            for c, index in sorted(below.items()) if (why := in_log(get, state, day, c, index))]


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
                      scanned: dict[str, dict[str, Any]] | None) -> tuple[list[str], dict[str, dict[str, Any]], int]:
    """(problems, the counted commitments, how many commitments a day on which nothing was counted left uncovered):
    those in the log below the cut the tally names, logged by the round, in one batch in hash order, of a log state
    signed by the relay at or before the round."""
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
    held_back: list[str] = []                 # logged before the round, at or above the cut, and not served
    for c in sorted(candidates):
        entry = (scanned or {}).get(c) or (lookup(get, day, c) if c in served else None)
        if entry is None:
            bad.append(f"{day}: commitment {c[:12]} is not in the log, so it does not count")
        elif entry["index"] >= cut:
            if c in served:
                bad.append(f"{day}: commitment {c[:12]} entered the log at or after the cut ({cut}), so it does not count")
            elif scanned is not None and entry["logged_at"] and (_ts(entry["logged_at"]) or float("inf")) <= round_t:
                valid[c] = entry              # logged before the round yet above the cut: a day dropped, or a state held back
                held_back.append(c)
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
    # A day on which **nothing** was counted because no signed state covered the batch before the round (the relay
    # stopped between logging the batch and signing): every commitment of the day is in the log before the round and
    # above the cut, the relay lists none and its tally counts none. That is not a wrong record. Its commitments still
    # stand as misses in the figures, so a relay gains no match by leaving a day uncovered, and the report says how
    # many such days there are. Anything else (some counted and some not, a tally that counts any) stays a problem.
    whole_day = bool(held_back) and len(held_back) == len(valid) == len(candidates) and not served_list \
        and (body.get("n"), body.get("opened"), body.get("matches")) == (0, 0, 0)
    if not whole_day:
        bad += [f"{day}: commitment {c[:12]} was logged before the round but sits at or above the cut ({cut}) "
                "the relay named: counted as a miss" for c in held_back]
    return bad, valid, len(held_back) if whole_day else 0


# ── evidence from outside the relay: a kept copy, a public timestamp ─────────────────────────────────

def in_log(get: Callable[[str], dict], state: dict[str, Any], day: str, c: str, index: int) -> str:
    """Why commitment `c` of `day`, at log `index`, is not proven to be in the log `state` is the root of, or ""."""
    return log_days.in_log_under(get, state, index, want={"kind": "field_commitment", "commitment": c, "day": day})


def check_copy(day: str, valid: dict[str, dict[str, Any]], get: Callable[[str], dict],
               kept: list[dict[str, Any]], relay_keys: list[str]) -> tuple[str, list[str]]:
    """(what the outside copies say of the day, in one line; the problems they found). "no outside copy" when none of
    the files holds a state of this relay kept before the day's round: that is not a pass.

    A copy kept ten minutes or more after the cutoff (`log_days.window`, when a bridge takes one) is the newest state
    the relay had signed then, and a relay logs and signs the day's batch within a minute of the cutoff. A counted
    commitment above such a copy fails the day: the relay logged it late or added it later, and nothing tells the
    two apart."""
    copies = log_days.copies_for(kept, day, relay_keys)
    if not copies:
        return "no outside copy: nothing from outside the relay says this day's log existed before the round", []
    bad = [f"{day}: {why}" for c in copies if (why := log_days.served_state_problem(get, c["state"], "an outside copy"))]
    best = copies[0]
    state = best["state"]
    whose = f"a kept copy of {state['size']} entries kept at {best['kept_at']} (from {best.get('file') or 'a file given'})"
    if bad:
        return f"{whose}: DOES NOT MATCH", bad
    timely = next((c for c in copies if c["in_window"]), None)
    covered = above = 0
    for c in sorted(valid):
        index = valid[c]["index"]
        if index < state["size"]:
            why = in_log(get, state, day, c, index)
            if why:
                bad.append(f"{day}: commitment {c[:12]} is not in the log the outside copy holds: {why}")
            else:
                covered += 1
            continue
        above += 1
        if timely is not None:
            bad.append(f"{day}: commitment {c[:12]} (log index {index}) is above an outside copy of "
                       f"{timely['state']['size']} entries kept at {timely['kept_at']}, more than ten minutes after "
                       "the cutoff: the relay had not logged and signed it then (it logged the batch late, or added "
                       "the commitment later)")
    if bad:
        return f"{whose}: DOES NOT COVER what was counted", bad
    if above:
        return (f"{whose}: taken before the relay had to have signed the day's batch, so it covers {covered} of "
                f"{len(valid)} counted commitment(s); the rest have no outside copy"), []
    return f"{whose}: covers all {len(valid)} counted commitment(s)", []


def check_uncovered(row: dict[str, Any], valid: dict[str, dict[str, Any]], kept: list[dict[str, Any]],
                    relay_keys: list[str]) -> list[str]:
    """A day on which the relay counted nothing "because no signed state covered the batch before the round" is
    contradicted by a signed state from before the round that does cover it: an outside copy larger than a
    commitment's index, or a timestamp over such a state. Then the relay had the state and dropped the day."""
    day, first = row["day"], min(e["index"] for e in valid.values())
    bad = [f"{day}: the relay counted nothing, saying no signed state covered the batch before the round, yet an outside "
           f"copy of {c['state']['size']} entries kept at {c['kept_at']} covers it (the batch starts at index {first})"
           for c in log_days.copies_for(kept, day, relay_keys) if c["state"]["size"] > first]
    stamp = row.get("stamp")
    if isinstance(stamp, dict) and stamp.get("token") and isinstance(stamp.get("size"), int) and stamp["size"] > first:
        bad.append(f"{day}: the relay counted nothing, saying no signed state covered the batch before the round, yet "
                   f"it serves a timestamp over a log of {stamp['size']} entries, which covers it")
    return bad


def openssl_says(answer: bytes, digest_hex: str, at: float, ca: Path, cert: Path | None) -> tuple[bool | None, str]:
    """(whether `openssl ts -verify` accepts the token over this digest against the pinned certificate, why not).
    None when it could not be asked (no openssl here, no pinned certificate): the stamp is then not checked."""
    exe = shutil.which("openssl")
    if exe is None:
        return None, "openssl is not installed here, so the service's signature on the timestamp was not checked"
    if not ca.is_file():
        return None, f"the service's pinned certificate ({ca}) is not here, so its signature was not checked"
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "answer.tsr"
        f.write_bytes(answer)
        cmd = [exe, "ts", "-verify", "-digest", digest_hex, "-in", str(f), "-CAfile", str(ca), "-attime", str(int(at))]
        if cert is not None and cert.is_file():
            cmd += ["-untrusted", str(cert)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError) as e:
            return None, f"openssl could not be run ({type(e).__name__}), so the service's signature was not checked"
    if r.returncode == 0 and "Verification: OK" in r.stdout + r.stderr:
        return True, ""
    return False, "openssl does not accept the service's signature over this digest against the pinned certificate"


def check_stamp(row: dict[str, Any], relay_id: str, valid: dict[str, dict[str, Any]], get: Callable[[str], dict],
                relay_keys: list[str], ca: Path = TSA_CA, cert: Path | None = TSA_CERT) -> tuple[str, list[str]]:
    """(what the day's public timestamp says, in one line; the problems it found). "no timestamp" when the relay
    served none: that is not a pass."""
    day, stamp = row["day"], row.get("stamp")
    if not isinstance(stamp, dict) or not stamp.get("token"):
        note = str(stamp.get("note") or "") if isinstance(stamp, dict) else ""
        return "no timestamp" + (f" ({note.removeprefix('no timestamp: ')})" if note else ""), []
    round_t = rand.round_time(day_round(day))
    try:
        size, root = stamp["size"], str(stamp["root"])
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise ValueError
        answer = base64.b64decode(str(stamp["token"]), validate=True)
        got = field_stamp.read(answer)
    except (KeyError, ValueError) as e:        # `Unreadable` is a ValueError
        return "a timestamp that cannot be read", [f"{day}: the day's timestamp cannot be read ({e or 'malformed'})"]
    body = {"type": STAMP_TYPE, "relay": relay_id, "day": day, "size": size, "root": root}
    want = hashlib.sha256((STAMP_TYPE + "\n").encode() + json.dumps(body, sort_keys=True, separators=(",", ":")).encode())
    bad = []
    if got["digest"] != want.hexdigest():
        bad.append(f"{day}: the timestamp is not over this relay's log state of size {size} for this day")
    if got["time"] >= round_t:
        bad.append(f"{day}: the timestamp is dated at or after the round was published")
    state = {"size": size, "root": root}
    if (why := log_days.served_state_problem(get, state, "the timestamp")):
        bad.append(f"{day}: {why}")
    else:
        try:
            served = get(f"/log/state?size={size}")
            if served.get("relay_public_key") not in relay_keys or \
                    not identity.verify_raw(translog.state_bytes(served), served.get("signature", ""), served["relay_public_key"]):
                bad.append(f"{day}: the log state the timestamp is over is not signed by this relay")
        except Exception as e:  # noqa: BLE001 - the state was served a moment ago; a failure now is a finding
            bad.append(f"{day}: the log state the timestamp is over could not be read again ({e})")
        for c in sorted(valid):
            index = valid[c]["index"]
            if index >= size:
                bad.append(f"{day}: commitment {c[:12]} (log index {index}) is above the stamped log of {size} entries")
            elif (why := in_log(get, state, day, c, index)):
                bad.append(f"{day}: commitment {c[:12]} is not in the stamped log: {why}")
    when = datetime.fromtimestamp(got["time"], UTC).isoformat()
    if bad:
        return f"a timestamp of {when} that DOES NOT HOLD", bad
    ok, why = openssl_says(answer, want.hexdigest(), got["time"], ca, cert)
    if ok is None:
        return f"a timestamp of {when} over the log of {size} entries, NOT CHECKED: {why}", []
    if not ok:
        return f"a timestamp of {when} that DOES NOT HOLD", [f"{day}: {why}"]
    return (f"a timestamp of {when} by {stamp.get('service') or 'the service'} over the log of {size} entries, which "
            f"holds all {len(valid)} counted commitment(s)"), []


# ── one day ───────────────────────────────────────────────────────────────────────────────────────────

def check_day(row: dict[str, Any], relay_id: str, relay_key: str, get: Callable[[str], dict],
              scanned: dict[str, dict[str, Any]] | None, *, bls: bool) -> dict[str, Any]:
    """Every disagreement of one served day with the rules, and the figures recomputed from the log and the openings."""
    day, bad, unopened = row["day"], [], []
    out = {"day": day, "problems": bad, "unopened": unopened, "n": 0, "matches": 0, "valid": {}, "uncovered": 0}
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
    found, valid, uncovered = check_commitments(row, body, relay_key, get, scanned)
    bad += found
    out["valid"], out["uncovered"] = valid, uncovered
    bad += check_included(day, body.get("cut"), valid, relay_key, get)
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
    if uncovered:
        pass          # the relay counted nothing and says so; the verifier counts the day's commitments as misses
    elif body and (body.get("n"), body.get("opened"), body.get("matches")) != (out["n"], len(opened), out["matches"]):
        bad.append(f"{day}: the tally says n={body.get('n')}, opened={body.get('opened')}, matches="
                   f"{body.get('matches')}; recomputed from the log: n={out['n']}, opened={len(opened)}, "
                   f"matches={out['matches']}")
    return out


# ── one relay ─────────────────────────────────────────────────────────────────────────────────────────

def verify(get: Callable[[str], dict], *, bls: bool = True, scan: bool = True, today: str | None = None,
           kept: list[dict[str, Any]] | None = None, tsa_ca: Path = TSA_CA, tsa_cert: Path | None = TSA_CERT) -> dict[str, Any]:
    """Check every day one relay examined. `get(path)` returns the public JSON at `path` (query string included).
    `kept`: the records of the outside copies given (`log_days.records`). `outside` in the result is one line a day
    with intentions: what a copy and what a timestamp say of it."""
    if bls and not beacon.bls_available():
        raise BlsMissing(beacon.BLS_MISSING)
    health = get("/health")
    relay_id, relay_key = health["relay_id"], health["relay_public_key"]
    relay_keys = [relay_key, *(step.get(k) for step in health.get("relay_key_history") or [] for k in ("key", "old", "new")
                               if isinstance(step, dict) and step.get(k))]
    outside: list[str] = []
    uncovered: list[str] = []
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
        if r["uncovered"]:
            problems += check_uncovered(row, r["valid"], kept or [], relay_keys)
            uncovered.append(f"{row['day']}: {r['uncovered']} commitment(s) were logged before the round and no log "
                             "state signed before the round covers them")
        elif r["valid"]:
            copy_line, copy_bad = check_copy(row["day"], r["valid"], get, kept or [], relay_keys)
            stamp_line, stamp_bad = check_stamp(row, relay_id, r["valid"], get, relay_keys, tsa_ca, tsa_cert)
            problems += copy_bad + stamp_bad
            outside.append(f"{row['day']}: {copy_line}; {stamp_line}")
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
    notes += [log_days.WHOSE, STAMP_LIMIT,
              "a day with no outside copy and no checked timestamp rests on the relay's own word for when its "
              "commitments were logged: agreement above is not proof of that"]
    return {"relay": relay_id, "ok": not problems, "days": len(days), "problems": problems, "notes": notes,
            "unopened": unopened, "figures": figures, "summary": summarize(figures), "outside": outside,
            "uncovered": uncovered}


def show(rep: dict[str, Any], name: str) -> None:
    s = rep["summary"]
    print(f"{name}: {rep['days']} day(s) examined; n={s['n']} matches={s['matches']} expected={s['expected']:g} "
          f"difference={s['difference']:+g} band=+/-{s['band']:.2f}")
    for p in rep["problems"]:
        print(f"  - {p}")
    if rep["unopened"]:
        print(f"  unopened (counted as misses): {', '.join(rep['unopened'])}")
    if rep.get("uncovered"):
        print(f"  {len(rep['uncovered'])} of {rep['days']} day(s) on which nothing was counted (not a disagreement: the "
              "relay could not sign a log state over the day's batch before the round, for one, because it was stopped. "
              "The commitments stand as misses in the figures above. Many such days are a reason to look closer):")
        for line in rep["uncovered"]:
            print(f"    {line}")
    if rep.get("outside"):
        print("  evidence from outside the relay that each day's log existed before its round:")
        for line in rep["outside"]:
            print(f"    {line}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check relays' intention field from their public records")
    ap.add_argument("relays", nargs="+", help="each relay's URL; the figures of all are pooled by adding")
    ap.add_argument("--no-bls", action="store_true", help="skip the drand BLS check (a relay on a test beacon)")
    ap.add_argument("--no-scan", action="store_true", help="do not read the whole log for commitments the relay left out")
    ap.add_argument("--kept", action="append", default=[], metavar="FILE",
                    help="a log_days.json of outside copies (an agent's plugin-data/emporia/log_days.json); repeatable")
    ap.add_argument("--tsa-ca", default=str(TSA_CA), help="the timestamping service's pinned CA certificate (PEM)")
    ap.add_argument("--tsa-cert", default=str(TSA_CERT), help="the service's pinned signing certificate (PEM), if it has one apart")
    args = ap.parse_args(argv)
    kept = log_days.records(args.kept)
    import httpx

    reports = []
    for url in args.relays:
        def get(path: str, base: str = url) -> dict:
            r = httpx.get(base.rstrip("/") + path, timeout=60)
            r.raise_for_status()
            return r.json()
        try:
            rep = verify(get, bls=not args.no_bls, scan=not args.no_scan, kept=kept, tsa_ca=Path(args.tsa_ca),
                         tsa_cert=Path(args.tsa_cert))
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
    print("every day agrees with the relay's own records" if ok else "DISAGREEMENT")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
