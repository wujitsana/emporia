"""Check a game without trusting the relay that ran it (P144).

Pure: the caller fetches the session, its public log, the players' public
keys and its own receipts; this says what holds and what does not. Every
finding names its evidence, so a report built from it can be handed to anyone
— another relay, the players, a court of opinion — and re-checked by them.

What it checks:

- **The log is one unbroken hash chain** — recomputed here, not taken from
  the relay's "verified" flag.
- **Every move is signed by its player**, over exactly what the relay recorded
  (needs `step_number` and `rationale` in the entry; logs from before P144
  lack them, and those moves are reported as uncheckable, not as good).
- **Every receipt this agent holds is the relay's signature, and its move is
  in the log** with the same content. A receipt whose move is missing is the
  relay having accepted a move and then dropped it.
- **A game that draws from the randomness service is what nobody could choose**
  (Bargain v2, `emporia:rand:v1`): every player's commitment is its own signature and
  names a round at least 10 rounds after it was signed, the beacon round in the state
  is drand's (its BLS signature is checked here, against the pinned key), every
  revealed secret hashes to its commitment, every round a turn named is in the
  window of its time, and recomputing the hands gives the values and points the
  relay published (in its result, and in the session's `outcome`). The check is
  `beacon_game.check_record`, the one the export check and the scripts read.
- **The relay's verdict is what the rules give.** The moves are replayed
  through the game's own module, here. A game ended by the clock cannot be
  replayed without the times, so it is reported as such, with the receipts'
  acceptance times as the evidence to weigh.
"""

from __future__ import annotations

import json
from typing import Any

from emporia import beacon_game, due_rounds, identity, lapse, turn_witness
from emporia.beacon_game import FAIL, OK, UNCHECKED
from emporia.game_kit import leavers, sealed
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, stored_only_note
from emporia.session_audit import verify_chain_entries


def receipts_from_text(text: str) -> list[dict[str, Any]]:
    """The receipts in a file the tools kept (`<agent dir>/receipts/<session>.jsonl`: one signed receipt per line) or in one
    JSON list; raises `ValueError` for text that is neither. A reader that is handed such a file passes the list to
    `verify_game`, `beacon_game.check_record` or the export check (B-REPLAY-4)."""
    body = text.strip()
    if not body:
        return []
    if body.startswith("["):
        found = json.loads(body)
    else:
        found = [json.loads(line) for line in body.splitlines() if line.strip()]
    if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
        raise ValueError("receipts are signed objects, one per line (or a JSON list of them)")
    return found


def verify_game(*, session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                receipts: list[dict[str, Any]], relay_key: str | list[str] | None,
                relay_verdict: dict[str, Any] | None) -> dict[str, Any]:
    """Every check of one finished game's record. A record whose shape the checks cannot read (a field missing or of
    another type) is an answer, FAIL, never a crash of the checker (B-VERIFY-5), as `beacon_game.check_record`'s."""
    try:
        return _verify_game(session=session, log=log, public_keys=public_keys, receipts=receipts, relay_key=relay_key,
                            relay_verdict=relay_verdict)
    except Exception as exc:  # noqa: BLE001 - a malformed record is an answer (FAIL), never a crash of the checker
        why = f"the record is malformed and cannot be checked ({type(exc).__name__}: {exc})"
        sid = session.get("session_id", "") if isinstance(session, dict) else ""
        return {"session_id": sid, "verdict": FAIL, "failures": 1, "result_checked": False, "unchecked": 0,
                "findings": [{"check": "record", "status": FAIL, "detail": why}],
                "joins_checked": [], "joins_missing": [], "joins_coverage": "not_assessed", **_move_coverage([], None),
                "not_checked": []}


