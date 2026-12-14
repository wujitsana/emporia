"""LAPSE-3, the producing side (B-DUE-5, B-DUE-4): the client signs a PHASE lapse for its own seat, and only when it should.

The client's own record of a game tags what it was handed and what it tried to send with the round of play and phase
(`turn_witness.note_play`, `note_attempt(..., sess, payload, act)`). `mcp_tools.sessions.phase_lapse_marks` signs a phase lapse
exactly when: the game is finished, the rules (`lapse_marks`) name this seat's miss of that phase, the signed log holds no act of
the seat for it, the record shows its model was handed that very phase with time to act, and nothing it tried to send could have
been for it. Anything else stays "unverified", which is the honest reading.

Pure (a stand-in game that names its misses, no relay, no pytest plugin beyond monkeypatch). Tables of rows, no property library."""
from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from emporia import due_rounds, lapse, turn_witness
from emporia.game_kit import clock
from emporia.mcp_tools import sessions as S
from emporia.modules import tesseract as T
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from tests import test_tesseract_v2 as TV

NAMES = ("A", "B", "C")
DUE, DRAW = 1000, 1020
LIMIT = 300                          # k = 100 rounds: the model must have been handed the phase 80 rounds before it was due


def _head(i: int) -> str:
    return hashlib.sha256(f"block {i}".encode()).hexdigest()


def _move(who: str, step: int, action: str, epoch: int = 1) -> dict[str, Any]:
    return {"sender": who, "stable_id": who.lower(), "action": action, "step_number": step, "payload": {"epoch": epoch},
            "block_hash": _head(step + 1)}


def _log(*moves) -> list[dict[str, Any]]:
    return [{"genesis": True, "block_hash": _head(0)}, *moves]


def _table_log() -> list[dict[str, Any]]:
    """A and C sealed round 1; B sealed nothing (its seal was due before round DUE)."""
    return _log(_move("A", 0, "seal"), _move("C", 1, "seal"))


def mark(seat="B", rnd=DUE, step=2, epoch=1, act="seal", kind=lapse.PHASE) -> lapse.Mark:
    return lapse.Mark(seat, kind, rnd, step, 1, DRAW, epoch, act)


class _Game:
    def __init__(self, marks):
        self.marks = marks

    def lapse_marks(self, data, players, log):
        return list(self.marks)


def _sess(**over) -> dict[str, Any]:
    return {"status": "completed", "participants": list(NAMES), "module_type": "x:y", "session_id": "s1",
            "state": {"data": {"move_time_limit_s": LIMIT}, "metadata": {}}, **over}


def _rec(**over) -> dict[str, Any]:
    return {"attempts": [], turn_witness.PLAYS_HANDED: {"1:seal": {"round": 800, "pending": ["B", "C"]}}, **over}


def _go(monkeypatch, marks, *, aid="B", sess=None, rec="default", receipts=(), log="default", held=False):
    monkeypatch.setattr(due_rounds, "_module_of", lambda session: _Game(marks))
    monkeypatch.setattr(due_rounds, "record_held", lambda session: held)
    return S.phase_lapse_marks(sess or _sess(), aid, _rec() if rec == "default" else rec, list(receipts) if receipts is not None else None,
                               _table_log() if log == "default" else log)


# ── the decision: exactly when it should ───────────────────────────────────────────────────────────────────────

def test_the_seat_signs_a_phase_lapse_when_handed_the_phase_and_it_did_not_act(monkeypatch):
    assert _go(monkeypatch, [mark()]) == [mark()]


def test_it_signs_each_of_its_own_missed_phases_once(monkeypatch):
    two = [mark(), mark(rnd=DUE + 100, epoch=1, act="open", step=3)]
    rec = _rec()
    rec[turn_witness.PLAYS_HANDED]["1:open"] = {"round": 900, "pending": ["B"]}
    assert _go(monkeypatch, two, rec=rec) == two


