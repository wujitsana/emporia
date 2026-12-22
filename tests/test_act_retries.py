"""B-WITNESS-1: a witnessed act whose log head moved under it is read and signed again, by one policy in both clients.

The relay takes one act of a table at a time and each act names the head it was signed over, so of n seats that act on
the same frame one is taken and the others are told the head moved (409, code `table_changed`). The closed-table
confirmation had eight tries with a short spread wait; every other act (a move, an open, a reveal) had four tries and
no wait, so at a six-seat table two seats gave up their open (audit 12-22). They share the policy now
(`rand_moves.ACT_RETRIES`, `rand_moves.retry_wait`).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from emporia import agent_sdk, rand_moves, turn_witness
from emporia.mcp_tools import moves
from emporia.wire import ERR_TABLE_CHANGED
from tests import beacon_chain as BC
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon

DICE = "emporia:liars-dice:v1"


class _Moved:
    """The relay's answer to an act signed over a head that is no longer the last."""

    status_code = 409
    headers: dict[str, str] = {}

    def __init__(self) -> None:
        self._body = {"detail": {"code": ERR_TABLE_CHANGED, "message": "the log moved since you read it"}}
        self.text = json.dumps(self._body)

    def json(self) -> dict[str, Any]:
        return self._body


def test_both_clients_share_one_policy_that_seats_a_full_table(monkeypatch):
    monkeypatch.setattr(rand_moves, "CONFIRM_WAIT_S", (0.2, 1.0))      # as shipped (the suite sets it to 0)
    from emporia.modules import tesseract as T
    assert moves._WITNESS_RETRIES == agent_sdk._WITNESS_RETRIES == rand_moves.ACT_RETRIES
    assert T.BOUNDS["players"][1] - 1 <= rand_moves.ACT_RETRIES, "the last of six seats acting at once is still taken"
    waits = [rand_moves.retry_wait("a", "sess_x", n) for n in range(1, rand_moves.ACT_RETRIES + 1)]
    low, high = rand_moves.CONFIRM_WAIT_S
    assert all(low <= w <= high for w in waits) and sum(waits) < 10
    assert len({rand_moves.retry_wait(seat, "sess_x", 1) for seat in "abcdef"}) > 1, "seats refused together come back apart"


def test_a_move_told_five_times_that_the_head_moved_is_signed_again_until_it_is_taken(relay, monkeypatch):  # noqa: F811
    """Through the agent's own tool against this tree's relay: five answers "the head moved" (what the sixth seat of a
    full table gets when all act at once), then the relay's own. With three further tries the move was given up."""
    t = relay.table(BC.GAMES[DICE]).open().deal()
    real, sent, slept = moves._post_move, [], []

    def post(aid: str, url: str, body: dict[str, Any]):
        sent.append(body)
        if turn_witness.KEY not in (body.get("payload") or {}):
            pytest.skip("this table's moves carry no witness: nothing is signed again")
        return _Moved() if len(sent) <= 5 else real(aid, url, body)
    monkeypatch.setattr(moves, "_post_move", post)
    monkeypatch.setattr(moves.ms, "_sleep", slept.append)
    assert t.step() is True, t.last
    low, high = rand_moves.CONFIRM_WAIT_S
    assert len(sent) == 6 and len(slept) == 5 and all(low <= s <= high for s in slept), (len(sent), slept)