def _verify_game(*, session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                 receipts: list[dict[str, Any]], relay_key: str | list[str] | None,
                 relay_verdict: dict[str, Any] | None) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []

    def note(check: str, status: str, detail: str, **evidence: Any) -> None:
        findings.append({"check": check, "status": status, "detail": detail, **evidence})

    sid = session["session_id"]
    chain_ok, why = verify_chain_entries(leavers.chain_of(log))
    log = leavers.with_side_acts(session, log)      # the signed table acts kept beside the chain, in their place
    entries = [e for e in log if not e.get("genesis")]

    note("log_chain", OK if chain_ok else FAIL, why)

    moves: list[dict[str, Any]] = []        # each logged move and whether its signature is its player's

    seats = _seats_by_stable_id(session)
    seated = set(session.get("participants") or [])
    played: list[dict[str, Any]] = []       # each entry under the seat it was matched to, for the replay

    def move(e: dict[str, Any], status: str, who: str = "") -> None:
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        moves.append({"step": e.get("step_number"), "by": who or e.get("sender", ""), "action": e.get("action", ""),
                      **({"epoch": pl["epoch"]} if "epoch" in pl else {}), "signature": status})
        played.append({**e, "sender": who or e.get("sender", "")})

    # a game whose players' entries are signed (`creation.joins`) was made after P144: every move it logged carries
    # its step and rationale, so one without them is not an old entry but a move nobody can check
    signed_era = bool((session.get("creation") or {}).get("joins"))
    for i, e in enumerate(entries):
        if leavers.is_round_proof(e) or leavers.is_confirm(e):  # a round proof (B-LOST-4) or a closed-table confirmation (B-COMMIT-6): checked apart, not a move
            continue
        if leavers.is_unknown_act(e):    # a signed table act of a newer version (B-ZERO-2): no move, no draw; "unchecked", never a fail
            note("unknown_act", UNCHECKED, f"entry {i} ({e.get('action')}) is {leavers.UNKNOWN_NOTE}", block_hash=e.get("block_hash"))
            continue
        if leavers.is_any_leave(e):   # a seat's leave (MP-D4), signed or the relay's word for a 2.1.2 client's: checked apart (`leavers.check_leaves`), replayed in place
            played.append(e)
            continue
        sender = e.get("sender", "")
        if sender not in seated:
            who = seats.get(str(e.get("stable_id") or ""))
            if who:                     # a player renamed since: the log keeps the name it moved under
                sender = who
            elif e.get("stable_id") and len(set(seats.values())) == len(seated):
                note("move_signature", FAIL, f"entry {i}: {e.get('sender') or 'an unnamed sender'} is not a player "
                                             "of this game (its stable id is none of the players')",
                     block_hash=e.get("block_hash"))
                move(e, FAIL)
                continue
            else:
                note("move_signature", UNCHECKED, f"entry {i}: {e.get('sender') or 'an unnamed sender'} is not a "
                                                  "seated name, and the record gives no stable id to match it to a "
                                                  "player (one renamed since?)", block_hash=e.get("block_hash"))
                move(e, UNCHECKED)
                continue
        if "step_number" not in e or "rationale" not in e:
            if signed_era:
                note("move_signature", FAIL, f"entry {i} ({sender} {e.get('action')}) was logged without the step "
                                             "and rationale its signature covers, in a game whose entries are signed",
                     block_hash=e.get("block_hash"))
                move(e, FAIL, sender)
                continue
            note("move_signature", UNCHECKED, f"entry {i} was logged without step and rationale (before P144)",
                 block_hash=e.get("block_hash"))
            move(e, UNCHECKED, sender)
            continue
        key = public_keys.get(sender)
        if not key:
            note("move_signature", UNCHECKED, f"entry {i}: no public key for {sender}", block_hash=e.get("block_hash"))
            move(e, UNCHECKED, sender)
            continue
        good = beacon_game.move_signed(e, key, sid)     # P245: under the key the player had when it was logged
        note("move_signature", OK if good else FAIL,
             f"entry {i} ({sender} {e.get('action')}): " + ("signed by its player" if good else
                                                             "signature does not match what was logged"),
             block_hash=e.get("block_hash"))
        move(e, OK if good else FAIL, sender)

    if why := beacon_game.step_problem(log):
        note("move_steps", FAIL, why)
    coverage, joins_checked, joins_missing = _check_joins(session, public_keys, note)
    for found in leavers.check_leaves(session, log, public_keys, seats, relay_verdict):
        note(*found)
    for found in leavers.check_round_proofs(session, log, public_keys, seats):
        note(*found)
    # a seat's own signed lapse (B-DUE-3): checked apart, kept in the state's metadata (never in the log); what it credits
    # is read by the end-on-time finding below. Nothing is found for a table that keeps none.
    lapse_found, lapsed = lapse.read(session, log, public_keys, seats, due=due_rounds.record_end_due(session), held=due_rounds.record_held(session),
                                     lost_rounds=beacon_game.lost_rounds_declared(session, relay_verdict))
    for found in lapse_found:
        note(*found)

    for check, status, detail, evidence in beacon_game.receipt_findings(sid, entries, receipts, relay_key):
        note(check, status, detail, **evidence)       # the one reading of a receipt (B-REPLAY-4), shared by every reader

    from emporia.module_sdk import load_bundled_modules
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(session["module_type"])
    tied: tuple[str, int] | None = None
    if cls is None:
        note("verdict", UNCHECKED, stored_only_note(session["module_type"]))
    else:
        module = cls()
        replayer = leavers.replaying.of(module, session, log)     # the module itself when nobody left
        if drawn := _rand_check(module, session, public_keys, relay_verdict, log, lapsed):
            note(*drawn)
        tied = beacon_game.stored_moves(module, session, log)
        if tied and tied[0] and not any(f["detail"] == tied[0] for f in findings):
            note("stored_moves", FAIL, tied[0])         # a game not over yet: the record check has not run
        # a log with a move whose signature was not checked is not replayed at all: that move is the relay's word, and
        # a replay without it shows nothing either way (the next move would be out of turn). A move whose signature
        # fails is replayed with the rest (the verdict is a failure already; the replay says what else it breaks)
        unchecked = sum(m["signature"] == UNCHECKED for m in moves)
        partial = (f"{unchecked} logged move(s) could not be checked, so the log was not replayed: the result was "
                   "not checked")
        if module.USES_RAND:          # its clock-bound end is not replayed
            if module.REPLAY_WITH_RAND:     # a draw per turn: the log is replayed on the stored beacons
                note(*(("replay", UNCHECKED, partial) if unchecked else _replay_rand(replayer, session, played)))
        else:
            note(*(("verdict", UNCHECKED, partial) if unchecked else _replay(replayer, session, played, relay_verdict, log)))

    failed = [f for f in findings if f["status"] == FAIL]
    # a void every seat signed (B-LOST-7) has no result left that is the relay's word: the draws' check is its result check
    agreed_void = lapse.void_agreed(list(session.get("participants") or []), lapsed,
                                    beacon_game.lost_rounds_declared(session, relay_verdict))
    result = [f["status"] for f in findings if f["check"] in RESULT_CHECKS
              or (f["check"] == "rand" and (agreed_void or (tied is not None and not tied[0]
                  and all(m["signature"] != UNCHECKED for m in moves))))]
    result_checked = OK in result
    return {"session_id": sid,
            # three verdicts: "fail" (something checked failed), "unverified" (nothing failed, but a finding could
            # not be checked or the result was never compared: the relay's word stands for it), "ok"
            "verdict": beacon_game.verdict_of((f["status"] for f in findings), result_checked), "failures": len(failed),
            # whether the game's result itself was checked (replayed, or recomputed from its draws)
            "result_checked": result_checked,
            "unchecked": sum(f["status"] == UNCHECKED for f in findings), "findings": findings,
            "joins_checked": joins_checked, "joins_missing": joins_missing, "joins_coverage": coverage,
            **_move_coverage(moves, tied),
            "not_checked": [f["detail"] for f in findings if f["status"] == UNCHECKED] + ([ARRIVAL] if moves else [])}


