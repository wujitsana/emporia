"""The relay's hold on a round it cannot read: what it stores, when it voids, and the ends around it.

* The wait is a relay fact: it is kept in `state.metadata`, never in the `data` a replay compares, for every game
  (B-HOLD-2; Tesseract's clock reads it from there, a Tesseract table in `tests/test_beacon_wait.py`).
* A relay cut off from drand while the players can read the round (Bargain, the auction: the relay needs it only to
  settle) does not void a table that is still being played; a table that stays still for the give-up time is voided.
* Liar's dice with no round at all still ends on its clock; a round the relay cannot look at is logged once.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from datetime import UTC, datetime, timedelta

import pytest

from emporia import rand, rand_game
from emporia import relay_server as rs
from emporia.module_sdk import SessionState, get_interaction_module
from emporia.routes import beacon as beacon_route
from emporia.routes import sessions
from emporia import relay_state
from tests import beacon_chain as BC
from tests.test_beacon_contract import BARGAIN, DICE, SPILLWAY, _table_round, relay  # noqa: F401  (the fixture)

KEEP = {"keep": {"silk": 2, "spice": 1, "amber": 0}}


def _stored(sid: str) -> dict:
    s = rs.load_session(sid)
    assert s is not None
    return s


@pytest.mark.parametrize("module_type", [DICE, SPILLWAY])
def test_a_held_table_keeps_the_wait_in_metadata_and_never_in_its_data(relay, module_type):  # noqa: F811
    chain = relay.chain
    t = relay.table(BC.GAMES[module_type]).open()
    round_no = _table_round(relay.raw(t.sid, t.agents[0]))
    chain.withhold(round_no)
    chain.to_round(round_no, after=60.0)
    relay.sweep()
    relay.sweep()
    s = _stored(t.sid)
    assert s["status"] == "active", "held, not ended"
    assert "beacon_wait" not in s["state"]["data"], "a relay fact in the data a replay compares"
    assert s["state"]["metadata"]["beacon_wait"][str(round_no)] > 0
    assert s["state"]["metadata"]["beacon_hold"]["round"] == round_no


def test_a_bargain_table_only_the_relay_cannot_read_is_neither_held_nor_voided_while_it_is_played(relay, monkeypatch):  # noqa: F811
    """B-HOLD-5: Bargain's hands come from the table's round, which every player reads from drand itself; the relay
    reads it only to settle. A relay cut off from drand (the players are not) holds no clock and voids nothing while
    offers keep coming, however long (before: held from the moment the table was full, and voided at 6 h). Its own move
    clock runs as for any table, so a table nobody plays ends on it, not as a lost-round void."""
    chain = relay.chain
    real_signature = beacon_route.signature
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None)      # the relay alone is blind
    monkeypatch.setattr(rand_game, "BEACON_GIVE_UP_S", 6 * 3600)          # past the give-up time (72 h live) in seven hours
    game = dataclasses.replace(BC.GAMES[BARGAIN], config={"move_time_limit_s": 12 * 3600, "max_offers": 10})
    t = relay.table(game).open()
    round_no = _table_round(relay.raw(t.sid, t.agents[0]))
    chain.to_round(round_no, after=1.0)
    for n in range(6):                          # an offer every 70 minutes, for seven hours
        chain.advance(70 * 60.0)
        relay.sweep()
        s = _stored(t.sid)
        assert s["status"] == "active", f"voided while the offers were landing (before offer {n + 1})"
        assert "beacon_hold" not in s["state"]["metadata"] and "beacon_wait" not in s["state"]["metadata"], \
            "held for a round the players read themselves"
        r = relay.act(t.sid, s["current_agent"], "offer", KEEP)
        assert r.status_code == 200, r.text
    assert rand_game.beacon_lost(round_no, time.time()), "the round is out of the relay's reach longer than the give-up time"
    relay.sweep()
    s = _stored(t.sid)
    assert s["status"] == "active" and "beacon_hold" not in s["state"]["metadata"], "a table being played is not voided"
    chain.advance(12 * 3600.0 + 120.0)          # nobody moves any more: the table's own move clock ends it
    relay.sweep()
    if _stored(t.sid)["status"] != "completed":
        # a table held to due rounds (B-DUE-1) ends at its due round, and only with that round's signature (B-DUE-2): a
        # relay that is blind waits (it never restarts the clock); once it can read the round the table ends on time
        due = get_interaction_module(BARGAIN).due_round(BC.data_of(relay.raw(t.sid, t.agents[0])))
        monkeypatch.setattr(beacon_route, "signature", real_signature)
        chain.to_round(due, after=1.0)
        relay.sweep()
    s = _stored(t.sid)
    assert s["status"] == "completed"
    end = s["state"]["metadata"].get("clock_end") or {}
    assert end.get("termination") == "timeout" and "beacon_lost" not in json.dumps(end)


def test_a_dice_table_with_no_round_still_ends_on_its_clock():
    """B-LOST-5: an active Liar's dice table with no readable order and an empty `rand.round` still names an end (its
    move clock: "the game never started"); a round named but not read waits (the clock held) and is voided only when
    lost for good. `lost_round_end` is never asked about no round at all."""
    module = get_interaction_module(DICE)
    data = dict(module.initial_state(["a", "b"], {"players": 2}).data)
    data["turn_started_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    meta = {"participants": ["a", "b"]}

    def ends(rnd):
        d = {**data, "rand": {**data["rand"], "round": rnd}}
        return module.is_terminal(SessionState(data=d, current_agent="a", step_number=0, metadata=meta))
    over, out = ends(None)
    assert over and out["termination"] == "timeout" and "never started" in out["reason"]
    assert ends(rand.round_at(time.time()) - 10) == (False, {}), "a round not read yet: it waits (the clock is held)"
    over, out = ends(5)
    assert over and out.get("beacon_lost") == 5, "a round lost for good: the stated void"


def test_a_round_the_relay_cannot_look_at_is_logged_once_per_session(monkeypatch):
    """B-HOLD-7: an error while reading the round a table waits on is logged (the session, the game and the error),
    once per session, and the wait then reads as nothing to wait for: the sweep, which logs its own failures, is the
    backstop."""
    warned: list = []
    monkeypatch.setattr(sessions, "_UNREAD_FAILED", set())
    monkeypatch.setattr(relay_state.logger, "warning", lambda msg, *a, **k: warned.append((msg, k.get("extra"))))
    module = get_interaction_module(BARGAIN)
    broken = {"module_type": BARGAIN, "state": "not a state"}
    for _ in range(3):
        assert asyncio.run(sessions._round_unread(module, "sess_broken", broken)) is None
    mine = [w for w in warned if w[0] == "beacon_round_unreadable_session"]
    assert len(mine) == 1 and mine[0][1]["session_id"] == "sess_broken" and mine[0][1]["error"]
