"""A public beacon round the relay cannot read yet is waited for, never a reason to void a game (live 11-24: 3 of 18
games were voided that way). The sweep asks again, the players' clocks stand still while the relay waits, and only a
round lost for hours (`rand_game.BEACON_GIVE_UP_S`) ends a game, as a void that says why.

Played under the real round rules on the test beacon (`tests/beacon_chain.py`): drand is late by withholding the
round (`withhold`), time passes by moving the chain's one clock, and the relay looks rounds up for real (its cache,
its remembered misses and the signature check)."""
import asyncio
import random
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import rand, rand_game
from emporia import relay_server as rs
from emporia.game_kit import clock
from emporia.modules import tesseract as T
from emporia.module_sdk import SessionState
from emporia.relay_server import app
from emporia.routes import beacon as beacon_route
from emporia.routes.sessions import sweep_service_deadlines
from tests import beacon_chain as BC
from tests.test_beacon_contract import Relay
from tests.test_spillway import _drop, _game, _gated, _served

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51243))


def _sweep():
    asyncio.run(sweep_service_deadlines())


def _edit(sid, fn):
    """Rewrite a stored game's data with `fn(data)`, as the relay would have stored it."""
    s = rs.load_session(sid)
    fn(s["state"]["data"])
    rs.save_session(session_id=sid, module_type=s["module_type"], config=s["config"], payment_rules=s["payment_rules"],
                    state=SessionState.from_dict(s["state"]), current_agent=s["current_agent"],
                    step_number=s["step_number"], status="active", participants=s["participants"],
                    created_at=s["created_at"], updated_at=datetime.now(UTC).isoformat())


def _dealt_game(client, chain):
    """A Spillway game whose opening round is out (the chain's clock moved to it): the first gate is drawn."""
    sid, agents = _game(client)
    chain.to_round(rs.load_session(sid)["state"]["data"]["rand"]["round"])
    return sid, agents


def _after_one_drop(client, chain):
    """A Spillway game after its first drop: `(sid, agents, mover, named)`, `named` the round the drop named for the
    next gate."""
    sid, agents = _dealt_game(client, chain)
    _, mover, d = _gated(client, sid, agents[0])
    assert _drop(client, sid, mover, d["open"][0]).status_code == 200
    return sid, agents, mover, rs.load_session(sid)["state"]["data"]["moves"][0]["round"]


def _after_one_drop_with_unread_gate(client, chain, idle_s=700):
    """A Spillway game after its first drop whose next gate round is published but unreadable (drand withholds it),
    the next mover's clock already past its limit by the time the relay looks (the wait ate it)."""
    sid, agents, mover, named = _after_one_drop(client, chain)
    chain.withhold(named)
    chain.advance(idle_s)
    assert rand.round_time(named) < time.time(), "the round is published by the beacon's cadence"
    return sid, agents, mover, named


def _readable_again(chain, rnd):
    """drand answers `rnd` again; the relay asks for it once the miss it remembers has run out (`miss_ttl`)."""
    chain.release()
    ttl = beacon_route.miss_ttl(rnd, time.time())
    assert beacon_route.miss_ttl(rnd, time.time() + ttl + 1) == ttl
    chain.advance(ttl + 1)


def _play(client, sid, agents, rng, chain):
    """Play to the end, the chain's clock moved to each gate's round when it is not out yet."""
    for _ in range(120):
        s = _served(client, sid, agents[0])
        if s["status"] != "active":
            return s
        d = s["state"]["data"]
        if not d["gate_ready"]:
            chain.to_round(d["gate_round"])
            continue
        r = _drop(client, sid, d["to_move"], rng.choice(d["open"]))
        assert r.status_code == 200, r.text
    raise AssertionError("the game did not end")


