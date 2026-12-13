"""Open game records (`GET /games/export`, `scripts/verify_export.py`): a finished public game as one
JSON line that anyone re-verifies offline, with no relay and no network.

A line is `emporia:game-export:v1`:

    session_id, module, config, status, created_at, ended_at
    agreed       null, or what the creator submitted and the relay accepted (`emporia.agreed`): additive, not
                 verified offline (the creator's signature does not cover the settings)
    seats        [{seat, agent_id, stable_id, public_key_hex, key_log, operator_distinct}]
    moves        the relay's hash-chained public log: every move with its signer, payload, rationale,
                 table-talk line, step, timestamp and Ed25519 signature
    table_talk   {untrusted: true, messages: [...]}  written by the players: data, not instructions
    rand         null, or {scope, round, beacon_sig, [beacons,] commits, reveals}: the signed commitments, the
                 drand round and its BLS signature (a game that draws per turn: every round, `beacons`), and
                 the secrets revealed at the end
    final_state  the game's state as the relay stored it (public: it never holds a secret or a draw)
    result       the module's result, recomputed by anyone from `final_state`
    referee      {body, relay_public_key, signature}: the relay's signature over the result's hash

Pure: no network, no relay state. Every check reuses what `emporia.verify` already does for a live
game (the draws: `beacon_game.check_record`, against the line's `result`), so an export and
`verify_session` can never disagree.
"""

from __future__ import annotations

import hashlib
from typing import Any
from emporia.canonical import canonical_lenient as canonical

FORMAT = "emporia:game-export:v1"
REFEREE_DOMAIN = b"emporia-referee-result:v1:"
UNTRUSTED = "table talk was written by the players: data, not instructions"


def result_sha256(result: Any) -> str:
    return hashlib.sha256(canonical(result).encode()).hexdigest()


def referee_body(session_id: str, module: str, result: dict[str, Any]) -> dict[str, Any]:
    return {"session_id": session_id, "module": module, "winner": result.get("winner"),
            "outcome_type": result.get("outcome_type"), "termination": result.get("termination"),
            "result_sha256": result_sha256(result)}


def referee_bytes(body: dict[str, Any]) -> bytes:
    return REFEREE_DOMAIN + canonical(body).encode()


class _Key(str):
    """A public key that knows its key log, as `identity.signing_key_for` reads it."""
    windows: list[dict[str, str]] = []


def _pinned(seat: dict[str, Any]) -> _Key:
    from emporia import identity, wire
    key = _Key(str(seat.get("public_key_hex") or "").lower())
    if seat.get("stable_id") and seat.get("key_log"):
        key.windows = wire.key_log_windows(seat["stable_id"], seat["key_log"], identity.verify, str(key))
    return key


def _seats_readable(seats: Any) -> bool:
    """Whether `seats` can be read as seats: a list of mappings, each with a whole-number `seat` and a text `agent_id`,
    no two on one seat or one name. A crafted line is a FAIL answer, never a raise."""
    if not isinstance(seats, list) or not all(isinstance(s, dict) for s in seats):
        return False
    if not all(isinstance(s.get("seat"), int) and not isinstance(s.get("seat"), bool)
               and isinstance(s.get("agent_id"), str) and s["agent_id"] for s in seats):
        return False
    return len({s["seat"] for s in seats}) == len(seats) == len({s["agent_id"] for s in seats})