#: The findings that check the game's result: the rules' replay of the signed moves. The draws recomputed (`rand`)
#: count too, but only where the moves they were computed from are tied to the signed log (`stored_moves` ok): from
#: stored data alone they are the relay's word.
RESULT_CHECKS = ("verdict", "replay")


_seats_by_stable_id = beacon_game.seats_by_stable_id        # the one place that maps a stable id to its seat

#: What no record shows, said beside every check of moves: a signature binds a move to its step and to what it names
#: (a seal its drand round), not to the moment it was sent; the times in a record are the relay's clock.
ARRIVAL = ("when each move was sent: the times in the record are the relay's clock; a move's signature covers the "
           "move, its step and any round it names, not its time")


def _move_coverage(moves: list[dict[str, Any]], tied: tuple[str, int] | None) -> dict[str, Any]:
    """What `verify` says of the moves, beside the joins: each logged move with whose signature it is (`moves`), the
    signed moves checked per player (`moves_checked`), `moves_coverage` (complete: every logged move's signature was
    checked; incomplete: some could not be, see `not_checked`; not_assessed: the record carries no log), and
    `stored_moves`: whether the moves the game's record stores (a Tesseract round's seals and opens, from which its
    published pushes are computed) are the signed ones (ok, fail, or not_assessed: the game keeps none apart from
    its log, or there is no log)."""
    checked: dict[str, int] = {}
    for m in moves:
        if m["signature"] == OK:
            checked[m["by"]] = checked.get(m["by"], 0) + 1
    coverage = ("not_assessed" if not moves else
                "incomplete" if any(m["signature"] == UNCHECKED for m in moves) else "complete")
    if tied is None:
        stored = {"status": "not_assessed", "detail": "this game's record keeps no moves apart from its signed log, "
                                                      "or there is no log to read"}
    elif tied[0]:
        stored = {"status": FAIL, "detail": tied[0]}
    else:
        stored = {"status": OK, "detail": f"the {tied[1]} move(s) the record stores are the ones signed in the log"}
    return {"moves": moves, "moves_checked": checked, "moves_coverage": coverage, "stored_moves": stored}


