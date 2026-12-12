"""Deadlines as drand rounds from signed data: the pure rules (`emporia.clock_rounds`) and the `clock-rounds` marker."""
import pytest

from emporia import clock_rounds as cr
from emporia import game_settings as gs
from emporia import rand


def test_the_schedules_are_rounds_from_signed_data_and_never_shorter_than_the_limit():
    """B-DUE-1: `k` rounds last at least the limit in seconds, and each game's schedule is the table's round plus whole
    multiples of `k`, or the round the move before named plus `k`."""
    assert cr.PERIOD_S == rand.PERIOD_S
    for limit in (1, 2, 3, 4, 30, 31, 600, 601, 43200):
        k = cr.k_rounds(limit)
        assert k * cr.PERIOD_S >= limit > (k - 1) * cr.PERIOD_S or k == 1
    assert cr.k_rounds(600) == 200 and cr.k_rounds(601) == 201
    table = 1_000_000
    assert cr.chained_due(table, 600) == table + 200                  # Spillway: the first move
    assert cr.chained_due(table + 250, 600) == table + 450            # ... the next, from the round the move before named
    assert [cr.phase_due(table, n, 600) for n in (1, 2, 3)] == [table + 200, table + 400, table + 600]
    assert [cr.bank_due(table, i, 600) for i in range(3)] == [table + 200, table + 400, table + 600]
    # the bank: a seat that moved early keeps the time, so a later move is due no earlier than 'previous move + limit'
    for i in range(1, 6):
        assert cr.bank_due(table, i, 600) - cr.bank_due(table, i - 1, 600) == cr.k_rounds(600)
    assert cr.last_act_bound(table, 4, 600) == cr.bank_due(table, 3, 600)
    assert cr.last_act_bound(table, 0, 600) == cr.bank_due(table, 0, 600)
    for bad in (0, -5, True, "600", None, float("nan")):
        with pytest.raises(ValueError):
            cr.k_rounds(bad)
    with pytest.raises(ValueError):
        cr.bank_due(0, 0, 600)
    with pytest.raises(ValueError):
        cr.bank_due(table, -1, 600)
    with pytest.raises(ValueError):
        cr.phase_due(table, 0, 600)
    with pytest.raises(ValueError):
        cr.chained_due(True, 600)


def test_a_relay_takes_an_act_only_before_its_due_round_is_published_and_a_client_stops_earlier():
    """B-DUE-1."""
    assert cr.may_take(300, 299) and not cr.may_take(300, 300) and not cr.may_take(300, 301)
    assert not cr.may_take(0, 1) and not cr.may_take(True, 0)
    assert cr.client_stop_round(300) == 300 - cr.CLIENT_MARGIN_ROUNDS
    assert cr.may_take(300, cr.client_stop_round(300))


def test_the_clock_rounds_guard_binds_only_when_every_seat_signed_it():
    """B-DUE-1: a rule marker like `withhold-v2`: one seat without it (a 2.1.2 client signs no claim) and the table is
    played by the relay's clock as before; the guard is a thing a client signs, never one to find in the record."""
    both = {"a": {"guards": ["clock-rounds", "commit"]}, "b": {"guards": ["clock-rounds"]}}
    assert gs.marked(both, ["a", "b"], gs.GUARD_CLOCK_ROUNDS)
    assert not gs.marked({**both, "b": {"guards": ["commit"]}}, ["a", "b"], gs.GUARD_CLOCK_ROUNDS)
    assert not gs.marked({"a": both["a"]}, ["a", "b"], gs.GUARD_CLOCK_ROUNDS)       # a seat with no claim at all
    assert not gs.marked(both, [], gs.GUARD_CLOCK_ROUNDS)
    assert not gs.marked(both, ["a", "b"])                                            # the default marker is withhold-v2
    assert gs.GUARD_CLOCK_ROUNDS in gs.GUARDS and gs.GUARD_CLOCK_ROUNDS == "clock-rounds"
    assert gs.guards_for(commits=True, creation=False, clock_rounds=True) == ["clock-rounds", "commit", "seen"]
    assert gs.guards_for(commits=True, creation=False) == ["commit", "seen"]          # off unless asked for
    claim = gs.claim_of({"players": 2}, gs.guards_for(commits=True, creation=False, clock_rounds=True))
    assert gs.claim_problem(gs.signed_claim(claim, "s" * 64)) == ""


def test_an_end_on_time_is_a_fail_unless_it_names_the_due_round_with_its_signature():
    """B-DUE-2: the due round is the one the signed data fixes, its signature is stored and true, and the act it waited
    for is not in the log; an act whose own `seen` reached its due round is late."""
    ok = dict(due_signature_ok=True, awaited_act_in_log=False)
    assert cr.end_problem(300, 300, **ok) == ""
    assert "fixes round 300" in cr.end_problem(299, 300, **ok)                         # another round named
    assert "fixes round 300" in cr.end_problem(None, 300, **ok)
    assert "fixes round 1" in cr.end_problem(True, 1, **ok)                            # a boolean is no round
    assert "no true signature" in cr.end_problem(300, 300, due_signature_ok=False, awaited_act_in_log=False)
    assert "holds it" in cr.end_problem(300, 300, due_signature_ok=True, awaited_act_in_log=True)
    assert cr.act_late_problem(300, 299) == "" and cr.act_late_problem(300, 300) and cr.act_late_problem(300, 400, "b")
    assert cr.act_late_problem(None, 400) == "" and cr.act_late_problem(300, None) == ""
