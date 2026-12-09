"""The clock every round check reads (`emporia.beacon_clock`): this machine's own, corrected by what the beacon
proves. A relay whose clock is slow took a void after the deal could be read (3 s slow), a turn's round that was
already public (9 s) and a commitment naming a published round (30 s); with the corrected clock it refuses them.

The suite runs with the correction off (`rand_testmode`: made-up rounds prove nothing); each test here turns it on.
A slow relay is played by the real clock, with a checked round from 12 s ahead noted: the beacon then proves the
true time is 12 s later than this machine says."""
import asyncio
import time
import uuid

import pytest
from conftest import make_test_commit, signed_session_body
from fastapi.testclient import TestClient

from emporia import beacon, beacon_clock, rand, rand_game, wire
from emporia import relay_server as rs
from emporia.relay_server import app
from emporia.routes import beacon as beacon_route
from tests.emporia_helpers import _register_keyed, _signed_action_body
from tests.test_rand import R1000

REAL_SIGNATURE = beacon_route.signature     # captured before the suite's autouse fake replaces it
SPILLWAY = "emporia:spillway:v1"
LIARS = "emporia:liars-dice:v1"
BARGAIN = "emporia:bargain:v2"
WHY = "Reading the board and the gate before I drop"
BEHIND_S = 12


@pytest.fixture
def anchored(monkeypatch):
    beacon_clock.reset()
    monkeypatch.setattr(beacon_clock, "ANCHOR", True)
    yield
    beacon_clock.reset()


def _relay_clock_is_behind(monkeypatch, seconds=BEHIND_S):
    """From here on this machine's clock is `seconds` slow, and the beacon has shown it: a round that true time has
    already published was checked."""
    beacon_clock.reset()
    monkeypatch.setattr(beacon_clock, "ANCHOR", True)
    beacon_clock.note(rand.round_at(time.time() + seconds))
    assert seconds - rand.PERIOD_S < beacon_clock.behind_s() <= seconds


def _hdr(agent):
    return {"x-emporia-agent-id": agent}


# ── the clock itself ─────────────────────────────────────────────────────────────────────────────────────────

class Clocks:
    """This machine's two clocks in a test's hands: `wall` (the one that can be stepped) and `mono` (only ever
    forward). `tick` is time passing on both; `step` is somebody setting the wall clock."""

    def __init__(self, wall=1_800_000_000.0, mono=5_000.0):
        self.wall, self.mono = wall, mono

    def tick(self, seconds):
        self.wall += seconds
        self.mono += seconds

    def step(self, seconds):
        self.wall += seconds


@pytest.fixture
def clocks(anchored, monkeypatch):
    c = Clocks()
    monkeypatch.setattr(beacon_clock, "_local", lambda: c.wall)
    monkeypatch.setattr(beacon_clock, "_mono", lambda: c.mono)
    return c


def test_a_checked_round_newer_than_the_clock_proves_the_lag_and_now_reads_the_proven_time(clocks):
    local = clocks.wall
    assert beacon_clock.now() == local and beacon_clock.behind_s() == 0.0
    ahead = rand.round_at(local) + 4                       # published 9 to 12 s after `local`
    beacon_clock.note(ahead)
    lag = rand.round_time(ahead) - local
    assert 9 < lag <= 12 and beacon_clock.behind_s() == lag
    assert beacon_clock.now() == rand.round_time(ahead), "at least the round's time"
    clocks.tick(30)
    assert beacon_clock.now() == local + 30 + lag and beacon_clock.behind_s() == lag, \
        "the proof moves on with time: a clock that stays slow stays corrected"
    beacon_clock.note(ahead - 2)                           # an older proof does not lower it
    assert beacon_clock.behind_s() == lag
    assert beacon_clock.now(local + 500) == local + 500, "never lower than the time a caller reads"


def test_the_corrected_time_is_never_lower_than_the_local_clock(clocks):
    """A relay whose clock is right, or ahead, changes nothing: only a round newer than the clock moves it."""
    local = clocks.wall
    for back in (0, 1, 50, 10**6):
        beacon_clock.note(rand.round_at(local) - back)
        assert beacon_clock.behind_s() == 0.0 and beacon_clock.now() == local == beacon_clock.now(local)


