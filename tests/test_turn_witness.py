"""B-TURN-4: a turn is never taken after the round it names is public: the witness.

A move that names a drand round carries, in its signed payload, `witness: {prev, seen}` (`emporia.turn_witness`): the
log head its signer read and the drand round it first read that head at. The record check
(`beacon_game.witness_finding`, called from `check_record`) reads every witness the signed log holds: a move that names
round R is covered when a later act by ANOTHER seat has `seen` < R. These tests build logs by hand (the checker's input
is a signed log; signatures are the caller's, `unsigned_move`) and play real games on the test beacon
(`tests/beacon_chain.py`: the chain can delay and withhold rounds).
"""

from __future__ import annotations

import copy
import hashlib
from typing import Any

import pytest

from emporia import beacon_game, rand, round_gate, turn_witness
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

OK, FAIL, UNCHECKED = beacon_game.OK, beacon_game.FAIL, beacon_game.UNCHECKED
A, B = "alice", "bob"


def block(n: int) -> str:
    return hashlib.sha256(f"block {n}".encode()).hexdigest()


def module(kind: str):
    load_bundled_modules()
    return MODULE_REGISTRY[kind]()


def entry(i: int, who: str, action: str, payload: dict[str, Any], seen: int | None = None) -> dict[str, Any]:
    """Log entry `i` (the genesis entry is 0), chained to the one before it; `seen` adds a witness on the entry before."""
    pl = dict(payload)
    if seen is not None:
        pl["witness"] = {"prev": turn_witness.GENESIS if i == 1 else block(i - 1), "seen": seen}
    return {"sender": who, "action": action, "payload": pl, "block_hash": block(i), "step_number": i - 1}


def log_of(*entries: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"genesis": True, "block_hash": "GENESIS"}, *entries]


SESSION = {"participants": [A, B], "session_id": "sess_w", "creation": {}, "config": {}}


def spillway(*pairs: tuple[str, int, int | None]) -> list[dict[str, Any]]:
    """A Spillway log of drops: each `(who, round it names, seen of its witness or None)`."""
    return log_of(*(entry(i, who, "drop", {"channel": 1, "round": rnd}, seen) for i, (who, rnd, seen) in
                    enumerate(pairs, 1)))


def finding(kind: str, log: list[dict[str, Any]]):
    return beacon_game.witness_finding(module(kind), SESSION, log)


# ── the record check ──────────────────────────────────────────────────────────────────────────────────────────

def test_a_move_the_other_seat_read_before_its_round_is_covered():
    """B-TURN-4: A names round 100; B's later move says it first read the log (holding A's move) at round 96."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == OK


def test_a_move_taken_late_by_a_relay_working_with_its_player_is_never_ok():
    """B-TURN-4: the relay holds A's move until round 100 is public, then logs it. The only honest witness, B's next
    move, first read the log at round 100 or later, so A's move is not shown early: unverified, never ok."""
    log = spillway((A, 100, 99), (B, 110, 100), (A, 120, 109))
    status, why = finding("emporia:spillway:v1", log)
    assert status == UNCHECKED and "round 100" in why
    assert status != OK


def test_a_move_recorded_early_cannot_be_covered_by_its_own_players_witness():
    """B-TURN-4: A signs a witness for itself that says it read round 99 (a lie that suits it): another seat's act is
    what covers a move, so A's own later act does not."""
    log = spillway((A, 100, 99), (A, 120, 99), (B, 110, 100))
    assert finding("emporia:spillway:v1", log)[0] == UNCHECKED


