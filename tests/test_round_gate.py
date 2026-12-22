"""Every comparison of a drand round with a clock, pinned: the exact words a round check answers with, for the four
kinds (a commitment against its signing time, a commitment against the relay's clock, a turn's round, a void), and the
two sights a client keeps (every commitment in, a seat still open). The table was recorded from `emporia.rand` and
`emporia.rand_client` before the checks moved into `emporia.round_gate`; the same rows must read the same after."""
from datetime import UTC, datetime

import pytest

from emporia import rand, rand_client, round_gate

T = 1_800_000_000.0
CUR = 35732212          # rand.round_at(T)
AT = datetime.fromtimestamp(T, UTC).isoformat()

SHAPE = "beacon_round must be a whole number of a drand round"
TURN_SHAPE = '"round" must be a whole number of a drand round. Send round 35732232'

GOLDEN = [
    ("commit", -5, "beacon_round 35732207 is too early: it must be at least 10 rounds (30 s) after the commitment is "
                   "signed (round 35732222 or later)"),
    ("commit", 0, "beacon_round 35732212 is too early: it must be at least 10 rounds (30 s) after the commitment is "
                  "signed (round 35732222 or later)"),
    ("commit", 9, "beacon_round 35732221 is too early: it must be at least 10 rounds (30 s) after the commitment is "
                  "signed (round 35732222 or later)"),
    ("commit", 10, ""),
    ("commit", 30, ""),
    ("commit", 1200, ""),
    ("commit", 1201, "beacon_round 35733413 is too far ahead: it may be at most 1200 rounds (3600 s) after the "
                     "commitment is signed"),
    ("relay", -5, "beacon_round 35732207 is too early by the relay's clock: it must be at least 10 rounds (30 s) "
                  "ahead of now (round 35732222 or later)"),
    ("relay", 0, "beacon_round 35732212 is too early by the relay's clock: it must be at least 10 rounds (30 s) "
                 "ahead of now (round 35732222 or later)"),
    ("relay", 9, "beacon_round 35732221 is too early by the relay's clock: it must be at least 10 rounds (30 s) "
                 "ahead of now (round 35732222 or later)"),
    ("relay", 10, ""),
    ("relay", 30, ""),
    ("relay", 1200, ""),
    ("relay", 1201, "beacon_round 35733413 is too far ahead of the relay's clock: it may be at most 1200 rounds "
                    "(3600 s) ahead of now"),
    ("turn", -5, "round 35732207 is too early: it must be at least 3 rounds (9 s) ahead of now (round 35732212), so "
                 "nobody has seen it yet. Send round 35732232"),
    ("turn", 0, "round 35732212 is too early: it must be at least 3 rounds (9 s) ahead of now (round 35732212), so "
                "nobody has seen it yet. Send round 35732232"),
    ("turn", 2, "round 35732214 is too early: it must be at least 3 rounds (9 s) ahead of now (round 35732212), so "
                "nobody has seen it yet. Send round 35732232"),
    ("turn", 3, ""),
    ("turn", 5, ""),
    ("turn", 40, ""),
    ("turn", 41, "round 35732253 is too far ahead: at most 40 rounds (120 s) ahead of now (round 35732212). Send "
                 "round 35732232"),
]

#: (seconds before the round's time, whether a void is closed then)
VOID = [(10.0, False), (3.01, False), (3.0, True), (2.0, True), (0.0, True), (-5.0, True)]
#: (seconds before the round's time a sight was noted, whether it counts as late)
SIGHT = [(60.0, False), (10.01, False), (10.0, True), (3.0, True), (0.0, True), (-30.0, True)]
NOT_A_ROUND = ("x", True, 0, None, 1.5)


@pytest.fixture(autouse=True)
def real_rules(monkeypatch):
    monkeypatch.setattr(rand, "MIN_LEAD_ROUNDS", 10)
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)
    monkeypatch.setattr(rand, "RELAY_CLOCK_CHECK", True)


def _ask(kind: str, round_no):
    if kind == "commit":
        return rand.commit_round_problem(AT, round_no)
    if kind == "relay":
        return rand.relay_clock_problem(round_no, T)
    return rand.turn_round_problem(T, round_no)


def test_the_table_stands_on_the_round_it_was_recorded_at():
    assert rand.round_at(T) == CUR


@pytest.mark.parametrize(("kind", "ahead", "words"), GOLDEN)
def test_a_round_check_answers_with_the_recorded_words(kind, ahead, words):
    assert _ask(kind, CUR + ahead) == words


@pytest.mark.parametrize("bad", NOT_A_ROUND)
def test_what_is_not_a_round_is_refused_with_the_recorded_words(bad):
    assert rand.commit_round_problem(AT, bad) == SHAPE
    assert rand.turn_round_problem(T, bad) == TURN_SHAPE


@pytest.mark.parametrize(("before", "closed"), VOID)
def test_a_void_closes_one_period_before_the_round(before, closed):
    rnd = CUR + 20
    assert rand.void_closed(rnd, rand.round_time(rnd) - before) is closed


