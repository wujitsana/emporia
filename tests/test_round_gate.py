"""Every comparison of a drand round with a clock, pinned: the exact words a round check answers with, for the four
kinds (a commitment against its signing time, a commitment against the relay's clock, a turn's round, a void), and the
two sights a client keeps (every commitment in, a seat still open). The table was recorded from `emporia.rand` and
`emporia.rand_client` before the checks moved into `emporia.round_gate`; the same rows must read the same after."""
from datetime import UTC, datetime

import pytest

from emporia import rand, rand_client

T = 1_800_000_000.0
CUR = 35732212          # rand.round_at(T)
AT = datetime.fromtimestamp(T, UTC).isoformat()

SHAPE = "beacon_round must be a whole number of a drand round"
TURN_SHAPE = '"round" must be a whole number of a drand round. Send round 35732217'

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
                 "nobody has seen it yet. Send round 35732217"),
    ("turn", 0, "round 35732212 is too early: it must be at least 3 rounds (9 s) ahead of now (round 35732212), so "
                "nobody has seen it yet. Send round 35732217"),
    ("turn", 2, "round 35732214 is too early: it must be at least 3 rounds (9 s) ahead of now (round 35732212), so "
                "nobody has seen it yet. Send round 35732217"),
    ("turn", 3, ""),
    ("turn", 5, ""),
    ("turn", 40, ""),
    ("turn", 41, "round 35732253 is too far ahead: at most 40 rounds (120 s) ahead of now (round 35732212). Send "
                 "round 35732217"),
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
