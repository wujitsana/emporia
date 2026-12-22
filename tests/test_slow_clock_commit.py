"""A client compares its clock with drand before it names a commitment's round (audit 12-22, finding 6).

Only a relay compared its clock with drand by itself; a client's beacon clock was the bare local clock until that
process had checked some signature. A machine a minute slow had every create and join refused as "too early by the
relay's clock", and one half a minute slow named a round too near as the last joiner.
"""

from __future__ import annotations

import contextlib

import pytest

from emporia import beacon, beacon_clock, rand, rand_moves, round_gate

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


def _commit(now: float) -> dict:
    kept: dict = {}

    @contextlib.contextmanager
    def store():
        yield kept
    return rand_moves.commit("sess_x", "me", 0, now, store, lambda *a: "sig")


@pytest.mark.parametrize("slow_s", [30.0, 75.0, 600.0])
def test_a_slow_machine_names_a_round_the_relay_takes(beacon_chain, slow_s):
    """The process has checked no signature yet. Its commitment still names a round the full client lead ahead of the
    TRUE time, so a relay with a right clock takes it (before: `slow_s` less, refused from a minute on)."""
    beacon_clock.reset()
    beacon_chain.lag = slow_s
    local = beacon_chain.wall()
    assert rand.round_at(local) < beacon_chain.round()
    c = _commit(local)
    assert c["beacon_round"] >= beacon_chain.round() + rand.CLIENT_LEAD_ROUNDS
    assert round_gate.check("commit", c["beacon_round"], beacon_chain.true()).ok


def test_the_comparison_is_made_once_a_minute_and_never_raises(beacon_chain, monkeypatch):
    beacon_clock.reset()
    asked: list[str] = []
    real = beacon.http_get

    def get(url):
        asked.append(url)
        return real(url)
    monkeypatch.setattr(beacon, "http_get", get)
    beacon_clock.compared()
    beacon_clock.compared()
    assert len(asked) == 1, "a proof newer than a minute is enough"
    beacon_chain.advance(beacon_clock.COMPARED_MAX_AGE_S + 1)
    beacon_clock.compared()
    assert len(asked) == 2

    def down(url):
        raise OSError("unreachable")
    beacon_clock.reset()
    monkeypatch.setattr(beacon, "http_get", down)
    beacon_clock.compared()
    local = beacon_chain.wall()
    assert _commit(local)["beacon_round"] == rand.round_at(local) + rand.CLIENT_LEAD_ROUNDS, "drand out of reach: the clock's own round"


def test_a_signature_checked_a_moment_ago_does_not_stand_in_for_the_comparison(beacon_chain):
    """Reading any finished game checks an old round's signature: that says nothing of the clock now."""
    from emporia import beacon, beacon_clock
    beacon_clock.reset()
    old = beacon_chain.round() - 200
    assert beacon.verify(old, beacon_chain.sig(old))
    asked = []

    def spy(url, *a, **k):
        asked.append(url)
        return None
    beacon_clock.compared(spy)
    assert asked, "drand is asked although a signature was checked a moment ago"