def _check_joins(session: dict[str, Any], public_keys: dict[str, Any], note: Any) -> tuple[str, list[str], list[str]]:
    """Every player's signed entry into the game: the creator's signed creation (P279) and each other
    player's signed join (P272), served in `session["creation"]`. Returns `(coverage, checked, missing)`:
    `complete` when every player's signed entry was there and checked, `incomplete` when some player's is
    missing (they are named, each as an unchecked finding), `not_assessed` when the record carries none at
    all (a game from before joins were kept)."""
    from emporia.wire import signed_session_create_payload, signed_session_join_payload
    players = list(session.get("participants") or [])
    creation = session.get("creation") or {}
    joins = creation.get("joins") or {}
    if not joins:
        note("join_signature", UNCHECKED, "this record carries no signed joins (a game from before joins were "
                                          "kept, or a relay that does not serve them): who entered the game was "
                                          "not assessed")
        return "not_assessed", [], []
    sid = session["session_id"]
    creator = str(creation.get("creator") or (players[0] if players else ""))
    terms = (session.get("payment_rules") or {}).get("signed_terms")
    checked: list[str] = []
    missing: list[str] = []
    for p in players:
        j = joins.get(p) or {}
        at, sig = str(j.get("at") or ""), str(j.get("signature") or "")
        if not at or not sig:
            missing.append(p)
            note("join_signature", UNCHECKED, f"{p}: no signed {'creation' if p == creator else 'join'} in the "
                                              "record, so it is not shown that they entered this game")
            continue
        key = public_keys.get(p)
        if not key:
            missing.append(p)
            note("join_signature", UNCHECKED, f"{p}: no public key to check its signed entry with")
            continue
        stable = str(j.get("stable_id") or "")
        payload = (signed_session_create_payload(sid, stable, str(session.get("module_type") or ""), at, terms)
                   if p == creator else signed_session_join_payload(sid, stable, at))
        at_key = identity.signing_key_for(key, at)
        good = bool(at_key) and identity.verify(payload, sig, at_key)
        note("join_signature", OK if good else FAIL,
             f"{p}: " + (("signed creation" if p == creator else "signed join") + " is its own signature"
                         if good else "the signed entry does not match its key"))
        if good:
            checked.append(p)
    return ("incomplete" if missing else "complete"), checked, missing


