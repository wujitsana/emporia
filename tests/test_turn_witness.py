"""B-WITNESS-1 to 7: one witness on every signed act of a game that draws from the beacon.

Every signed act of every module with a `DRAWS` declaration (a move, a secret's reveal, a leave, a closed-table
confirmation, a round proof) carries `witness: {prev, seen[, sights]}` inside its signed payload
(`emporia.turn_witness`): the log head its signer read (strict: the entry just before the act, or the table's start for
the first) and the drand round it first read that head at. One reader (`turn_witness.read`, called from
`beacon_game.check_record`) holds all of it; one relay function (`routes.sessions.action.check_witness`) checks it.
These tests build logs by hand (the checker's input is a signed log; signatures are the caller's, `unsigned_move`) and
play real games on the test beacon (`tests/beacon_chain.py`: the chain can delay and withhold rounds).

A witness may change a verdict, never a draw or a result.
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
START = turn_witness.start_hash("sess_w", "5" * 64, "c" * 64)


def block(n: int) -> str:
    return hashlib.sha256(f"block {n}".encode()).hexdigest()


def module(kind: str):
    load_bundled_modules()
    return MODULE_REGISTRY[kind]()


def entry(i: int, who: str, action: str, payload: dict[str, Any], seen: int | None = None) -> dict[str, Any]:
    """Log entry `i` (the genesis entry is 0), chained to the one before it; `seen` adds a witness on the entry before."""
    pl = dict(payload)
    if seen is not None:
        pl["witness"] = {"prev": START if i == 1 else block(i - 1), "seen": seen}
    return {"sender": who, "action": action, "payload": pl, "block_hash": block(i), "step_number": i - 1}


def log_of(*entries: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"genesis": True, "block_hash": "GENESIS"}, *entries]


SESSION = {"participants": [A, B], "session_id": "sess_w", "creation": {}, "config": {}}


@pytest.fixture(autouse=True)
def _the_start(request, monkeypatch):
    """The table's start is the one definition (`turn_witness.start_hash`); these hand-built logs name `START`. A game
    played through the tools on the test relay (`relay`) keeps the real start: its client signs it and its readers
    check it, so a fake one there would let the client and the readers agree on nothing real."""
    if "relay" in request.fixturenames:
        return
    monkeypatch.setattr(turn_witness, "start_of", lambda session: START)


def spillway(*pairs: tuple[str, int, int | None]) -> list[dict[str, Any]]:
    """A Spillway log of drops: each `(who, round it names, seen of its witness or None)`."""
    return log_of(*(entry(i, who, "drop", {"channel": 1, "round": rnd}, seen) for i, (who, rnd, seen) in
                    enumerate(pairs, 1)))


def finding(kind: str, log: list[dict[str, Any]]):
    return beacon_game.witness_finding(module(kind), SESSION, log)


# ── the record check ──────────────────────────────────────────────────────────────────────────────────────────

def test_a_move_the_other_seat_read_before_its_round_is_covered():
    """B-WITNESS-3: A names round 100; B's later move says it first read the log (holding A's move) at round 96."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == OK


def test_a_move_taken_late_by_a_relay_working_with_its_player_is_never_ok():
    """B-TURN-4, B-WITNESS-3: the relay holds A's move until round 100 is public, then logs it. The only honest witness, B's next
    move, first read the log at round 100 or later, so A's move is not shown early: unverified, never ok."""
    log = spillway((A, 100, 99), (B, 110, 100), (A, 120, 109))
    status, why = finding("emporia:spillway:v1", log)
    assert status == UNCHECKED and "round 100" in why
    assert status != OK


def test_a_move_recorded_early_cannot_be_covered_by_its_own_players_witness():
    """B-WITNESS-3: A signs a witness for itself that says it read round 99 (a lie that suits it): another seat's act is
    what covers a move, so A's own later act does not."""
    log = spillway((A, 100, 99), (A, 120, 99), (B, 110, 100))
    assert finding("emporia:spillway:v1", log)[0] == UNCHECKED


