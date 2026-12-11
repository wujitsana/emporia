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
(`emporia.beacon_game.check_record`): every commitment's signature, every stored round, every round a turn named,
every revealed secret, the stored moves against the relay's signed log, and what the game drew. A commitment's
signature is checked against the player's key only when that key is tied to the stable id the commitment itself
carries (the stable id is the hash of the player's first key, and a key log links the later ones); when it cannot
be, the script says so plainly: the commitments are then the relay's word, and that is not a pass.

Verdicts: ok, UNVERIFIED (nothing failed, but something could not be checked, or part of the record is the relay's
word: a round it says it could not read, a silent seal round, an unsigned set of earlier commitments) or FAIL.

Exit status: 0 only when every check holds and nothing is unverified, 1 when one fails, 3 when nothing failed but
something is unverified, 2 when the game cannot be read or has not drawn yet. Needs `py_ecc` (a dependency of
Emporia).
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


def read_log(relay: str, session_id: str) -> list | None:
    """The session's public signed log, or None when the relay does not serve it (the stored moves are then not
    compared with it, and the check says so)."""
    try:
        chain = get_json(f"{relay.rstrip('/')}/sessions/{session_id}/audit").get("chain")
    except (urllib.error.URLError, ValueError, OSError, AttributeError):
        return None
    return chain if isinstance(chain, list) else None


def pinned_keys(relay: str, session: dict) -> dict | None:
    """Each player's signing key, tied to the stable id its commitment carries (the hash of its first key; a key log
    links the later ones), or None when any player's key cannot be tied that way: the relay's word for a key is
    worth nothing here, so a key it serves that does not hash to the signed stable id is never used."""
    from emporia import beacon_game, signed_end
    by_player, _, problem = beacon_game.signed_commitments(session)
    if problem or not by_player:
        return None
    agents: dict = {}
    for p in by_player:
        try:
            agents[p] = get_json(f"{relay.rstrip('/')}/agents/{p}")
        except (urllib.error.URLError, ValueError, OSError):
            return None
    # the same tie the clients make; a commitment whose signature is not its key's keeps the keys (`check_record` says FAIL)
    keys, _ = signed_end.pinned_keys(session["session_id"], by_player, agents)
    return keys if len(keys) == len(by_player) else None


def lost_round_verdict(session: dict, module, keys: dict | None, relay: str, offline: bool, failed: int,
                       unverified: int) -> int:
    """A game that ended as a void because the relay "could not read" a drand round (`beacon_lost`, B-LOST-3, B-VERIFY-4):
    UNVERIFIED, the relay's word, unless the record or its signed log holds that round's signature (or a later round's,
    as a round proof): then FAIL, by the same function `verify` uses (`beacon_game.lost_round_disproof`), so one record
    has one verdict in every reader. That drand serves the round NOW shows nothing about whether the relay could read it
    when it said it could not (a real outage ends), so the printed line says when drand published it and no more.
    Returns the exit status."""
    from datetime import UTC, datetime

    from emporia import beacon, beacon_game, rand
    lost = beacon_game.lost_rounds_declared(session)
    print(f"  the relay ended this game as a void: it says it could not read drand round(s) {', '.join(map(str, lost))}")
    if not beacon.bls_available():
        print(beacon.BLS_MISSING, file=sys.stderr)
        return 2
    for rnd in lost:
        when = datetime.fromtimestamp(rand.round_time(rnd), UTC).isoformat()[:19]
        if offline:
            print(f"  (offline: drand was not asked for round {rnd}, published at {when} UTC)")
            continue
        try:
            served = beacon.fetch(int(rnd), beacon.http_get)
        except Exception as e:  # noqa: BLE001
            served = None
            print(f"  could not reach drand: {e}", file=sys.stderr)
        unverified += 1
        if served and beacon.verify(int(rnd), served):
            print(f"  UNVERIFIED drand published round {rnd} at {when} UTC (it serves it now): that does not show the "
                  "relay could read it then, so the void is the relay's word")
        else:
            print(f"  UNVERIFIED drand did not serve a valid round {rnd} to this machine either: whether it was "
                  "out of reach is not shown")
    log = read_log(relay, session["session_id"])
    if disproved := beacon_game.lost_round_disproof(module, session, None, log):
        failed += 1
        print(f"  FAIL {disproved}")
    elif module is not None:
        status, why = beacon_game.check_record(module, session, keys, None, log) or (beacon_game.OK, "")
        if status == beacon_game.FAIL:
            failed += 1
            print(f"  FAIL {why}")
        elif status == beacon_game.UNCHECKED:
            unverified += 1
            print(f"  UNVERIFIED {why}")
        else:
            print(f"  ok   {why}")
    if failed:
        print(f"{failed} check(s) failed" + (f", {unverified} unverified" if unverified else ""))
        return 1
    if unverified:
        print(f"{unverified} check(s) could not be made, or rest on the relay's word: the game is UNVERIFIED, "
              "not shown to hold")
        return 3
    print("all checks hold")
    return 0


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
    failed = unverified = 0

    def report(ok: bool, text: str) -> None:
        nonlocal failed
        failed += not ok
        print(f"  {'ok  ' if ok else 'FAIL'} {text}")

    def unsure(text: str) -> None:
        nonlocal unverified
        unverified += 1
        print(f"  UNVERIFIED {text}")

    keys = pinned_keys(args.relay, session)
    if keys is None:
        unsure("commitment signatures: not checked (a player's key could not be tied to the stable id its commitment "
               "carries): the commitments, their times and their seats are the relay's word")
    else:
        print("  the commitments' signatures are checked below against keys tied to each player's stable id")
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
    if not sig and beacon_game.lost_rounds_declared(session):
        return lost_round_verdict(session, module, keys, args.relay, args.offline, failed, unverified)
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
        log = read_log(args.relay, args.session_id)
        status, why = beacon_game.check_record(module, session, keys, None, log) or (beacon_game.OK, "")
        if status == beacon_game.FAIL:
            report(False, why)
        elif status == beacon_game.UNCHECKED:
            unsure(why)
        else:
            print(f"  ok   {why}")
    else:
        unsure(f"the record check was not run: this install has no module for {session.get('module_type')!r}, so the "
               "commitments' signatures, the reveals, the stored moves and the draws were not checked (B-VERIFY-1)")
    print(f"  randomness of round {rnd}: {beacon.randomness(sig)}")
    if failed:
        print(f"{failed} check(s) failed" + (f", {unverified} unverified" if unverified else ""))
        return 1
    if unverified:
        print(f"{unverified} check(s) could not be made, or rest on the relay's word: the game is UNVERIFIED, "
              "not shown to hold")
        return 3
    print("all checks hold")
    return 0


if __name__ == "__main__":
    sys.exit(main())