def test_a_game_waits_for_an_unread_beacon_round_and_then_completes(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(client, beacon_chain)
    other = agents[1] if mover == agents[0] else agents[0]
    for _ in range(3):                        # several sweeps while drand is out of reach: the game waits
        _sweep()
        s = rs.load_session(sid)
        assert s["status"] == "active", "the game was thrown away for a round it could not read"
    data = s["state"]["data"]
    assert s["state"]["metadata"]["beacon_wait"][str(named)] > time.time() - 30
    assert clock.time_left(data, "move_time_limit_s", "turn_started_at") > data["move_time_limit_s"] - 60, \
        "the player's clock ran while the relay waited"
    _readable_again(beacon_chain, named)                                   # the round is readable at last
    _sweep()
    assert rs.load_session(sid)["status"] == "active"
    served = _served(client, sid, other)["state"]["data"]
    assert served["gate_ready"] is True and served["to_move"] == other
    s = _play(client, sid, agents, random.Random(3), beacon_chain)
    assert s["status"] == "completed" and s["outcome"]["termination"] in ("four", "threes", "level", "coin")


def test_the_players_clock_still_runs_once_the_round_is_read(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(client, beacon_chain)
    _sweep()
    _readable_again(beacon_chain, named)
    _sweep()                                                               # read: the clock runs from here
    assert rs.load_session(sid)["status"] == "active"
    beacon_chain.advance(700)
    _sweep()
    assert rs.load_session(sid)["state"]["metadata"]["clock_end"]["termination"] == "timeout"


def test_a_round_lost_for_hours_ends_the_game_with_a_stated_reason(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(
        client, beacon_chain, idle_s=rand_game.BEACON_GIVE_UP_S + 100 * rand.PERIOD_S)
    _sweep()
    s = rs.load_session(sid)
    assert s["status"] == "completed"
    end = s["state"]["metadata"]["clock_end"]
    assert end["termination"] == "void" and end["winner"] is None and end["beacon_lost"] == named
    assert f"drand round {named}" in end["reason"] and "6 hours" in end["reason"]
    assert _served(client, sid, agents[0])["outcome"]["reason"] == end["reason"]


def test_a_round_overdue_by_less_than_the_bound_is_still_waited_for(client, beacon_chain):
    sid, agents, mover, named = _after_one_drop_with_unread_gate(
        client, beacon_chain, idle_s=rand_game.BEACON_GIVE_UP_S - 200 * rand.PERIOD_S)
    _sweep()
    assert rs.load_session(sid)["status"] == "active"


def test_the_failed_lookup_is_asked_for_less_often_as_the_round_ages():
    now = time.time()
    young, hour, day = (beacon_route.miss_ttl(rand.round_at(now - s), now) for s in (60, 1800, 7200))
    assert young == beacon_route.MISS_TTL_S < hour < day


# ── Tesseract: the clock is derived from the stored actions, so the wait is a stored mark ────────────────────

def _tesseract_table(chain) -> BC.Table:
    """A full Tesseract table made and joined through the agents' tools, its first round not out yet."""
    return Relay(chain).table(BC.GAMES["emporia:tesseract:v1"]).open()


def _data(sid):
    return rs.load_session(sid)["state"]["data"]


def test_a_tesseract_table_waits_for_its_unread_first_round_and_its_clock_starts_when_it_is_read(beacon_chain):
    table = _tesseract_table(beacon_chain)
    first = table.round()
    beacon_chain.withhold(first)
    beacon_chain.to_round(first, after=20)
    limit = int(_data(table.sid)["move_time_limit_s"])
    for _ in range(3):
        beacon_chain.advance(limit + 25)      # longer than a move's limit each time: the old rule voided here
        swept_at = time.time()
        _sweep()
        assert rs.load_session(table.sid)["status"] == "active"
    mark = rand_game.wait_mark(_data(table.sid), _data(table.sid)["rand"]["round"])
    assert mark == pytest.approx(swept_at, abs=1.0), "the mark is the last sweep that found the round unread"
    _readable_again(beacon_chain, first)
    _sweep()
    fl = T.flow(rand_game.session_data(rs.load_session(table.sid)), time.time())
    assert rs.load_session(table.sid)["status"] == "active" and fl["phase"] == "seal" and fl["epoch"] == 1
    assert fl["deadline"] == mark + limit, "the seal phase starts when the relay could read the round"


def test_a_tesseract_table_whose_round_is_lost_ends_with_a_stated_reason(beacon_chain):
    table = _tesseract_table(beacon_chain)
    first = table.round()
    beacon_chain.withhold(first)
    beacon_chain.to_round(first, after=rand_game.BEACON_GIVE_UP_S + 600)
    _sweep()
    s = rs.load_session(table.sid)
    end = s["state"]["metadata"]["clock_end"]
    assert s["status"] == "completed" and end["termination"] == "void" and "6 hours" in end["reason"]
