"""Integrity review of 12-20, M1: `POST /sessions/{id}/round` ran the pairing check (about a third of a second of the
relay's one process) before any cap, for any round: an agent seated at any running table could spend it 60 times a
minute, and a repeat of a kept proof was checked again. Everything the stored table answers now comes first, a round
the relay holds is compared as text, and the check itself has a relay-wide budget and a count of wrong ones an agent.
"""
from __future__ import annotations

import pytest

from emporia import beacon
from emporia import relay_server  # noqa: F401  (loads the routes in order: round_proofs alone is a circular import)
from emporia.routes.sessions import round_proofs
from tests import test_beacon_contract as BC0
from tests.test_beacon_contract import DICE, relay, wakes  # noqa: F401  (the fixtures)
from tests.test_beacon_relay_waits import _hand, _held_dice, _stored


@pytest.fixture
def checks(monkeypatch):
    """Every pairing check the route makes, counted; the budgets start empty."""
    seen: list[int] = []
    real = beacon.verify

    def counted(round_no, sig):
        seen.append(round_no)
        return real(round_no, sig)
    monkeypatch.setattr(round_proofs.beacon, "verify", counted)
    monkeypatch.setattr(round_proofs, "_verifies", [])
    monkeypatch.setattr(round_proofs, "_wrong", {})
    return seen


def test_a_table_that_is_not_held_takes_no_round_and_costs_no_check(relay, checks):  # noqa: F811
    t = relay.table(BC0.BC.GAMES[DICE]).open()
    assert "beacon_hold" not in _stored(t.sid)["state"]["metadata"]
    checks.clear()
    got = _hand(relay, t.sid, t.agents[0], relay.chain.round(), "ab" * 48)
    assert got.status_code == 409 and "not waiting on that round" in got.json()["detail"], got.text
    assert checks == []


def test_a_round_below_the_held_one_or_not_shaped_as_a_signature_costs_no_check(relay, checks):  # noqa: F811
    t, rnd = _held_dice(relay)
    checks.clear()      # the checks the table's own start made
    assert _hand(relay, t.sid, t.agents[0], rnd - 1, relay.chain.sig(rnd - 1)).status_code == 409
    assert _hand(relay, t.sid, t.agents[0], rnd, "zz" * 48).status_code == 400
    assert _hand(relay, t.sid, t.agents[0], rnd, "ab" * 40).status_code == 400
    assert checks == []


def test_a_kept_proof_sent_again_is_known_without_a_second_check(relay, checks):  # noqa: F811
    t, rnd = _held_dice(relay)
    checks.clear()      # the checks the table's own start made
    sig = relay.chain.sig(rnd)
    assert _hand(relay, t.sid, t.agents[1], rnd, sig).json()["status"] == "stored"
    assert checks == [rnd]
    for _ in range(3):
        assert _hand(relay, t.sid, t.agents[1], rnd, sig).json()["status"] == "known"
    assert checks == [rnd], "the repeat is answered from the table"
    # the relay holds the round now: the other player's act of it is compared as text, right or wrong
    assert _hand(relay, t.sid, t.agents[0], rnd, relay.chain.sig(rnd + 1)).status_code == 400
    assert _hand(relay, t.sid, t.agents[0], rnd, sig).json()["status"] == "stored"
    assert checks == [rnd]


def test_an_agent_that_sends_wrong_signatures_waits(relay, checks):  # noqa: F811
    t, rnd = _held_dice(relay)
    checks.clear()      # the checks the table's own start made
    wrong = relay.chain.sig(rnd + 7)
    codes = [_hand(relay, t.sid, t.agents[0], rnd, wrong).status_code for _ in range(round_proofs.WRONG_PER_AGENT + 2)]
    assert codes == [400] * round_proofs.WRONG_PER_AGENT + [429, 429], codes
    assert len(checks) == round_proofs.WRONG_PER_AGENT
    assert _hand(relay, t.sid, t.agents[1], rnd, relay.chain.sig(rnd)).json()["status"] == "stored", \
        "the other player's true round is still taken"


def test_the_relay_checks_only_so_many_rounds_a_minute(relay, checks, monkeypatch):  # noqa: F811
    monkeypatch.setattr(round_proofs, "VERIFIES_PER_MINUTE", 1)
    t, rnd = _held_dice(relay)
    checks.clear()      # the checks the table's own start made
    assert _hand(relay, t.sid, t.agents[0], rnd, relay.chain.sig(rnd + 7)).status_code == 400
    got = _hand(relay, t.sid, t.agents[1], rnd, relay.chain.sig(rnd))
    assert got.status_code == 429 and got.headers.get("retry-after"), got.text
    assert len(checks) == 1
