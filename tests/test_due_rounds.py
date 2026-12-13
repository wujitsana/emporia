"""Due rounds wired into the games (B-DUE-1, B-DUE-2): what each game reads of its own table (`emporia.due_rounds`, the
`BeaconGame` methods), when a relay's move clock is up for a table held to rounds, and what a record of such a table must
show. No relay and no network here: the table is a state, a session dict and a log, and the beacon is a function.
The same rules played end to end through the tools are `tests/test_due_rounds_contract.py`."""
from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any

import pytest

from emporia import beacon, beacon_game, clock_rounds, due_rounds, rand, rand_game
from emporia import game_settings as gs
from emporia.beacon_game import FAIL, UNCHECKED
from emporia.module_sdk import MODULE_REGISTRY, SessionState, load_bundled_modules

BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
SPILLWAY, SPILLWAY2 = "emporia:spillway:v1", "emporia:spillway:v2"
DUE_GAMES = (BARGAIN, DICE, AUCTION, SPILLWAY, SPILLWAY2)

T0 = 1_800_000_000.0                        # a time in the test's own era: every round below is derived from it
R = rand.round_at(T0)                       # the table's round
SEATS = ["a", "b"]
LIMIT = 600
K = clock_rounds.k_rounds(LIMIT)            # 200 rounds


def module(module_type: str):
    load_bundled_modules()
    return MODULE_REGISTRY[module_type]()


def table_data(**extra: Any) -> dict[str, Any]:
    return {"rand": {"round": R, "beacon_sig": "ab" * 48, "commits": {}}, "move_time_limit_s": LIMIT, **extra}


# ── what each game reads ────────────────────────────────────────────────────────────────────────────────────────

def test_each_game_reads_the_round_its_awaited_act_is_due_before_from_its_own_table():
    """B-DUE-1: Spillway chained to the round the move before named, Liar's dice and Bargain a time bank by the moves made,
    the auction by phase; nothing once the play is over or before the table has a round."""
    spill, v2 = module(SPILLWAY), module(SPILLWAY2)
    for game in (spill, v2):
        assert game.due_round(table_data(moves=[])) == R + K
        assert game.due_round(table_data(moves=[{"round": R + 250}])) == R + 250 + K
        assert game.due_round(table_data(moves=[{"round": R + 250}, {"round": R + 301}])) == R + 301 + K
    dice, bargain = module(DICE), module(BARGAIN)
    assert [dice.due_round(table_data(bids=[{}] * n)) for n in (0, 1, 5)] == [R + K, R + 2 * K, R + 6 * K]
    assert [bargain.due_round(table_data(offers=[{}] * n)) for n in (0, 1, 3)] == [R + K, R + 2 * K, R + 4 * K]
    auction = module(AUCTION)
    assert auction.due_round(table_data(phase="commit")) == R + K
    assert auction.due_round(table_data(phase="reveal")) == R + 2 * K
    for game in (spill, dice, bargain, auction):
        assert game.due_round(table_data(ended={"how": "x"})) is None and game.due_round(table_data(voided={"by": "a"})) is None
        assert game.due_round({"move_time_limit_s": LIMIT, "rand": {}}) is None           # no table round yet
        assert game.due_round({"rand": {"round": R}}) is None                              # no limit stated


def test_a_games_deadlines_are_never_fewer_seconds_than_its_limit_and_keep_their_order():
    """B-DUE-1, as a property over many tables: whatever the limit and the moves made, an act is due at least `limit`
    seconds after the round its clock starts from, and later acts are due no earlier than the ones before them."""
    rng = random.Random(2113)
    dice, spill = module(DICE), module(SPILLWAY)
    for _ in range(300):
        limit = rng.randint(30, 43200)
        table = rng.randint(1_000_000, 90_000_000)
        k = clock_rounds.k_rounds(limit)
        assert k * rand.PERIOD_S >= limit
        base = {"rand": {"round": table}, "move_time_limit_s": limit}
        banked = [dice.due_round({**base, "bids": [{}] * n}) for n in range(rng.randint(1, 12))]
        assert all((b - table) * rand.PERIOD_S >= limit * (i + 1) for i, b in enumerate(banked))
        assert banked == sorted(banked) and len(set(banked)) == len(banked)
        named = table
        for _ in range(rng.randint(1, 8)):
            due = spill.due_round({**base, "moves": [{"round": named}] if named != table else []})
            assert (due - named) * rand.PERIOD_S >= limit and due - named == k
            named += rng.randint(5, 60)