@pytest.mark.parametrize("why,kw", [
    ("not handed the phase at all", {"rec": {"attempts": []}}),
    ("handed another phase only", {"rec": {"attempts": [], turn_witness.PLAYS_HANDED: {"1:open": {"round": 800, "pending": ["B"]}}}}),
    ("handed another round of play only", {"rec": {"attempts": [], turn_witness.PLAYS_HANDED: {"2:seal": {"round": 800, "pending": ["B"]}}}}),
    ("the table did not wait on the seat when handed", {"rec": _rec(**{turn_witness.PLAYS_HANDED: {"1:seal": {"round": 800, "pending": ["C"]}}})}),
    ("handed too late to be its own miss", {"rec": _rec(**{turn_witness.PLAYS_HANDED: {"1:seal": {"round": DUE - 10, "pending": ["B"]}}})}),
    ("a malformed handed entry", {"rec": _rec(**{turn_witness.PLAYS_HANDED: {"1:seal": {"round": "x", "pending": ["B"]}}})}),
    ("no record", {"rec": None}),
    ("a record with no attempts list (an older client)", {"rec": {turn_witness.PLAYS_HANDED: {"1:seal": {"round": 800, "pending": ["B"]}}}}),
    ("an attempt for this very phase (the relay may have dropped it)", {"rec": _rec(attempts=[{"step": 2, "kind": "move", "at": 1.0, "play": [[1, "seal"]]}])}),
    ("an attempt that named this round's seal while the table showed another phase",
     {"rec": _rec(attempts=[{"step": 2, "kind": "move", "at": 1.0, "play": [[1, "open"], [1, "seal"]]}])}),
    ("an older client's attempt that carries no tag", {"rec": _rec(attempts=[{"step": 0, "kind": "move", "at": 1.0}])}),
    ("an attempt whose tag could not be made", {"rec": _rec(attempts=[{"step": 0, "kind": "move", "at": 1.0, "play": None}])}),
    ("an empty tag", {"rec": _rec(attempts=[{"step": 0, "kind": "reveal", "at": 1.0, "play": []}])}),
    ("a leave (it never carries a round of play)", {"rec": _rec(attempts=[{"step": 2 ** 31, "kind": "leave", "at": 1.0}])}),
    ("an attempt entry that is not one", {"rec": _rec(attempts=["x"])}),
    ("a receipt of an act the log does not hold", {"receipts": [{"step_number": 5}]}),
    ("a receipt that is not one", {"receipts": ["x"]}),
    ("receipts that cannot be read", {"receipts": None}),
    ("no signed log", {"log": None}),
    ("a table the relay holds", {"held": True}),
    ("the game is not over", {"sess": _sess(status="active")}),
    ("a table of two", {"sess": _sess(participants=["A", "B"])}),
    ("this seat is not at the table", {"aid": "D"}),
    ("another seat's miss (the seat has no mark of its own)", {"aid": "A"}),
    ("the seat did act for it in the log", {"log": _log(_move("A", 0, "seal"), _move("B", 1, "seal"), _move("C", 2, "seal"))}),
    ("no move limit stated", {"sess": _sess(state={"data": {}, "metadata": {}})}),
])
def test_it_signs_nothing_otherwise(monkeypatch, why, kw):
    assert _go(monkeypatch, [mark()], **kw) == [], why


@pytest.mark.parametrize("limit", [30, 60, 63, 90, 300, 600])
def test_a_phase_lapse_needs_a_real_part_of_the_limit_at_any_limit(monkeypatch, limit):
    """B-DUE-4/5: at a limit of 63 s or less the wait used to be `max(k - 20, 1)` (one round, 3 s, or nothing): a seat handed its
    phase a round before it closed signed a lapse. The wait is `rand.client_lapse_wait(k)`, the one the end's guard uses (never under
    1 round, at least two thirds of the limit). Handed one round short of it: nothing; handed the wait before the due round: signs."""
    from emporia import clock_rounds, rand
    wait = rand.client_lapse_wait(clock_rounds.k_rounds(limit))
    sess = _sess(state={"data": {"move_time_limit_s": limit}, "metadata": {}})

    def handed(at):
        return _rec(**{turn_witness.PLAYS_HANDED: {"1:seal": {"round": at, "pending": ["B"]}}})
    assert _go(monkeypatch, [mark()], sess=sess, rec=handed(DUE - wait + 1)) == [], "handed one round too late"
    assert _go(monkeypatch, [mark()], sess=sess, rec=handed(DUE)) == [], "handed as it closed"
    assert _go(monkeypatch, [mark()], sess=sess, rec=handed(DUE - wait)) == [mark()]


def test_other_attempts_that_are_not_for_this_phase_do_not_block(monkeypatch):
    """An earlier round's act, a confirmation, a round proof: none could have been this phase's act."""
    rec = _rec(attempts=[{"step": 0, "kind": "move", "at": 1.0, "play": [[0, "seal"]]},
                         {"step": 1, "kind": "confirm", "at": 1.0},
                         {"step": 1, "kind": "round-proof", "at": 1.0}])
    assert _go(monkeypatch, [mark()], rec=rec) == [mark()]