def test_a_move_whose_own_witness_says_it_had_read_the_round_is_a_failure():
    """B-TURN-4: a move names round 100 and says its signer had read round 100 by then."""
    log = spillway((A, 100, 100), (B, 110, 96), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == FAIL


def test_a_log_whose_moves_carry_no_witness_reads_unverified():
    """B-TURN-4: a record made by 2.1.2 clients: nothing shows when each move was taken."""
    log = spillway((A, 100, None), (B, 110, None), (A, 120, None))
    status, why = finding("emporia:spillway:v1", log)
    assert status == UNCHECKED and "before 2.1.3" in why


def test_the_last_move_of_a_spillway_game_names_a_round_nothing_draws_from():
    """B-TURN-4: the last drop's round gates no later move, so the rule asks nothing of it."""
    log = spillway((A, 100, 90), (B, 110, 96))
    assert finding("emporia:spillway:v1", log)[0] == OK


def test_a_witness_that_does_not_name_the_entry_before_it_is_a_failure():
    """B-TURN-4: an entry put into the log (or taken out) after a move was signed leaves its witness naming another
    head than the one just before it: a reorder."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    log[3]["payload"]["witness"]["prev"] = block(1)      # B read the head, then entry 2 was put ahead of it
    assert finding("emporia:spillway:v1", log)[0] == FAIL


def test_a_witness_that_names_a_block_not_in_the_log_is_a_failure():
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    log[2]["payload"]["witness"]["prev"] = "f" * 64
    assert finding("emporia:spillway:v1", log)[0] == FAIL


@pytest.mark.parametrize("bad", [{"prev": block(1)}, {"prev": "xyz", "seen": 5}, {"prev": block(1), "seen": True},
                                 {"prev": block(1), "seen": 0}, "no", {"prev": block(1), "seen": 5, "x": 1}])
def test_a_witness_that_is_not_prev_and_seen_is_a_failure(bad):
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    log[2]["payload"]["witness"] = bad
    assert finding("emporia:spillway:v1", log)[0] == FAIL


def test_a_reveal_by_another_seat_witnesses_the_last_seal():
    """B-TURN-4: Tesseract's last seal is covered by the other seat's open or reveal, which carries a witness like
    any act."""
    log = log_of(entry(1, A, "seal", {"commitment": "c", "round": 100, "epoch": 1}, seen=90),
                 entry(2, B, "seal", {"commitment": "c", "round": 101, "epoch": 1}, seen=96),
                 entry(3, A, "reveal", {"s": "0" * 64, "nonce": "1" * 64}, seen=97))
    assert finding("emporia:tesseract:v1", log)[0] == OK


def test_a_seal_with_no_later_act_by_another_seat_is_not_covered():
    log = log_of(entry(1, A, "seal", {"commitment": "c", "round": 100, "epoch": 1}, seen=90),
                 entry(2, A, "open", {"move": {"push": {}}, "nonce": "0" * 64, "epoch": 1}, seen=91))
    assert finding("emporia:tesseract:v1", log)[0] == UNCHECKED


def test_a_game_that_draws_no_round_per_turn_has_nothing_to_witness():
    assert finding("emporia:bargain:v2", log_of(entry(1, A, "offer", {"x": 1}))) is None


# ── what the relay takes ───────────────────────────────────────────────────────────────────────────────────────

def test_the_relay_takes_a_witness_on_its_log_head_and_refuses_the_rest():
    head = block(7)
    now = rand.round_time(1000)
    good = {"prev": head, "seen": 1000}
    assert turn_witness.relay_problem(good, head, now) == ("", "")
    assert turn_witness.relay_problem({**good, "seen": 1000 + round_gate.WITNESS_SLACK_ROUNDS}, head, now)[0] == ""
    assert turn_witness.relay_problem({**good, "seen": 1000 + round_gate.WITNESS_SLACK_ROUNDS + 1}, head, now)[0] == "ahead"
    assert turn_witness.relay_problem({**good, "prev": block(6)}, head, now)[0] == "changed"
    assert turn_witness.relay_problem({"prev": head}, head, now)[0] == "shape"
    assert turn_witness.relay_problem({"prev": turn_witness.GENESIS, "seen": 5}, turn_witness.GENESIS, now)[0] == ""


def test_a_game_that_draws_no_round_per_turn_takes_no_witness():
    assert not turn_witness.wants(module("emporia:bargain:v2").__class__, "offer")
    assert turn_witness.wants(module("emporia:spillway:v1").__class__, "drop")
    assert not turn_witness.wants(module("emporia:spillway:v1").__class__, "void")


# ── the client ─────────────────────────────────────────────────────────────────────────────────────────────────

class Store:
    """A player's record of one game, opened as a context manager like `commitment_store.Commitments`."""

    def __init__(self) -> None:
        self.rec: dict[str, Any] = {"s": "0" * 64}

    def __call__(self):
        return self

    def __enter__(self) -> dict[str, Any]:
        return self.rec

    def __exit__(self, *exc: Any) -> None:
        return None


def test_a_client_signs_the_round_it_first_read_a_head_at_not_the_round_of_its_move():
    """B-TURN-4: the head is noted when first read (while waiting); the witness of the move made later says that
    round, even though drand has moved on."""
    cls, store, head = module("emporia:spillway:v1").__class__, Store(), block(3)
    turn_witness.note(store.rec, {"log_head": head}, newest=lambda: 96)
    turn_witness.note(store.rec, {"log_head": head}, newest=lambda: 104)         # a later read of the same head
    out = turn_witness.fill(cls, "drop", {"channel": 2, "round": 120}, {"log_head": head}, store, lambda: True,
                            newest=lambda: 104)
    assert out["witness"] == {"prev": head, "seen": 96}
    assert out["channel"] == 2 and out["round"] == 120


def test_a_client_sends_no_witness_to_a_relay_that_does_not_take_one():
    """B-N1-1: a 2.1.2 relay refuses a payload key its game does not know."""
    cls, store = module("emporia:spillway:v1").__class__, Store()
    payload = {"channel": 2, "round": 120}
    assert turn_witness.fill(cls, "drop", payload, {"log_head": block(3)}, store, lambda: False,
                             newest=lambda: 96) == payload
    assert turn_witness.takes(lambda path: {"status": "ok"}) is False
    assert turn_witness.takes(lambda path: {"turn_witness": True}) is True


def test_a_client_that_cannot_read_drand_sends_no_witness():
    cls, store = module("emporia:spillway:v1").__class__, Store()
    payload = {"channel": 2, "round": 120}
    assert turn_witness.fill(cls, "drop", payload, {"log_head": block(3)}, store, lambda: True,
                             newest=lambda: None) == payload


# ── games played on the test beacon ────────────────────────────────────────────────────────────────────────────

@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [F.SPILLWAY, F.TESSERACT])
def test_an_honest_game_whose_seats_looked_while_they_waited_reads_ok_everywhere(
        relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-TURN-4: a game played through the tools carries a witness on its acts, and the game check, the exported line
    and the offline script all read it ok."""
    played = F.honest(relay, module_type)
    assert any(turn_witness.of(e) for e in played.record["log"]), "the tools put no witness on the acts"
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.OK for k in F.READERS}, got


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [F.SPILLWAY, F.TESSERACT])
def test_a_record_whose_witnesses_all_say_the_rounds_were_public_is_never_ok(relay, module_type):  # noqa: F811
    """B-TURN-4: what a late move leaves in the record: every other seat first read the log after the rounds were
    public. The finding is then a failure (a seat's own witness past its own round) or unverified, never ok."""
    played = F.honest(relay, module_type)
    log = copy.deepcopy(played.record["log"])
    for e in log:
        if turn_witness.of(e):
            e["payload"]["witness"]["seen"] = 10 ** 9
    found = beacon_game.witness_finding(F.module_of(module_type), played.record["session"], log)
    assert found is not None and found[0] in (UNCHECKED, FAIL)