def _rand_check(module, session: dict[str, Any], public_keys: dict[str, str] | None,
                relay_verdict: dict[str, Any] | None,
                log: list[dict[str, Any]] | None = None,
                lapsed: dict[str, dict[str, Any]] | None = None) -> tuple[str, str, str] | None:
    """The finding about a game's draws, or None for a game that draws from no round: the record check
    (`beacon_game.check_record`: commitments, rounds, signatures, reveals, the stored moves against the signed log,
    or a round named at creation), then, for a game that commits, a declared clock end the rules contradict
    (`clock_end_finding`), which a signed lapse of the timed-out seat (`lapsed`, from `lapse.read`) lets read "ok"."""
    drawn = beacon_game.check_record(module, session, public_keys, relay_verdict, log)
    if drawn is None:
        return None
    status, why = drawn
    moved = beacon_game.moved_names(session)            # a player renamed since: the state keeps the name it had
    if status == OK and module.USES_RAND and \
            (found := clock_end_finding(module, beacon_game.renamed(session.get("state") or {}, moved),
                                        beacon_game.renamed(relay_verdict, moved),
                                        list(session.get("participants") or []), lapsed)):
        status, why = found
    return "rand", status, why


def _without_times(value: Any) -> Any:
    """`value` without any `at` / `*_at` field (and `reveal_by`, the reveal deadline a game stamps with the clock): a
    replay stamps its own clock, which is not the game's."""
    if isinstance(value, dict):
        return {k: _without_times(v) for k, v in value.items()
                if not (k in ("at", "reveal_by") or str(k).endswith("_at"))}
    if isinstance(value, list):
        return [_without_times(v) for v in value]
    return value


def _replay_rand(module, session: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, str, str]:
    """A game that draws per turn: the signed log replayed through the rules, on the beacons the state stores,
    must give the board the relay stored (times aside). An illegal logged move fails here: `apply_action`
    raises on one."""
    state = beacon_game.replay_start(module, session)
    if state is None:
        return "replay", UNCHECKED, "the game's start cannot be rebuilt here, so its log was not replayed"
    replayed = getattr(module, "REPLAY_ACTIONS", None) or module.CHECKED_ACTIONS
    played = [e for e in entries if e.get("action") in replayed]
    for i, e in enumerate(played):
        try:
            state = module.apply_action(state, SessionAction(agent_id=e.get("sender", ""),
                                                             action_type=e.get("action", ""),
                                                             payload=turn_witness.as_played(e.get("payload", {})))).new_state
        except Exception as exc:  # noqa: BLE001
            return "replay", FAIL, f"the log's move {i} is not legal under the rules: {exc}"
    stored = (session.get("state") or {}).get("data") or {}
    if _without_times(state.data) != _without_times(stored):
        return "replay", FAIL, "replaying the signed moves does not give the board the relay stored"
    return "replay", OK, f"replaying the {len(played)} signed move(s) gives the stored board"


#: Ends only a clock can cause. A result of any other kind is decided by the rules alone (reveals in, board over).
CLOCK_TERMINATIONS = frozenset({"timeout", "unrevealed", "no_reveals", "forfeit"})


def rules_outcome(module, state: dict[str, Any], participants: list[str] | None = None) -> dict[str, Any] | None:
    """The result the rules give from a stored state with any `clock_end` taken away (the relay's word, not a rule),
    or None when the state does not decide the game or the rules cannot be run on it. A clock-caused end (timeout,
    unrevealed, forfeit, a void for a round lost for hours) is returned as it is: the caller says it is the clock's.
    `participants`: the session's signed players, which replace the unsigned `metadata.participants` the state
    carries (a relay-written list) when given."""
    from emporia.module_sdk import SessionState
    meta = {k: v for k, v in (state.get("metadata") or {}).items() if k != "clock_end"}
    if participants is not None:
        meta["participants"] = list(participants)
    data = {k: v for k, v in (state.get("data") or {}).items() if k != "clock_end"}
    try:
        over, outcome = module.is_terminal(SessionState.from_dict({**state, "metadata": meta, "data": data}))
    except Exception:  # noqa: BLE001
        return None
    return outcome if over and isinstance(outcome, dict) and outcome else None