def test_a_receipt_for_an_act_the_log_holds_is_fine(monkeypatch):
    log = _log(_move("A", 0, "seal"), _move("C", 1, "seal"), _move("B", 2, "open", epoch=0))
    assert _go(monkeypatch, [mark()], receipts=[{"step_number": 2}], log=log) == [mark()]


def test_two_marks_for_one_round_sign_none(monkeypatch):
    """Red team: a mark list that names one due round twice is not read: no two lapses for one miss, and nothing guessed."""
    assert _go(monkeypatch, [mark(), mark(act="open")]) == []


def test_an_end_mark_is_not_a_phase_lapse(monkeypatch):
    assert _go(monkeypatch, [lapse.Mark("B", lapse.END)]) == []


def test_a_mark_with_no_step_or_round_of_play_signs_nothing(monkeypatch):
    for bad in (mark(step=-1), mark(epoch=0), mark(act="")):
        assert _go(monkeypatch, [bad]) == [], bad


def test_the_decision_never_reads_another_seats_miss(monkeypatch):
    """Red team: marks of A and C only, asked as B (and the reverse): never a lapse of someone else's miss."""
    marks = [mark("A"), mark("C", rnd=DUE + 1)]
    assert _go(monkeypatch, marks, aid="B") == []
    assert all(m.seat == "A" for m in _go(monkeypatch, marks, aid="A"))      # A's own marks, by A's own record, only


def test_a_mark_list_is_not_changed_by_the_decision(monkeypatch):
    marks = [mark()]
    before = copy.deepcopy(marks)
    _go(monkeypatch, marks)
    assert marks == before


# ── the tags: additive, in the client's own state ──────────────────────────────────────────────────────────────

class _Rec(dict):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Phase:
    """A stand-in module that says what round of play and phase the table is in."""

    def __init__(self, shown):
        self.shown = shown

    def play_of(self, data):
        return self.shown


def _shown(monkeypatch, shown):
    monkeypatch.setattr(due_rounds, "_module_of", lambda session: _Phase(shown))


SESS = {"module_type": "x:y", "state": {"data": {"seats": list(NAMES)}}}


def test_an_attempt_is_tagged_with_the_round_of_play_it_was_for(monkeypatch):
    _shown(monkeypatch, (2, "open", ["B"]))
    rec = _Rec()
    turn_witness.note_attempt(lambda: rec, "move", 4, 1.0, sess=SESS, payload={"epoch": 2}, act="open")
    turn_witness.note_attempt(lambda: rec, "move", 5, 1.0, sess=SESS, payload={"epoch": 3}, act="seal")
    turn_witness.note_attempt(lambda: rec, "move", 6, 1.0, sess=SESS, payload={}, act="")
    turn_witness.note_attempt(lambda: rec, "move", 7, 1.0)                    # no table given: no tag at all
    plays = [a.get("play", "none") for a in rec[turn_witness.ATTEMPTS]]
    assert plays == [[[2, "open"]], [[2, "open"], [3, "seal"]], [[2, "open"]], "none"]


def test_an_attempt_on_a_table_that_shows_no_round_of_play_has_no_tag(monkeypatch):
    """A tag that cannot be made is None: such an attempt blocks every phase lapse (the record cannot say what it was for)."""
    _shown(monkeypatch, None)
    rec = _Rec()
    turn_witness.note_attempt(lambda: rec, "move", 1, 1.0, sess=SESS, payload={"epoch": 1}, act="seal")
    assert rec[turn_witness.ATTEMPTS][0]["play"] is None