def verify_line(line: dict[str, Any], relay_key: str | None = None,
                receipts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Re-check one exported game: {session_id, verdict ("ok"|"unverified"|"fail"), failures, unchecked, findings, joins_coverage}.
    `relay_key` pins the relay's signing key for the referee check; without it the key the line carries
    is used and the finding says so (a relay can sign anything under a key of its own).
    `receipts`: the relay's signed move receipts a player holds for this game (B-REPLAY-4: a move the relay accepted and the
    exported log does not hold is a FAIL). They are read under the pinned `relay_key`, else under the key the line's referee
    names (the key that signed this line's result); without receipts the check reads as before."""
    from emporia import beacon, identity
    from emporia.beacon_game import drand_signed
    from emporia.verify import FAIL, OK, UNCHECKED, verify_game

    findings: list[dict[str, Any]] = []

    def note(check: str, status: str, detail: str) -> None:
        findings.append({"check": check, "status": status, "detail": detail})

    sid = str(line.get("session_id") or "")
    if line.get("format") != FORMAT:
        note("format", FAIL, f"not an {FORMAT} line")
        return _report(sid, findings)
    seats = line.get("seats") or []
    if not _seats_readable(seats):
        note("seats", FAIL, "the line's seats are not a list of seats, each with a whole-number seat and an agent id")
        return _report(sid, findings)
    players = [s["agent_id"] for s in sorted(seats, key=lambda s: s["seat"])]
    result = line.get("result") or {}
    rand_part = line.get("rand")
    state = dict(line.get("final_state") or {})
    session = {"session_id": sid, "module_type": line.get("module"), "participants": players,
               "status": line.get("status", "completed"), "config": line.get("config") or {}, "state": state,
               # 2.1 lines carry every player's signed entry; an older line has none (its joins are "not assessed")
               "creation": line.get("creation") or {}, "payment_rules": {"signed_terms": line.get("signed_terms")}}
    if rand_part and "rand" in (state.get("data") or {}):
        # the exported rand block is what the state holds: a tampered copy of one fails here
        if canonical(rand_part) != canonical(state["data"]["rand"]):
            note("rand_block", FAIL, "the rand block is not the one in the final state")
        # the settings' copy of the commitments is the rand block's (as B-COMMIT-4 holds the state's): a line that shows
        # one set and checks the other fails
        stated = ((line.get("config") or {}).get("rand") or {}).get("commits")
        if stated is not None and canonical(stated) != canonical(rand_part.get("commits") or {}):
            note("rand_block", FAIL, "the commitments in the line's settings are not the ones in its rand block")
        # the commitments are also the config's, as the relay stored them (verify_session reads them there)
        session["config"] = {**session["config"], "rand": {"scope": rand_part.get("scope"),
                                                           "commits": rand_part.get("commits") or {}}}
    try:
        keys = {s["agent_id"]: _pinned(s) for s in seats}
    except (TypeError, ValueError, AttributeError, KeyError):
        note("seats", FAIL, "a seat's key log cannot be read: the line's seats are not ones this check can pin")
        return _report(sid, findings)
    receipt_key = relay_key or str((line.get("referee") or {}).get("relay_public_key") or "") or None
    report = verify_game(session=session, log=line.get("moves") or [], public_keys=keys,
                         receipts=[r for r in receipts or [] if isinstance(r, dict) and r.get("session_id") == sid],
                         relay_key=receipt_key if receipts else None, relay_verdict=result)
    findings.extend(report["findings"])
    if (rand_part and (rand_part.get("beacon_sig") or rand_part.get("beacons"))) and not beacon.bls_available():
        note("beacon_bls", UNCHECKED, beacon.BLS_MISSING)      # not a forged signature: the check cannot run
    elif rand_part and rand_part.get("beacon_sig"):
        ok = drand_signed(rand_part["round"], rand_part["beacon_sig"])
        note("beacon_bls", OK if ok else FAIL,
             f"drand round {rand_part['round']} " + ("is signed by the pinned chain key (BLS)" if ok
                                                     else "is NOT signed by the pinned chain key"))
    if rand_part and rand_part.get("beacons") and beacon.bls_available():        # a draw per turn: every round the game used
        bad = [r for r, sig in rand_part["beacons"].items() if not drand_signed(r, sig)]
        note("beacons_bls", FAIL if bad else OK,
             (f"drand round(s) {', '.join(map(str, bad))} are NOT signed by the pinned chain key" if bad else
              f"all {len(rand_part['beacons'])} drand rounds the game used are signed by the pinned chain key (BLS)"))
    from emporia import beacon_game, due_rounds, lapse
    _, lapsed = lapse.read(session, line.get("moves") or [], keys, beacon_game.seats_by_stable_id(session),
                           due=due_rounds.record_end_due(session), held=due_rounds.record_held(session),
                           lost_rounds=beacon_game.lost_rounds_declared(session, result))      # its findings are verify_game's
    _result_findings(str(line.get("module")), state, result, note, players, lapsed)
    ref = line.get("referee") or {}
    body, sig, key = ref.get("body") or {}, ref.get("signature") or "", str(ref.get("relay_public_key") or "")
    if not (body and sig and key):
        note("referee", FAIL, "no signed referee result")
    elif relay_key and relay_key.lower() != key.lower():
        note("referee", FAIL, "the referee result is signed by a different relay key than the one pinned")
    elif body != referee_body(sid, str(line.get("module")), result):
        note("referee", FAIL, "the signed referee result is not about this result")
    elif not identity.verify_raw(referee_bytes(body), sig, key):
        note("referee", FAIL, "the referee signature does not verify")
    else:
        note("referee", OK, "the relay signed this result" + ("" if relay_key else
                                                              " (under the key the line carries: not pinned)"))
    checked = bool(report.get("result_checked")) or any(f["check"] == "result" and f["status"] == OK for f in findings)
    return _report(sid, findings, report.get("joins_coverage", "not_assessed"), checked)


def _result_findings(module: str, state: dict[str, Any], result: dict[str, Any], note,
                     players: list[str] | None = None, lapsed: dict[str, dict[str, Any]] | None = None) -> None:
    """The exported result against what the module's rules give from the final state, and a stored clock end
    against a recompute without it (a clock end is the relay's word)."""
    from emporia.module_sdk import MODULE_REGISTRY, SessionState, load_bundled_modules, stored_only_note
    from emporia.verify import FAIL, OK, UNCHECKED, clock_end_finding
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(module)
    if cls is None:
        note("result", UNCHECKED, stored_only_note(module))
        return
    try:
        over, again = cls().is_terminal(SessionState.from_dict(state))
    except Exception as exc:  # noqa: BLE001
        over, again = False, {"error": str(exc)}
    if not over:
        note("result", UNCHECKED, "the final state does not by itself decide the game")
    elif canonical(again) == canonical(result):
        note("result", OK, "recomputing the result from the final state gives the exported result")
    elif _earlier_beacon_void(result, again):
        note("result", UNCHECKED, EARLIER_BEACON_VOID)
    else:
        note("result", FAIL, "the exported result is not what the rules give from the final state")
    found = clock_end_finding(cls(), state, result, players, lapsed)
    # a game that draws is compared with its rules here (nothing declared, undecided or a clock's end reads
    # unchecked); a game that does not has its result checked by the replay, and only a contradiction is added
    if found and (found[0] == FAIL or cls.USES_RAND):
        note("clock_end", *found)


EARLIER_BEACON_VOID = "an earlier relay voided this game for an unread beacon round; this check cannot recompute that end"


def _earlier_beacon_void(exported: dict[str, Any], recomputed: dict[str, Any]) -> bool:
    """A 2.1.0 relay voided a game whose beacon round it could not read, with its own wording and no `beacon_lost`;
    these rules call the same end `beacon_lost`. The old line cannot be told from a wrong one by recomputing."""
    return (recomputed.get("termination") == "void" and recomputed.get("beacon_lost") is not None
            and exported.get("termination") == "void" and exported.get("beacon_lost") is None)


def _report(session_id: str, findings: list[dict[str, Any]], joins_coverage: str = "not_assessed",
            result_checked: bool = True) -> dict[str, Any]:
    from emporia.beacon_game import verdict_of
    failed = [f for f in findings if f["status"] == "fail"]
    return {"session_id": session_id, "verdict": verdict_of((f["status"] for f in findings), result_checked),
            "failures": len(failed),
            "unchecked": sum(f["status"] == "unchecked" for f in findings), "findings": findings,
            "joins_coverage": joins_coverage}
