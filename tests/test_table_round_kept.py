"""The relay keeps every beacon table's round in its cache from the moment it is published (beacon audit F6).

Bargain and the auction read their round only when the game has ended, and `GET /beacon/{round}` looks up only
recent rounds for a reader: a player whose machine could not reach drand, first reading its hand more than ten
minutes after the round, got "could not be read" for ever and lost on the clock. The cache only: no game state moves."""
import asyncio
import random
import time
import uuid

from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import beacon, rand
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes import beacon as beacon_route
from emporia.routes.sessions import clocks, rand_commits
from tests.emporia_helpers import _register_keyed

REAL_SIGNATURE = beacon_route.signature     # captured before the suite's autouse fake replaces it
BARGAIN = "emporia:bargain:v2"


def _hdr(agent):
    return {"x-emporia-agent-id": agent}


def _drand(monkeypatch):
    """The relay's real read of a round, with drand played by a recorder: the lookups made."""
    asked = []

    def get(url):
        rnd = int(url.rsplit("/", 1)[1])
        asked.append(rnd)
        return {"round": rnd, "signature": fake_beacon_sig(rnd)}

    monkeypatch.setattr(beacon_route, "signature", REAL_SIGNATURE)
    monkeypatch.setattr(beacon_route, "_FETCH", get)
    monkeypatch.setattr(beacon_route, "_MISS", {})
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: sig == fake_beacon_sig(rnd))
    return asked


def test_a_round_kept_for_its_table_is_served_from_the_cache_whatever_its_age(monkeypatch):
    asked = _drand(monkeypatch)
    client = TestClient(app, client=("127.0.0.1", 51270))
    rnd = rand.round_at(time.time()) - random.randrange(5_000, 500_000)     # long past the ten minutes a reader gets
    before = client.get(f"/beacon/{rnd}")
    assert before.status_code == 404 and "only recent rounds" in before.text and asked == [], "the gap: not looked up"
    assert asyncio.run(rand_commits.keep_round(rnd)) is True
    assert asked == [rnd] and beacon_route.cached(rnd) == fake_beacon_sig(rnd)
    r = client.get(f"/beacon/{rnd}")
    assert r.status_code == 200 and r.json()["signature"] == fake_beacon_sig(rnd)
    assert asked == [rnd], "answered from the cache, without a lookup"


def test_a_table_that_starts_has_its_round_kept_and_its_state_is_not_touched(monkeypatch):
    kept = []
    monkeypatch.setattr(clocks, "keep_table_round",
                        lambda module, state: kept.append((module.USES_RAND, state.data["rand"]["round"])))
    client = TestClient(app, client=("127.0.0.1", 51271))
    for game in (BARGAIN, BARGAIN):          # each table of its own, every time
        a, b = f"tk_{uuid.uuid4().hex[:6]}", f"tl_{uuid.uuid4().hex[:6]}"
        _register_keyed(client, a)
        _register_keyed(client, b)
        r = client.post("/sessions", json={"module_type": game, "config": {}}, headers=_hdr(a))
        assert r.status_code == 200, r.text
        sid = r.json()["session_id"]
        assert kept == [], "a table still filling names no round yet"
        r = client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers=_hdr(b))
        assert r.status_code == 200, r.text
        s = rs.load_session(sid)
        named = max(int(c["beacon_round"]) for c in s["state"]["data"]["rand"]["commits"].values())
        assert kept == [(True, named)], (game, kept)
        assert s["state"]["data"]["rand"]["beacon_sig"] is None, "the game reads its round when its rules say: unchanged"
        kept.clear()


def test_keeping_a_round_starts_a_task_only_for_a_game_that_names_one():
    from emporia.module_sdk import SessionState, get_interaction_module

    async def go():
        bargain = get_interaction_module(BARGAIN)
        named = SessionState(data={"rand": {"round": rand.round_at(time.time()) - 5}}, current_agent="a", step_number=0, metadata={})
        task = rand_commits.keep_table_round(bargain, named)
        assert task is not None and await task is True          # the suite's stand-in beacon answers at once
        for junk in (None, 0, True, "7"):
            state = SessionState(data={"rand": {"round": junk}}, current_agent="a", step_number=0, metadata={})
            assert rand_commits.keep_table_round(bargain, state) is None
        chess_like = type("Plain", (), {"USES_RAND": False})()
        assert rand_commits.keep_table_round(chess_like, named) is None
    asyncio.run(go())


def test_keeping_waits_for_the_round_tries_a_while_and_never_raises(monkeypatch):
    slept = []

    async def sleep(s):
        slept.append(s)

    cur = rand.round_at(time.time())
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None)          # drand does not have it
    assert asyncio.run(rand_commits.keep_round(cur + 10, sleep)) is False
    assert 24 < slept[0] <= 30, "first it waits until the round is due"
    assert slept[1:] == [rand_commits.KEEP_ROUND_WAIT_S] * rand_commits.KEEP_ROUND_TRIES
    slept.clear()
    assert asyncio.run(rand_commits.keep_round(cur + 10**6, sleep)) is False and slept == [], "no table names that"

    def down(rnd):
        raise OSError("no network")
    monkeypatch.setattr(beacon_route, "signature", down)
    assert asyncio.run(rand_commits.keep_round(cur - 5, sleep)) is False
    got = iter([None, None, "ab" * 48])
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: next(got))
    slept.clear()
    assert asyncio.run(rand_commits.keep_round(cur - 5, sleep)) is True and slept == [0.0, 2.0, 2.0]