def test_the_acts_of_a_signed_log_are_each_given_their_due_round_in_the_games_own_way():
    """B-DUE-1, B-DUE-2: `act_dues` reads the log (the order of the acts, the round a drop named, the phase of a bid), the
    same schedule `due_round` reads from the table: act i of a banked game is due at the table's round + (i + 1) x k."""
    data = table_data()
    dice = module(DICE)
    acts = [{"action": "bid", "payload": {}}, {"action": "bid", "payload": {}}, {"action": "liar", "payload": {}}]
    assert dice.act_dues(data, acts) == [R + K, R + 2 * K, R + 3 * K]
    spill = module(SPILLWAY)
    drops = [{"action": "drop", "payload": {"round": R + 30}}, {"action": "drop", "payload": {"round": R + 70}},
             {"action": "drop", "payload": {"round": R + 99}}]
    assert spill.act_dues(data, drops) == [R + K, R + 30 + K, R + 70 + K]
    auction = module(AUCTION)
    acts = [{"action": "commit", "payload": {}}] * 3 + [{"action": "reveal", "payload": {"move": 4, "nonce": "n"}}] * 3
    assert auction.act_dues(data, acts) == [R + K] * 3 + [R + 2 * K] * 3
    assert auction.deadline_bound({"action": "reveal", "payload": {"move": 4}})
    assert not auction.deadline_bound({"action": "reveal", "payload": {"s": "00", "nonce": "11"}})   # the secret's reveal: no deadline


# ── when the move clock is up ──────────────────────────────────────────────────────────────────────────────────────

def _dice_state(*, marked: bool, started: float, bids: int = 0) -> SessionState:
    data = {**table_data(bids=[{"n": i} for i in range(bids)]), "players": 2, "seats": SEATS, "ended": None, "voided": None,
            "turn_started_at": datetime.fromtimestamp(started, UTC).isoformat()}
    meta = {"participants": SEATS, **({gs.CLOCK_ROUNDS_KEY: True} if marked else {})}
    return SessionState(data=data, current_agent="a", step_number=bids, metadata=meta)


@pytest.fixture
def at(monkeypatch):
    """Set the relay's clock (the game clock and the beacon clock read by live checks) to a unix time."""
    def set_time(ts: float) -> None:
        monkeypatch.setattr(rand_game, "now", lambda: datetime.fromtimestamp(ts, UTC))
        monkeypatch.setattr(rand_game, "beacon_now", lambda now_ts=None: ts if now_ts is None else now_ts)
    return set_time


def test_a_marked_tables_clock_is_up_only_once_its_due_round_is_published(at):
    """B-DUE-1: the relay takes an act only while its due round is not published (`clock_rounds.may_take`)."""
    dice = module(DICE)
    due = R + K
    first = rand.round_time(R)
    state = _dice_state(marked=True, started=first)
    at(rand.round_time(due) - 1.0)
    assert not dice.move_time_up(state, "turn_started_at")
    at(rand.round_time(due) + 1.0)
    assert dice.move_time_up(state, "turn_started_at")


def test_a_marked_tables_time_bank_keeps_the_time_a_seat_did_not_use_and_an_unmarked_table_plays_on_the_relay_clock(at):
    """B-DUE-1: the first bid came early, so the second is due at the table's round + 2k rounds, long after the relay's
    clock (that bid's time + the limit) ran out. The same table without every seat's guard is on the relay's clock."""
    dice = module(DICE)
    early = rand.round_time(R) + 30.0
    marked, plain = _dice_state(marked=True, started=early, bids=1), _dice_state(marked=False, started=early, bids=1)
    at(early + LIMIT + 60.0)                                  # the relay's clock for that bid ran out a minute ago
    assert dice.move_time_up(plain, "turn_started_at")
    assert not dice.move_time_up(marked, "turn_started_at")
    at(rand.round_time(R + 2 * K) + 1.0)                       # the second bid's due round is published
    assert dice.move_time_up(marked, "turn_started_at")


def test_a_marked_table_held_for_a_round_it_cannot_read_is_never_timed_out_for_that_wait(at):
    """B-DUE-1, B-HOLD-1: the due round is published, but the relay's own move clock stands still while it holds the table
    (the sweep moves `turn_started_at` forward), so the end comes later than the due round, which is always provable."""
    dice = module(DICE)
    at(rand.round_time(R + K) + 5.0)
    held = _dice_state(marked=True, started=rand.round_time(R + K) + 4.0)        # the hold moved the start to the last look
    assert not dice.move_time_up(held, "turn_started_at")
    state = _dice_state(marked=True, started=rand.round_time(R))
    state.data["rand"].pop("beacon_sig")                       # the round the table stands on is not stored here
    assert not dice.move_time_up(state, "turn_started_at"), "nobody is timed out for the relay's wait"