def test_the_correction_is_off_where_rounds_are_made_up():
    """The suite's default (`rand_testmode`): a round from the far future, noted, moves nothing."""
    assert beacon_clock.ANCHOR is False
    beacon_clock.note(rand.round_at(time.time()) + 10**6)
    assert beacon_clock.behind_s() == 0.0 and abs(beacon_clock.now() - time.time()) < 1
    assert beacon_clock.refresh(lambda url: {"round": 5, "signature": "00"}) is None


def test_a_true_signature_is_the_proof_and_a_false_one_is_not(clocks):
    """`beacon.verify` notes a round only when its signature is the chain's: a recorded real round, read on a
    machine whose clock says the round is still 12 s away."""
    if not beacon.bls_available():
        pytest.skip("py_ecc is not installed")
    rnd, sig = R1000["round"], R1000["signature"]
    clocks.wall = float(rand.round_time(rnd) - 12)
    flipped = sig[:-2] + ("00" if sig[-2:] != "00" else "01")
    assert not beacon.verify(rnd, flipped) and not beacon.verify(rnd + 1, sig)
    assert beacon_clock.behind_s() == 0.0, "a signature that does not verify proves nothing"
    assert beacon.verify(rnd, sig)
    assert beacon_clock.behind_s() == 12 and beacon_clock.now() == rand.round_time(rnd)


def _latest(rnd, sig="aa"):
    return lambda url: {"round": rnd, "signature": sig}


def test_refresh_measures_the_lag_from_drands_newest_round_and_only_from_a_verified_one(clocks, monkeypatch):
    checked = []
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: checked.append((rnd, sig)) or sig == "good")
    t = clocks.wall
    cur = rand.round_at(t)
    assert beacon_clock.refresh(_latest(cur + 5, "forged")) is None
    assert beacon_clock.behind_s() == 0.0 and checked, "a newest round whose signature fails is not believed"
    for junk in ({"round": "x"}, {"round": True, "signature": "good"}, None, {"signature": "good"}):
        assert beacon_clock.refresh(lambda url, j=junk: j) is None
    assert beacon_clock.status()["read_at"] is None, "no reading yet"
    lag = beacon_clock.refresh(_latest(cur + 5, "good"))
    assert lag == rand.round_time(cur + 5) - t and beacon_clock.behind_s() == lag
    st = beacon_clock.status()
    assert st["behind_s"] == round(lag, 1) and st["round"] == cur + 5 and st["read_at"]

    asked = []

    def first_host_down(url):
        asked.append(url)
        if len(asked) == 1:
            raise OSError("down")
        return {"round": cur + 5, "signature": "good"}

    assert beacon_clock.refresh(first_host_down) == lag and len(asked) == 2, "the next host is asked"


def test_a_reading_that_cannot_be_had_leaves_the_proof_as_it_was(clocks, monkeypatch):
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: True)
    lag = beacon_clock.refresh(_latest(rand.round_at(clocks.wall) + 5))
    assert lag > 12
    assert beacon_clock.refresh(lambda url: None) is None and beacon_clock.behind_s() == lag


def test_the_lag_is_taken_when_the_answer_arrived_not_when_it_was_asked(clocks, monkeypatch):
    """A slow answer must not read as a slow clock: the round was out when the answer came."""
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: True)
    rnd = rand.round_at(clocks.wall) + 2

    def slow(url):
        clocks.tick(9)                                     # the answer is nine seconds in coming
        return {"round": rnd, "signature": "aa"}

    assert beacon_clock.refresh(slow) == 0.0


def test_a_clock_found_behind_is_said_once_in_the_log(clocks, caplog):
    local = clocks.wall
    with caplog.at_level("ERROR", logger="emporia.beacon_clock"):
        beacon_clock.note(rand.round_at(local) + 1)                        # under a round: not said
        assert not caplog.records
        beacon_clock.note(rand.round_at(local) + 6)
        beacon_clock.note(rand.round_at(local) + 6)
    said = [r for r in caplog.records if "behind the drand beacon" in r.getMessage()]
    assert len(said) == 1


# ── the relay's round checks read it ─────────────────────────────────────────────────────────────────────────

