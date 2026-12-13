"""One due round, three readers (B-DUE-1, B-DUE-2, B-HOLD-1, B-HOLD-2): over a set of table states (what the table has played,
the move limit, the relay's wait marks: none, a beacon hold, a restart's hold, both, a mark that does not count) the relay's
sweep, the client's stop and the verifier read ONE due round, and each reads it from the same pure function. Pure: a state,
a session dict and a clock the test sets as an input (nothing here is patched to skip what is tested).

The relay: `module.due_round` of the table with its marks (`rand_game.ruled`), and the end on time (`move_time_up`, Liar's dice
as the real method; every game by `round_gate.due_open`, the one test `move_time_up` makes): open before the due round is
published, closed from it. The client: `rand_moves.stop_problem`, which names the due round it reads and stops
`clock_rounds.CLIENT_MARGIN_ROUNDS` before it. The verifier: `due_rounds.end_due` of the record, and `act_dues` of its log."""
# ruff: noqa: F811
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pytest

from emporia import (
    beacon_clock,
    clock_rounds,
    due_rounds,
    rand,
    rand_game,
    rand_moves,
    restart_grace,
    round_gate,
    turn_witness,
)
from emporia.module_sdk import SessionState
from tests.test_due_rounds import (  # noqa: F401
    AUCTION,
    DICE,
    SEATS,
    SPILLWAY,
    R,
    at,
    module,
    session,
    table_data,
)

META = {"clock_rounds": True}
LIMITS = (30, 600, 3600)
#: A move clock that started long before the table's round: the relay's own seconds are always out, so only the due round decides.
OLD_START = rand.round_time(R) - 10_000.0
MARGIN = clock_rounds.CLIENT_MARGIN_ROUNDS
STOP_WORDS = re.compile(r"due before drand round (\d+)")

#: (module type, what the table has played, the round its deadline counts from, the action a client would send)
STATES = {
    "dice, no bid": (DICE, {"bids": []}, R, "bid"),
    "dice, three bids": (DICE, {"bids": [{}] * 3}, R, "bid"),
    "spillway, first drop": (SPILLWAY, {"moves": []}, R, "drop"),
    "spillway, after a drop naming a round": (SPILLWAY, {"moves": [{"round": R + 37}]}, R + 37, "drop"),
    "auction, commit phase": (AUCTION, {"phase": "commit"}, R, "commit"),
    "auction, reveal phase": (AUCTION, {"phase": "reveal"}, R, "reveal"),
}


def _acts(module_type: str, extra: dict[str, Any]) -> list[dict[str, Any]]:
    """The signed log's deadline-bound acts that lead to (and include) the act the table waits on."""
    if module_type == DICE:
        return [{"action": "bid", "payload": {}}] * (len(extra["bids"]) + 1)
    if module_type == SPILLWAY:
        return [{"action": "drop", "payload": {"round": m["round"]}} for m in extra["moves"]] + [{"action": "drop", "payload": {}}]
    return [{"action": "reveal" if extra["phase"] == "reveal" else "commit", "payload": {"move": 4, "nonce": "n"}}]


def _mark_cases(mod: Any, data: dict[str, Any], base: int, plain_due: int, limit: int) -> dict[str, dict[str, float]]:
    """The wait marks a table can carry, each keyed as the relay keys it (the round the deadline counts from)."""
    grace = restart_grace.grace_s(limit)
    down = rand.round_time(plain_due) + 150.0            # the relay came back 150 s after the due round: it was down across it
    cases: dict[str, dict[str, float]] = {"no mark": {}}
    hold = rand.round_time(base + 7) + 1.0               # a beacon hold released 7 rounds after the round
    cases["beacon hold"] = {str(base): hold}
    cases["hold past the old due round"] = {str(base): rand.round_time(plain_due + 30) + 1.0}
    cases["mark older than the round"] = {str(base): rand.round_time(base) - 5.0}
    cases["mark past the 72-hour give-up"] = {str(base): rand.round_time(base) + rand_game.BEACON_GIVE_UP_S + 10.0}
    cases["mark on another round"] = {str(base + 1): hold}
    found = due_rounds.restart_hold(mod, data, META, down, grace)
    assert found is not None and found[0] == base, "the relay was down across the due round: the restart must hold it"
    cases["restart"] = {str(found[0]): found[1]}
    both = due_rounds.restart_hold(mod, data, {**META, "beacon_wait": {str(base): hold}}, down, grace)
    assert both is not None and both[0] == base and both[1] == down, "a restart later than a hold replaces the hold's mark"
    cases["hold, then restart"] = {str(both[0]): both[1]}
    assert due_rounds.restart_hold(mod, data, {**META, "beacon_wait": {str(base): down + 500.0}}, down, grace) is None, \
        "a restart earlier than the mark the table has moves nothing"
    return cases


