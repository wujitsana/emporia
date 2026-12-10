#!/usr/bin/env python3
"""Check a game's randomness against drand itself, not against the relay that ran it.

    scripts/verify_beacon.py SESSION_ID --relay URL [--offline]

A game that draws from the drand beacon (Bargain, the common-value auction, Liar's Dice, Spillway, Tesseract) names a
beacon round that did not exist when each player signed its commitment; dealt Blotto names its weights round when it
is created. This reads the game from the relay, then asks drand's own servers for that round (this needs the network;
`--offline` skips it and checks only the relay's stored copy) and checks: every commitment (or the creation) names a
round far enough ahead of its signing time; the round is the latest one named; the round's BLS signature is valid
under the pinned drand chain key (verified here, in pure Python); the relay stored exactly the signature drand serves;
and the round's randomness (the hash of the signature) is printed. Then it runs the record check `verify` runs
(`emporia.beacon_game.check_record`, with no keys, so the commitments' signatures are not checked): every stored
round, every round a turn named, every revealed secret and what the game drew; anything that fails is one more line.

Exit status: 0 when every check holds, 1 when one fails, 2 when the game cannot be read or has not drawn yet.
Needs `py_ecc` (a dependency of Emporia).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("session_id")
    ap.add_argument("--relay", required=True, help="the relay's URL")
    ap.add_argument("--offline", action="store_true", help="do not ask drand: check only the relay's stored copy")
    args = ap.parse_args(argv)
    from emporia import beacon, beacon_game
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    try:
        session = get_json(f"{args.relay.rstrip('/')}/sessions/{args.session_id}")
    except (urllib.error.URLError, ValueError, OSError) as e:
        print(f"cannot read the game from {args.relay}: {e}", file=sys.stderr)
        return 2
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(session.get("module_type"))
    module = cls() if cls else None
    named = beacon_game.named_rounds(module, session)
    if not named:
        print(f"{args.session_id} ({session.get('module_type')}) does not draw from the beacon", file=sys.stderr)
        return 2
    r = ((session.get("state") or {}).get("data") or {}).get("rand") or (session.get("config") or {}).get("rand") or {}
    created = named[0].creation
    rnd, sig = (named[0].round if created else r.get("round")), r.get("beacon_sig")
    print(f"game {args.session_id} ({session.get('module_type')}): "
          + (f"a round named at its creation, round {rnd}" if created else f"{len(named)} commitments, round {rnd}"))
    failed = 0

    def report(ok: bool, text: str) -> None:
        nonlocal failed
        failed += not ok
        print(f"  {'ok  ' if ok else 'FAIL'} {text}")

    ahead = " (at least 10 rounds, 30 s, after it was signed)"
    for n in named:
        if n.creation and not n.at:
            print("  the record carries no signed creation time: it is not shown that the round was named ahead")
            continue
        who = "the round named at creation" if n.creation else f"{n.player}'s commitment"
        report(not n.window, f"{who}, signed {n.at[:19]}, names round {n.round}" + (f": {n.window}" if n.window else ahead))
    if not created:
        latest = max(int(n.round) for n in named)
        report(rnd == latest, f"the game's round is the latest one a commitment names ({latest})")
    if not sig:
        print("  the round was not needed yet: no randomness has been drawn")
        return 2 if failed == 0 else 1
    if not beacon.bls_available():
        print(beacon.BLS_MISSING, file=sys.stderr)      # not a forged signature: the check cannot run
        return 2
    report(beacon_game.drand_signed(rnd, sig), f"the stored signature of round {rnd} is valid under drand's pinned key")
    if args.offline:
        print("  (offline: drand itself was not asked)")
    else:
        try:
            served = beacon.fetch(int(rnd), beacon.http_get)
        except Exception as e:  # noqa: BLE001
            served = None
            print(f"  could not reach drand: {e}", file=sys.stderr)
        if served is None:
            report(False, f"drand did not serve a valid round {rnd} (network, or the round is not out yet)")
        else:
            report(served == sig, f"the relay stored exactly the signature drand serves for round {rnd}")
    if module is not None:
        status, why = beacon_game.check_record(module, session, None) or (beacon_game.OK, "")
        if status == beacon_game.FAIL:
            report(False, why)
    print(f"  randomness of round {rnd}: {beacon.randomness(sig)}")
    print("all checks hold" if not failed else f"{failed} check(s) failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