def _spillway(client, ahead=None):
    agents = [f"bc{i}_{uuid.uuid4().hex[:6]}" for i in range(2)]
    for a in agents:
        _register_keyed(client, a)
    if ahead is None:
        r = client.post("/sessions", json={"module_type": SPILLWAY, "config": {}}, headers=_hdr(agents[0]))
    else:
        body = signed_session_body(agents[0], {"module_type": SPILLWAY, "config": {}})
        sid0 = wire.session_id_for(body["nonce"])
        r = client.post("/sessions", json={**body, "rand_commit": make_test_commit(sid0, agents[0], 0, round_offset=ahead)},
                        headers=_hdr(agents[0]))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    join = {"agent_id": agents[1]}
    if ahead is not None:
        join["rand_commit"] = make_test_commit(sid, agents[1], 1, round_offset=ahead)
    r = client.post(f"/sessions/{sid}/join", json=join, headers=_hdr(agents[1]))
    assert r.status_code == 200, r.text
    return sid, agents


def _drop(client, sid, who, channel, rnd):
    return client.post(f"/sessions/{sid}/action",
                       json=_signed_action_body(client, sid, who, "drop", {"channel": channel, "round": rnd}, WHY))


def test_a_relay_whose_clock_is_slow_refuses_a_drop_that_names_a_published_round(monkeypatch):
    """12 s slow, a drop naming the round 4 ahead of the relay's clock names one that is already out: the mover could
    pick the other side's gate. The relay's own clock would take it (3 to 40 ahead); the corrected one refuses."""
    client = TestClient(app, client=("127.0.0.1", 51260))
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)
    sid, agents = _spillway(client)
    d = client.get(f"/sessions/{sid}", headers=_hdr(agents[0])).json()["state"]["data"]
    mover, ch = d["to_move"], d["open"][0]
    _relay_clock_is_behind(monkeypatch)
    named = rand.round_at(time.time()) + 4
    assert rand.turn_round_problem(time.time(), named) == "", "by the relay's own clock the round is far enough ahead"
    r = _drop(client, sid, mover, ch, named)
    assert r.status_code == 400 and "too early" in r.text and "Send round" in r.text, r.text
    assert rs.load_session(sid)["state"]["data"]["moves"] == []
    good = rand.round_at(beacon_clock.now()) + rand.CLIENT_TURN_LEAD_ROUNDS
    assert str(good) in r.text or str(good - 1) in r.text, "the refusal names a round the relay will take"
    r = _drop(client, sid, mover, ch, good)
    assert r.status_code == 200, r.text
    move = rs.load_session(sid)["state"]["data"]["moves"][0]
    assert rand.turn_round_problem(rand.to_ts(move["at"]), move["round"]) == "", "inside the window verify reads"


def test_the_round_a_slow_relay_offers_is_one_it_will_take(monkeypatch):
    client = TestClient(app, client=("127.0.0.1", 51261))
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)
    sid, agents = _spillway(client)
    _relay_clock_is_behind(monkeypatch)
    d = client.get(f"/sessions/{sid}", headers=_hdr(agents[0])).json()["state"]["data"]
    own = rand.round_at(time.time()) + rand.CLIENT_TURN_LEAD_ROUNDS       # what its own clock alone would offer
    assert d["name_round"] >= own + 2, "offered from the corrected clock"
    assert _drop(client, sid, d["to_move"], d["open"][0], d["name_round"]).status_code == 200


def test_a_relay_whose_clock_is_slow_refuses_a_void_once_the_round_is_out(monkeypatch):
    """The table's round is 12 s ahead of the relay's clock, which is 12 s slow: the round is published, a player can
    read its deal at drand, and a void would be a reroll. The relay's own clock would take the void."""
    client = TestClient(app, client=("127.0.0.1", 51262))
    sid, agents = _spillway(client, ahead=4)
    rnd = rs.load_session(sid)["state"]["data"]["rand"]["round"]
    assert not rand.void_closed(rnd, time.time()), "by the relay's own clock the void is still open"
    _relay_clock_is_behind(monkeypatch)
    r = client.post(f"/sessions/{sid}/action",
                    json=_signed_action_body(client, sid, agents[1], "void", {"reason": "late_commit"}, WHY))
    assert r.status_code == 400 and "Too late to void" in r.text, r.text
    assert rs.load_session(sid)["status"] == "active"