def test_a_reveal_sent_when_only_secrets_are_owed_is_tagged_for_no_phase_and_blocks_no_phase_lapse(monkeypatch):
    """Review should-fix 3: a silent seat stays in the game and reveals its secret at the end; that attempt (the table shows no seal
    or open: `play_of` is None) was untagged and so blocked every phase lapse of the seat. A reveal while the game says only
    secrets are owed (`in_secrets`) is tagged `SECRETS`, which names no seal or open: it blocks nothing. Any other act on such a
    table (a move, a leave) stays untagged and blocks as before, and a reveal on a table the game cannot read stays untagged.
    A seal or open attempt is tagged as before."""
    from emporia import clock_rounds, rand
    secrets = type("S", (_Phase,), {"in_secrets": lambda self, data: True})
    monkeypatch.setattr(due_rounds, "_module_of", lambda session: secrets(None))
    rec = _Rec()
    turn_witness.note_attempt(lambda: rec, "reveal", 9, 1.0, sess=SESS, payload={}, act="reveal")
    turn_witness.note_attempt(lambda: rec, "move", 9, 1.0, sess=SESS, payload={}, act="seal")
    turn_witness.note_attempt(lambda: rec, "leave", 9, 1.0, sess=SESS, payload={}, act="leave")
    assert [a["play"] for a in rec[turn_witness.ATTEMPTS]] == [[[0, "secrets"]], None, None]
    _shown(monkeypatch, None)                                              # a game that cannot say: untagged
    turn_witness.note_attempt(lambda: rec, "reveal", 9, 1.0, sess=SESS, payload={}, act="reveal")
    assert rec[turn_witness.ATTEMPTS][-1]["play"] is None
    # ... and the tagged reveal does not stop the phase lapse of the same seat
    wait = rand.client_lapse_wait(clock_rounds.k_rounds(LIMIT))
    ok = _rec(**{turn_witness.PLAYS_HANDED: {"1:seal": {"round": DUE - wait, "pending": ["B"]}},
                 "attempts": [{"step": 9, "kind": "reveal", "at": 1.0, "play": [[0, "secrets"]]}]})
    assert _go(monkeypatch, [mark()], rec=ok) == [mark()]
    bad = _rec(**{turn_witness.PLAYS_HANDED: {"1:seal": {"round": DUE - wait, "pending": ["B"]}},
                  "attempts": [{"step": 9, "kind": "reveal", "at": 1.0, "play": None}]})
    assert _go(monkeypatch, [mark()], rec=bad) == []


def test_tesseract_v2_knows_when_only_secrets_are_owed(monkeypatch):
    mod = T.TesseractModuleV2()
    data = TV._table(who=(), opened=())
    _at_start(monkeypatch, 5)
    assert mod.in_secrets(data) is False, "a seal phase is running"
    _at_start(monkeypatch, 10 ** 7)
    assert mod.in_secrets(data) is True
    assert mod.in_secrets({**data, "ended": {"how": "x"}}) is True
    assert mod.in_secrets({**data, "voided": True}) is False
    assert T.TesseractModule().in_secrets(TV._table(TV.V1, who=(), opened=())) is False, "v1 is not read"
    sess = {"module_type": T.GAME_ID_V2, "state": {"data": data}}
    rec = _Rec()
    turn_witness.note_attempt(lambda: rec, "reveal", 9, 1.0, sess=sess, payload={}, act="reveal")
    assert rec[turn_witness.ATTEMPTS][0]["play"] == [[0, "secrets"]]


def test_a_handed_turn_keeps_the_first_sight_of_each_phase(monkeypatch):
    _shown(monkeypatch, (1, "seal", ["B", "C"]))
    rec: dict[str, Any] = {}
    turn_witness.note_play(rec, SESS, lambda: 800)
    turn_witness.note_play(rec, SESS, lambda: 900)                  # the first sight binds
    _shown(monkeypatch, (1, "open", ["B"]))
    turn_witness.note_play(rec, SESS, lambda: 950)
    assert rec[turn_witness.PLAYS_HANDED] == {"1:seal": {"round": 800, "pending": ["B", "C"]},
                                              "1:open": {"round": 950, "pending": ["B"]}}


def test_only_a_delivered_read_notes_the_phase_and_a_bridge_look_does_not(monkeypatch):
    _shown(monkeypatch, (1, "seal", ["B"]))
    head = _head(7)
    sess = {**SESS, "log_head": head, "session_id": "s" * 8}
    seen: dict[str, Any] = {}
    turn_witness.note(seen, sess, lambda: 800)
    assert turn_witness.PLAYS_HANDED not in seen
    turn_witness.note(seen, sess, lambda: 800, delivered=True)
    assert seen[turn_witness.PLAYS_HANDED] == {"1:seal": {"round": 800, "pending": ["B"]}}


def test_the_tags_are_additive_an_old_record_signs_no_phase_lapse(monkeypatch):
    """N-1: a record written before this release (attempts with no tag, no handed phases) reads as it did: it can produce the end's
    lapse (`attempt_problem` ignores the tag) and no phase lapse."""
    old = {"attempts": [{"step": 0, "kind": "move", "at": 1.0}], turn_witness.TURN_DELIVERED: {_head(1): 100}}
    assert turn_witness.attempt_problem(old, 5, []) == ""
    assert _go(monkeypatch, [mark()], rec=old) == []