@pytest.mark.parametrize(("before", "late"), SIGHT)
def test_a_sight_inside_the_void_margin_is_late(before, late):
    rnd = CUR + 20
    at = rand.round_time(rnd) - before
    assert rand_client.late_commit({"seen_all_at": at}, rnd) is late
    assert rand_client.opened_late({"open_at": at}, rnd) is late
    assert rand_client.late_commit({}, rnd) is False and rand_client.opened_late({}, rnd) is False


def test_the_relay_clock_check_can_be_off_and_then_says_nothing():
    rand.RELAY_CLOCK_CHECK = False          # the fixture puts it back
    assert rand.relay_clock_problem(CUR - 5, T) == ""


# ── the gate itself ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("kind", "ahead", "words"), GOLDEN)
def test_the_gate_gives_the_same_words_with_a_verdict(kind, ahead, words):
    if kind == "turn":
        gate = round_gate.check("turn", CUR + ahead, T)
    else:
        gate = round_gate.check("commit", CUR + ahead, AT if kind == "commit" else T,
                                by="signer" if kind == "commit" else "relay")
    assert gate.words == words and gate.verdict == ("refuse" if words else "ok") and gate.ok is (not words)


def test_a_weights_round_is_checked_as_a_commitment_is():
    for ahead in (-5, 9, 10, 1201):
        for by, now in (("signer", AT), ("relay", T)):
            assert round_gate.check("weights", CUR + ahead, now, by=by) == round_gate.check("commit", CUR + ahead, now, by=by)


def test_a_void_gate_refuses_from_one_period_before_the_round():
    rnd = CUR + 20
    for before, closed in VOID:
        gate = round_gate.check("void", rnd, rand.round_time(rnd) - before)
        assert gate.verdict == ("refuse" if closed else "ok"), before


def test_an_unknown_kind_is_an_error_not_a_pass():
    with pytest.raises(ValueError):
        round_gate.check("deal", CUR + 20, T)
    with pytest.raises(ValueError):
        round_gate.late("deal", CUR + 20, T)


def test_a_turn_round_is_too_early_by_the_corrected_clock_and_too_far_by_the_recorded_one():
    """A relay whose clock is 12 s behind checks "too early" against the corrected time and "too far" against the
    time it records the move with, so the stored move is inside the window `verify` reads from that time."""
    local, corrected = T - 12, T
    assert round_gate.check("turn", CUR + 2, corrected, local=local).verdict == "refuse"       # published by true time
    assert round_gate.check("turn", CUR + 2, local).ok, "the same round passes the uncorrected clock: the gap M1 closes"
    assert round_gate.check("turn", CUR + 3, corrected, local=local).ok
    far = rand.round_at(local) + rand.MAX_TURN_LEAD_ROUNDS
    assert round_gate.check("turn", far, corrected, local=local).ok
    gate = round_gate.check("turn", far + 1, corrected, local=local)
    assert gate.verdict == "refuse" and "too far ahead" in gate.words
    assert rand.turn_round_problem(local, far) == "" and rand.turn_round_problem(local, CUR + 3) == "", "verify's read"


def test_published_lost_and_older_than_read_the_time_they_are_given():
    rnd = CUR + 20
    at = rand.round_time(rnd)
    assert round_gate.published(rnd, at) and not round_gate.published(rnd, at - 0.01)
    assert round_gate.lost(rnd, at + 3601, 3600) and not round_gate.lost(rnd, at + 3600, 3600)
    assert round_gate.older_than(CUR - 201, 200, T) and not round_gate.older_than(CUR - 200, 200, T)


def test_the_round_a_client_names():
    assert round_gate.name("commit", T) == CUR + rand.CLIENT_LEAD_ROUNDS == round_gate.name("weights", T)
    lead = rand.CLIENT_TURN_LEAD_ROUNDS
    assert lead == 20 and lead * rand.PERIOD_S == 60, "a turn's round is a minute out: time for the other seat to be told"
    assert round_gate.name("turn", T) == CUR + lead == rand.client_turn_round(T)
    assert round_gate.name("turn", T, after=CUR + lead + 4) == CUR + lead + 5, "later than the round named before"
    assert round_gate.name("turn", T, after=CUR + 2, served=CUR + lead + 3) == CUR + lead + 3, "no earlier than the relay's offer"
    assert round_gate.name("turn", T, served=CUR + 1) == CUR + lead, "a relay only pushes the round later"
    for junk in (None, "x", True, -3, 1.5):
        assert round_gate.name("turn", T, after=junk, served=junk) == CUR + lead