def test_bargains_void_reads_the_same_clock(monkeypatch):
    from emporia.module_sdk import SessionAction, SessionState, get_interaction_module
    now = time.time()
    rnd = rand.round_at(now) + 4
    state = SessionState(data={"rand": {"round": rnd, "commits": {}}}, current_agent="a", step_number=0, metadata={})
    void = SessionAction(agent_id="a", action_type="void", payload={"reason": "late_commit"})
    module = get_interaction_module(BARGAIN)
    assert module.validate_action(state, void) == (True, "")
    _relay_clock_is_behind(monkeypatch)
    ok, why = module.validate_action(state, void)
    assert not ok and "Too late to void" in why


def test_a_relay_whose_clock_is_slow_refuses_a_join_commitment_that_is_too_near(monkeypatch):
    """A join whose commitment names the round 12 ahead of the relay's clock: 10 are asked, so the relay's own clock
    takes it, but with the clock 12 s slow the round is only 8 or 9 ahead of the true time."""
    c = TestClient(app, client=("127.0.0.1", 51263))
    a, b = f"bj_{uuid.uuid4().hex[:6]}", f"bk_{uuid.uuid4().hex[:6]}"
    _register_keyed(c, a)
    _register_keyed(c, b)
    created = c.post("/sessions", json={"module_type": LIARS}, headers=_hdr(a))
    assert created.status_code == 200, created.text
    sid = created.json()["session_id"]
    monkeypatch.setattr(rand, "RELAY_CLOCK_CHECK", True)
    monkeypatch.setattr(rand, "MIN_LEAD_ROUNDS", 10)
    monkeypatch.setattr(rand, "commit_round_problem", lambda *_: "")     # the signer's own time passes: the relay's is left
    near = make_test_commit(sid, b, 1, round_offset=12)
    assert rand.relay_clock_problem(near["beacon_round"], time.time()) == "", "the relay's own clock takes it"
    _relay_clock_is_behind(monkeypatch)
    r = c.post(f"/sessions/{sid}/join", json={"agent_id": b, "rand_commit": near}, headers=_hdr(b))
    assert r.status_code == 400 and "relay's clock" in r.text, r.text
    r = c.post(f"/sessions/{sid}/join", json={"agent_id": b, "rand_commit": make_test_commit(sid, b, 1, round_offset=40)},
               headers=_hdr(b))
    assert r.status_code == 200, r.text


def test_a_relay_whose_clock_is_slow_refuses_dealt_weights_that_are_too_near(monkeypatch):
    c = TestClient(app, client=("127.0.0.1", 51264))
    a = f"bw_{uuid.uuid4().hex[:6]}"
    _register_keyed(c, a)
    monkeypatch.setattr(rand, "RELAY_CLOCK_CHECK", True)
    monkeypatch.setattr(rand, "MIN_LEAD_ROUNDS", 10)
    monkeypatch.setattr(rand, "commit_round_problem", lambda *_: "")
    _relay_clock_is_behind(monkeypatch)
    near = rand.round_at(time.time()) + 12
    assert rand.relay_clock_problem(near, time.time()) == ""
    r = c.post("/sessions", json={"module_type": "emporia:blotto:v2", "config": {"dealt": True, "weights_round": near}},
               headers=_hdr(a))
    assert r.status_code == 400 and "weights_round" in r.text and "relay's clock" in r.text, r.text


def test_a_slow_relay_reads_a_round_as_soon_as_it_is_truly_out(monkeypatch):
    """`signature` (the relay's own read of a round) asked the local clock whether the round was published: 12 s
    slow, it would not even look for 12 s. With the corrected clock it fetches."""
    rnd = rand.round_at(time.time()) + 3                   # 6 to 9 s ahead of the local clock
    fetched = []
    monkeypatch.setattr(beacon_route, "cached", lambda r: None)
    monkeypatch.setattr(beacon_route, "_MISS", {})
    monkeypatch.setattr(beacon, "fetch", lambda r, get: fetched.append(r))
    assert REAL_SIGNATURE(rnd) is None and fetched == [], "not published by this machine's clock: not asked"
    _relay_clock_is_behind(monkeypatch)
    REAL_SIGNATURE(rnd)
    assert fetched == [rnd]


