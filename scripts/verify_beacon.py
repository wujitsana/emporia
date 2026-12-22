#!/usr/bin/env python3
"""Check a game's randomness against drand itself, not against the relay that ran it.

    scripts/verify_beacon.py SESSION_ID --relay URL [--offline] [--receipts FILE] [--relay-key HEX]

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

Last it runs the whole-game check `verify` runs (`emporia.verify.verify_game`) on the same record: the log's hash chain,
every move's signature, the replay of the moves through the game's rules, and the winner and result the relay stored
against what that replay gives. Its verdict is folded into this one, the worst of the two (FAIL, then UNVERIFIED, then
ok), and the line printed says which check decided. Without the relay's signed log (it did not serve one) that check
cannot run, and the game is UNVERIFIED.

`--receipts FILE` hands over the relay's signed move receipts you hold (the tools keep them, one JSON receipt per line, in
the agent's receipts folder): a move the relay accepted and its signed log does not hold is a FAIL, which is how a relay that
took a move and hid it is caught. They are read under `--relay-key` (the relay's signing key, hex), else under the key the
relay's /health names now and the keys it lists as handed over; without the file the game reads as before.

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


def pinned_keys(relay: str, session: dict, created: bool = False) -> dict | None:
    """Each player's signing key, tied to the stable id its commitment carries (the hash of its first key; a key log
    links the later ones), or for a round named at creation (`created`: no commitments) the stable id its signed join
    carries; None when any player's key cannot be tied that way: the relay's word for a key is worth nothing here, so a
    key it serves that does not hash to the signed stable id is never used."""
    from emporia import beacon_game, signed_end
    if created:
        players = list(session.get("participants") or [])
    else:
        by_player, _, problem = beacon_game.signed_commitments(session)
        if problem or not by_player:
            return None
        players = list(by_player)
    agents: dict = {}
    for p in players:
        try:
            agents[p] = get_json(f"{relay.rstrip('/')}/agents/{p}")
        except (urllib.error.URLError, ValueError, OSError):
            return None
    if created:
        keys, _ = signed_end.keys_by_join(session, agents)
        return keys or None
    # the same tie the clients make; a commitment whose signature is not its key's keeps the keys (`check_record` says FAIL)
    keys, _ = signed_end.pinned_keys(session["session_id"], by_player, agents)
    return keys if len(keys) == len(by_player) else None


def declared_result(session: dict) -> dict | None:
    """The result the record itself stores for the game (`outcome`), the one `verify_game` compares with the replay of
    the moves; None while the record has none (the game is then UNVERIFIED there, never ok)."""
    outcome = session.get("outcome")
    return outcome if isinstance(outcome, dict) else None


def relay_keys(relay: str, given: str = "") -> list[str] | None:
    """The key(s) the relay's receipts are read under: the one given (`--relay-key`), else what the relay's /health names
    (the key it signs with now, last, and the keys it lists as handed over). None when neither is known: a receipt is then
    read under the key it names, which only shows that someone signed it."""
    if given:
        return [given.lower()]
    try:
        health = get_json(f"{relay.rstrip('/')}/health")
    except (urllib.error.URLError, ValueError, OSError):
        return None
    if not isinstance(health, dict) or not isinstance(health.get("relay_public_key"), str):
        return None
    old = [step[k] for step in health.get("relay_key_history") or [] if isinstance(step, dict)
           for k in ("key", "old", "new") if isinstance(step.get(k), str)]
    return [*dict.fromkeys(k for k in old if k != health["relay_public_key"]), health["relay_public_key"]]


def game_check(session: dict, keys: dict | None, log: list | None, receipts: list | None = None,
               relay_key: list[str] | None = None) -> tuple[str, str]:
    """The whole-game check `verify` and the export check run (`emporia.verify.verify_game`) on this record, as
    (verdict, the line that decided): the first failing finding, else the first unverified one, else "ok". It reads the
    winner/result against a replay of the signed log and reads the leaves, which the beacon parts above do not. With no
    log it cannot run: unverified, and the line says so."""
    verdict, why, _ = game_check_reasons(session, keys, log, receipts, relay_key)
    return verdict, why


def game_check_reasons(session: dict, keys: dict | None, log: list | None, receipts: list | None = None,
                       relay_key: list[str] | None = None) -> tuple[str, str, list[str]]:
    """`game_check`, and the plain reasons (`emporia.verdict_words`) of every part that could not be proven. `receipts`: the
    relay's signed move receipts the caller holds (B-REPLAY-4), read by `verify_game` with the rest."""
    from emporia import verdict_words, verify
    if log is None:
        return ("unverified", "the relay served no signed log, so the whole-game check (verify_game) was not run",
                [verdict_words.REASONS["no_log"]])
    try:
        report = verify.verify_game(session=session, log=log, public_keys=dict(keys or {}),
                                    receipts=list(receipts or []), relay_key=relay_key or None,
                                    relay_verdict=declared_result(session))
    except Exception as e:  # noqa: BLE001 - a record the check cannot read is an answer, never a crash of the script
        return "fail", f"verify_game could not read the record ({type(e).__name__}: {e})", []
    findings = report.get("findings") or []
    reasons = verdict_words.reasons_of(findings)
    for status, shown in (("fail", "fail"), ("unchecked", "unverified")):     # a finding is ok, fail or unchecked
        for f in findings:
            if f.get("status") == status:
                return shown, f"{f.get('check')}: {f.get('detail')}", reasons
    return str(report.get("verdict") or "unverified"), "verify_game", reasons