def test_a_sight_of_the_set_is_void_then_advice_and_never_a_stop():
    rnd = CUR + 20
    at = rand.round_time(rnd)
    assert round_gate.sight("set", rnd, None, at - 60).ok and round_gate.sight("set", rnd, at - 60, at + 5).ok
    assert round_gate.sight("set", rnd, at - 8, at - 7).verdict == "void"
    assert round_gate.sight("set", rnd, at - 8, at - 3.01).verdict == "void", "the relay takes a void until the cutoff"
    for now in (at - 3, at - 2, at - 0.5):          # the relay refuses a void from one period before the round
        assert round_gate.sight("set", rnd, at - 8, now).verdict == "advice", now
        assert round_gate.sight("set", rnd, now, now).verdict == "advice", "first seen when the void is already closed"
    assert round_gate.sight("set", rnd, at - 8, at + 1).verdict == "advice", "seen in the margin, not voided: no STOP"
    assert round_gate.sight("set", rnd, at + 4, at + 5).verdict == "advice", "first seen after the round"


def test_a_sight_of_an_open_seat_is_a_stop_unless_the_clock_runs_ahead():
    rnd = CUR + 20
    at = rand.round_time(rnd)
    asked = []

    def ahead(v):
        return lambda: asked.append(v) or v

    assert round_gate.sight("open", rnd, at - 60, at, ahead(99.0)).ok and not asked, "drand is asked only when it matters"
    assert round_gate.sight("open", rnd, at - 5, at, ahead(0.0)).verdict == "stop"
    assert round_gate.sight("open", rnd, at - 5, at, ahead(None)).verdict == "stop"
    assert round_gate.sight("open", rnd, at - 5, at, ahead(10.0)).verdict == "stop"
    gate = round_gate.sight("open", rnd, at - 5, at, ahead(25.0))
    assert gate.verdict == "advice" and gate.ahead == 25.0


# ── one fill for a turn's round (Spillway, Tesseract, declared games) ────────────────────────────────────────

def _fills(data, now):
    """The round each of the three fills names for the same state and clock."""
    from emporia.game_kit import actions
    from emporia.modules.spillway import SpillwayModule
    from emporia.modules.tesseract import TesseractModule
    board = {"board": {"name_round": data["name_round"]}} if "name_round" in data else {}
    return (SpillwayModule().fill_move("drop", {"channel": 3}, data, now)["round"],
            actions.fill_draw({"channel": 3}, data, now)["round"],
            TesseractModule().fill_move("seal", {"commitment": "c", "epoch": 1}, {**data, **board}, now)["round"])


def test_spillway_names_the_relays_round_when_its_own_clock_is_slow():
    """A machine 9 s slow named a round the relay refused as too early on every drop, until the model typed the
    round the refusal names. Tesseract already took the larger of its own and the relay's `name_round`; now every
    fill does."""
    lead = rand.CLIENT_TURN_LEAD_ROUNDS
    slow = T - lead * rand.PERIOD_S                                                    # as slow as the client's lead
    served = {"rand": {"round": CUR - 30}, "moves": [], "name_round": CUR + 5}          # the state as a relay serves it
    own = rand.round_at(slow) + lead
    assert own == CUR and rand.turn_round_problem(T, own) != "", "what its own clock names, the relay refuses"
    assert _fills(served, slow) == (CUR + 5, CUR + 5, CUR + 5)
    assert rand.turn_round_problem(T, CUR + 5) == ""


def test_a_fill_never_names_earlier_than_its_own_clock_or_the_round_before():
    lead = rand.CLIENT_TURN_LEAD_ROUNDS
    served = {"rand": {"round": CUR - 30}, "moves": [], "name_round": CUR + 5}
    assert _fills(served, T + 9) == (CUR + 3 + lead,) * 3, "a clock that is ahead names its own, later round"
    after = {"rand": {"round": CUR + lead + 6}, "moves": [], "name_round": CUR + 5}
    assert _fills(after, T) == (CUR + lead + 7,) * 3, "later than the round named before"
    raw = {"rand": {"round": CUR - 30}, "moves": []}                                       # no offer: its own clock
    from emporia.game_kit import actions
    from emporia.modules.spillway import SpillwayModule
    assert SpillwayModule().fill_move("drop", {"channel": 3}, raw, T)["round"] == CUR + lead
    assert actions.fill_draw({"channel": 3}, raw, T)["round"] == CUR + lead
    for junk in ("soon", True, -4, 2.5, None):
        assert SpillwayModule().fill_move("drop", {"channel": 3}, {**raw, "name_round": junk}, T)["round"] == CUR + lead


def test_a_fill_leaves_a_named_round_and_another_verb_alone():
    from emporia.modules.spillway import SpillwayModule
    data = {"rand": {"round": CUR - 30}, "moves": [], "name_round": CUR + 5}
    assert SpillwayModule().fill_move("drop", {"channel": 3, "round": 4}, data, T) == {"channel": 3, "round": 4}
    assert SpillwayModule().fill_move("void", {"reason": "late_commit"}, data, T) == {"reason": "late_commit"}
    assert rand_game_fill("not a dict") == "not a dict"


def rand_game_fill(payload):
    from emporia import rand_game
    return rand_game.fill_turn_round(payload, T, after=CUR, served=CUR + 9)
