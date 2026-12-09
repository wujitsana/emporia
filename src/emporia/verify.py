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
  revealed secret hashes to its commitment, and recomputing both hands gives the
  values and points the relay published.
- **The relay's verdict is what the rules give.** The moves are replayed
  through the game's own module, here. A game ended by the clock cannot be
  replayed without the times, so it is reported as such, with the receipts'
  acceptance times as the evidence to weigh.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from emporia import identity
from emporia.rand_game import ruled
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, stored_only_note
from emporia.session_audit import verify_chain_entries
from emporia.wire import signed_action_payload

OK, FAIL, UNCHECKED = "ok", "fail", "unchecked"


def _payload_sha(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_game(*, session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                receipts: list[dict[str, Any]], relay_key: str | list[str] | None,
                relay_verdict: dict[str, Any] | None) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []

    def note(check: str, status: str, detail: str, **evidence: Any) -> None:
        findings.append({"check": check, "status": status, "detail": detail, **evidence})

    sid = session["session_id"]
    entries = [e for e in log if not e.get("genesis")]

    chain_ok, why = verify_chain_entries(log)
    note("log_chain", OK if chain_ok else FAIL, why)

    for i, e in enumerate(entries):
        sender, sig = e.get("sender", ""), e.get("signature", "")
        if "step_number" not in e or "rationale" not in e:
            note("move_signature", UNCHECKED, f"entry {i} was logged without step and rationale (before P144)",
                 block_hash=e.get("block_hash"))
            continue
        key = public_keys.get(sender)
        if not key:
            note("move_signature", UNCHECKED, f"entry {i}: no public key for {sender}", block_hash=e.get("block_hash"))
            continue
        signed = signed_action_payload(e.get("stable_id", ""), e.get("action", ""), e.get("payload", {}),
                                       e.get("rationale", ""), sid, e["step_number"],
                                       say=e.get("say", ""), model_commit=e.get("model_commit", ""),
                                       say_tags=e.get("say_tags"))
        # P245: the key the player had when the relay logged the move.
        at_key = identity.signing_key_for(key, e.get("timestamp"))
        good = bool(at_key) and identity.verify(signed, sig, at_key)
        note("move_signature", OK if good else FAIL,
             f"entry {i} ({sender} {e.get('action')}): " + ("signed by its player" if good else
                                                             "signature does not match what was logged"),
             block_hash=e.get("block_hash"))

    coverage, joins_checked, joins_missing = _check_joins(session, public_keys, note)

    by_hash = {e.get("block_hash"): e for e in entries}
    for r in receipts:
        if r.get("session_id") != sid:
            continue
        # P191: a relay that rotated its key signed older receipts with an older
        # key in the chain the agent trusts; each receipt checks against its own.
        trusted = [relay_key] if isinstance(relay_key, str) else list(relay_key or [])
        named = r.get("relay_public_key")
        signed_by_relay = identity.verify_action_receipt(r, named if named in trusted or not trusted else trusted[-1])
        if not signed_by_relay:
            note("receipt", FAIL, f"receipt for step {r.get('step_number')} is not signed by the relay key",
                 receipt=r)
            continue
        if trusted and named not in trusted:
            note("receipt", FAIL, "receipt signed by a different relay key than the one pinned", receipt=r)
            continue
        logged = by_hash.get(r.get("block_hash"))
        if logged is None:
            note("receipt", FAIL, (f"the relay accepted {r.get('agent_id')}'s {r.get('action_type')} at "
                                   f"{r.get('accepted_at')} and its public log does not contain it"), receipt=r)
        elif _payload_sha(logged.get("payload", {})) != r.get("payload_sha256"):
            note("receipt", FAIL, "the logged move differs from the move the relay accepted", receipt=r)
        else:
            note("receipt", OK, f"{r.get('action_type')} accepted at {r.get('accepted_at')} is in the log")

    from emporia.module_sdk import load_bundled_modules
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(session["module_type"])
    if cls is None:
        note("verdict", UNCHECKED, stored_only_note(session["module_type"]))
    else:
        if getattr(cls, "USES_RAND", False):
            note(*_rand_check(cls(), session, public_keys, relay_verdict))    # its clock-bound end is not replayed
            if getattr(cls, "REPLAY_WITH_RAND", False):     # a draw per turn: the log is replayed on the stored beacons
                note(*_replay_rand(cls(), session, entries))
        else:
            if drawn := _creation_draw_check(cls(), session, relay_verdict):     # dealt Blotto: its weights round
                note(*drawn)
            note(*_replay(cls(), session, entries, relay_verdict))

    failed = [f for f in findings if f["status"] == FAIL]
    return {"session_id": sid, "verdict": "fail" if failed else "ok", "failures": len(failed),
            "unchecked": sum(f["status"] == UNCHECKED for f in findings), "findings": findings,
            "joins_checked": joins_checked, "joins_missing": joins_missing, "joins_coverage": coverage}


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


def _rand_check(module, session: dict[str, Any], public_keys: dict[str, str],
                relay_verdict: dict[str, Any] | None) -> tuple[str, str, str]:
    """`emporia:rand:v1`: the draws were what nobody could choose, and the published result follows."""
    from emporia import beacon, rand, wire
    players = list(session.get("participants") or [])
    data = (session.get("state") or {}).get("data") or {}
    r = data.get("rand") or {}
    commits = ((session.get("config") or {}).get("rand") or {}).get("commits") or {}
    sid = session["session_id"]
    if session.get("status") not in ("completed", "abandoned"):
        return "rand", UNCHECKED, "the game is not over, so its secrets are not revealed yet"
    if len(players) < module.MIN_PARTICIPANTS:
        return "rand", UNCHECKED, "the game ended before it started, so nothing was drawn"
    for seat, p in enumerate(players):
        c = commits.get(p)
        if not c or c.get("seat") != seat:
            return "rand", FAIL, f"{p} has no commitment for seat {seat}"
        key = public_keys.get(p)
        if not key:
            return "rand", UNCHECKED, f"no public key for {p} to check its commitment"
        signed = wire.signed_rand_commit_payload(sid, c.get("stable_id", ""), seat, c["hash"], c["beacon_round"],
                                                 c["at"])
        at_key = identity.signing_key_for(key, c.get("at")) if c.get("at") else key
        if not (at_key and identity.verify(signed, c.get("signature", ""), at_key)):
            return "rand", FAIL, f"{p}'s commitment is not its own signature"
        if why := rand.commit_round_problem(c["at"], c["beacon_round"]):
            return "rand", FAIL, f"{p}'s commitment: {why}"
        if "seen" in c and not identity.verify(       # the commitments it signed as already in (a client that signs them)
                wire.signed_rand_seen_payload(sid, c.get("stable_id", ""), seat, c["hash"], c["seen"]),
                c.get("seen_signature", ""), at_key):
            return "rand", FAIL, f"{p}'s signed set of earlier commitments is not its own signature"
    for seat, p in enumerate(players):      # the closed set: what each player signed is what sits before its seat
        if "seen" in commits[p] and commits[p]["seen"] != rand.seen_hash((commits[q] for q in players), seat):
            return "rand", FAIL, (f"{p} (seat {seat}) signed a different set of earlier commitments than the "
                                  f"record holds before its seat. The statement is {p}'s own, under its key: "
                                  f"either {p} signed a set that was not the table's, or a commitment was put in, "
                                  f"taken out or changed ahead of seat {seat} after {p} joined. The record does "
                                  "not say which, so this draw cannot be shown to be one nobody chose")
    rnd = max(int(c["beacon_round"]) for c in commits.values())
    if r.get("round") != rnd or r.get("scope") != sid:
        return "rand", FAIL, "the game's round or scope is not the one its commitments name"
    sig = r.get("beacon_sig")
    if (sig or r.get("beacons")) and not beacon.bls_available():
        return "rand", UNCHECKED, beacon.BLS_MISSING             # not a forged signature: the check cannot run
    for b_round, b_sig in (r.get("beacons") or {}).items():       # a draw per turn: every round it used
        if not str(b_round).isdigit() or int(b_round) < 1:
            return "rand", FAIL, f"the stored beacons name {b_round!r}, which is not a drand round"
        if int(b_round) == rnd and b_sig == sig:
            continue                                              # the game's own round: checked just below
        if not beacon.verify(int(b_round), b_sig):
            return "rand", FAIL, f"the stored beacon for round {b_round} is not drand's signature (pinned key)"
    if not sig:
        return "rand", UNCHECKED, "the game ended before its beacon round was needed: no hands were drawn"
    if not beacon.verify(rnd, sig):
        return "rand", FAIL, f"the stored beacon for round {rnd} is not drand's signature (pinned key)"
    for p, rev in (r.get("reveals") or {}).items():
        if not hasattr(module, "reveal_problem"):
            return "rand", UNCHECKED, "this game's module has no check of a revealed secret"
        if why := module.reveal_problem(commits[p], rev):
            return "rand", FAIL, f"{p}'s reveal: {why}"
    if why := module.rand_problem(ruled(data, (session.get("state") or {}).get("metadata")), players, relay_verdict):
        return "rand", FAIL, why
    if found := clock_end_finding(module, session.get("state") or {}, relay_verdict):
        return "rand", *found
    return "rand", OK, (f"commitments are the players' own, round {rnd} is drand's, "
                        f"{len(r.get('reveals') or {})} revealed secret(s) recompute to what was published")


def _creation_draw_check(module, session: dict[str, Any],
                         relay_verdict: dict[str, Any] | None) -> tuple[str, str, str] | None:
    """A game that takes a public draw from a round named at its creation, with no commitments (dealt Blotto's field
    weights; `module.creation_round`): the round is the one the game was created with and was named ahead of the
    creator's signed time, the scope is the game's id, the stored signature is drand's (BLS, pinned key), and what
    the game stored of the draw is what that signature gives. None for a game with no such round."""
    from emporia import beacon, rand
    data = (session.get("state") or {}).get("data") or {}
    rnd = module.creation_round(data)
    if rnd is None:
        return None
    sid = session["session_id"]
    players = list(session.get("participants") or [])
    r = data.get("rand") or {}
    try:
        named = module.creation_round(module.initial_state(players, session.get("config") or {}).data)
    except Exception:  # noqa: BLE001 - a config the module cannot start from is a record that cannot be checked
        named = None
    if named != rnd:
        return "rand", FAIL, f"the state draws from drand round {rnd}, and the game was created naming {named}"
    if r.get("scope") != sid:
        return "rand", FAIL, "the scope of the game's draw is not the game's id"
    sig = r.get("beacon_sig")
    if not sig:
        if why := module.rand_problem(data, players, relay_verdict):
            return "rand", FAIL, why
        return "rand", UNCHECKED, f"the game ended before drand round {rnd} was needed: nothing was drawn"
    if not beacon.bls_available():
        return "rand", UNCHECKED, beacon.BLS_MISSING             # not a forged signature: the check cannot run
    if not beacon.verify(rnd, sig):
        return "rand", FAIL, f"the stored beacon for round {rnd} is not drand's signature (pinned key)"
    if why := module.rand_problem(data, players, relay_verdict):
        return "rand", FAIL, why
    creation = session.get("creation") or {}
    creator = str(creation.get("creator") or (players[0] if players else ""))
    at = ((creation.get("joins") or {}).get(creator) or {}).get("at")
    if not at:
        return "rand", UNCHECKED, (f"round {rnd} is drand's and the draw is what it gives, but the record carries no "
                                   "signed creation time, so it is not shown that the round was named ahead")
    if why := rand.commit_round_problem(at, rnd):
        return "rand", FAIL, f"the round named at creation: {why}"
    return "rand", OK, (f"round {rnd} was named ahead at creation, is drand's, and the draw the game used is what "
                        "it gives")


def _without_times(value: Any) -> Any:
    """`value` without any `at` / `*_at` field: a replay stamps its own clock, which is not the game's."""
    if isinstance(value, dict):
        return {k: _without_times(v) for k, v in value.items() if not (k == "at" or str(k).endswith("_at"))}
    if isinstance(value, list):
        return [_without_times(v) for v in value]
    return value


def _replay_rand(module, session: dict[str, Any], entries: list[dict[str, Any]]) -> tuple[str, str, str]:
    """A game that draws per turn: the signed log replayed through the rules, on the beacons the state stores,
    must give the board the relay stored (times aside). An illegal logged move fails here: `apply_action`
    raises on one."""
    state = module.replay_state(session)
    if state is None:
        return "replay", UNCHECKED, "the game's start cannot be rebuilt here, so its log was not replayed"
    replayed = getattr(module, "REPLAY_ACTIONS", None) or module.CHECKED_ACTIONS
    played = [e for e in entries if e.get("action") in replayed]
    for i, e in enumerate(played):
        try:
            state = module.apply_action(state, SessionAction(agent_id=e.get("sender", ""),
                                                             action_type=e.get("action", ""),
                                                             payload=e.get("payload", {}))).new_state
        except Exception as exc:  # noqa: BLE001
            return "replay", FAIL, f"the log's move {i} is not legal under the rules: {exc}"
    stored = (session.get("state") or {}).get("data") or {}
    if _without_times(state.data) != _without_times(stored):
        return "replay", FAIL, "replaying the signed moves does not give the board the relay stored"
    return "replay", OK, f"replaying the {len(played)} signed move(s) gives the stored board"


#: Ends only a clock can cause. A result of any other kind is decided by the rules alone (reveals in, board over).
CLOCK_TERMINATIONS = frozenset({"timeout", "unrevealed", "no_reveals", "forfeit"})


def rules_outcome(module, state: dict[str, Any]) -> dict[str, Any] | None:
    """The result the rules give from a stored state with any `clock_end` taken away (the relay's word, not a rule),
    or None when the state does not decide the game. A clock-caused end (timeout, unrevealed, forfeit, a void for a
    round lost for hours) is returned as None too: only the clock says it."""
    from emporia.module_sdk import SessionState
    meta = {k: v for k, v in (state.get("metadata") or {}).items() if k != "clock_end"}
    data = {k: v for k, v in (state.get("data") or {}).items() if k != "clock_end"}
    try:
        over, outcome = module.is_terminal(SessionState.from_dict({**state, "metadata": meta, "data": data}))
    except Exception:  # noqa: BLE001
        return None
    if not (over and outcome) or outcome.get("termination") in CLOCK_TERMINATIONS \
            or outcome.get("beacon_lost") is not None:
        return None
    return outcome


def relay_word_void(declared: dict[str, Any]) -> bool:
    """A void no player asked for: the relay's own (a round it could not read, or a game an older relay voided and
    this one settled later). Recomputing cannot tell it from a lie: a round unreadable for hours may be readable later."""
    return declared.get("termination") == "void" and not declared.get("voided_by")


def clock_end_finding(module, state: dict[str, Any], declared: dict[str, Any] | None) -> tuple[str, str] | None:
    """`(status, why)` when a declared end disagrees with what the rules give from the stored state without its
    `clock_end`, else None. Only a game the rules decide can be contradicted: a clock end of a game they do not decide
    (timeout, unrevealed, forfeit) is the relay's word and there is nothing to compare. A relay's own void of a game
    the rules do decide is UNCHECKED (the round may have been unreadable for hours); another winner is a FAIL."""
    outcome = rules_outcome(module, state)
    if outcome is None or not declared:
        return None
    if relay_word_void(declared):
        return UNCHECKED, ("the relay ended this game as a void because it could not read a beacon round, yet the "
                           f"game's own state decides it ({outcome.get('winner') or 'a draw'}): the end is the "
                           "relay's word")
    if (outcome.get("winner"), outcome.get("outcome_type")) == (declared.get("winner"), declared.get("outcome_type")):
        return None
    return FAIL, (f"recomputing the result without the clock end gives {outcome.get('winner') or 'a draw'} "
                  f"({outcome.get('termination')}); the relay declared {declared.get('winner') or 'a draw'}")


def _replay(module, session: dict[str, Any], entries: list[dict[str, Any]],
            relay_verdict: dict[str, Any] | None) -> tuple[str, str, str]:
    state = module.initial_state(list(session["participants"]), session.get("config") or {})
    final = (session.get("state") or {}).get("data") or {}
    drawn, sig = module.creation_round(final), (final.get("rand") or {}).get("beacon_sig")
    if drawn is not None and sig and module.creation_round(state.data) == drawn:
        # a draw from a round named at creation (dealt Blotto's weights): the replay starts with the signature the
        # game drew from, as the relay had it before the first move (`_creation_draw_check` checks the signature)
        state = module.with_beacon(state, drawn, sig)
    outcome: dict[str, Any] | None = None
    for i, e in enumerate(entries):
        try:
            res = module.apply_action(state, SessionAction(agent_id=e.get("sender", ""),
                                                           action_type=e.get("action", ""),
                                                           payload=e.get("payload", {})))
        except Exception as exc:  # noqa: BLE001 — any rule failure is a verdict of FAIL, not a raise
            return "verdict", FAIL, f"the log's move {i} is not legal under the rules: {exc}"
        state = res.new_state
        if res.artifacts and isinstance(res.artifacts.get("result"), dict):
            outcome = res.artifacts["result"]
    if relay_verdict is None:
        return "verdict", UNCHECKED, "the relay has not declared a result"
    if outcome is None:
        return "verdict", UNCHECKED, (f"the moves do not finish the game; the relay says it ended by "
                                      f"{relay_verdict.get('termination') or 'its clock'} — weigh the "
                                      f"receipts' acceptance times")
    same = (outcome.get("winner"), outcome.get("outcome_type")) == \
        (relay_verdict.get("winner"), relay_verdict.get("outcome_type"))
    if same:
        return "verdict", OK, f"replaying the moves gives the relay's result ({outcome.get('winner') or 'draw'})"
    return "verdict", FAIL, (f"replaying the moves gives {outcome.get('winner') or 'a draw'}, the relay "
                             f"declared {relay_verdict.get('winner') or 'a draw'}")