# ── the record of a marked table (B-DUE-2) ─────────────────────────────────────────────────────────────────────────

@pytest.fixture
def drand(monkeypatch):
    """A beacon whose true signature of round n is `sig<n>`."""
    monkeypatch.setattr(beacon, "bls_available", lambda: True)
    monkeypatch.setattr(beacon_game, "drand_signed", lambda n, s: s == f"sig{n}")


def session(module_type: str = DICE, *, marked: bool = True, end: dict[str, Any] | None = None, step: int = 1,
            data_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    joins = {p: {"settings": {"sha256": "x", "guards": ["clock-rounds"] if marked else [], "signature": "s" * 64}}
             for p in SEATS}
    data = {**table_data(bids=[{"n": 1}], ended=None, voided=None), **(data_extra or {})}
    end = {"winner": "b", "outcome_type": "won", "termination": "timeout", "due_round": R + 2 * K,
           "due_signature": f"sig{R + 2 * K}"} if end is None else end
    return {"session_id": "sess_due", "module_type": module_type, "participants": SEATS, "creation": {"joins": joins},
            "state": {"data": data, "metadata": {"participants": SEATS, "clock_end": end}, "step_number": step}}


def entry(step: int, action: str = "bid", sender: str = "a", **payload: Any) -> dict[str, Any]:
    return {"action": action, "sender": sender, "step_number": step, "payload": payload}


def test_an_end_on_time_that_names_the_due_round_with_its_signature_stands_even_when_it_came_much_later(drand):
    """B-DUE-2: later than the due round is always provable; the check never reads a time."""
    dice = module(DICE)
    assert due_rounds.problem(dice, session(), [entry(0)]) is None
    assert due_rounds.end_due(dice, session()) == R + 2 * K


def test_an_end_on_time_that_cannot_be_shown_to_come_after_its_due_round_fails(drand):
    """B-DUE-2: a clock end naming another round than the signed data fixes (an early one), with no signature or a signature
    that is not drand's, or one whose awaited act is in the signed log, is a FAIL."""
    dice = module(DICE)
    good = session()["state"]["metadata"]["clock_end"]
    for why, change, words in (
            ("an earlier round", {"due_round": R + K, "due_signature": f"sig{R + K}"}, "fixes round"),
            ("no round", {"due_round": None}, "fixes round"),
            ("no signature", {"due_signature": None}, "no true signature"),
            ("a signature of another round", {"due_signature": f"sig{R + 2 * K + 1}"}, "no true signature"),
            ("a made-up signature", {"due_signature": "00" * 48}, "no true signature")):
        status, text = due_rounds.problem(dice, session(end={**good, **change}), [entry(0)])
        assert status == FAIL and words in text, why
    status, text = due_rounds.problem(dice, session(), [entry(0), entry(1, sender="b")])      # the act it waited for is there
    assert status == FAIL and "holds it" in text
    status, text = due_rounds.problem(dice, session(), None)                                    # no log: not checked, never ok
    assert status == UNCHECKED and "no signed log" in text


def test_a_table_that_is_not_marked_or_whose_end_is_not_on_the_move_limit_reads_as_it_always_did(drand):
    """B-DUE-2, B-N1-4: one seat without the guard (a 2.1.2 client signs no claim) and the check says nothing; so for a
    void or a leave's forfeit, which are not an end on a move deadline."""
    dice = module(DICE)
    bad = {"winner": "b", "outcome_type": "won", "termination": "timeout", "due_round": 5, "due_signature": "no"}
    assert due_rounds.problem(dice, session(marked=False, end=bad), [entry(0), entry(1)]) is None
    one = session(end=bad)
    one["creation"]["joins"]["b"]["settings"]["guards"] = []
    assert due_rounds.problem(dice, one, [entry(0)]) is None and due_rounds.end_due(dice, one) == 0
    assert due_rounds.problem(dice, session(end={**bad, "termination": "void"}), [entry(0)]) is None
    leave = {**bad, "termination": "forfeit", "forfeited_by": "a"}      # a leave's forfeit is the seat's own signed act
    assert due_rounds.problem(dice, session(end=leave), [entry(0)]) is None
    assert due_rounds.problem(dice, session(end={}), [entry(0)]) is None


def test_the_record_check_carries_the_due_round_verdict_so_every_reader_reads_one_answer(drand):
    """B-DUE-2: `beacon_game.check_record` is what `verify`, the export check and `scripts/verify_beacon.py` call, so a
    forged end is one FAIL in all of them; the script has no verdict of its own about due rounds."""
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "scripts" / "verify_beacon.py"
    text = src.read_text(encoding="utf-8")
    assert "check_record" in text and "end_problem" not in text and "due_rounds.problem" not in text
    bad = session(end={"winner": "b", "outcome_type": "won", "termination": "timeout", "due_round": R + 1,
                       "due_signature": f"sig{R + 1}"})
    found = beacon_game.check_record(module(DICE), bad, None, None, [entry(0)])
    assert found is not None and found[0] == FAIL and "fixes round" in found[1]


def test_an_act_whose_own_witness_reached_its_due_round_is_late_and_fails(drand):
    """B-DUE-2 (`clock_rounds.act_late_problem`): the witness's `seen` is the newest round the signer had read when it first
    read the head it acted on. At or after the round the act was due before, it was made too late."""
    dice = module(DICE)

    def with_seen(*seen: int) -> list[dict[str, Any]]:
        return [entry(i, "bid" if i < len(seen) - 1 else "liar", "ab"[i % 2], witness={"prev": "x", "seen": s})
                for i, s in enumerate(seen)]
    on_time = with_seen(R + K - 1, R + 2 * K - 1, R + 3 * K - 1)
    assert due_rounds.late_problem(dice, session(), on_time) == ""
    late = with_seen(R + K - 1, R + 2 * K, R + 3 * K - 1)
    assert "acted after its deadline" in due_rounds.late_problem(dice, session(), late)
    assert due_rounds.late_problem(dice, session(marked=False), late) == ""                  # not marked: as it always was
    unwitnessed = [entry(0), entry(1, "liar")]
    assert due_rounds.late_problem(dice, session(), unwitnessed) == ""                       # no witness: unverified, never a fail here
    spill = module(SPILLWAY)
    drops = [entry(0, "drop", channel=1, round=R + 30, witness={"prev": "x", "seen": R + K - 1}),
             entry(1, "drop", "b", channel=2, round=R + 90, witness={"prev": "y", "seen": R + 30 + K})]
    assert "acted after its deadline" in due_rounds.late_problem(spill, session(SPILLWAY), drops)


def test_the_state_the_relay_reads_carries_the_marked_rule_under_one_key():
    """B-DUE-1: `state.metadata.clock_rounds` is the one stated fact; `rand_game.ruled` copies it to a read copy of the data
    (never stored), and the three names for it are one."""
    assert gs.CLOCK_ROUNDS_KEY == due_rounds.KEY == "clock_rounds"
    assert rand_game.ruled({"x": 1}, {"clock_rounds": True})[rand_game.CLOCK_ROUNDS_KEY] is True
    assert rand_game.CLOCK_ROUNDS_KEY not in rand_game.ruled({"x": 1}, {"clock_rounds": False})
    assert rand_game.CLOCK_ROUNDS_KEY not in rand_game.ruled({"x": 1}, {})


# ── the client signs the guard ─────────────────────────────────────────────────────────────────────────────────────

def test_a_client_signs_clock_rounds_only_for_a_relay_that_holds_tables_to_it_and_a_game_that_has_a_schedule():
    """B-DUE-1: the guard rides the signed claim, only where the relay's /health says `clock_rounds` and the game has due
    rounds (`CLOCK_ROUNDS`); every other claim is as before."""
    health = {gs.HEALTH_FLAG: True, gs.HEALTH_CLOCK_ROUNDS: True}
    kept = gs.claim_from_health(health, {"players": 2}, commits=True, creation=False, clock_rounds=True)
    assert "clock-rounds" in kept["guards"]
    assert "clock-rounds" not in gs.claim_from_health({gs.HEALTH_FLAG: True}, {"players": 2}, commits=True, creation=False,
                                                      clock_rounds=True)["guards"]       # a relay that does not say it
    assert "clock-rounds" not in gs.claim_from_health(health, {"players": 2}, commits=True, creation=False)["guards"]
    assert gs.claim_from_health({}, {"players": 2}, commits=True, creation=False, clock_rounds=True) is None   # no claims at all
    assert all(gs.keeps_clock_rounds(module(t)) for t in DUE_GAMES)
    assert not gs.keeps_clock_rounds(module("emporia:tesseract:v2"))         # its rounds already are its deadlines
    assert not gs.keeps_clock_rounds(module("emporia:blotto:v2"))