def test_the_margin_is_one_round_and_defined_once():
    """B-WITNESS-3: an act's `seen` covers a round R when `seen + MARGIN_ROUNDS < R`, in one place for every act."""
    assert turn_witness.MARGIN_ROUNDS == 1
    assert turn_witness.covers(98, 100) and not turn_witness.covers(99, 100) and not turn_witness.covers(100, 100)
    log = spillway((A, 100, 90), (B, 110, 98), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == OK
    log = spillway((A, 100, 90), (B, 110, 99), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == UNCHECKED


def test_a_move_whose_own_witness_says_it_had_read_the_round_is_a_failure():
    """B-WITNESS-4: a move names round 100 and says its signer had read round 100 by then."""
    log = spillway((A, 100, 100), (B, 110, 96), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == FAIL


def test_a_log_whose_acts_carry_no_witness_reads_unverified():
    """B-WITNESS-7: a record made by 2.1.2 clients: nothing shows when each move was taken, and nothing is a failure."""
    log = spillway((A, 100, None), (B, 110, None), (A, 120, None))
    status, why = finding("emporia:spillway:v1", log)
    assert status == UNCHECKED and "before 2.1.3" in why


def test_a_game_no_2_1_2_client_plays_fails_without_a_witness():
    """B-WITNESS-7: Tesseract v2 takes no act without a witness from any client, so a record that holds one is a
    failure, never unverified (and never ok)."""
    assert module("emporia:tesseract:v2").WITNESS_REQUIRED is True
    assert module("emporia:tesseract:v1").WITNESS_REQUIRED is False
    log = log_of(entry(1, A, "seal", {"commitment": "c", "epoch": 1}, seen=90),
                 entry(2, B, "seal", {"commitment": "c", "epoch": 1}))
    status, why = turn_witness.read(log, ["", A, B], START, {}, required=True)
    assert status == FAIL and "no witness" in why
    assert turn_witness.read(log, ["", A, B], START, {}, required=False)[0] == UNCHECKED


def test_the_last_move_of_a_spillway_game_names_a_round_nothing_draws_from():
    """B-WITNESS-3: the last drop's round gates no later move, so the rule asks nothing of it."""
    log = spillway((A, 100, 90), (B, 110, 96))
    assert finding("emporia:spillway:v1", log)[0] == OK


def test_an_entry_signed_again_at_the_same_step_is_a_failure():
    """6a: the relay and one player swap that player's earlier entry for another signed at the same step. The entries
    after it were signed over the head that held the first one, and the swapped entry's block is another: its follower's
    `prev` is no longer the entry just before it."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    assert finding("emporia:spillway:v1", log)[0] == OK
    log[1]["block_hash"] = block(99)          # entry 1 re-signed: another block; entry 2's witness names the old one
    status, why = finding("emporia:spillway:v1", log)
    assert status == FAIL and "just before" in why


def test_a_witness_that_does_not_name_the_entry_before_it_is_a_failure():
    """B-WITNESS-2: an entry put into the log (or taken out) after a move was signed leaves its witness naming another
    head than the one just before it: a reorder."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    log[3]["payload"]["witness"]["prev"] = block(1)      # B read the head, then entry 2 was put ahead of it
    assert finding("emporia:spillway:v1", log)[0] == FAIL


def test_the_first_entry_names_the_start_of_the_table():
    """B-WITNESS-2: the log's first act has no entry before it; it names `start_hash`, a hash of the table (its id, its
    settings and its closed set of commitments): another table's start, or none, is a failure."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    log[1]["payload"]["witness"]["prev"] = turn_witness.start_hash("another", "5" * 64, "c" * 64)
    assert finding("emporia:spillway:v1", log)[0] == FAIL
    assert turn_witness.start_hash("sess_w", "5" * 64, "c" * 64) == START
    assert turn_witness.start_hash("sess_w", "5" * 64, "d" * 64) != START, "the closed set is part of it"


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


def test_sights_name_blocks_before_the_act_or_fail():
    """B-WITNESS-3: `sights` lists heads the signer read earlier with the round it first read each at; one that is not a
    block before the act is a failure."""
    log = spillway((A, 100, 90), (B, 110, 96), (A, 120, 105))
    log[3]["payload"]["witness"]["sights"] = {block(1): 91}
    assert finding("emporia:spillway:v1", log)[0] == OK
    log[3]["payload"]["witness"]["sights"] = {block(3): 91}
    assert finding("emporia:spillway:v1", log)[0] == FAIL


def test_a_leave_and_a_confirmation_are_acts_with_their_own_place_in_the_log():
    """B-WITNESS-1: a leave, a round proof and a closed-table confirmation are table acts (`leavers.not_a_move`): read
    like a move by the one reader, never replayed as one."""
    from emporia.game_kit import leavers
    leave = {"sender": leavers.LEAVE_SENDER, "action": leavers.LEAVE, "block_hash": block(3), "signature": "s",
             "payload": {"type": "emporia:session-leave:v2", "agent_id": B, "stable_id": "x",
                         "witness": {"prev": block(2), "seen": 99}}}
    assert leavers.not_a_move(leave) and not leavers.not_a_move(entry(1, A, "drop", {}))
    log = log_of(entry(1, A, "drop", {"channel": 1, "round": 100}, 90), entry(2, B, "drop", {"channel": 2, "round": 110}, 96),
                 leave)
    assert finding("emporia:spillway:v1", log)[0] == OK
    leave["payload"]["witness"]["prev"] = block(1)
    assert finding("emporia:spillway:v1", log)[0] == FAIL, "a leave logged anywhere but after the head it read"


def test_a_reveal_by_another_seat_witnesses_the_last_seal():
    """B-WITNESS-3: Tesseract's last seal is covered by the other seat's open or reveal, which carries a witness like
    any act."""
    log = log_of(entry(1, A, "seal", {"commitment": "c", "round": 100, "epoch": 1}, seen=90),
                 entry(2, B, "seal", {"commitment": "c", "round": 101, "epoch": 1}, seen=96),
                 entry(3, A, "reveal", {"s": "0" * 64, "nonce": "1" * 64}, seen=97))
    assert finding("emporia:tesseract:v1", log)[0] == OK


def test_a_seal_with_no_later_act_by_another_seat_is_not_covered():
    log = log_of(entry(1, A, "seal", {"commitment": "c", "round": 100, "epoch": 1}, seen=90),
                 entry(2, A, "open", {"move": {"push": {}}, "nonce": "0" * 64, "epoch": 1}, seen=91))
    assert finding("emporia:tesseract:v1", log)[0] == UNCHECKED


def test_a_seal_logged_after_an_open_of_its_round_is_a_failure():
    """B-WITNESS-4: the seal phase closes before the first open, so a seal after an open of the same round was not made
    when the round's seal phase was open."""
    log = log_of(entry(1, A, "seal", {"commitment": "c", "round": 100, "epoch": 1}, seen=90),
                 entry(2, A, "open", {"move": {"push": {}}, "nonce": "0" * 64, "epoch": 1}, seen=91),
                 entry(3, B, "seal", {"commitment": "c", "round": 101, "epoch": 1}, seen=92))
    status, why = finding("emporia:tesseract:v1", log)
    assert status == FAIL and "after an open" in why


def test_tesseract_v2_acts_name_the_round_their_round_of_play_is_drawn_from():
    """B-WITNESS-3 (6d): a v2 seal and a v2 open name the draw round of their round of play (fixed by signed data), so an
    open made after that round was public is no honest one."""
    mod = module("emporia:tesseract:v2")
    data = {"rand": {"round": 1000}, "move_time_limit_s": 30}
    log = log_of(entry(1, A, "seal", {"commitment": "c", "epoch": 1}, seen=990),
                 entry(2, B, "open", {"move": {"push": {}}, "nonce": "0" * 64, "epoch": 1}, seen=991),
                 entry(3, A, "open", {"move": {"push": {}}, "nonce": "0" * 64, "epoch": 2}, seen=992))
    named = mod.witness_named(data, log)
    assert set(named) == {1, 2, 3} and named[1] == named[2] < named[3], named


def test_a_game_that_draws_nothing_has_no_witness():
    assert not turn_witness.wants(object)
    assert turn_witness.wants(module("emporia:spillway:v1").__class__, "drop")
    assert turn_witness.wants(module("emporia:bargain:v2").__class__, "offer"), "every act of a drawing game"


# ── what the relay takes ───────────────────────────────────────────────────────────────────────────────────────

def test_the_relay_takes_a_witness_on_its_log_head_and_refuses_the_rest():
    head = block(7)
    now = rand.round_time(1000)
    good = {"prev": head, "seen": 1000}
    assert turn_witness.relay_problem(good, head, now) == ("", "")
    assert turn_witness.relay_problem({**good, "seen": 1000 + round_gate.WITNESS_SLACK_ROUNDS}, head, now)[0] == ""
    assert turn_witness.relay_problem({**good, "seen": 1000 + round_gate.WITNESS_SLACK_ROUNDS + 1}, head, now)[0] == "ahead"
    assert turn_witness.relay_problem({**good, "prev": block(6)}, head, now)[0] == "changed", "strict: 409"
    assert turn_witness.relay_problem({"prev": head}, head, now)[0] == "shape"
    assert turn_witness.relay_problem({**good, "sights": {block(6): 5000}}, head, now)[0] == "ahead"


def test_the_one_health_flag_replaces_three():
    """B-WITNESS-6: /health says `witness: true`; a client sends a witnessed act only to a relay that says so."""
    assert turn_witness.takes(lambda path: {"witness": True}) is True
    assert turn_witness.takes(lambda path: {"status": "ok"}) is False
    for old in ("turn_witness", "reveal_answers", "signed_leave_steps"):
        assert turn_witness.takes(lambda path, old=old: {old: True}) is False, old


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
    """B-WITNESS-3: the head is noted when first read (while waiting); the witness of the move made later says that
    round, even though drand has moved on."""
    cls, store, head = module("emporia:spillway:v1").__class__, Store(), block(3)
    turn_witness.note(store.rec, {"log_head": head}, lambda: 96)
    turn_witness.note(store.rec, {"log_head": head}, lambda: 104)         # a later read of the same head
    out = turn_witness.fill(cls, "drop", {"channel": 2, "round": 120}, {"log_head": head}, store, lambda: True,
                            lambda: 104)
    assert out["witness"] == {"prev": head, "seen": 96}
    assert out["channel"] == 2 and out["round"] == 120


def test_heads_read_since_the_last_act_ride_along_as_sights():
    """B-WITNESS-3: an act that lands after a move (a round proof, a leave) does not throw an early sight away."""
    cls, store = module("emporia:spillway:v1").__class__, Store()
    for n, rnd in ((1, 90), (2, 95), (3, 99)):
        turn_witness.note(store.rec, {"log_head": block(n)}, lambda rnd=rnd: rnd)
    w = turn_witness.fill(cls, "drop", {"channel": 2}, {"log_head": block(3)}, store, lambda: True, lambda: 120)["witness"]
    assert w["prev"] == block(3) and w["seen"] == 99 and w["sights"] == {block(1): 90, block(2): 95}


@pytest.mark.parametrize("module_type, seen, sights", [
    ("emporia:tesseract:v1", 99, True), ("emporia:tesseract:v2", 99, True), ("emporia:spillway:v1", 99, True),
    ("emporia:spillway:v2", 99, False), ("emporia:bargain:v2", 99, False), ("emporia:cv-auction:v1", 99, False),
    ("emporia:liars-dice:v1", 99, False), ("emporia:blotto:v2", 120, False), ("emporia:not-known-here:v1", 99, True)])
def test_when_this_machine_first_read_a_move_is_signed_only_where_a_check_reads_it(module_type, seen, sights):
    """A first sight is a read receipt with a time on it (Duet's review, 12-28): B-WITNESS-3 names who needs one."""
    rec: dict = {turn_witness.GAME: module_type}
    sess = {"log_head": block(3), "module_type": module_type}
    for n, rnd in ((1, 90), (2, 95), (3, 99)):
        turn_witness.note(rec, {**sess, "log_head": block(n)}, lambda rnd=rnd: rnd)
    w = turn_witness.witness_for(rec, sess, lambda: 120)
    assert w == {"prev": block(3), "seen": seen, **({"sights": {block(1): 90, block(2): 95}} if sights else {})}


def test_a_client_sends_no_witness_to_a_relay_that_does_not_take_one():
    """B-N1-1: a 2.1.2 relay refuses a payload key its game does not know."""
    cls, store = module("emporia:spillway:v1").__class__, Store()
    payload = {"channel": 2, "round": 120}
    assert turn_witness.fill(cls, "drop", payload, {"log_head": block(3)}, store, lambda: False, lambda: 96) == payload


def test_a_client_that_names_no_head_signs_no_witness():
    cls, store = module("emporia:spillway:v1").__class__, Store()
    payload = {"channel": 2, "round": 120}
    assert turn_witness.fill(cls, "drop", payload, {}, store, lambda: True, lambda: 96) == payload


# ── games played on the test beacon ────────────────────────────────────────────────────────────────────────────

def _resigned_without_witness(played: F.Played) -> None:
    """The record a 2.1.2 client's game leaves: every move signed without a witness, no leave and no confirmation (it
    sends none). The players' own signatures over each move again, the hash chain made again."""
    sid = played.sid
    rec = played.record
    rec["receipts"] = []
    for j in ((rec["session"].get("creation") or {}).get("joins") or {}).values():
        j.pop("settings", None)          # an older client signs no settings claim, so no `witness` guard (B-WITNESS-8)
    F.unmark_due_rounds(rec["session"]["state"], played.line.get("final_state") or {})
    log = [e for e in rec["log"] if e.get("action") != "rand_confirm"]
    for e in log:
        if e.get("genesis") or "step_number" not in e:
            continue
        e["payload"] = turn_witness.without(e["payload"])
        F.resign_move(e, sid)
    rec["log"][:] = log
    F.rechain(rec["log"])


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", list(F.GAMES))
def test_an_honest_game_of_each_drawing_game_reads_ok_in_all_three_readers(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-WITNESS-1, 6f: a game played through the tools carries a witness on every act, whose seats looked while they
    waited, and the game check, the exported line and the offline script all read it ok."""
    played = F.honest(relay, module_type)
    assert any(turn_witness.of(e) for e in played.record["log"]), "the tools put no witness on the acts"
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.OK for k in F.READERS}, {k: (v.verdict, v.why) for k, v in got.items()}


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", list(F.GAMES))
def test_a_2_1_2_style_record_reads_unverified_and_never_ok_or_fail(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-WITNESS-7, B-N1-4: a record whose acts carry no witness reads unverified (Tesseract v2 and Measure: a
    failure, no 2.1.2 client plays them), never ok."""
    played = F.honest(relay, module_type)
    _resigned_without_witness(played)
    got = F.read_game(played.record)
    want = F.FAIL if module_type in (F.TESSERACT2, "emporia:measure:v1") else F.UNVERIFIED
    assert got.verdict == want, (module_type, got)


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [F.SPILLWAY, F.TESSERACT2, F.DICE])
def test_an_entry_signed_again_at_the_same_step_fails_in_all_three_readers(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """6a, B-WITNESS-2: the relay and one player swap that player's earlier entry for another that player signs at the
    same step (here only the signed rationale differs, so the stored game is untouched). Every signature holds and the
    steps are consecutive; the entry after it was signed over the head that held the first one."""
    played = F.honest(relay, module_type)
    assert F.read_game(played.record).verdict == F.OK
    for rec_log in (played.record["log"], played.line["moves"]):
        i = next(i for i, e in enumerate(rec_log) if e.get("sender") and "step_number" in e and e.get("step_number") == 0)
        e = rec_log[i]
        e["rationale"] = (e.get("rationale") or "") + " (signed again)"
        F.resign_move(e, played.sid)
        F.rechain(rec_log)
    played.record["receipts"] = []
    F.resign_referee(played.line)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.FAIL for k in F.READERS}, {k: (v.verdict, v.why) for k, v in got.items()}


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [F.SPILLWAY, F.TESSERACT2])
def test_a_record_whose_witnesses_all_say_the_rounds_were_public_is_never_ok(relay, module_type):  # noqa: F811
    """B-WITNESS-3: what a late move leaves in the record: every other seat first read the log after the rounds were
    public. The finding is then a failure (a seat's own witness past its own round) or unverified, never ok."""
    played = F.honest(relay, module_type)
    log = copy.deepcopy(played.record["log"])
    for e in log:
        if turn_witness.of(e):
            e["payload"]["witness"]["seen"] = 10 ** 9
    found = beacon_game.witness_finding(F.module_of(module_type), played.record["session"], log)
    assert found is not None and found[0] in (UNCHECKED, FAIL)


def test_a_move_on_an_ended_game_says_it_ended_not_try_again():
    """Release check 12-18 (scripts/e2e.py): a move on a finished table shows no head to witness, and the answer told the
    model to try again in a moment, which it would, on a game that is over."""
    from emporia.mcp_tools import moves
    e = turn_witness.Unwitnessed("the log head of the table could not be read")
    for status in ("completed", "abandoned"):
        why = moves._unwitnessed_why({"status": status}, "sess_1", e)
        assert f"this game has ended ({status})" in why and "try again" not in why, why
    assert moves._unwitnessed_why({"status": "active"}, "sess_1", e) == str(e)      # a running table: the witness rule