# ── the game's own hook ───────────────────────────────────────────────────────────────────────────────────────────

def _at_start(monkeypatch, seconds: float):
    monkeypatch.setattr(clock, "now", lambda: datetime.fromtimestamp(TV.T_R0 + seconds, UTC))


def test_tesseract_v2_says_which_phase_the_table_is_in_and_whom_it_waits_on(monkeypatch):
    mod = T.TesseractModuleV2()
    _at_start(monkeypatch, 5)
    assert mod.play_of(TV._table(who=(), opened=())) == (1, "seal", ["a", "b", "c"])
    assert mod.play_of(TV._table(who=("a", "b"), opened=())) == (1, "seal", ["c"])
    _at_start(monkeypatch, TV.LIMIT + 10)                                      # past the seals' deadline: the opens
    assert mod.play_of(TV._table(who=("a", "b"), opened=("a",))) == (1, "open", ["b"])


def test_tesseract_play_of_names_nothing_for_v1_a_finished_or_unreadable_table(monkeypatch):
    _at_start(monkeypatch, 5)
    assert T.TesseractModule().play_of(TV._table(TV.V1, who=(), opened=())) is None
    assert T.TesseractModuleV2().play_of({**TV._table(who=(), opened=()), "ended": {"how": "x"}}) is None
    assert T.TesseractModuleV2().play_of({**TV._table(who=(), opened=()), "voided": True}) is None
    assert T.TesseractModuleV2().play_of({"game": T.GAME_ID_V2, "seats": ["a"]}) is None
    _at_start(monkeypatch, 10 ** 7)                                            # long after every deadline: the secrets phase
    assert T.TesseractModuleV2().play_of(TV._table(who=(), opened=())) is None


def test_tesseract_marks_carry_the_round_of_play_and_phase():
    mod = T.TesseractModuleV2()
    data = TV._table(who=("a", "b"), opened=("a",))
    log = _log(_move("a", 0, "seal"), _move("b", 1, "seal"), _move("a", 2, "open"))
    got = [(m.seat, m.epoch, m.act) for m in mod.lapse_marks(data, ["a", "b", "c"], log)]
    assert got == [("c", 1, "seal"), ("b", 1, "open")]


# ── the other games with three or more seats: unverified, and the stance is pinned ───────────────────────────────

def test_the_auction_and_two_thirds_name_no_misses_and_say_so():
    """B-DUE-5: both clocks are the relay's wall clock (no drand round fixes a due round, `end_due` is 0), the awaited set is a
    per-phase set of seats that can include seats that left (metadata a mark hook is not given), and a commit-phase timeout of
    Two Thirds is a draw nobody loses by. No honest lapse could be checked against them, so they declare none."""
    load_bundled_modules()
    for t in ("emporia:cv-auction:v1", "emporia:two-thirds:v1", "emporia:two-thirds:v2"):
        cls = MODULE_REGISTRY.get(t)
        if cls is None:
            continue
        assert getattr(cls, "LAPSE_3", False) is False, t         # (Two Thirds has no hook at all: nothing to read, which is right)
        hook = getattr(cls(), "lapse_marks", None)
        assert hook is None or hook({"seats": list(NAMES), "pending": ["A"]}, list(NAMES), None) == [], t
        assert not hasattr(cls, "play_of"), t


# ── the bridge ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_bridge_asks_the_tool_on_a_finished_tesseract_v2_game_only():
    from emporia import autoreveal
    asked: list[str] = []
    br = autoreveal.AutoReveal("B", table=lambda: None, lore=lambda: None, local=lambda: ([], False), is_on=lambda: True,
                               log=lambda *a, **k: None, lapse=lambda sid: asked.append(sid) or "nothing")
    sid = "abc123"
    won = {"type": "session_completed", "session_id": sid, "module_type": "emporia:tesseract:v2",
           "outcome": {"winner": "A", "outcome_type": "won", "termination": "score"}}
    br.sign_lapse(won)
    assert asked == [sid], "a finished v2 game the seat did not lose on the clock: the tool decides"
    for other in ({**won, "module_type": "emporia:liars-dice:v1"}, {**won, "type": "your_turn"},
                  {**won, "session_id": "bad id!"}):
        br.sign_lapse(other)
    assert asked == [sid], "no other frame asks"