def _expected(base: int, plain_due: int, marks: dict[str, float]) -> int:
    """The due round worked out from the rule alone (B-HOLD-1, `round_gate.held_from`): a mark on the round the deadline counts
    from that is later than the round and within the give-up moves the deadline to the first round after it; any other mark
    changes nothing."""
    mark = marks.get(str(base))
    if mark is None or not (0 < mark - rand.round_time(base) <= rand_game.BEACON_GIVE_UP_S):
        return plain_due
    return plain_due + max(0, rand.round_at(mark) + 1 - base)


@pytest.mark.parametrize("state", sorted(STATES))
def test_the_relay_the_client_and_the_verifier_read_one_due_round_for_every_hold_restart_and_limit(state, at, monkeypatch):
    """B-DUE-1, B-HOLD-1 (three-party agreement): for each game state x limit x set of wait marks, (1) the relay's due round is
    the one the rule gives (`max(base, round_at(mark) + 1) + what is left of the schedule`, never earlier than the plain
    schedule), (2) the relay's end on time opens exactly at that round's publication, (3) the client stops
    `CLIENT_MARGIN_ROUNDS` before it and names that same round, and (4) the verifier's `end_due` and the last of `act_dues`
    are that same round."""
    module_type, extra, base, action = STATES[state]
    mod = module(module_type)
    monkeypatch.setattr(beacon_clock, "floor", lambda: None)            # this machine's clock is what the test says it is
    for limit in LIMITS:
        k = clock_rounds.k_rounds(limit)
        data = table_data(**extra, move_time_limit_s=limit)
        plain_due = mod.due_round(data)
        assert plain_due is not None and plain_due >= base + k
        for label, marks in _mark_cases(mod, data, base, plain_due, limit).items():
            where = f"{state}, limit {limit}, {label}"
            meta = {**META, **({"beacon_wait": marks} if marks else {})}
            want = _expected(base, plain_due, marks)
            assert want >= plain_due, where                              # a relay's mark only ever moves a deadline later
            # the relay
            due = mod.due_round(rand_game.ruled(data, meta))
            assert due == want, f"relay, {where}"
            assert round_gate.due_open(due, rand.round_time(due) - 1.0) and not round_gate.due_open(due, rand.round_time(due) + 1.0), where
            # the client: the table as the record's session dict states it
            sess = session(module_type, data_extra={**extra, "move_time_limit_s": limit})
            sess["state"]["metadata"] = {**sess["state"]["metadata"], **({"beacon_wait": marks} if marks else {})}
            quiet = rand.round_time(due - MARGIN - 1) + 0.5
            assert rand_moves.stop_problem(mod, sess, action, quiet) == "", f"client, {where}: stopped a round too early"
            for later in (rand.round_time(due - MARGIN) + 0.5, rand.round_time(due) + 0.5):
                why = rand_moves.stop_problem(mod, sess, action, later)
                found = STOP_WORDS.search(why)
                assert found and int(found.group(1)) == due, f"client, {where}: {why!r}"
            # the verifier
            assert due_rounds.end_due(mod, sess) == due, f"verifier end_due, {where}"
            ruled = rand_game.ruled(sess["state"]["data"], sess["state"]["metadata"])
            assert mod.act_dues(ruled, _acts(module_type, extra))[-1] == due, f"verifier act_dues, {where}"
            assert due_rounds.held_end(mod, sess) == (due != plain_due), f"held reading, {where}"


@pytest.mark.parametrize("marks_label", ["no mark", "restart", "hold, then restart"])
def test_the_relays_move_clock_of_liars_dice_opens_at_the_due_round_every_reader_agrees_on(at, marks_label):
    """B-DUE-1, B-HOLD-1: the real `move_time_up` of a marked Liar's dice table whose relay-side seconds are long out ends it
    exactly when the round `due_round` (and so the client and the verifier) names is published, with a restart's or a hold's
    mark counted: one round earlier it is not up, at it it is."""
    mod = module(DICE)
    for limit in LIMITS:
        data = table_data(bids=[{}], move_time_limit_s=limit)
        plain_due = mod.due_round(data)
        marks = _mark_cases(mod, data, R, plain_due, limit)[marks_label]
        meta = {"participants": SEATS, **META, **({"beacon_wait": marks} if marks else {})}
        full = {**data, "players": 2, "seats": SEATS, "ended": None, "voided": None,
                "turn_started_at": datetime.fromtimestamp(OLD_START, UTC).isoformat()}
        state = SessionState(data=full, current_agent="a", step_number=1, metadata=meta)
        due = mod.due_round(rand_game.ruled(full, meta))
        assert due == _expected(R, plain_due, marks)
        at(rand.round_time(due) - 1.0)
        assert not mod.move_time_up(state, "turn_started_at"), f"limit {limit}, {marks_label}: up before round {due}"
        at(rand.round_time(due) + 1.0)
        assert mod.move_time_up(state, "turn_started_at"), f"limit {limit}, {marks_label}: not up at round {due}"


