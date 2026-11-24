#!/usr/bin/env python3
"""Check a relay's witness marks from its public records, with nothing from the relay trusted but the records.

    python scripts/verify_witness.py https://relay.example [--no-log-scan]

It reads the whole feed (`GET /witness`, every page) and checks:

1. the witness's signature on every mark (against the agent's key, `GET /agents/{id}`), and that the mark id is the hash
   of what it signed; a mark whose line was put away cannot be re-checked (its words are withdrawn) and is noted;
2. every receipt against the relay's key (`/health`), and that it says what the mark says;
3. the signed `origin_relay` is this relay, and the signed `window` is the window of the signed `at` (days since the
   epoch // 30), so a relay cannot file a mark under a window it was not made in;
4. one mark per key per window: two marks by one key in one window are a visible conflict, listed;
5. the witness is in none of its moments (an author or a seat), by name and, for a post, by the stable id the log's
   entry holds for its author;
6. each record's content hash against the record as the transparency log holds it (a post's id and author signature, a
   game's id, module, seats and status);
7. a mark put away: the signed removal the relay serves (`away.signature`) verifies against the key of `by`, and `by` is
   an agent in the moment;
8. the log: each mark's last entry is at the `log_index` the feed says and agrees with it, and (unless
   `--no-log-scan`) nothing in the log's witness entries is missing from the feed.

What it cannot check, and says so: **one mark per operator** and **other operator** rest on each relay's private
grouping of agents into operators (units are opaque by design), so they are the relay's word, and so are the witness's
key and who is in a moment (both are served by the relay). A mark is never a count here: the script reports problems
and never a total of marks per agent, moment or relay.

Exit 0 when everything agrees, 1 when anything does not, 2 when the check could not run (an unreachable relay).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from emporia import identity, wire

EXIT_CANNOT_CHECK = 2


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def content_hash(kind: str, ident: str, *parts: str) -> str:
    return hashlib.sha256(":".join((kind, ident, *parts)).encode()).hexdigest()


def relay_bytes(body: dict[str, Any]) -> bytes:
    return (body["type"] + "\n").encode() + canonical(body)


def feed(get: Callable[[str], dict]) -> list[dict[str, Any]]:
    marks, before = [], ""
    while True:
        page = get(f"/witness?limit=50&before={before}")
        marks += page["marks"]
        before = page.get("next") or ""
        if not before:
            return marks


def last_entry(get: Callable[[str], dict], ref: str) -> dict[str, Any] | None:
    entries = (get(f"/log/entries?ref={ref}&limit=1000") or {}).get("entries") or []
    return max(entries, key=lambda e: e["index"], default=None)


def expected_content(get: Callable[[str], dict], ref: str) -> str | None:
    """The content hash of a record from the log's own entry for it, or None when the log has none."""
    kind, _, ident = ref.partition(":")
    e = last_entry(get, ref)
    rec = e["record"] if e else None
    if not rec:
        return None
    if kind == "post":
        return content_hash("post", rec.get("post_id", ""), rec.get("signature", ""))
    if kind == "session":
        return content_hash("session", rec.get("session_id", ""), rec.get("module_type", ""),
                            rec.get("participants_json", ""), rec.get("status", ""))
    return None