def test_the_games_round_checks_share_the_corrected_clock(monkeypatch):
    now = time.time()
    rnd = rand.round_at(now) + 3
    assert not rand_game.published(rnd) and not beacon.available(rnd)
    _relay_clock_is_behind(monkeypatch)
    assert rand_game.published(rnd) and beacon.available(rnd)
    assert now < rand_game.beacon_now(now) == pytest.approx(time.time() + beacon_clock.behind_s(), abs=0.5)
    assert rand_game.not_dealt_problem({"rand": {"round": rnd}}) == ""
    assert "Nothing is dealt yet" in rand_game.not_dealt_problem({"rand": {"round": rnd + 20}})


# ── said where an operator looks ─────────────────────────────────────────────────────────────────────────────

def test_health_says_how_far_the_relays_clock_is_behind(monkeypatch):
    c = TestClient(app, client=("127.0.0.1", 51265))
    st = c.get("/health").json()["beacon_clock"]
    assert st == {"behind_s": 0.0, "round": None, "read_at": None}
    _relay_clock_is_behind(monkeypatch)
    st = c.get("/health").json()["beacon_clock"]
    assert BEHIND_S - rand.PERIOD_S < st["behind_s"] <= BEHIND_S and st["round"]


def test_doctor_says_when_the_relays_clock_is_behind_the_beacon(monkeypatch, capsys):
    from emporia import cli
    assert beacon_clock.behind_line(None) == "" and beacon_clock.behind_line({"behind_s": 2.9}) == ""
    assert beacon_clock.behind_line({"behind_s": True}) == "" and beacon_clock.behind_line({"behind_s": "9"}) == ""
    monkeypatch.setattr(cli, "_relay_code_behind", lambda h: "")
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    monkeypatch.setattr(cli, "health", lambda: {"version": "1", "fee_bps": 0,
                                                "beacon_clock": {"behind_s": 12.4, "round": 5, "read_at": None}})
    cli.doctor_relay(cli.Report())
    out = capsys.readouterr().out
    assert "! this relay's clock is behind the beacon by 12 s" in out and "time sync" in out
    monkeypatch.setattr(cli, "health", lambda: {"version": "1", "fee_bps": 0})        # a relay that says nothing of it
    cli.doctor_relay(cli.Report())
    assert "behind the beacon" not in capsys.readouterr().out


def test_the_relay_reads_its_clock_against_drand_in_the_background(monkeypatch):
    """The loop: a first reading soon after start, then every minute while a beacon table is open (every ten
    otherwise); a reading that fails does not end it, and with a table open the next comes at the busy pace."""
    waits, reads = [], []

    async def fake_pause(s):
        waits.append(s)
        if len(waits) > 4:
            raise asyncio.CancelledError
        return False

    def refresh():
        reads.append(1)
        if len(reads) == 2:
            raise OSError("drand is down")
        return 0.0

    busy = iter([True, True, False, False])
    monkeypatch.setattr(rs, "_beacon_clock_pause", fake_pause)
    monkeypatch.setattr(beacon_clock, "refresh", refresh)
    monkeypatch.setattr(rs, "beacon_tables_open", lambda: next(busy))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(rs._beacon_clock_loop())
    assert len(reads) == 4
    assert waits == [rs._BEACON_CLOCK_FIRST_S, rs._BEACON_CLOCK_BUSY_S, rs._BEACON_CLOCK_BUSY_S,
                     rs._BEACON_CLOCK_IDLE_S, rs._BEACON_CLOCK_IDLE_S], "a failed reading with a table open: the busy pace"
    assert rs._BEACON_CLOCK_WAKE == {}, "the wake-up goes with the loop"


def test_a_beacon_table_counts_as_open_while_it_waits_or_plays():
    c = TestClient(app, client=("127.0.0.1", 51266))
    a = f"bt_{uuid.uuid4().hex[:6]}"
    _register_keyed(c, a)
    r = c.post("/sessions", json={"module_type": LIARS}, headers=_hdr(a))
    assert r.status_code == 200, r.text
    assert rs.beacon_tables_open() is True