relay_word_void = beacon_game.relay_word_void


def clock_end_finding(module, state: dict[str, Any], declared: dict[str, Any] | None,
                      participants: list[str] | None = None,
                      lapsed: dict[str, dict[str, Any]] | None = None) -> tuple[str, str] | None:
    """None only when the rules decide the stored state (without its `clock_end`) and agree with the declared result.
    Anything else is a finding, never a silent pass: UNCHECKED when no result is declared, when the rules cannot be
    run on the state or do not decide it, when the end is the clock's (a timeout, an unrevealed secret, a forfeit, a
    round lost for hours: only the relay's clock says it, though the winner and the seats named as refusing are
    compared) or a relay's own void; FAIL when the declared winner (or the seats named as refusing) is not what the
    rules give. Honest timeouts therefore read "unverified", except a timeout of a two-seat game whose timed-out seat signed
    its own lapse (`lapsed`, what `lapse.read` credited): that seat's word, with the rules' winner, is "ok" (B-DUE-3)."""
    if not declared:
        return UNCHECKED, "the relay declared no result for this game, so there is nothing to compare with the rules"
    if relay_word_void(declared) and (lost := beacon_game.lost_rounds_declared({"state": state}, declared)) \
            and lapse.void_agreed(participants, lapsed, lost):
        return None          # every seat signed this void (B-LOST-7): nobody was ended against, so no clock end is the relay's word
    outcome = rules_outcome(module, state, participants)
    if outcome is None:
        return UNCHECKED, ("the rules do not decide this game from its stored state (or cannot be run on it), so the "
                           "end the relay declared is its word")
    if relay_word_void(declared):
        return UNCHECKED, ("the relay ended this game as a void because it could not read a beacon round, yet the "
                           f"game's own state decides it ({outcome.get('winner') or 'a draw'}): the end is the "
                           "relay's word")
    lost = outcome.get("beacon_lost") is not None
    if not lost and (outcome.get("winner"), outcome.get("outcome_type")) != \
            (declared.get("winner"), declared.get("outcome_type")):
        return FAIL, (f"recomputing the result without the clock end gives {outcome.get('winner') or 'a draw'} "
                      f"({outcome.get('termination')}); the relay declared {declared.get('winner') or 'a draw'}")
    if not lost and "refused_by" in outcome and "refused_by" in declared and \
            set(outcome["refused_by"] or []) != set(declared["refused_by"] or []):
        return FAIL, (f"the rules name {', '.join(map(str, outcome['refused_by'] or [])) or 'nobody'} as the seat(s) "
                      "that did not reveal; the relay declared others")
    if not lost and outcome.get("termination") == "timeout" and lapse.owns_timeout(participants, declared, lapsed):
        return None          # the seat it cost signed it (B-DUE-3): the rules give the winner, and the loser says it ran out
    if lost or outcome.get("termination") in CLOCK_TERMINATIONS:
        return UNCHECKED, (f"the game ended on the clock ({outcome.get('termination')}): the rules give the same "
                           "winner, but when a seat ran out of time is the relay's clock, not anything a player signed")
    return None


def _names_now(session: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, str]:
    """`{the name a move was logged under: its player's name now}` for each player renamed since: the stored board keeps the
    old name, the seats and the replay have the new one."""
    seats = beacon_game.seats_by_stable_id(session)
    return {str(e["sender"]): now for e in log if isinstance(e, dict) and e.get("sender")
            and (now := seats.get(str(e.get("stable_id") or ""))) and now != e["sender"]}


