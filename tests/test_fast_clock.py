"""A machine whose clock runs AHEAD (audit 12-22, findings 3 and 14). The beacon clock corrects a slow clock; nothing
corrected a fast one, and a relay takes signed times up to two minutes ahead, so such a machine plays. Two things then
cost its seat the game: its witness named drand rounds nobody had published (every act refused as "read ahead"), and
its client read a deadline as passed before it had (the secret left early, and no move follows a secret).

Played on the test beacon: `lag` below zero is a wall clock ahead of the true time the chain keeps."""
from __future__ import annotations

import pytest

from emporia import beacon, beacon_clock, rand, round_gate, turn_witness
from emporia.modules import spillway_v2 as V
from tests import beacon_chain as chains

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

SIGNED = {"move_time_limit_s": 30}


def _released_after(chain, fast: float, step: float = 0.5) -> float:
    """True seconds after the round the last drop named until the client lets the secret go for a move not made in
    time, on a machine `fast` seconds ahead. The clock moves in small steps, as time does."""
    beacon_clock.reset()
    chain.lag = -float(fast)
    named = chain.round()
    start = chain.true()
    for _ in range(400):
        if V.signed_timeout_problem(SIGNED, named, named) == "":
            return round(chain.true() - start, 3)
        chain.advance(step)
    raise AssertionError("the secret was never released")


def test_a_clock_that_runs_ahead_releases_the_secret_no_earlier_than_a_right_one(beacon_chain):
    """B-DRAW-6: the move clock has run out when a drand signature this machine checked shows the round
    (`beacon_clock.proven_now`), not when a fast clock reads it. 7, 10, 30 and 110 s fast released the secret 1, 4, 24
    and 104 s before the deadline; none now releases before a right clock does, or more than one round after it."""
    right = _released_after(beacon_chain, 0)
    assert right > 30
    for fast in (5, 7, 10, 30, 110):
        got = _released_after(beacon_chain, fast)
        assert right <= got <= right + rand.PERIOD_S, (fast, got, right)      # never earlier; at most one round later


def test_the_proven_time_is_the_clocks_own_on_a_right_clock_and_at_every_round_boundary(beacon_chain):
    """`proven_now` never reads a round the clock is in as unpublished on a right clock (no step behind), reads the true
    round on a fast one, and with drand out of reach leaves the clock's word (a machine with no way to drand can still
    reveal). With the correction off (a suite of made-up rounds) it is the clock."""
    beacon_clock.reset()
    for _ in range(150):
        assert round_gate.published(beacon_chain.round(), beacon_clock.proven_now())
        beacon_chain.advance(0.5)
    beacon_chain.lag = -30.0
    assert rand.round_at(beacon_clock.now()) == beacon_chain.round() + 10
    assert rand.round_at(beacon_clock.proven_now()) == beacon_chain.round()


def test_with_drand_out_of_reach_the_clock_decides_as_before(beacon_chain, monkeypatch):
    beacon_clock.reset()
    beacon_chain.lag = -30.0

    def down(url, *a, **k):
        raise OSError("unreachable")
    monkeypatch.setattr(beacon, "http_get", down)
    assert beacon_clock.proven_now() == pytest.approx(beacon_chain.true() + 30, abs=0.01)
    monkeypatch.setattr(beacon_clock, "ANCHOR", False)
    assert beacon_clock.proven_now(5.0) == 5.0


def test_a_fast_clocks_witness_names_no_round_the_relay_cannot_read(beacon_chain):
    """B-WITNESS-1: the newest round a machine read (`turn_witness.latest_round`) is drand's own newest plus the relay's
    tolerance when the clock is ahead of it, so a relay with a right clock takes the witness. Named by the clock alone,
    a machine 9 s fast was refused on every act."""
    true_round = beacon_chain.round()
    for fast_rounds in (3, 10, 40):
        at = rand.round_time(true_round + fast_rounds)
        seen = turn_witness.latest_round(at)
        assert seen == true_round + round_gate.WITNESS_SLACK_ROUNDS, fast_rounds
        assert not round_gate.read_ahead(seen, beacon_chain.true())
    for near in (0, 1, 2):
        assert turn_witness.latest_round(rand.round_time(true_round + near)) == true_round + near, "inside the tolerance: the clock's"
    far = rand.round_time(true_round + rand.MAX_RELAY_AHEAD_ROUNDS + 1)
    assert turn_witness.latest_round(far) == true_round + rand.MAX_RELAY_AHEAD_ROUNDS + 1, "a stale answer is not believed"


def test_a_later_round_from_drand_counts_only_with_its_true_signature(beacon_chain):
    """A host that answers a round higher than the clock's raises the reading only with a signature that verifies: an
    unsigned or wrongly signed "latest" made the seat's own witness say it had read a round nobody published."""
    chain = chains.active()
    now_round = chain.round()
    behind = rand.round_time(now_round - 5)
    true_sig = chain.sig(now_round)
    assert turn_witness.latest_round(behind, get=lambda url: {"round": now_round, "signature": true_sig}) == now_round
    assert turn_witness.latest_round(behind, get=lambda url: {"round": now_round}) == now_round - 5
    assert turn_witness.latest_round(behind, get=lambda url: {"round": now_round + 50, "signature": true_sig}) == now_round - 5
    assert turn_witness.latest_round(behind, get=lambda url: {"round": True}) == now_round - 5


def test_a_stale_answer_never_lowers_the_reading_under_what_this_machine_has_proven(beacon_chain):
    """`seen` is a seat's signed word on how much it had read. A server that hands out a round two minutes old must not
    make a seat with a right clock sign that it had read less: the signature it checked itself is the floor."""
    chain = chains.active()
    now_round = chain.round()
    assert beacon.verify(now_round, chain.sig(now_round))                 # proven here, just now
    for old in (3, 10, 40):
        assert turn_witness.latest_round(chain.true(), get=lambda url, r=now_round - old: {"round": r}) >= now_round - 1, old
    beacon_clock.reset()                                                  # nothing proven: a fast clock and a true answer
    assert turn_witness.latest_round(chain.true(), get=lambda url: {"round": now_round - 10}) == now_round - 10 + round_gate.WITNESS_SLACK_ROUNDS