def test_a_chains_head_is_read_one_way_by_the_relay_and_by_a_client(tmp_path, monkeypatch):
    """B-WITNESS-1, B-DUE-3: `turn_witness.head_of_chain` (a client over the audit chain it fetched) and
    `session_audit.head_of` (the relay over the public file) give the same head for a log with only its genesis entry, with
    acts, and with an act kept beside the chain served after them (no block: the head is still the last block's); a log with no
    entry has none ("")."""
    import json

    from emporia import session_audit
    monkeypatch.setattr(session_audit, "_PUBLIC_DIR", tmp_path / "public")
    monkeypatch.setattr(session_audit, "_PRIVATE_DIR", tmp_path / "private")
    genesis = {"genesis": True, "block_hash": "GENESIS"}
    blocks = [{"sender": "a", "action": "bid", "block_hash": "ab" * 32}, {"sender": "b", "action": "bid", "block_hash": "cd" * 32}]
    for name, chain in (("only", [genesis]), ("one", [genesis, blocks[0]]), ("two", [genesis, *blocks])):
        (tmp_path / "public").mkdir(exist_ok=True)
        (tmp_path / "public" / f"{name}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in chain))
        assert turn_witness.head_of_chain(chain) == session_audit.head_of(name) == chain[-1]["block_hash"], name
    beside = {"sender": "x", "action": "leave", "side": True, "after": "ab" * 32}      # served in the audit chain, never in the file
    assert turn_witness.head_of_chain([genesis, *blocks, beside]) == session_audit.head_of("two") == "cd" * 32
    assert turn_witness.head_of_chain([]) == "" and session_audit.head_of("none") == ""
    assert turn_witness.head_of_chain([genesis, {"sender": "a"}]) == "", "a last block that names no hash has no head"


def test_the_delivery_is_found_past_blocks_that_are_no_move_but_never_before_the_last_move():
    """Review S7: a closed-table confirmation, a round proof or a leave appended after the turn was handed over moves the
    chain's head; `kept_delivery` looks back over such blocks to the last move, and never past it."""
    from emporia.game_kit import leavers
    sess = {"session_id": "s"}
    genesis = {"genesis": True, "block_hash": "GENESIS"}
    move1 = {"sender": "a", "action": "bid", "step_number": 0, "block_hash": "11" * 32}
    move2 = {"sender": "b", "action": "bid", "step_number": 1, "block_hash": "22" * 32}
    confirm = {"sender": leavers.LEAVE_SENDER, "action": leavers.CONFIRM, "block_hash": "33" * 32,
               "payload": {"type": "emporia:rand-confirm:v1"}}
    proof = {"sender": leavers.LEAVE_SENDER, "action": leavers.ROUND_PROOF, "block_hash": "44" * 32}
    beside = {"sender": "x", "action": "leave", "side": True, "after": "22" * 32}
    kept = {"22" * 32: 7}                                  # the model was handed its turn at move2's head
    chain = [genesis, move1, move2]
    assert turn_witness.kept_delivery(chain, sess, kept) == 7
    assert turn_witness.kept_delivery([*chain, confirm], sess, kept) == 7
    assert turn_witness.kept_delivery([*chain, confirm, proof, beside], sess, kept) == 7
    assert turn_witness.kept_delivery([*chain, proof], sess, {"44" * 32: 9, **kept}) == 9, "the newest head kept wins"
    # a head before the last move is a head before the awaited step: never taken
    assert turn_witness.kept_delivery([*chain, {**move2, "block_hash": "55" * 32, "step_number": 2}, confirm], sess, kept) is None
    assert turn_witness.kept_delivery(chain, sess, {"11" * 32: 3}) is None
    assert turn_witness.kept_delivery(chain, sess, None) is None and turn_witness.kept_delivery(None, sess, kept) is None
    assert turn_witness.kept_delivery([genesis, confirm], sess, kept) is None
