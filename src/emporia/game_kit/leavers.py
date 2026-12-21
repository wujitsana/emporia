"""Seats that left a running table (decision MP-D4): who is out, read from the state's `metadata`.

The relay writes `state.metadata["left"] = {agent_id: {"step": n, ...}}` when a seat leaves a table that has started
(never into `data`: a client replays the signed moves and requires the replay to equal the stored `data`). A game
that plays on without a seat (`InteractionModule.PLAYS_ON_WITHOUT_A_SEAT`) reads this in its own rules: whom a phase
waits on, who is ranked last. Pure: no relay, no clock.
"""

from __future__ import annotations

import re
from typing import Any

from emporia import turn_witness

KEY = "left"


def left_of(metadata: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """`{agent_id: mark}` of the seats that left, in the order they left. The mark always holds `step`, the table's
    step when it left, and may hold what the game asked to keep (`InteractionModule.seat_left`)."""
    raw = (metadata or {}).get(KEY)
    if not isinstance(raw, dict):
        return {}
    return {a: (m if isinstance(m, dict) else {}) for a, m in raw.items() if isinstance(a, str)}


def out_of(metadata: dict[str, Any] | None) -> list[str]:
    """The agents that left, in the order they left."""
    return list(left_of(metadata))


def active(participants: list[str], metadata: dict[str, Any] | None) -> list[str]:
    """The seats still in the game, in seat order."""
    gone = left_of(metadata)
    return [p for p in participants if p not in gone]


def with_left(metadata: dict[str, Any] | None, leaver: str, mark: dict[str, Any]) -> dict[str, Any]:
    """`metadata` with `leaver` marked as out (a seat already out keeps its first mark)."""
    gone = left_of(metadata)
    gone.setdefault(leaver, dict(mark))
    return {**(metadata or {}), KEY: gone}


def ranked_last(outcome: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A result of a table that played on without seats that left: those seats are named in `left` and in `out` (the
    seats that did not finish), so they are ranked last and counted as a loss and a walk-away (Craft reads `left`, the
    quests and Finish read `out`). The result of a table nobody left is returned as it was."""
    gone = out_of(metadata)
    if not gone or not isinstance(outcome, dict):
        return outcome
    return {**outcome, "left": gone, "out": list(dict.fromkeys([*(outcome.get("out") or []), *gone]))}


def forfeit_outcome(participants: list[str], metadata: dict[str, Any] | None, leaver: str) -> dict[str, Any]:
    """The result of a table that `leaver` left when it cannot play on: with one seat left in the game that seat wins
    by forfeit (`outcome_type` "forfeit"); with more (a game that does not play on without a seat) the leavers are
    ranked last, as a loss, and the seats still in the game draw (`tied`). Every seat that left is in `out` and `left`
    (Craft counts a loss, Finish a seat that did not finish, standing a walk-away), `refused_by` names them for the
    quests (the seat in play is paid). The relay stores it as the table's `clock_end`."""
    from emporia.game_kit.outcome import final_outcome
    gone = out_of(metadata)
    if leaver not in gone:
        gone.append(leaver)
    in_play = [p for p in participants if p not in gone]
    base: dict[str, Any] = {"out": gone, "left": gone, "refused_by": gone, "forfeited_by": leaver,
                            "reason": f"{', '.join(gone)} left the table"}
    if len(in_play) == 1:
        return final_outcome(in_play[0], "forfeit", "forfeit", **base)
    return final_outcome(None, "draw", "forfeit", tied=in_play, **base)


def carried(data: dict[str, Any], metadata: dict[str, Any] | None) -> dict[str, Any]:
    """A read copy of `data` that carries who left (`_left`), for a reader given the data alone; `data` itself when
    nobody left. Never stored."""
    gone = left_of(metadata)
    return {**data, "_left": gone} if gone else data


def in_data(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """`{agent_id: mark}` of the seats out, from a read copy of the game's data that carries them (`rand_game.ruled`):
    for the readers that are given the data alone (a phase's clock, a view). Iterating it gives the agents."""
    raw = data.get("_left")
    return {a: (m if isinstance(m, dict) else {}) for a, m in raw.items() if isinstance(a, str)} if isinstance(raw, dict) else {}


# ── the signed leave, kept in the game's log ─────────────────────────────────────────────────────────────────

#: A leave is the seat's own signed act (`wire.signed_session_leave_payload`, or for a game that draws from the beacon
#: `wire.signed_session_leave_v2_payload`), logged like a move: an entry whose `action` is "leave" and whose `sender` is
#: `LEAVE_SENDER` (not a seated name, and no stable id at the top of the entry, so a 2.1.2 verifier reads it as a move it
#: cannot match to a player and says "unchecked" instead of failing the game). A v1 leave's `payload` is `{"agent_id",
#: "stable_id", "at", "step"}`, its `signature` the leaver's over `(session id, stable id, at)`. A v2 leave's payload is
#: the signed payload and `agent_id`: its place is its witness's `prev` (strict), and no time is signed or read. The
#: entry sits in the hash chain, after every entry logged before it.
LEAVE = "leave"
LEAVE_SENDER = "table"


def is_leave(entry: Any) -> bool:
    """A seat's SIGNED leave (the seat's own signature is on it). The relay's word for a 2.1.2 client's leave is
    `is_unsigned_leave`; a check that reads a seat's own act reads this one and never the other."""
    return isinstance(entry, dict) and entry.get("action") == LEAVE and entry.get("sender") == LEAVE_SENDER


#: A 2.1.2 client's leave of a running table is a bare `POST /abandon` with no signature of the seat's over the act. The
#: relay takes it only from a player whose entries carry no signed settings (`game_settings.signed_by`) and logs it as ITS
#: OWN word: sender `LEAVE_SENDER`, the action below (never `LEAVE`: it is not shaped like a signed leave, and no check of
#: a seat's signature reads it), `unsigned` true and `by` "relay" in the payload, an empty signature. A verifier reads a game
#: that holds one as "unverified" (the seat's leave, and the result it caused, are the relay's word), and as FAIL when it
#: names a player whose entries carry signed settings (a 2.1.3 client always signs its leave). A 2.1.2 verifier reads it
#: as a table entry it cannot match to a player: "unchecked" in a game it replays by commitments, and not at all in a game
#: whose table acts are kept beside the chain (`SIDE_KEY`).
UNSIGNED_LEAVE = "leave_unsigned"
UNSIGNED_NOTE = ("a 2.1.2 client's leave: no signature of the seat covers it, so that the seat left, and the result "
                 "that followed, are the relay's word")


def is_unsigned_leave(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("action") == UNSIGNED_LEAVE and entry.get("sender") == LEAVE_SENDER \
        and "step_number" not in entry


def is_any_leave(entry: Any) -> bool:
    """A leave of either kind: the seat is out. For the readers that place a leave in the log or replay it; the ones that
    trust a seat's own act read `is_leave` alone."""
    return is_leave(entry) or is_unsigned_leave(entry)


def counts_as_left(session: dict[str, Any], entry: Any, keys: Any, log: list[dict[str, Any]] | None) -> bool:
    """The ONE reading a client takes before it lets an unsigned leave (`UNSIGNED_LEAVE`) release a secret or close a
    phase: the entry is the relay's word for a 2.1.2 client's leave, and it counts only for a seat of this table that
    `game_settings.proven_unsigned` PROVES a 2.1.2 client from what the seat itself signed (its entry verifies under the
    key this client already checks its moves with, it carries no settings claim, and it has signed no act only a 2.1.3
    client signs). A seat that is refuted or unknown never counts: the table waits for its clock instead. A signed leave is
    `is_leave`: the caller has checked its signature. `keys`: `{seat: key}`, `log`: the log the entries were read from."""
    from emporia import game_settings
    if not is_unsigned_leave(entry) or not isinstance(entry.get("payload"), dict):
        return False
    who = str(entry["payload"].get("agent_id") or "")
    if who not in (session.get("participants") or []):
        return False
    return game_settings.proven_unsigned(session, who, (keys or {}).get(who), log)[0] == game_settings.PROVEN


def unsigned_payload(agent_id: str, step: int) -> dict[str, Any]:
    """The logged payload of an unsigned leave: the seat, the step the relay saw the table at, and the marker."""
    return {"agent_id": agent_id, "step": step, "unsigned": True, "by": "relay", "note": UNSIGNED_NOTE}


def unsigned_leave_entries(log: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [e for e in log or [] if is_unsigned_leave(e)]


#: The action of a seat's closed-table confirmation in the public log (B-COMMIT-6): the player is the sender and the
#: signed `emporia:rand-confirm:v1` payload is the entry's payload. Like a leave it is not a move: no step, no replay.
CONFIRM = "rand_confirm"


def is_confirm(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("action") == CONFIRM and entry.get("sender") == LEAVE_SENDER \
        and "step_number" not in entry and isinstance(entry.get("payload"), dict) and entry["payload"].get("type") == "emporia:rand-confirm:v1"


def leave_entries(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in log if is_leave(e)]


#: A player's round proof (`wire.signed_round_proof_payload`, B-LOST-4) is logged the same way: sender `LEAVE_SENDER`,
#: action `ROUND_PROOF`, payload the signed payload and `agent_id`, the player's own signature. Like a leave it is not a
#: move (no step, no rationale), and a 2.1.2 verifier reads it as an entry it cannot match to a player: "unchecked",
#: never a failure.
ROUND_PROOF = "round_proof"


def is_round_proof(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("action") == ROUND_PROOF and entry.get("sender") == LEAVE_SENDER


#: THE closed list of the table acts this release knows (B-ZERO-2): a leave, the relay's word for a 2.1.2 client's leave,
#: a closed-table confirmation and a round proof. A signed table act of any other action is from a newer version.
TABLE_ACTIONS = (LEAVE, UNSIGNED_LEAVE, CONFIRM, ROUND_PROOF)
UNKNOWN_NOTE = "an act from a newer version this checker cannot read"
_ACT_TYPE = re.compile(r"emporia:[a-z0-9][a-z0-9-]*:v[0-9]{1,4}")


def is_unknown_act(entry: Any) -> bool:
    """A signed table act of a kind this release does not know (B-ZERO-2): an entry with an action that is not one of
    `TABLE_ACTIONS`, no step (it is no move) and a payload that says what it is, `type` "emporia:<name>:v<n>" (the shape
    of every signed act: a leave, a round proof, a future lapse), by the table or by a seat. Anything shaped like a known
    act (a known action) or like a move (a step, or no `type`) is not it: the rules for those apply. A reader skips it
    for every move and every draw, and reads the record "unverified" for it, never "fail"; a client never reveals a
    secret nor settles a phase because of it."""
    if not isinstance(entry, dict) or entry.get("genesis") or "step_number" in entry:
        return False
    action, pl = entry.get("action"), entry.get("payload")
    return (isinstance(action, str) and bool(action) and action not in TABLE_ACTIONS and isinstance(pl, dict)
            and isinstance(pl.get("type"), str) and _ACT_TYPE.fullmatch(pl["type"]) is not None)


def unknown_note(log: list[dict[str, Any]] | None) -> str:
    """Why a log reads "unverified" for the acts it holds that this release cannot read (`is_unknown_act`), or ""."""
    n = sum(1 for e in log or [] if is_unknown_act(e))
    return f"{n} act(s) in the log were not read: each is {UNKNOWN_NOTE} (it changes no move and no draw here)" if n else ""


def not_a_move(entry: Any) -> bool:
    """An entry of the log that is a player's own signed act about the table and not a move (a leave, a round proof, a
    closed-table confirmation), the relay's word for a 2.1.2 client's leave (`UNSIGNED_LEAVE`), or a signed table act of a
    newer version (`is_unknown_act`). The ONE predicate: every check that reads moves (`step_problem`, `unsigned_move`,
    `stored_moves`, the replay, the end of the play) skips by it, and the witness reading counts every entry."""
    return is_any_leave(entry) or is_round_proof(entry) or is_confirm(entry) or is_unknown_act(entry)


def round_proof_entries(log: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [e for e in log or [] if is_round_proof(e)]


# ── table acts kept beside the chain, for the games a 2.1.2 verifier replays move by move ────────────────────────

#: `state.metadata["table_acts"]`: the player-signed table acts (a leave, a round proof) of a game that 2.1.2's verifier
#: replays entry by entry, kept as they would be logged (sender `LEAVE_SENDER`, the player's own signature) but NOT in
#: the hash chain. A 2.1.2 verifier applies every chain entry through the game's rules and fails the game at one it does
#: not know (2.1.2 `verify.py` `_replay`); in 2.1.3 these acts are served in the record's state and read through ONE
#: function, `with_side_acts`, which places each after the chain block its witness's `prev` names. The place is signed
#: (the witness is in the signed payload), so a relay cannot move one; dropping one leaves the game's end the relay's word
#: (a timeout), which reads "unverified", and it cannot forge one (the player's signature).
SIDE_KEY = "table_acts"
MAX_SIDE_ACTS = 64


def replayed_by_previous(module: Any) -> bool:
    """THE predicate: whether a 2.1.2 verifier replays this game's whole log through its rules. It does for a game that
    does not draw from commitments (2.1.2 `verify.py:121-125` sends a `USES_RAND` game to the rand check, whose replay
    skips any action the game does not list, and every other game to `_replay`)."""
    return not getattr(module, "USES_RAND", False)


def side_acts(metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = (metadata or {}).get(SIDE_KEY)
    return [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []


def side_entry(action: str, payload: dict[str, Any], signature: str, after: str, timestamp: int) -> dict[str, Any]:
    """A table act as it is kept beside the chain: the shape of a logged entry without a block. `after`: the chain head
    when the relay took it (its own note; the place of an act with no witness, a 2.1.2 client's v1 leave); `timestamp`:
    the relay's clock when it took it (the caller's: the kernel reads no clock)."""
    return {"timestamp": int(timestamp), "sender": LEAVE_SENDER, "action": action, "payload": payload,
            "signature": signature, "side": True, "after": after}


def with_side_act(metadata: dict[str, Any] | None, entry: dict[str, Any]) -> dict[str, Any]:
    """`metadata` with `entry` kept beside the chain (at most `MAX_SIDE_ACTS`: the oldest stay)."""
    kept = side_acts(metadata)
    return {**(metadata or {}), SIDE_KEY: [*kept, entry][:MAX_SIDE_ACTS]}


def is_side(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("side") is True


def with_side_acts(session: dict[str, Any], log: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """`log` with the session's side acts placed: each after the chain block its witness's `prev` names (the table's
    start: after the genesis entry), several at one block in the order kept; an act whose `prev` names no block of the
    log is placed after the genesis entry, where the witness reading fails it. An act with no witness (a v1 leave) goes
    after the block the relay noted. Idempotent. The ONE place a reader gets the log of such a game; the hash chain's own
    check is of `chain_of(log)`."""
    if log is None or any(is_side(e) for e in log):
        return log
    side = side_acts((session.get("state") or {}).get("metadata"))
    if not side:
        return log
    start = turn_witness.start_of(session)
    block_at = {e["block_hash"]: i for i, e in enumerate(log) if isinstance(e, dict) and isinstance(e.get("block_hash"), str)}
    first = 0 if log and isinstance(log[0], dict) and log[0].get("genesis") else -1      # after the genesis entry
    placed: dict[int, list[dict[str, Any]]] = {}
    for act in side:
        w = turn_witness.of(act)
        if isinstance(w, dict):
            prev = w.get("prev")
            at = first if prev == start or prev == turn_witness.GENESIS else block_at.get(prev, first)
        else:
            after = act.get("after")
            at = first if after in (start, turn_witness.GENESIS, None) else block_at.get(after, len(log) - 1)
        placed.setdefault(at, []).append(act)
    out: list[dict[str, Any]] = list(placed.get(-1, []))
    for i, e in enumerate(log):
        out.append(e)
        out.extend(placed.get(i, []))
    return out


def chain_of(log: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """`log` without the acts kept beside the chain: what the hash chain's own check is given."""
    return [e for e in log or [] if not is_side(e)]


def logged_act(signed: dict[str, Any], agent_id: str) -> dict[str, Any]:
    """The payload a table act (v2 leave, round proof) is logged with: what its player signed, and the seat's name."""
    return {**signed, "agent_id": agent_id}


def leave_payload(agent_id: str, stable_id: str, at: str, step: int) -> dict[str, Any]:
    """The logged payload of a v1 leave (a 2.1.2 client's: `step` is the relay's own note of where the table was)."""
    return {"agent_id": agent_id, "stable_id": stable_id, "at": at, "step": step}


def v2_leave(entry: Any) -> bool:
    """Whether a logged leave is the v2 one (it carries a witness: its place in the log is signed)."""
    pl = entry.get("payload") if isinstance(entry, dict) else None
    return isinstance(pl, dict) and pl.get("type") == "emporia:session-leave:v2" and turn_witness.KEY in pl


def signed_ok(sid: str, entry: dict[str, Any], key: Any) -> tuple[bool, bool]:
    """`(good, v2)` for a logged leave: whether its signature is its player's, over the v2 payload (a logged leave that
    carries a witness: the key of the entry's time) or the v1 one (the key of its signed `at`). One check, for the
    verifier and for a client that reads the log (`signed_end`)."""
    from emporia import beacon_game, wire
    identity = beacon_game.signatures()
    pl = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    stable, signature = str(pl.get("stable_id") or ""), entry.get("signature", "") or ""
    if v2_leave(entry):
        at_key = identity.signing_key_for(key, entry.get("timestamp"))
        return bool(at_key) and identity.verify(wire.signed_session_leave_v2_payload(sid, stable, pl[turn_witness.KEY]),
                                                signature, at_key), True
    at = str(pl.get("at") or "")
    at_key = identity.signing_key_for(key, at) if at else ""
    return bool(at_key) and identity.verify(wire.signed_session_leave_payload(sid, stable, at), signature, at_key), False


def check_round_proofs(session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                       seats: dict[str, str]) -> list[tuple[str, str, str]]:
    """The findings `(check, status, detail)` about the round proofs in the log: each must be the signature of the
    player its payload names (a seat of this table) over `wire.signed_round_proof_payload`, and carry the chain's true
    signature of its round. Nothing is found for a table with none. (Where the proof sits in the log is the witness
    reading's.)"""
    from emporia import beacon, beacon_game, wire
    identity = beacon_game.signatures()
    sid = session["session_id"]
    out: list[tuple[str, str, str]] = []
    for i, e in enumerate(round_proof_entries(log)):
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who, stable = str(pl.get("agent_id") or ""), str(pl.get("stable_id") or "")
        rnd, bsig = pl.get("round"), str(pl.get("beacon_signature") or "")
        if seats.get(stable) != who or who not in (session.get("participants") or []):
            out.append(("round_proof", "fail", f"round proof {i}: {who or 'an unnamed seat'} is not the player its "
                                               "stable id names at this table"))
            continue
        key = public_keys.get(who)
        if not key:
            out.append(("round_proof", "unchecked", f"round proof {i}: no public key for {who}"))
            continue
        at_key = identity.signing_key_for(key, e.get("timestamp"))
        witness = pl.get(turn_witness.KEY)
        good = bool(at_key) and isinstance(rnd, int) and not isinstance(rnd, bool) and not turn_witness.shape_problem(witness) \
            and identity.verify(wire.signed_round_proof_payload(sid, stable, rnd, bsig, witness), e.get("signature", ""), at_key)
        if not good:
            out.append(("round_proof", "fail", f"round proof {i} ({who}): its signature does not match what was logged"))
        elif not beacon.verify(rnd, bsig):
            out.append(("round_proof", "fail", f"round proof {i} ({who}): round {rnd}'s signature is not drand's"))
        else:
            out.append(("round_proof", "ok", f"round proof {i} ({who}): drand round {rnd}, signed by its player"))
    return out


#: What a mark may hold that is the relay's own clock and no rule's: never signed, never compared. (A game that opens a
#: phase when a seat leaves says THAT it did in the mark, from the log; the relay writes WHEN beside it.)
CLOCK_FACTS = ("reveal_opened_at", "turn_passed_at")


def rule_mark(mark: dict[str, Any]) -> dict[str, Any]:
    """`mark` as the rules read it: without the relay's clock facts."""
    return {k: v for k, v in mark.items() if k not in CLOCK_FACTS}


def stamped(mark: dict[str, Any], now_ts: float, turn_passed: bool = False) -> dict[str, Any]:
    """`mark` with the relay's own clock facts: beside a phase it says it opened (`reveal_opened`), when it did; and,
    `turn_passed` (the seat that left was the one on the move clock, so the turn passed to the next seat with this
    leave), when: the next seat's move clock counts from then (`turn_passed_at`), never from the leaver's spent one."""
    from emporia.game_kit import clock
    out = {**mark, "reveal_opened_at": clock.iso(now_ts)} if mark.get("reveal_opened") else dict(mark)
    return {**out, "turn_passed_at": clock.iso(now_ts)} if turn_passed else out


def turn_passed_at(metadata: dict[str, Any] | None) -> Any:
    """The latest time a turn passed on by a leave of the seat that was to move (a datetime), or None: what a game with
    a move clock per turn counts the clock from when it is later than the turn's own start (`started_after_leave`)."""
    from datetime import datetime
    best = None
    for m in left_of(metadata).values():
        try:
            at = datetime.fromisoformat(str(m["turn_passed_at"]))
        except (KeyError, TypeError, ValueError):
            continue
        if at.tzinfo is not None and (best is None or at > best):
            best = at
    return best


def started_after_leave(data: dict[str, Any], metadata: dict[str, Any] | None, started_key: str) -> dict[str, Any]:
    """`data` with its move clock's start (`data[started_key]`) moved to the leave of the seat that was to move, when
    that is the later of the two: a seat that inherits a turn from a leaver gets a full move's time. The ONE place a
    leave moves a move clock; `data` itself when no such leave is later (or the start cannot be read)."""
    from datetime import datetime
    at = turn_passed_at(metadata)
    try:
        started = datetime.fromisoformat(str(data[started_key]))
    except (KeyError, TypeError, ValueError):
        return data
    if at is None or started.tzinfo is None or at <= started:
        return data
    return {**data, started_key: at.isoformat()}


def moves_before(entries: list[dict[str, Any]]) -> int:
    """How many moves a log prefix holds: the table's step as the signed log leaves it (a leave moves no step)."""
    return sum(1 for e in entries if isinstance(e, dict) and not e.get("genesis") and not not_a_move(e))


def _renamed_log(session: dict[str, Any], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from emporia import beacon_game
    players, named = set(session.get("participants") or []), beacon_game.seats_by_stable_id(session)
    return [{**e, "sender": named[str(e.get("stable_id"))]}
            if e.get("sender") not in players and str(e.get("stable_id") or "") in named else e for e in entries]


def _state_before(module: Any, session: dict[str, Any], prefix: list[dict[str, Any]],
                  marks: dict[str, dict[str, Any]]) -> Any:
    """The table's state as the signed log leaves it before a leave: the module's own `state_from_log` when it has one
    (a game whose moves carry their own recorded times, which a replay would not reproduce: it builds the board from
    the moves the log holds), else the log replayed through the rules from the start on the stored round. None when it
    cannot be rebuilt. A function of the log prefix and nothing else."""
    from emporia import beacon_game
    from emporia.module_sdk import SessionAction
    data = (session.get("state") or {}).get("data") or {}
    meta = (session.get("state") or {}).get("metadata") or {}
    if (hook := getattr(module, "state_from_log", None)) is not None:
        return hook(data, meta, [e for e in prefix if not not_a_move(e)], marks)
    state = beacon_game.replay_start(module, session)
    final = data.get("rand") or {}
    if state is not None and not getattr(module, "REPLAY_WITH_RAND", False) and final.get("beacon_sig") \
            and not (state.data.get("rand") or {}).get("beacon_sig"):
        state = module.with_beacon(state, final.get("round"), final["beacon_sig"])
    if state is None:
        return None
    player = replaying(module, list(session.get("participants") or []))
    for e in prefix:
        if is_confirm(e) or is_round_proof(e):
            continue
        try:
            state = player.apply_action(state, SessionAction(agent_id=e.get("sender", ""),
                                                             action_type=e.get("action", ""),
                                                             payload=turn_witness.as_played(e.get("payload", {})))).new_state
        except Exception:  # noqa: BLE001 - a log that cannot be replayed gives no state to recompute a mark on
            return None
    return state


def _mark_findings(session: dict[str, Any], log: list[dict[str, Any]], v2: set[str]) -> list[tuple[str, str, str]]:
    """The findings about the marks `metadata.left` holds: each mark is the relay's word until the module's own
    `seat_left` on the table as the signed log leaves it before the seat's leave gives the same, to the letter. The
    table is the log prefix and the step is the moves in it: no time is read (B-WITNESS-5), and the leave's place in
    the log is its witness's `prev`, which `turn_witness.read` holds to the entry just before. A stored mark that
    differs FAILs; a seat of a game that draws and plays on whose leave is not v2 (a 2.1.2 client's: nothing signs where
    in the log it was made, so the mark that puts the seat out is the relay's word) or whose state cannot be rebuilt is
    "unchecked": its mark decides the result. A game that draws nothing takes no witness on any act (the relay refuses
    one): there every act's place is the log's order, a leave's no less than a move's, and the mark is read from the
    log before it like a v2 leave's. A forfeit's mark is the step alone. `v2`: the seats whose leave is v2."""
    from emporia.module_sdk import MODULE_REGISTRY, InteractionModule, load_bundled_modules
    out: list[tuple[str, str, str]] = []
    stored = left_of((session.get("state") or {}).get("metadata"))
    players = list(session.get("participants") or [])
    load_bundled_modules()
    cls = MODULE_REGISTRY.get(session.get("module_type"))
    module = cls() if cls is not None else None
    entries = _renamed_log(session, [e for e in log if isinstance(e, dict) and not e.get("genesis")])
    witnessed = module is None or turn_witness.wants(type(module))      # (a game that draws: its acts sign their place)
    gone: dict[str, dict[str, Any]] = {}
    for i, e in enumerate(entries):
        if not is_any_leave(e):
            continue
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who = str(pl.get("agent_id") or "")
        mark = stored.get(who)
        if mark is None or who in gone:
            continue
        plays_on = (module is not None and len(active(players, {KEY: gone})) >= 3
                    and bool(module.PLAYS_ON_WITHOUT_A_SEAT))
        if who not in v2 and witnessed:
            if plays_on and (len(rule_mark(mark)) > 1 or type(module).seat_left is not InteractionModule.seat_left):
                out.append(("leave_mark", "unchecked", f"{who}'s leave is a 2.1.2 client's: nothing signs where in the "
                                                       "log it was made, so the mark that puts the seat out of the "
                                                       "game is the relay's word"))
            gone[who] = mark
            continue
        want = {"step": moves_before(entries[:i])}
        if plays_on:
            state = _state_before(module, session, entries[:i], gone)
            if state is None:
                out.append(("leave_mark", "unchecked", f"{who}'s mark cannot be rebuilt from the signed log"))
                gone[who] = mark
                continue
            try:
                want = {**want, **module.seat_left(state, who)}
            except Exception:  # noqa: BLE001 - a rule that cannot run on the rebuilt state gives no mark to compare
                out.append(("leave_mark", "unchecked", f"{who}'s mark cannot be recomputed from the signed log"))
                gone[who] = mark
                continue
        if rule_mark(mark) != want:
            out.append(("leave_mark", "fail", f"the record's mark for {who}'s leave is {rule_mark(mark)}, and the signed "
                                              f"log before the leave gives {want}"))
        else:
            out.append(("leave_mark", "ok", f"{who}'s mark is what the signed log before its leave gives"))
        gone[who] = mark
    return out


def unsigned_findings(session: dict[str, Any], log: list[dict[str, Any]] | None,
                      keys: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
    """The findings `(check, status, detail)` about the leaves the relay took on its own word (`UNSIGNED_LEAVE`, a 2.1.2
    client's bare abandon): "unchecked" for each (the seat's leave, and the result it caused, are the relay's word: the
    game reads "unverified", never "ok"), FAIL for one whose seat `game_settings.proven_unsigned` REFUTES as a 2.1.2 client
    (a 2.1.3 client always signs its leave: its entries carry signed settings, its served entry is not its signature, or it
    signed an act only a 2.1.3 client signs) or that is no seat of the table. A seat whose entry or key the record does not
    give (`keys` None: a reader with no keys) is "unchecked" with the reason. Nothing is found for a log with none. The ONE
    place that reads them."""
    from emporia import game_settings
    seated = list(session.get("participants") or [])
    out: list[tuple[str, str, str]] = []
    for i, e in enumerate(unsigned_leave_entries(log)):
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who = str(pl.get("agent_id") or "")
        if who not in seated:
            out.append(("leave_unsigned", "fail", f"unsigned leave entry {i}: {who or 'an unnamed seat'} is not a seat "
                                                   "of this table"))
            continue
        verdict, why = game_settings.proven_unsigned(session, who, (keys or {}).get(who), log)
        if verdict == game_settings.REFUTED:
            out.append(("leave_unsigned", "fail", f"unsigned leave entry {i} names {who}, who is not shown to be a 2.1.2 "
                                                   f"client: {why}. A 2.1.3 client signs its leave, so a leave of that "
                                                   "seat with no signature of its own is not one it made"))
        else:
            out.append(("leave_unsigned", "unchecked", f"unsigned leave of {who}: {UNSIGNED_NOTE}"
                        + (f" ({why})" if why else "")))
    return out


def unsigned_status(session: dict[str, Any], log: list[dict[str, Any]] | None,
                    keys: dict[str, Any] | None = None) -> tuple[str, str] | None:
    """`(status, why)` of the worst of `unsigned_findings` (a failure first), or None: the one reading `check_record` takes."""
    found = unsigned_findings(session, log, keys)
    for want in ("fail", "unchecked"):
        for _, status, why in found:
            if status == want:
                return status, why
    return None


def check_leaves(session: dict[str, Any], log: list[dict[str, Any]], public_keys: dict[str, str],
                 seats: dict[str, str], declared: dict[str, Any] | None) -> list[tuple[str, str, str]]:
    """The findings `(check, status, detail)` about the seats that left a running table. A relay fact in `metadata`
    is nobody's word until the seat's own signed leave backs it: every seat in `metadata.left` must have a leave
    entry whose signature is its player's, every leave entry must be shown in `metadata.left`, and a forfeit
    (`outcome_type` "forfeit", or `forfeited_by`) must be one a signed leave of the losing seat caused and must name
    the winner the rules give. `seats`: stable id -> seat. A v1 leave (a 2.1.2 client's) must be later than its seat's
    signed join (a leave signed at a waiting table, then joined again, is not a forfeit of the table that started); a
    v2 leave's place is its witness (`turn_witness.read`; one that names no head of this log FAILs here), and every field of a mark in `metadata.left` is recomputed
    from the signed log before it (`_mark_findings`). Nothing is found for a table nobody left."""
    from emporia import wire
    sid = session["session_id"]
    meta = (session.get("state") or {}).get("metadata") or {}
    stored = left_of(meta)
    joins = (session.get("creation") or {}).get("joins") or {}
    out: list[tuple[str, str, str]] = []
    signed: dict[str, int] = {}
    v2: set[str] = set()
    # what a v2 leave's witness may name: the table's start or a block of the chain (B-WITNESS-2, read here too, so a
    # record whose draws are not read, or a game that draws nothing, still holds a leave to a place in its own log)
    heads = {turn_witness.start_of(session), turn_witness.GENESIS} | {
        e["block_hash"] for e in chain_of(log) if isinstance(e, dict) and isinstance(e.get("block_hash"), str)}
    for i, e in enumerate(leave_entries(log)):
        pl = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        who, stable, at = str(pl.get("agent_id") or ""), str(pl.get("stable_id") or ""), str(pl.get("at") or "")
        if stable not in seats and who in (session.get("participants") or []) and who not in seats.values():
            # the record ties no stable id to this seat (no signed join, no commitment): whose leave it is cannot be
            # shown, and it is not shown to be another's either (never better than "unverified")
            out.append(("leave_signature", "unchecked", f"leave entry {i}: the record ties no stable id to {who} (no "
                                                        "signed join), so it is not shown the leave is its player's"))
            signed[who] = i
            continue
        if seats.get(stable) != who or who not in (session.get("participants") or []):
            out.append(("leave_signature", "fail", f"leave entry {i}: {who or 'an unnamed seat'} is not the player "
                                                   "its stable id names at this table"))
            continue
        key = public_keys.get(who)
        if not key:
            out.append(("leave_signature", "unchecked", f"leave entry {i}: no public key for {who}"))
            signed[who] = i
            continue
        good, is_v2 = signed_ok(sid, e, key)
        out.append(("leave_signature", "ok" if good else "fail",
                    f"leave entry {i} ({who}): " + ("signed by its player" if good else
                                                    "signature does not match what was logged")))
        if not good:
            continue
        signed[who] = i
        if is_v2:
            prev = (turn_witness.of(e) or {}).get("prev")
            if prev not in heads:       # (where it is placed, the witness reading holds it to the entry before; this
                out.append(("leave_signature", "fail", f"{who}'s leave names a log head this log does not hold: entries "
                                                       "were taken out or changed after it was signed"))   # holds anywhere)
                continue
            v2.add(who)
            continue
        joined = wire.when_of(str((joins.get(who) or {}).get("at") or ""))
        left_at = wire.when_of(at)
        if joined is None:
            out.append(("leave_time", "unchecked", f"{who}'s leave: the record carries no signed join to place it "
                                                   "after, so it is not shown that it was not signed at a waiting table"))
        elif left_at is None or left_at <= joined:
            out.append(("leave_time", "fail", f"{who}'s leave is signed at {at}, not later than the join that seated "
                                              "it: a leave of a table that was still waiting, not of this one"))
    out.extend(unsigned_findings(session, log, public_keys))
    relayed = {str((e.get("payload") or {}).get("agent_id") or "") for e in unsigned_leave_entries(log)
               if isinstance(e.get("payload"), dict)} & set(session.get("participants") or [])
    for who in relayed & set(signed):
        out.append(("leave_signature", "fail", f"the log holds both a signed leave of {who}'s and an unsigned leave the "
                                               "relay took on its own word"))
    for who in stored:
        if who not in signed and who not in relayed:
            out.append(("leave_signature", "fail", f"the record says {who} left the table, and its log holds no leave "
                                                   "signed by that player"))
    for who in (*signed, *relayed):
        if who not in stored:
            out.append(("leave_signature", "fail", f"the log holds {who}'s leave and the record does not show "
                                                   "the seat out"))
    out.extend(_mark_findings(session, log, v2))
    stored_end = meta.get("clock_end") if isinstance(meta.get("clock_end"), dict) else {}
    for end in [x for x in (declared, meta.get("clock_end")) if isinstance(x, dict)]:
        loser = end.get("forfeited_by")
        if not loser and end is declared and end.get("outcome_type") == "forfeit":
            # a published result row names the winner, not the seat that forfeited: the stored end (checked in this
            # loop too) names it, and the row's winner must still be the one the rules give for that seat
            loser = stored_end.get("forfeited_by")
        if end.get("outcome_type") != "forfeit" and not loser:
            continue
        if (loser not in signed and loser not in relayed) or loser not in stored:
            out.append(("leave_signature", "fail", f"the result is a forfeit by {loser or 'a seat it does not name'} "
                                                   "and the log holds no leave of that player's"))
            continue
        before = {k: v for k, v in stored.items() if k != loser}
        want = forfeit_outcome(list(session.get("participants") or []), {KEY: before}, loser)
        if (want.get("winner"), want.get("outcome_type")) != (end.get("winner"), end.get("outcome_type")):
            out.append(("leave_signature", "fail", f"the forfeit names {end.get('winner') or 'a draw'}; the seats "
                                                   f"left in the game give {want.get('winner') or 'a draw'}"))
    return out


class replaying:
    """A module as a replay of the signed log reads it: a leave entry is applied as the relay applied it (`seat_left`,
    the seat marked in `metadata`, the table over when the rules or a forfeit say so); every other move is the module's
    own. `replaying.of(module, session, log)` is the module itself for a table nobody left. Nothing here reads a time."""

    def __init__(self, module: Any, participants: list[str]) -> None:
        self._module = module
        self._participants = list(participants)

    @classmethod
    def of(cls, module: Any, session: dict[str, Any], log: list[dict[str, Any]]):
        meta = (session.get("state") or {}).get("metadata") or {}
        return cls(module, session.get("participants") or []) if (left_of(meta) or any(is_any_leave(e) for e in log)) else module

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)

    @property
    def REPLAY_ACTIONS(self) -> tuple[str, ...]:
        base = getattr(self._module, "REPLAY_ACTIONS", None) or self._module.CHECKED_ACTIONS
        return (*base, LEAVE, UNSIGNED_LEAVE)

    def apply_action(self, state: Any, action: Any):
        from emporia.module_sdk import SessionResult, SessionState
        m = self._module
        if action.action_type not in (LEAVE, UNSIGNED_LEAVE):
            return m.apply_action(state, action)
        who = str((action.payload or {}).get("agent_id") or "")
        if who not in self._participants or who in left_of(state.metadata):
            raise ValueError(f"{who or 'a seat'} cannot leave: it is not at the table or is out already")
        plays_on = len(active(self._participants, state.metadata)) >= 3 and m.PLAYS_ON_WITHOUT_A_SEAT
        mark = {"step": state.step_number, **(m.seat_left(state, who) if plays_on else {})}
        marked = SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                              metadata=with_left(state.metadata, who, mark))
        if plays_on:
            over, outcome = m.is_terminal(marked)
        else:
            over, outcome = True, forfeit_outcome(self._participants, state.metadata, who)
        return SessionResult(success=True, new_state=marked, artifacts={"result": outcome} if over else None)
