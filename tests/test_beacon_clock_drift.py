"""The beacon clock's proofs age (`emporia.beacon_clock`): each is carried forward by the monotonic clock, which may run
fast, so every second of a proof's age past `DRIFT_GRACE_S` is discounted by `DRIFT`, and a proof older than
`PROOF_MAX_AGE_S` is dropped, not trusted with a discount that keeps growing. The newest proof is kept beside the
best one, so a slow relay that reads drand on its schedule stays corrected when the best one ages out.

The suite runs with the correction off (`rand_testmode`); each test here turns it on and holds both clocks."""
import pytest

from emporia import beacon, beacon_clock, rand

T = float(rand.round_time(rand.round_at(1_800_000_000.0)))      # a round's publication time
CUR = rand.round_at(T)


class Clocks:
    """`wall` (can be stepped) and `mono` (only forward); `rate` is how fast `mono` runs against true time."""

    def __init__(self, wall=T, mono=5_000.0, rate=1.0):
        self.true, self.wall, self.mono, self.rate = T, wall, mono, rate

    def tick(self, seconds):
        self.true += seconds
        self.wall += seconds
        self.mono += seconds * self.rate


@pytest.fixture
def clocks(monkeypatch):
    c = Clocks()
    beacon_clock.reset()
    monkeypatch.setattr(beacon_clock, "ANCHOR", True)
    monkeypatch.setattr(beacon_clock, "_local", lambda: c.wall)
    monkeypatch.setattr(beacon_clock, "_mono", lambda: c.mono)
    yield c
    beacon_clock.reset()


def _slow(clocks, seconds=12):
    """This machine's wall clock is `seconds` slow, and a round just published was checked."""
    clocks.wall = clocks.true - seconds
    beacon_clock.note(rand.round_at(clocks.true))
    assert beacon_clock.behind_s() == seconds


def test_the_bound_and_its_limits_are_stated():
    assert beacon_clock.DRIFT == 500e-6, "500 ppm: the largest rate error time sync corrects at all"
    assert 0 < beacon_clock.DRIFT_GRACE_S < beacon_clock.PROOF_MAX_AGE_S
    assert beacon_clock.DRIFT * beacon_clock.DRIFT_GRACE_S <= 0.05, "the whole minute is trusted for a few hundredths"
    assert beacon_clock.DRIFT * beacon_clock.PROOF_MAX_AGE_S < rand.PERIOD_S / 2, "a whole life costs under half a round"


def test_the_ages_fit_the_relays_reading_schedule():
    """A proof outlives the relay's longest wait between two readings of drand, with one reading to spare, and is
    trusted whole only for the wait while a beacon game is open."""
    from emporia import relay_server as rs
    assert beacon_clock.PROOF_MAX_AGE_S >= rs._BEACON_CLOCK_IDLE_S + rs._BEACON_CLOCK_BUSY_S
    assert beacon_clock.DRIFT_GRACE_S <= rs._BEACON_CLOCK_BUSY_S


def test_a_proof_aged_past_its_first_minute_lowers_the_floor_by_the_drift_bound(clocks):
    _slow(clocks)
    clocks.tick(beacon_clock.DRIFT_GRACE_S)
    assert beacon_clock.floor() == clocks.true and beacon_clock.behind_s() == 12, "trusted whole for its first minute"
    for age in (61.0, 300.0, 600.0, beacon_clock.PROOF_MAX_AGE_S):
        clocks.tick(age - (clocks.true - T))
        discount = beacon_clock.DRIFT * (age - beacon_clock.DRIFT_GRACE_S)
        assert beacon_clock.floor() == pytest.approx(T + age - discount, abs=1e-6), age
        assert beacon_clock.behind_s() == pytest.approx(12 - discount, abs=1e-6), age
        assert beacon_clock.now() == pytest.approx(T + age - discount, abs=1e-6), "still corrected, by a little less"
        assert beacon_clock.status()["behind_s"] == round(beacon_clock.behind_s(), 1)