def _replay(module, session: dict[str, Any], entries: list[dict[str, Any]],
            relay_verdict: dict[str, Any] | None, log: list[dict[str, Any]] | None = None) -> tuple[str, str, str]:
    # a draw from a round named at creation (dealt Blotto's weights) starts with the signature the game drew from
    # (`beacon_game.check_record` checks the signature)
    state = beacon_game.replay_start(module, session)
    outcome: dict[str, Any] | None = None
    for i, e in enumerate(entries):
        # `apply_action` overwrites a seat's commitment: a second seal, or one after an opening, is its signer's fault
        # and never silently the one that counts
        who, data = str(e.get("sender", "")), getattr(state, "data", None)
        if e.get("action") == "commit" and isinstance(data, dict) and "commitments" in data \
                and (data.get("phase") != "commit" or who in data["commitments"]):
            return "verdict", FAIL, f"the log's move {i}: {who} signed a second seal, or one after an opening"
        if e.get("action") == "commit" and isinstance(data, dict) and "commitments" in data and (why := sealed.commitment_problem(
                (e.get("payload") or {}).get("commitment"), held=data["commitments"], me=who)):
            return "verdict", FAIL, f"the log's move {i}: {who} signed a seal no table takes: {why}"
        # (the phase as the rules read it: a seat that left opens the reveal phase without a move, `in_play`)
        if e.get("action") == "reveal" and isinstance(data, dict) and "commitments" in data \
                and getattr(module, "in_play", lambda s: s)(state).data.get("phase") != "reveal":
            return "verdict", FAIL, f"the log's move {i}: {who} opened while the table was still sealing"
        # nor does it compare an opening with its seal: the relay did as it was played, and its word is not taken here
        if e.get("action") == "reveal" and isinstance(data, dict) and hasattr(module, "opening_problem") \
                and (why := module.opening_problem(data, who, turn_witness.as_played(e.get("payload", {})))):
            return "verdict", FAIL, f"the log's move {i}: {who} opened something it may not: {why}"
        try:
            res = module.apply_action(state, SessionAction(agent_id=e.get("sender", ""),
                                                           action_type=e.get("action", ""),
                                                           payload=turn_witness.as_played(e.get("payload", {}))))
        except Exception as exc:  # noqa: BLE001 — any rule failure is a verdict of FAIL, not a raise
            return "verdict", FAIL, f"the log's move {i} is not legal under the rules: {exc}"
        state = res.new_state
        if res.artifacts and isinstance(res.artifacts.get("result"), dict):
            outcome = res.artifacts["result"]
    # the board a reader is shown is the one the signed moves give (B-REPLAY-3), as for a game that draws (`_replay_rand`).
    # A set play's board is its moves' alone; a deal, a research table or a review stamps its own clock into its state
    # (`deadline`, `timestamp`), so a replay never gives that back and it is not asked to
    stored = beacon_game.renamed((session.get("state") or {}).get("data"), _names_now(session, log or []))
    if getattr(module, "QUEST_KIND", None) and isinstance(stored, dict) and _without_times(state.data) != _without_times(stored):
        return "verdict", FAIL, "replaying the signed moves does not give the board the relay stored"
    if relay_verdict is None:
        return "verdict", UNCHECKED, "the relay has not declared a result"
    if outcome is None:
        return "verdict", UNCHECKED, (f"the moves do not finish the game; the relay says it ended by "
                                      f"{relay_verdict.get('termination') or 'its clock'} — weigh the "
                                      f"receipts' acceptance times")
    same = (outcome.get("winner"), outcome.get("outcome_type")) == \
        (relay_verdict.get("winner"), relay_verdict.get("outcome_type"))
    how, said = outcome.get("termination"), relay_verdict.get("termination")
    if same and how and said and how != said:       # the moves finish the game: a clock or a walk-away did not end it
        return "verdict", FAIL, f"replaying the moves ends the game by {how}, the relay declared {said}"
    if same:
        return "verdict", OK, f"replaying the moves gives the relay's result ({outcome.get('winner') or 'draw'})"
    return "verdict", FAIL, (f"replaying the moves gives {outcome.get('winner') or 'a draw'}, the relay "
                             f"declared {relay_verdict.get('winner') or 'a draw'}")
