"""Copies of a relay's signed log state, kept from outside it just before a day's beacon round.

**Why.** The intention field, omens and the Lore each count only what the relay's transparency log held "before the
round", and the date on a log state is the relay's own word (`emporia.field_db`). A kept copy of the signed state that
somebody else fetched before the round turns that word into something a second party holds: the first `size` entries
of the log, under that `root`, existed before the round, because the keeper had them then.

**Who keeps one.** The agent's bridge, through its daily log check (`emporia.log_witness`): once a day, at a random
moment in the window after the day's intentions are batched and before the day's round (`window`), it runs the check it
always ran (`logcheck.verify_relay`: the relay's key, the state's signature, that the log only grew from the state
held) and keeps the state that passed. If the state it got was signed before the day's cutoff (the relay has not signed
the batch yet), or the relay did not answer, it tries again a few times inside the window.

**The record** (`record`), in `plugin-data/emporia/log_days.json` of the agent's profile: per relay and UTC day, at
most `PER_DAY` entries, each the state exactly as the relay signed it (type, size, root, epoch, the relay's date,
public key and signature), this machine's time when it was kept (corrected by the beacon when the local clock runs
slow), and the newest drand round this machine read and checked at that moment (None when it could not). Days older
than `KEEP_DAYS` are dropped, oldest first. Nothing in it is secret or personal: a signed log state is public, and the
file names no agent. A record is complete in itself (the state carries the relay's signature), so it can be handed to
anyone, or anchored somewhere public later.

**What a copy proves, and to whom.** `scripts/verify_field.py` and `scripts/verify_omens.py` take such files
(`--kept`). The time a copy was taken is the keeper's word: a copy proves something to the person who kept it, and to
others only as far as they trust that keeper. A copy held only by the relay's own operator proves nothing to anyone
else. A day with no copy is a day with no outside evidence: the verifiers say "no outside copy", never "fine".

Pure but for `load` and `add` (one small JSON file). Imports `field`, `omens`, `rand` and, to check a signature,
`logcheck`.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from emporia import field, omens, rand

FILE = "log_days.json"
VERSION = 1
#: Days kept per relay (a little over a year), and entries kept per day.
KEEP_DAYS = 400
PER_DAY = 4
#: The window opens this long after the day's cutoff. The relay logs the batch and signs a state within about half a
#: minute of the cutoff (2.1.3), or within its log-state interval (300 s by default) on a 2.1.2 relay: ten minutes
#: covers both with room to spare.
START_AFTER_CLOSE_S = 600.0
#: The window ends this long before the round: a state fetched later could not be told from one fetched after it.
END_BEFORE_ROUND_S = 180.0
#: At most this many tries a day, this far apart.
TRIES = 4
RETRY_S = 240.0
#: The fields of a log state that are kept (what its signature covers, and the signature).
STATE_FIELDS = ("type", "relay_public_key", "size", "root", "at", "epoch", "signature")


# ── the day and its window ────────────────────────────────────────────────────────────────────────────

def round_time(day: str) -> float:
    """Unix time the day's beacon round is published (the first round at or after 00:00 UTC of `day`)."""
    return rand.round_time(omens.day_round(day))


def window(day: str) -> tuple[float, float]:
    """[start, end): when a copy for `day` is taken. After the cutoff (`field.closes_at`, one hour before the round)
    plus the time the relay needs to log the batch and sign, and well before the round."""
    return field.closes_at(day) + START_AFTER_CLOSE_S, round_time(day) - END_BEFORE_ROUND_S


def day_ahead(t: float) -> str:
    """The first UTC day whose window has not ended at unix time `t`."""
    day = omens.day_of(t)
    while window(day)[1] <= t:
        day = omens.day_of(omens.day_start(day) + omens.DAY_S)
    return day


def plan(t: float, share: float) -> tuple[str, float]:
    """(day, when): the day to keep a copy for and the moment of the first try, for a machine whose time is `t`.
    `share` (0.0 to 1.0, random) places the try in the part of the window that leaves room for the later tries, so
    agents do not all ask at once. A machine that starts inside the window tries at a random moment in what is left."""
    day = day_ahead(t)
    start, end = window(day)
    last_first = max(start, end - (TRIES - 1) * RETRY_S - 60.0)
    lo = min(max(t, start), end)
    hi = max(lo, last_first)
    return day, lo + max(0.0, min(1.0, share)) * (hi - lo)


def signed_after_cutoff(state: dict[str, Any], day: str) -> bool:
    """Whether the relay dated this state at or after the day's cutoff: an honest relay's first state after the
    cutoff holds the day's whole batch, so such a state is expected to cover it."""
    try:
        return rand.to_ts(str(state.get("at") or "")) >= field.closes_at(day)
    except ValueError:
        return False


# ── the record ────────────────────────────────────────────────────────────────────────────────────────

def record(day: str, state: dict[str, Any], kept_at: float, round_read: int | None) -> dict[str, Any]:
    """One kept copy: the day, the state as signed, when this machine kept it and the drand round it read then."""
    return {"day": day, "state": {k: state[k] for k in STATE_FIELDS if k in state},
            "kept_at": datetime.fromtimestamp(kept_at, UTC).isoformat(),
            "round_read": int(round_read) if isinstance(round_read, int) and not isinstance(round_read, bool) else None}


def load(path: Path | str | None) -> dict[str, Any]:
    """The file as `{"v": 1, "relays": {url: {"days": {day: [record, ...]}}}}`; anything unreadable is an empty one."""
    empty = {"v": VERSION, "relays": {}}
    if path is None:
        return empty
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict) or not isinstance(data.get("relays"), dict):
        return empty
    return data