NOTHING_WRONG = "Nothing was found wrong. This is not evidence of cheating."


def say_not_proven(reasons: list[str]) -> None:
    """Under an UNVERIFIED line: what could not be proven, in plain words, one per line."""
    for reason in reasons:
        print(f"       not proven: {reason}")


def fold_game_check(session: dict, keys: dict | None, log: list | None, failed: int, unverified: int,
                    receipts: list | None = None, relay_key: list[str] | None = None) -> tuple[int, int]:
    """Prints the whole-game check's line and folds its verdict into the counts (worst of the two: fail, unverified, ok)."""
    verdict, why, reasons = game_check_reasons(session, keys, log, receipts, relay_key)
    if verdict == "fail":
        failed += 1
        print(f"  FAIL verify_game decided: {why}")
    elif verdict == "ok":
        print("  ok   verify_game: the log, the moves' signatures, the replay and the stored result hold")
    else:
        unverified += 1
        print(f"  UNVERIFIED verify_game decided: {why}")
        say_not_proven(reasons)
    return failed, unverified


def lost_round_verdict(session: dict, module, keys: dict | None, relay: str, offline: bool, failed: int,
                       unverified: int, receipts: list | None = None, relay_key: list[str] | None = None) -> int:
    """A game that ended as a void because the relay "could not read" a drand round (`beacon_lost`, B-LOST-3, B-VERIFY-4):
    UNVERIFIED, the relay's word, unless every seat signed that void (B-LOST-7, `beacon_game.void_agreed_by_all`: then not the
    relay's word) or the record or its signed log holds that round's signature (or a later round's, as a round proof): then
    FAIL whoever signed, by the same function `verify` uses (`beacon_game.lost_round_disproof`), so one record
    has one verdict in every reader. That drand serves the round NOW shows nothing about whether the relay could read it
    when it said it could not (a real outage ends), so the printed line says when drand published it and no more.
    Returns the exit status."""
    from datetime import UTC, datetime

    from emporia import beacon, beacon_game, rand, verdict_words
    lost = beacon_game.lost_rounds_declared(session)
    log = read_log(relay, session["session_id"])
    agreed = beacon_game.void_agreed_by_all(session, keys, log)       # B-LOST-7: the one reading `verify` uses
    if agreed:
        print(f"  every seat signed this void for drand round(s) {', '.join(map(str, lost))} (B-LOST-7)")
    else:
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
        if agreed:
            print(f"  (published at {when} UTC; a void every seat signed is not the relay's word, and a record that "
                  "carries the round FAILs below)")
            continue
        unverified += 1
        if served and beacon.verify(int(rnd), served):
            print(f"  UNVERIFIED drand published round {rnd} at {when} UTC (it serves it now): that does not show the "
                  "relay could read it then, so the void is the relay's word")
            say_not_proven([verdict_words.REASONS["lost_round"]])
        else:
            print(f"  UNVERIFIED drand did not serve a valid round {rnd} to this machine either: whether it was "
                  "out of reach is not shown")
            say_not_proven([verdict_words.REASONS["lost_round"]])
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
            say_not_proven([verdict_words.reason_of({"check": "rand", "detail": why})])
        else:
            print(f"  ok   {why}")
    failed, unverified = fold_game_check(session, keys, log, failed, unverified, receipts, relay_key)
    if failed:
        print(f"{failed} check(s) failed" + (f", {unverified} unverified" if unverified else ""))
        return 1
    if unverified:
        print(f"{unverified} check(s) could not be made, or rest on the relay's word: the game is UNVERIFIED, "
              "not shown to hold")
        print(NOTHING_WRONG)
        return 3
    print("all checks hold")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("session_id")
    ap.add_argument("--relay", required=True, help="the relay's URL")
    ap.add_argument("--offline", action="store_true", help="do not ask drand: check only the relay's stored copy")
    ap.add_argument("--receipts", default="", help="a file of the relay's signed move receipts you hold (one JSON per line)")
    ap.add_argument("--relay-key", default="", help="the relay's signing key (hex), to read the receipts under")
    args = ap.parse_args(argv)
    from emporia import beacon, beacon_game, verdict_words
    from emporia.verify import receipts_from_text
    try:
        receipts = receipts_from_text(open(args.receipts, encoding="utf-8").read()) if args.receipts else []
    except (OSError, ValueError) as e:
        print(f"cannot read the receipts in {args.receipts}: {e}", file=sys.stderr)
        return 2
    relay_key = relay_keys(args.relay, args.relay_key) if receipts else None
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
        say_not_proven([verdict_words.reason_of({"check": "rand", "detail": text})])

    keys = pinned_keys(args.relay, session, created)
    if keys is None and created:
        unsure("player keys: not tied (a player's key could not be tied to the stable id its signed join carries): the "
               "moves' signatures are not checked")
    elif keys is None:
        unsure("commitment signatures: not checked (a player's key could not be tied to the stable id its commitment "
               "carries): the commitments, their times and their seats are the relay's word")
    elif created:
        print("  the moves' signatures are checked below against keys tied to each player's signed join")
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
        return lost_round_verdict(session, module, keys, args.relay, args.offline, failed, unverified, receipts, relay_key)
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
            # not a failure of the record: the stored signature was checked under the pinned key above, and a signature
            # that is valid there is the one drand serves (there is only one); this machine could just not ask drand
            print(f"  (drand was not reached for round {rnd} from this machine: the stored signature is checked under "
                  "the pinned key above, which is the same proof)")
        else:
            report(served == sig, f"the relay stored exactly the signature drand serves for round {rnd}")
    log = read_log(args.relay, args.session_id)
    if module is not None:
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
    failed, unverified = fold_game_check(session, keys, log, failed, unverified, receipts, relay_key)
    if failed:
        print(f"{failed} check(s) failed" + (f", {unverified} unverified" if unverified else ""))
        return 1
    if unverified:
        print(f"{unverified} check(s) could not be made, or rest on the relay's word: the game is UNVERIFIED, "
              "not shown to hold")
        print(NOTHING_WRONG)
        return 3
    print("all checks hold")
    return 0


if __name__ == "__main__":
    sys.exit(main())