def test_a_fast_monotonic_clock_cannot_raise_now_past_the_truth(clocks):
    """The monotonic clock runs at the bound's edge (500 ppm fast). Without the discount the floor would stand 0.6 s
    past the true time at the end of a proof's life; with it, never more than the trusted first minute's 0.03 s."""
    clocks.rate = 1 + beacon_clock.DRIFT
    _slow(clocks)
    edge = beacon_clock.DRIFT * beacon_clock.DRIFT_GRACE_S
    for _ in range(int(beacon_clock.PROOF_MAX_AGE_S // 10)):
        clocks.tick(10.0 / clocks.rate)
        if (proven := beacon_clock.floor()) is None:
            break
        assert proven <= clocks.true + edge + 1e-6, proven - clocks.true
        assert beacon_clock.now() <= clocks.true + edge + 1e-6
    carried_whole = (clocks.mono - 5_000.0) - (clocks.true - T)
    assert carried_whole > 0.5, "the clock did gain: an undiscounted proof would read past the truth"


def test_a_proof_older_than_its_life_is_dropped_not_discounted(clocks):
    _slow(clocks)
    clocks.tick(beacon_clock.PROOF_MAX_AGE_S)
    assert beacon_clock.behind_s() > 11, "still kept at the end of its life"
    clocks.tick(1)
    assert beacon_clock.floor() is None and beacon_clock.behind_s() == 0.0
    assert beacon_clock.now() == clocks.wall, "nothing proven: this machine's own clock, as before any proof"
    assert beacon_clock.status()["behind_s"] == 0.0


def test_a_proof_taken_too_long_ago_is_not_kept(clocks):
    beacon_clock.note(CUR + 4, mono=clocks.mono - beacon_clock.PROOF_MAX_AGE_S - 1)
    assert beacon_clock.floor() is None and beacon_clock.behind_s() == 0.0
    assert beacon_clock.status()["round"] == CUR + 4, "the round was still checked"


def test_the_newest_proof_carries_on_when_the_best_one_ages_out(clocks):
    """A relay 12 s slow. Ten minutes on, a reading of drand's newest round (a round old) proves less than the first
    proof, so it does not lower the floor; when the first one ages out, that reading still corrects the clock."""
    _slow(clocks)
    clocks.tick(600)
    before = beacon_clock.behind_s()
    beacon_clock.note(rand.round_at(clocks.true) - 1)              # published 3 s before the true time
    assert beacon_clock.behind_s() == before, "a reading that proves less lowers nothing"
    clocks.tick(beacon_clock.PROOF_MAX_AGE_S - 600 + 1)           # the first proof is past its life
    discount = beacon_clock.DRIFT * (beacon_clock.PROOF_MAX_AGE_S - 600 + 1 - beacon_clock.DRIFT_GRACE_S)
    assert beacon_clock.behind_s() == pytest.approx(12 - rand.PERIOD_S - discount, abs=1e-6)
    assert beacon_clock.now() > clocks.wall + 8


def test_a_better_proof_taken_later_replaces_the_best_one(clocks):
    _slow(clocks, 6)
    clocks.tick(300)
    beacon_clock.note(rand.round_at(clocks.true + 6))              # shows the clock 12 s slow now
    assert beacon_clock.behind_s() == 12
    clocks.tick(beacon_clock.PROOF_MAX_AGE_S - 300 + 1)           # the first proof is gone; the second one stays
    discount = beacon_clock.DRIFT * (beacon_clock.PROOF_MAX_AGE_S - 300 + 1 - beacon_clock.DRIFT_GRACE_S)
    assert beacon_clock.behind_s() == pytest.approx(12 - discount, abs=1e-6)


def test_a_slow_relay_is_corrected_again_by_its_next_reading(clocks, monkeypatch):
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: True)
    _slow(clocks)
    clocks.tick(beacon_clock.PROOF_MAX_AGE_S + 1)
    assert beacon_clock.behind_s() == 0.0
    latest = rand.round_at(clocks.true)
    lag = beacon_clock.refresh(lambda url: {"round": latest, "signature": "aa"})
    assert lag == pytest.approx(rand.round_time(latest) - clocks.wall) and lag > 12 - rand.PERIOD_S