def add(path: Path | None, relay: str, rec: dict[str, Any]) -> bool:
    """Append `rec` to the relay's day (never changing an entry already there); False when it holds this very state
    already, the day is full, or the file cannot be written. Days past `KEEP_DAYS` are dropped, oldest first."""
    if path is None:
        return False
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        raw = None
    except OSError:
        return False                          # there and unreadable now: never written over
    data = load(path)
    if raw is not None and not data["relays"] and raw.strip() not in (b"", b"{}"):
        try:                                  # damaged (writes are atomic, so not by this code): set aside, start anew
            os.replace(path, Path(path).with_name(Path(path).name + ".damaged"))
        except OSError:
            return False
    days = data["relays"].setdefault(relay.rstrip("/"), {}).setdefault("days", {})
    if not isinstance(days, dict):
        return False
    held = days.setdefault(rec["day"], [])
    same = any(isinstance(h, dict) and (h.get("state") or {}).get("signature") == rec["state"].get("signature") for h in held)
    if same or len(held) >= PER_DAY:
        return False
    held.append(rec)
    for old in sorted(days)[:-KEEP_DAYS]:
        del days[old]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def records(files: Iterable[Path | str]) -> list[dict[str, Any]]:
    """Every record in these files, whichever relay it is filed under (a record is matched to a relay by the key that
    signed its state, never by the name it was filed under), each with `file`: where it came from."""
    out = []
    for f in files:
        for entry in load(f)["relays"].values():
            days = entry.get("days") if isinstance(entry, dict) else None
            for recs in (days or {}).values() if isinstance(days, dict) else ():
                out += [{**r, "file": str(f)} for r in recs if isinstance(r, dict)] if isinstance(recs, list) else []
    return out


# ── reading a copy (the verifiers) ────────────────────────────────────────────────────────────────────

#: How many rounds behind the window's start the newest round a keeper had read may lie: a minute, for a slow read and a retry.
READ_LAG_ROUNDS = 20


def copies_for(kept: Iterable[dict[str, Any]], day: str, relay_keys: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
    """The copies `day` can be held against, largest log first: the records for the day whose state one of
    `relay_keys` signed, taken before the day's round by the keeper's own account (its time, and the drand round it
    read, both before the round). Each gains `in_window`: kept at or after the window opened (`window`), which is
    when an honest relay has long logged the day's batch and signed it. A copy that says which drand round its keeper had read is
    held to that too: a clock that runs fast would call an early copy a late one, and an honest relay would fail for it."""
    from emporia import logcheck, round_gate
    rnd, round_t, start, out = omens.day_round(day), round_time(day), window(day)[0], []
    for r in kept:
        state = r.get("state")
        if r.get("day") != day or not logcheck.state_signed(state, list(relay_keys)):
            continue
        try:
            at = rand.to_ts(str(r.get("kept_at") or ""))
        except ValueError:
            continue
        read = r.get("round_read")
        if at >= round_t or (read is not None and (isinstance(read, bool) or not isinstance(read, int) or read >= rnd)):
            continue
        out.append({**r, "in_window": at >= start and (read is None or not round_gate.older_than(read, READ_LAG_ROUNDS, start))})
    return sorted(out, key=lambda r: -r["state"]["size"])


def served_state_problem(get: Callable[[str], dict], state: dict[str, Any], what: str) -> str:
    """Why the relay's own state of that size is not the one in hand (`what`: "the outside copy", "the timestamp"),
    or "". A relay that signed a log of that size serves it again; a different root at the same size is two histories."""
    try:
        served = get(f"/log/state?size={state['size']}")
    except Exception as e:  # noqa: BLE001 - not served: said as a finding about the day
        return f"the relay does not serve the log state of size {state['size']} that {what} holds ({e})"
    if not isinstance(served, dict) or served.get("size") != state["size"]:
        return f"the relay does not serve the log state of size {state['size']} that {what} holds"
    if served.get("root") != state["root"]:
        return (f"the relay now shows another log of size {state['size']} than the one {what} holds: "
                "two histories of one log")
    return ""


def in_log_under(get: Callable[[str], dict], state: dict[str, Any], index: int, *,
                 want: dict[str, Any] | None = None, same_as: dict[str, Any] | None = None) -> str:
    """Why the log entry at `index` is not proven to be in the log of `state` (its first `size` entries, under its
    `root`), or "". The entry is read by its index, its record must show the fields of `want` (or be `same_as`, a
    record already in hand), the leaf is hashed here from that record, and the relay's inclusion proof is checked
    against the root in hand, never against the relay's word."""
    from emporia import translog
    if not 0 <= index < state["size"]:
        return f"index {index} is not below size {state['size']}"
    try:
        entries = (get(f"/log/entries?start={index}&limit=1") or {}).get("entries") or []
        entry = entries[0] if entries and entries[0].get("index") == index else None
        if entry is None or any(entry["record"].get(k) != v for k, v in (want or {}).items()) \
                or (same_as is not None and entry["record"] != same_as):
            return f"the log's entry at index {index} is not the record that was counted"
        proof = get(f"/log/proof/inclusion?index={index}&size={state['size']}")
        good = translog.verify_inclusion(index, state["size"], translog.leaf_hash(translog.canonical(entry["record"])),
                                         [bytes.fromhex(h) for h in proof.get("proof") or []],
                                         bytes.fromhex(state["root"]))
    except Exception as e:  # noqa: BLE001 - no proof served, or one that cannot be read: not proven
        return f"the relay gave no proof that entry {index} is in the log of size {state['size']} ({type(e).__name__})"
    return "" if good else f"entry {index} is not in the log of size {state['size']} under its signed root"


WHOSE = ("An outside copy is a log state somebody fetched before the round and kept. Its time is the keeper's word: it "
         "proves something to whoever kept it, and to others as far as they trust that keeper. A copy held only by the "
         "relay's own operator proves nothing to anyone else")
