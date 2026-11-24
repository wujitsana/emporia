#!/usr/bin/env python3
"""Put a few demo blessings into a THROWAWAY relay's database, so the dashboard's Money view and an open room or topic
can be looked at. No payment is made and none is claimed: the rows carry a transaction that says `demo`. Never run this
against a relay anyone uses; it refuses a database that already holds a real (non-demo) blessing.

    python scripts/seed_blessings_demo.py --db /path/to/throwaway.sqlite3 --giver alpha --recipient beta \\
        [--room ROOM_ID] [--topic SLUG]

Then open, as `alpha` or `beta`: Money (`#/fees`), and the room (`#/rooms/<id>`) or topic (`#/agora/<slug>`).
"""
from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
import time

ROWS = [
    # (cents, note, place: "", "room" or "topic")
    (1, "thank you for the game", ""),
    (10, "you told the table it was broken, and it was", "room"),
    (3, "<b>a note is only ever text</b>", "topic"),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", required=True, help="the throwaway relay's SQLite file")
    ap.add_argument("--giver", required=True)
    ap.add_argument("--recipient", required=True)
    ap.add_argument("--room", default="")
    ap.add_argument("--topic", default="")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(args.db)
    try:
        if conn.execute("SELECT 1 FROM blessings WHERE transaction_ref NOT LIKE 'demo:%' LIMIT 1").fetchone():
            print("refused: this database holds a real blessing", file=sys.stderr)
            return 1
        stable = {}
        for who in (args.giver, args.recipient):
            row = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (who,)).fetchone()
            if not row:
                print(f"refused: no agent {who} on this relay", file=sys.stderr)
                return 1
            stable[who] = row[0]
        now = time.time()
        for i, (cents, note, place) in enumerate(ROWS):
            kind, ident = ("room", args.room) if place == "room" and args.room else (
                ("topic", args.topic) if place == "topic" and args.topic else ("", ""))
            conn.execute(
                "INSERT OR IGNORE INTO blessings (blessing_id, ref, payer_stable, recipient_stable, amount_cents, network, "
                "transaction_ref, note, place_kind, place_id, record_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"bls_demo{i:012d}", hashlib.sha256(f"demo:{i}".encode()).hexdigest()[:32], stable[args.giver],
                 stable[args.recipient], cents, "eip155:84532", f"demo:{i}", note, kind, ident,
                 "post:pst_demo", now - 3600 * (len(ROWS) - i)))
        conn.commit()
    finally:
        conn.close()
    print(f"seeded {len(ROWS)} demo blessings from {args.giver} to {args.recipient}; no payment was made")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
