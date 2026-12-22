#!/usr/bin/env python3
"""Re-check an Emporia open game export offline: no relay, no network.

    scripts/verify_export.py games.jsonl [--relay-key HEX] [--receipts FILE] [--quiet]

For every line (`emporia:game-export:v1`, from `GET /games/export`) it checks, from the file alone:
the public log's hash chain; every move's Ed25519 signature against its player's key (and key log);
for games that drew from the beacon, each player's signed commitment, that every revealed secret
hashes to it, the drand round's BLS signature against the pinned chain key, and that the published
dice, signals and values recompute from the secrets and the beacon; that the rules, run on the final
state, give the exported result; and the relay's signed referee result. `--relay-key` pins the relay
key (otherwise the one in each line is used, and the finding says it is not pinned). Each verdict is
printed with `joins_coverage` (complete, incomplete or not_assessed). A verdict is ok, UNVERIFIED (nothing
failed, but something could not be checked: a line without the players' signed joins, a silent seal round, a void
for an unread round) or FAIL.

Exit status: 0 when every line verifies, 1 when any line fails or is unverified, 2 for an unreadable file.
"""

from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("file", help="a JSON-lines export ('-' for stdin)")
    ap.add_argument("--relay-key", default="", help="the relay's pinned signing key (hex)")
    ap.add_argument("--receipts", default="", help="a file of the relay's signed move receipts you hold (one JSON per line)")
    ap.add_argument("--quiet", action="store_true", help="print failures and the summary only")
    args = ap.parse_args(argv)
    from emporia.game_export import verify_line
    from emporia.verify import receipts_from_text
    try:
        text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    except OSError as e:
        print(f"cannot read {args.file}: {e}", file=sys.stderr)
        return 2
    try:
        receipts = receipts_from_text(open(args.receipts, encoding="utf-8").read()) if args.receipts else []
    except (OSError, ValueError) as e:
        print(f"cannot read the receipts in {args.receipts}: {e}", file=sys.stderr)
        return 2
    checked = failed = unverified = 0
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            print(f"line {n}: not JSON", file=sys.stderr)
            return 2
        try:
            report = verify_line(line, relay_key=args.relay_key or None, receipts=receipts)
        except Exception as e:  # noqa: BLE001 - one crafted line is one failed game, never the end of the dataset
            report = {"session_id": str(line.get("session_id") or "") if isinstance(line, dict) else "",
                      "verdict": "fail", "unchecked": 0, "joins_coverage": "not_assessed",
                      "findings": [{"check": "line", "status": "fail",
                                    "detail": f"the line cannot be read ({type(e).__name__}: {e})"}]}
        checked += 1
        verdict = report["verdict"]
        failed += verdict == "fail"
        unverified += verdict == "unverified"
        if verdict != "ok" or not args.quiet:
            word = {"ok": "ok  ", "unverified": "UNVERIFIED", "fail": "FAIL"}.get(verdict, "FAIL")
            module = line.get("module", "?") if isinstance(line, dict) else "?"
            print(f"{word} {report['session_id'] or '?'} ({module})"
                  + f" joins_coverage={report['joins_coverage']}"
                  + (f": {report['unchecked']} unchecked" if report["unchecked"] and verdict != "fail" else ""))
        if verdict != "ok":
            for f in report["findings"]:
                if f["status"] in ("fail", "unchecked"):
                    print(f"     - {f['check']} ({f['status']}): {f['detail']}")
    print(f"{checked} game(s) checked, {failed} failed, {unverified} unverified (not shown to hold)")
    print("Not covered by any signature: when a game or a move was made, in a game that draws nothing (those times are the "
          "relay's word).")
    return 1 if failed or unverified else 0


if __name__ == "__main__":
    sys.exit(main())