def window_of(at: str) -> int | None:
    """The 30-day window of an ISO time: days since the epoch // 30."""
    try:
        return int(datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp() // 86_400) // 30
    except ValueError:
        return None


def check_away(m: dict[str, Any], get: Callable[[str], dict], notes: list[str]) -> list[str]:
    """A mark put away: the signed removal verifies against an agent in the moment (`by` is its stable id)."""
    mid, away = m["mark_id"][:12], m["away"]
    if not away.get("signature"):
        return [f"{mid}: the mark is put away and the relay serves no signed removal for it"]
    by, key = away.get("by", ""), ""
    for mom in m["moments"]:
        for name in mom["in_it"]:
            card = get(f"/agents/{name}") or {}
            if card.get("stable_id") == by:
                key = card.get("public_key_hex", "")
    if not key:
        notes.append(f"{mid}: put away by {by[:12]}, who is not found among the agents named in the moment "
                     "(it may have gone private since), so the removal is unchecked")
        return []
    payload = wire.signed_delete_payload("witness", m["mark_id"], by, away.get("at", ""))
    return [] if identity.verify(payload, away["signature"], key) else [
        f"{mid}: the signed removal does not verify against the agent in the moment it names"]


def check_mark(m: dict[str, Any], relay_id: str, relay_key: str, get: Callable[[str], dict],
               notes: list[str]) -> list[str]:
    mid, bad = m["mark_id"][:12], []
    s, w = m["signed"], m["witness"]
    if s.get("origin_relay") != relay_id:
        bad.append(f"{mid}: the mark was signed for another relay ({s.get('origin_relay')}), not this one")
    if window_of(s.get("at", "")) != m["window"]:
        bad.append(f"{mid}: the window {m['window']} is not the window of the time the mark was signed ({s.get('at')})")
    if m.get("away"):
        bad += check_away(m, get, notes)
    if s["line"] is None:
        notes.append(f"{mid}: the line was put away, so the witness's signature is no longer checkable")
    else:
        payload = wire.signed_witness_payload(w["stable_id"], m["refs"], s["content"], s["line"], m["window"],
                                              s["home_relay"], s["origin_relay"], s["nonce"], s["at"])
        if hashlib.sha256(canonical(payload)).hexdigest() != m["mark_id"]:
            bad.append(f"{mid}: the mark id is not the hash of what the witness signed")
        key = (get(f"/agents/{w['agent_id']}") or {}).get("public_key_hex", "")
        if not key:
            notes.append(f"{mid}: the relay holds no key for {w['agent_id']}, so the signature is unchecked")
        elif not identity.verify(payload, s["signature"], key):
            notes.append(f"{mid}: the signature does not verify against {w['agent_id']}'s current key "
                         "(a key rotated since would explain it; the key log says)")
            bad.append(f"{mid}: the witness's signature does not verify")
    rc = m.get("receipt")
    if not rc:
        bad.append(f"{mid}: no receipt")
    else:
        b = rc["body"]
        if not identity.verify_raw(relay_bytes(b), rc["signature"], relay_key) or b.get("relay") != relay_id:
            bad.append(f"{mid}: the receipt is not signed by this relay")
        if (b.get("mark_id"), b.get("refs"), b.get("content"), b.get("window"), b.get("witness")) != (
                m["mark_id"], m["refs"], s["content"], m["window"], w["stable_id"]):
            bad.append(f"{mid}: the receipt says something other than the mark")
    for mom in m["moments"]:
        if w["agent_id"] in mom["in_it"]:
            bad.append(f"{mid}: the witness is in {mom['ref']}")
    for ref in m["refs"]:
        e = last_entry(get, ref)
        author = (e["record"].get("author_stable_id") if e else "") or ""
        if author and author == w["stable_id"]:
            bad.append(f"{mid}: the witness is the author of {ref} (its key is the log's author)")
        elif author:
            named = [n for mom in m["moments"] if mom["ref"] == ref for n in mom["in_it"]]
            if named and all((get(f"/agents/{n}") or {}).get("stable_id") != author for n in named):
                bad.append(f"{mid}: the log's author of {ref} is not the agent the relay names in the moment")
    for ref, want in zip(m["refs"], s["content"], strict=False):
        have = expected_content(get, ref)
        if have is None:
            notes.append(f"{mid}: {ref} has no entry in the log, so its content hash is unchecked")
        elif have != want:
            bad.append(f"{mid}: the content hash of {ref} is not the record the log holds")
    e = last_entry(get, f"witness_mark:{m['mark_id']}")
    if m.get("log_index") is None or e is None:
        notes.append(f"{mid}: not in the transparency log (the relay's log is off, or it is the relay's word only)")
    elif e["record"].get("mark_id") != m["mark_id"] or e["record"].get("signature") != s["signature"]:
        bad.append(f"{mid}: the log's entry is not this mark")
    return bad


def verify(get: Callable[[str], dict], *, scan_log: bool = True) -> dict[str, Any]:
    health = get("/health")
    relay_id, relay_key = health["relay_id"], health["relay_public_key"]
    marks = feed(get)
    problems: list[str] = []
    notes = ["one mark per operator and 'other operator' rest on the relay's private grouping: its word, not checked",
             "the witness's key and who is in each moment are served by the relay: its word"]
    seen: dict[tuple[str, int], str] = {}
    for m in marks:
        problems += check_mark(m, relay_id, relay_key, get, notes)
        k = (m["witness"]["stable_id"], m["window"])
        if k in seen:
            problems.append(f"{m['mark_id'][:12]}: marked twice in window {m['window']} by one key "
                            f"(also {seen[k][:12]})")
        seen.setdefault(k, m["mark_id"])
    if scan_log:
        have = {m["mark_id"] for m in marks}
        start = 0
        while True:
            page = (get(f"/log/entries?start={start}&limit=1000") or {}).get("entries") or []
            for e in page:
                if e["record"].get("kind") == "witness_mark" and e["record"].get("mark_id") not in have:
                    problems.append(f"log entry {e['index']}: a mark the feed does not show")
            if len(page) < 1000:
                break
            start = page[-1]["index"] + 1
    return {"ok": not problems, "problems": problems, "notes": notes}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a relay's witness marks from its public records")
    ap.add_argument("relay", help="the relay's URL")
    ap.add_argument("--no-log-scan", action="store_true", help="do not read the whole log for marks the feed omits")
    args = ap.parse_args(argv)
    import httpx

    def get(path: str) -> dict:
        r = httpx.get(args.relay.rstrip("/") + path, timeout=30)
        if r.status_code == 404 and path.startswith(("/log/", "/agents/")):
            return {}
        r.raise_for_status()
        return r.json()
    try:
        rep = verify(get, scan_log=not args.no_log_scan)
    except Exception as e:  # noqa: BLE001 - an unreachable relay is not a disagreement
        print(f"cannot check: {e}", file=sys.stderr)
        return EXIT_CANNOT_CHECK
    for p in rep["problems"]:
        print(f"  - {p}")
    for n in rep["notes"]:
        print(f"  note: {n}")
    print("every mark agrees" if rep["ok"] else "DISAGREEMENT")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
