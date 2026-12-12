"""The beacon review of 12-09 (review 9): what its findings were, as tests.

* B1: a lag the beacon proved must not outlive a step of the clock. It was kept as seconds added to the wall clock;
  a clock that was slow and then set right stayed "corrected", so a client stamped its sights late (honest games
  stopped) and a relay refused honest moves as too early.
* S1: the per-turn sight stopped a game on a round that was only near the sight. A player naming the nearest round
  the relay takes could stop a client whose clock ran a few seconds ahead.
* S2: a reading of drand's newest round (up to a round old, older behind a cache) replaced a fresher proof.
* S3: a relay too far behind for any turn round answered with a "send round N" it then refused.
* S4: the relay's clock loop is woken when a beacon table is created or started.
* S5: states recorded from the previous release's code (`tests/fixtures/n1_beacon`), and Tesseract across a seal
  phase the clock closed, read with a client clock either way.

Every test here runs under the real round rules and the clock correction (`real_beacon`). The clock's own tests hand
it clocks of their own (`clocks`); a relay plays on the test beacon (`tests/beacon_chain.py`, the `beacon_chain`
fixture), its clock set slow by the chain's `lag`. The states recorded from the previous release hold the signatures
that release's relay stored in the suite's legacy mode (`_as_recorded`), and are read as they were recorded."""
from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import beacon, beacon_clock, commit_reveal, rand, rand_client, rand_game, round_gate
from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY, draws_from_beacon, load_bundled_modules
from emporia.modules import tesseract as TS
from emporia.relay_server import app
from tests import test_beacon_clock as BC
from tests import test_beacon_served_values as SV
from tests import test_turn_sight as SIGHT
from tests.previous_release import PREVIOUS_TAG

T, CUR = SIGHT.T, SIGHT.CUR                 # T is the publication time of round CUR, to the second
STOPS = {"error", "unsafe_draw", "void"}
FIXTURES = Path(__file__).parent / "fixtures" / "n1_beacon"

pytestmark = pytest.mark.real_beacon


def _as_recorded(rnd, base=None):
    """What a player reads for a round of a recorded state: the signature that release's relay stored for it (the
    recordings were made in the suite's legacy mode, `tests/fixtures/n1_beacon/record_from_tag.py`)."""
    return fake_beacon_sig(rnd)


class Clocks:
    """This machine's two clocks in a test's hands: `wall` (the one that can be stepped) and `mono` (only ever
    forward). `tick` is time passing on both; `step` is somebody setting the wall clock."""

    def __init__(self, wall=T, mono=5_000.0):
        self.wall, self.mono = wall, mono

    def tick(self, seconds):
        self.wall += seconds
        self.mono += seconds

    def step(self, seconds):
        self.wall += seconds


@pytest.fixture
def clocks(monkeypatch):
    assert beacon_clock.ANCHOR is True and rand.MIN_TURN_LEAD_ROUNDS == 3, "the real rules are in force"
    c = Clocks()
    beacon_clock.reset()
    monkeypatch.setattr(beacon_clock, "_local", lambda: c.wall)
    monkeypatch.setattr(beacon_clock, "_mono", lambda: c.mono)
    yield c
    beacon_clock.reset()


# ── B1: a proven lag and a step of the clock ─────────────────────────────────────────────────────────────────

def test_a_clock_set_right_after_a_proven_lag_reads_as_right_at_once(clocks):
    """Forty seconds slow, shown by a checked round; then time sync steps the clock. Nothing is read again."""
    clocks.wall = T - 40
    beacon_clock.note(CUR)
    assert beacon_clock.behind_s() == 40 and beacon_clock.now() == T
    clocks.step(40)
    assert beacon_clock.behind_s() == 0.0 and beacon_clock.now() == clocks.wall == T, "not forty seconds ahead"
    clocks.tick(100)
    assert beacon_clock.behind_s() == 0.0 and beacon_clock.now() == T + 100
    assert beacon_clock.status()["behind_s"] == 0.0


def test_a_clock_stepped_back_reads_its_new_lag_at_once(clocks):
    beacon_clock.note(CUR)                                 # the clock is right: nothing shows it behind
    assert beacon_clock.behind_s() == 0.0
    clocks.step(-25)
    assert beacon_clock.behind_s() == 25 and beacon_clock.now() == T, "no reading was needed"
    clocks.tick(10)
    assert beacon_clock.behind_s() == 25 and beacon_clock.now() == T + 10
    clocks.step(-5)
    assert beacon_clock.behind_s() == 30
    clocks.step(60)
    assert beacon_clock.behind_s() == 0.0 and beacon_clock.now() == clocks.wall, "ahead: never lower than the clock"


def test_a_clock_that_stands_still_while_the_machine_sleeps_keeps_the_proof_a_lower_bound(clocks):
    """A suspended machine: the monotonic clock does not count the sleep, the wall clock is set on waking. The proof
    then says less than the truth, never more."""
    clocks.wall = T - 9
    beacon_clock.note(CUR)
    assert beacon_clock.behind_s() == 9
    clocks.step(3600 + 9)                                  # an hour asleep, and the clock right on waking
    assert beacon_clock.behind_s() == 0.0 and beacon_clock.now() == clocks.wall


def _view(data, rec, ahead=SIGHT.ON_TIME):
    """`me`'s private view of a Spillway game at this machine's own (corrected) clock: no `now` is handed in."""
    sess = {"session_id": SIGHT.SID, "module_type": "emporia:spillway:v1", "participants": ["a", "me"], "config": {},
            "status": "active", "state": {"data": data}}
    return rand_client.private_view(sess, "me", rec, fetch=lambda rnd, base=None: SIGHT._sig(rnd), clock_ahead=ahead)


def test_an_honest_game_is_not_stopped_on_a_client_whose_clock_was_slow_and_then_set_right(clocks):
    """The review's client scenario: the clock runs 40 s slow, a checked round proves it, time sync steps the clock.
    The sights of the open turn must then be stamped with the right time, or every honest move reads as named late."""
    clocks.wall = T - 40
    beacon_clock.note(CUR)
    rec = SIGHT._rec()
    first = _view(SIGHT._spillway(), rec)
    assert not SIGHT.FLAGS & set(first) and rec["turn_open"] == {"move 1": T}, "stamped with the proven time"
    clocks.step(40)                                        # time sync
    clocks.tick(6)
    _view(SIGHT._spillway(), rec)
    assert rec["turn_open"] == {"move 1": T + 6}, "the right time, not forty seconds later"
    moved_at = T + 7
    played = SIGHT._spillway([SIGHT._move(1, "a", 3, rand.client_turn_round(moved_at), at=moved_at)])
    clocks.tick(14)
    view = _view(played, rec)
    assert not SIGHT.FLAGS & set(view) and view["to_move"] == "me", view
    assert "turn_stop" not in rec


def test_a_client_names_its_rounds_by_the_right_time_after_its_clock_is_set(clocks):
    clocks.wall = T - 40
    beacon_clock.note(CUR)
    slow, _ = rand_client.make_commit(lambda *a: "signed", "sess_x", "me", 1)
    assert slow["beacon_round"] == CUR + rand.CLIENT_LEAD_ROUNDS, "a slow clock names by the proven time"
    clocks.step(40)
    commit, _ = rand_client.make_commit(lambda *a: "signed", "sess_x", "me", 1)
    assert commit["beacon_round"] == CUR + rand.CLIENT_LEAD_ROUNDS, "and a clock set right is not pushed 40 s ahead"
    assert rand_game.fill_turn_round({}, clocks.wall)["round"] == CUR + rand.CLIENT_TURN_LEAD_ROUNDS
    assert round_gate.name("weights") == CUR + rand.CLIENT_LEAD_ROUNDS
    assert not round_gate.published(CUR + 1), "a round three seconds off is not asked for yet"


def test_the_sdk_reads_the_same_corrected_clock_as_the_mcp_tools(clocks):
    from emporia.agent_sdk import EmporiaAgent
    clocks.wall = T - 12
    beacon_clock.note(CUR)
    agent = EmporiaAgent.__new__(EmporiaAgent)             # the clock seam alone: nothing else of the agent is used
    agent._clock = lambda: clocks.wall
    assert agent._round_clock() == T == beacon_clock.now()
    clocks.step(12)
    assert agent._round_clock() == T


def test_a_relay_whose_clock_was_slow_and_is_set_right_takes_what_an_earlier_client_names(beacon_chain):
    """The review's relay scenario. A client of the previous release names five rounds ahead of its own clock and
    nothing else. A relay still adding a lag it measured before its clock was set refused every such drop as too
    early, though the round was not public by the beacon's own clock."""
    client = TestClient(app, client=("127.0.0.1", 51290))
    sid, agents = BC._dealt_spillway(client, beacon_chain)
    d = client.get(f"/sessions/{sid}", headers=BC._hdr(agents[0])).json()["state"]["data"]
    beacon_chain.lag = 40.0                                               # the relay's clock is 40 s slow,
    assert beacon_clock.refresh() is not None                             # and drand's newest round shows it
    assert 36 < beacon_clock.behind_s() < 41
    beacon_chain.lag = 0.0
    assert beacon_clock.behind_s() < 1, "time sync set the clock: nothing was read, and it is not corrected any more"
    assert client.get("/health").json()["beacon_clock"]["behind_s"] < 1
    named = rand.round_at(time.time()) + rand.CLIENT_TURN_LEAD_ROUNDS
    r = BC._drop(client, sid, d["to_move"], d["open"][0], named)
    assert r.status_code == 200, r.text
    assert rand.MIN_LEAD_ROUNDS == 10 and rand.RELAY_CLOCK_CHECK
    assert rand.relay_clock_problem(rand.round_at(time.time()) + rand.MIN_LEAD_ROUNDS + 1, beacon_clock.now()) == "", \
        "a join commitment the same"


def test_a_relay_whose_clock_is_stepped_back_refuses_by_the_true_time_at_once(clocks):
    beacon_clock.note(CUR)                                 # read while the clock was right
    clocks.step(-25)                                       # then the clock is set wrong
    local = clocks.wall
    assert rand_game.beacon_now(local) == T
    assert round_gate.check("turn", rand.round_at(local) + 4, rand_game.beacon_now(local), local=local).verdict == "refuse"
    assert round_gate.void_closed(CUR + 1, rand_game.beacon_now(local)) and not round_gate.void_closed(CUR + 1, local)


# ── S2: a reading only adds a proof ──────────────────────────────────────────────────────────────────────────

def test_a_reading_of_an_older_newest_round_does_not_lower_what_a_signature_proved(clocks, monkeypatch):
    """A relay six seconds slow, shown by a signature checked as its round came out. drand's `latest` is up to a
    round old when read, and older behind a cache: it used to set the lag back every minute."""
    monkeypatch.setattr(beacon, "verify", lambda rnd, sig: True)
    beacon_clock.note(CUR + 2)
    assert beacon_clock.behind_s() == 6
    for stale in (CUR + 1, CUR, CUR - 20):
        assert beacon_clock.refresh(lambda url, r=stale: {"round": r, "signature": "aa"}) == 6, stale
        assert beacon_clock.behind_s() == 6
    assert beacon_clock.status()["read_at"], "the reading is still noted as taken"
    assert beacon_clock.refresh(lambda url: {"round": CUR + 4, "signature": "aa"}) == 12, "a newer round adds to it"


# ── S1: the sight of an open turn ────────────────────────────────────────────────────────────────────────────

def _judge(seen_at, named, measured):
    rec: dict = {}
    rand_client.turn_sight(rec, SIGHT._open(), seen_at, lambda: measured)
    return rec, rand_client.turn_sight(rec, {"open": None, "named": {"move 2": named}}, seen_at + 30, lambda: measured)


def test_a_player_naming_the_nearest_round_the_relay_takes_cannot_stop_a_client_whose_clock_runs_ahead():
    """The weapon: every move sent with the relay's minimum lead. The victim: a client whose clock runs up to six
    seconds ahead, which measures as three or less (the measure is a lower bound, a round short at the worst)."""
    for skew in range(0, 7):
        for measured in {max(0.0, skew - 3.0), float(skew)}:
            if measured > round_gate.TURN_SKEW_S:
                continue
            for phase in (0.0, 1.0, 2.0, 2.9):
                seen_true = T + phase                      # when the victim really last saw the turn open
                for moved_after in (0.0, 0.5, 2.0, 7.0):
                    named = rand.round_at(seen_true + moved_after) + rand.MIN_TURN_LEAD_ROUNDS
                    rec, view = _judge(seen_true + skew, named, measured)
                    assert not STOPS & set(view) and "turn_stop" not in rec, (skew, measured, phase, moved_after, view)


def test_the_allowed_skew_plus_the_minimum_lead_is_advice_with_its_own_words():
    """Clock six ahead, measured three; the move made as the victim looked, naming three rounds ahead."""
    named = rand.round_at(T) + rand.MIN_TURN_LEAD_ROUNDS
    rec, view = _judge(T + 6, named, 3.0)
    assert "nearer to that sight than a relay takes a round" in view["unverified_draw"] and f"round {named}" in view["unverified_draw"]
    assert "Play is allowed" in view["unverified_note"] and rec["unverified_draw"] == view["unverified_draw"]
    assert rec["turn_open"] == {}, "judged once: a later clock measure cannot turn it into a STOP"
    assert rand_client.turn_sight(rec, {"open": None, "named": {"move 2": named}}, T + 90, lambda: 0.0) == {}
    gate = round_gate.sight("turn", named, T + 6, None, lambda: 3.0)
    assert (gate.verdict, gate.doubt, gate.ahead) == ("advice", "margin", 3.0)
    assert round_gate.sight("turn", named, T + 6, None, lambda: None).doubt == "clock"
    assert round_gate.sight("turn", CUR, T + 6, None, lambda: 3.0).verdict == "stop", "public at the sight taken back"
    assert round_gate.sight("turn", CUR + 2, T + 6, None, lambda: 0.0).verdict == "stop"
    assert round_gate.sight("turn", CUR + 3, T + 6, None, lambda: 0.0).verdict == "advice"


def test_the_same_through_the_view_a_players_tools_read():
    rec = SIGHT._rec()
    SIGHT._view(SIGHT._spillway(), rec, T + 6, ahead=lambda: 3.0)
    named = rand.round_at(T + 0.5) + rand.MIN_TURN_LEAD_ROUNDS
    view = SIGHT._view(SIGHT._spillway([SIGHT._move(1, "a", 3, named, at=T + 0.5)]), rec, T + 40, ahead=lambda: 3.0)
    assert not STOPS & set(view) and view["to_move"] == "me" and "unverified_draw" in view, view
    assert rand_client.move_refusal(view) == "", "the move goes out"


# ── S3: a relay too far behind for any turn round ────────────────────────────────────────────────────────────

def test_a_relay_too_far_behind_for_any_turn_round_says_so_once_and_names_its_own_clock():
    local = T
    for behind, apart in ((12, False), (57, False), (63, True), (150, True), (900, True)):
        corrected = local + behind
        offered = round_gate.name("turn", corrected)
        gate = round_gate.check("turn", offered, corrected, local=local)
        assert round_gate.clocks_apart(corrected, local) is apart, behind
        if not apart:
            assert gate.ok, (behind, gate.words)
            late = offered - rand.CLIENT_TURN_LEAD_ROUNDS          # the round of now: too early for a turn
            assert "Send round" in round_gate.check("turn", late, corrected, local=local).words
            continue
        for named in (offered, offered - rand.CLIENT_TURN_LEAD_ROUNDS, rand.round_at(local) + 5, "x"):
            words = round_gate.check("turn", named, corrected, local=local).words
            assert f"this relay's clock is {behind} s behind the drand beacon" in words, (behind, named, words)
            assert "its operator: set the relay machine's clock" in words and "Send round" not in words
    assert not round_gate.clocks_apart(T, None), "a check of a stored move reads one clock"


def test_a_round_that_still_fits_both_windows_is_taken_even_there():
    """Between about 60 and 111 s behind the offered round does not fit, but the nearest one does: it is taken, as
    before. Only a refusal's words change."""
    local, corrected = T, T + 66
    near = rand.round_at(corrected) + rand.MIN_TURN_LEAD_ROUNDS
    assert near <= rand.round_at(local) + rand.MAX_TURN_LEAD_ROUNDS
    assert round_gate.check("turn", near, corrected, local=local).ok


def test_spillway_and_tesseract_answer_with_the_plain_line(clocks, monkeypatch):
    """Through the games' own checks: the relay's game clock reads `local`, the beacon proved 150 s more."""
    from datetime import UTC, datetime
    monkeypatch.setattr(rand_game, "now", lambda: datetime.fromtimestamp(clocks.wall, UTC))
    beacon_clock.note(rand.round_at(clocks.wall + 150))
    now_ts = rand_game.beacon_now(clocks.wall)
    assert now_ts == clocks.wall + 150
    why = rand.turn_round_problem(now_ts, rand.client_turn_round(now_ts), clocks.wall)
    assert "this relay's clock is 150 s behind the drand beacon" in why and "Send round" not in why


def test_doctor_fails_on_a_relay_that_far_behind_and_warns_below(monkeypatch, capsys):
    from emporia import cli
    assert beacon_clock.BEHIND_FAIL_S == 60
    assert not beacon_clock.too_far_behind({"behind_s": 60.0}) and beacon_clock.too_far_behind({"behind_s": 60.1})
    assert not beacon_clock.too_far_behind(None) and not beacon_clock.too_far_behind({"behind_s": True})
    monkeypatch.setattr(cli, "_relay_code_behind", lambda h: "")
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)

    def run(clock, **more):
        monkeypatch.setattr(cli, "health", lambda: {"version": "1", "fee_bps": 0, "beacon_clock": clock, **more})
        rep = cli.Report()
        cli.doctor_relay(rep)
        return rep.failed, capsys.readouterr().out

    failed, out = run({"behind_s": 140.0, "round": 5, "read_at": "2026-12-09T00:00:00+00:00"})
    assert failed and "✗ this relay's clock is behind the beacon by 140 s" in out and "refuses every move" in out
    failed, out = run({"behind_s": 40.0, "round": 5, "read_at": "2026-12-09T00:00:00+00:00"})
    assert not failed and "! this relay's clock is behind the beacon by 40 s" in out
    # a relay that offers a beacon game and has never compared its clock with drand
    unread = {"behind_s": 0.0, "round": None, "read_at": None}
    failed, out = run(unread, games_offered=["emporia:spillway:v1", "emporia:chess:v1"])
    assert not failed and "has not compared its clock with the drand beacon yet" in out
    for quiet in (run(unread), run(unread, games_offered=["emporia:two-thirds:v2"]),
                  run({**unread, "read_at": "2026-12-09T00:00:00+00:00"}, games_offered=["emporia:spillway:v1"])):
        assert "has not compared its clock" not in quiet[1]


# ── S4: the relay's loop is woken ────────────────────────────────────────────────────────────────────────────

def test_the_clock_loop_reads_at_once_when_a_beacon_table_opens_and_not_twice_in_a_minute(monkeypatch):
    reads: list[float] = []
    monkeypatch.setattr(beacon_clock, "refresh", lambda: reads.append(time.monotonic()) or 0.0)
    monkeypatch.setattr(rs, "beacon_tables_open", lambda: False)
    monkeypatch.setattr(rs, "_BEACON_CLOCK_FIRST_S", 0.05)
    monkeypatch.setattr(rs, "_BEACON_CLOCK_BUSY_S", 1.0)   # "a minute", in a test's time
    monkeypatch.setattr(rs, "_BEACON_CLOCK_IDLE_S", 60.0)

    async def run():
        task = asyncio.create_task(rs._beacon_clock_loop())
        await asyncio.sleep(0.4)
        assert len(reads) == 1, "the first reading, then the idle pace: nothing for ten 'minutes'"
        rs.wake_beacon_clock()
        await asyncio.sleep(0.2)
        assert len(reads) == 1, "the reading in hand is fresh: no second request"
        await asyncio.sleep(1.0)
        assert len(reads) == 2 and reads[1] - reads[0] >= 0.9, "read again as soon as that reading is 'a minute' old"
        await asyncio.sleep(1.1)
        await asyncio.to_thread(rs.wake_beacon_clock)       # from a worker thread, as a route may be
        await asyncio.sleep(0.4)
        assert len(reads) == 3, "woken with an old reading: read at once"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert rs._BEACON_CLOCK_WAKE == {}
    rs.wake_beacon_clock()                                  # no loop running: nothing happens


def test_a_reading_that_fails_is_tried_again_at_once_when_a_table_opens(monkeypatch):
    reads: list[int] = []
    monkeypatch.setattr(beacon_clock, "refresh", lambda: reads.append(1))          # None: no host answered
    monkeypatch.setattr(rs, "beacon_tables_open", lambda: (_ for _ in ()).throw(OSError("the database is busy")))
    waits: list[float] = []
    woken = iter([False, True, True])

    async def pause(seconds):
        waits.append(seconds)
        if len(waits) > 3:
            raise asyncio.CancelledError
        return next(woken)

    monkeypatch.setattr(rs, "_beacon_clock_pause", pause)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(rs._beacon_clock_loop())
    assert len(reads) == 3, "no reading answered: every wake reads"
    assert waits[1:] == [rs._BEACON_CLOCK_BUSY_S] * 3, "and when the tables cannot be counted, the busy pace"


def test_creating_and_starting_a_beacon_table_wakes_the_loop_and_another_game_does_not(monkeypatch, beacon_chain):
    woken: list[int] = []
    monkeypatch.setattr(rs, "wake_beacon_clock", lambda: woken.append(1))
    client = TestClient(app, client=("127.0.0.1", 51291))
    BC._spillway(client)
    assert len(woken) == 2, "once at the create, once at the start"
    woken.clear()
    a = f"r9_{time.time_ns()}"
    BC._register_keyed(client, a)
    r = client.post("/sessions", json={"module_type": "emporia:blotto:v2"}, headers=BC._hdr(a))
    assert r.status_code == 200, r.text
    assert woken == [], "a Blotto table whose weights are not dealt draws nothing from the beacon"


def test_a_beacon_game_is_told_by_its_own_declaration():
    load_bundled_modules()
    drawing = {k for k, c in MODULE_REGISTRY.items() if draws_from_beacon(c)}
    assert {"emporia:spillway:v1", "emporia:tesseract:v1", "emporia:bargain:v2", "emporia:liars-dice:v1",
            "emporia:blotto:v2"} <= drawing
    assert "emporia:two-thirds:v2" not in drawing, "calls are not a draw"
    assert draws_from_beacon(MODULE_REGISTRY["emporia:blotto:v2"]()), "an instance reads the same"


# ── the nits ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_served_name_round_is_taken_only_inside_the_window():
    far = CUR + rand.MAX_TURN_LEAD_ROUNDS
    assert round_gate.name("turn", T, served=far) == far
    assert round_gate.name("turn", T, served=far + 1) == far, "capped: a relay's word does not carry a round past it"
    assert round_gate.name("turn", T, served=CUR + 10**6) == far
    assert round_gate.name("turn", T, after=far + 5, served=CUR + 10**6) == far + 6, "the round before is the game's own"
    assert rand_game.fill_turn_round({"channel": 1}, T, served=CUR + 10**6) == {"channel": 1, "round": far}


def test_dealt_blotto_without_a_bls_check_says_it_cannot_check_and_does_not_blame_the_relay(monkeypatch, beacon_chain):
    """An install with the base dependencies only: `beacon.verify` is False for every signature, and a round read
    from the relay or drand cannot be checked either. (The test beacon's own `verify` is put back as the `with` ends,
    before the chain is taken out.)"""
    SV.set_rounds(beacon_chain)
    nothing = lambda rnd, base=None: None                   # what `get_beacon` answers without BLS
    with monkeypatch.context() as m:
        m.setattr(beacon, "verify", lambda rnd, sig: False)
        m.setattr(beacon, "bls_available", lambda: False)
        for stored in (True, False):
            why = rand_client.served_draw_problem(SV._dealt(stored), fetch=nothing)
            assert why == rand_client.NO_BLS and "STOP" not in why and "is not the beacon's" not in why, why
        m.setattr(beacon, "bls_available", lambda: True)
        assert "is not the beacon's" in rand_client.served_draw_problem(SV._dealt(), fetch=nothing), \
            "with BLS: a false one"


def test_dealt_blottos_signature_is_checked_once_for_the_game_not_with_every_commit(monkeypatch, beacon_chain):
    SV.set_rounds(beacon_chain)
    checks: list[int] = []
    with monkeypatch.context() as m:
        chain_verify = beacon.verify                        # the real BLS check, under the test beacon's key
        m.setattr(beacon, "verify", lambda rnd, sig: checks.append(rnd) or chain_verify(rnd, sig))
        for _ in range(3):
            assert rand_client.served_draw_problem(SV._dealt(), fetch=SV._fetch) == ""
        assert checks == [SV.W], "kept for the game in this process"
        false = SV._dealt()
        false["state"]["data"]["rand"]["beacon_sig"] = beacon_chain.sig(SV.W + 1)
        assert "is not the beacon's" in rand_client.served_draw_problem(false, fetch=SV._fetch), \
            "another signature is checked"


def test_the_rounds_a_relay_is_still_waiting_to_keep_are_cancelled_at_shutdown():
    from emporia.routes.sessions import rand_commits

    async def run():
        async def never(seconds):
            await asyncio.Event().wait()
        soon = rand.round_at(time.time()) + 20              # a table's round, a minute off
        task = asyncio.get_running_loop().create_task(rand_commits.keep_round(soon, sleep=never))
        rand_commits._KEEPING.add(task)
        task.add_done_callback(rand_commits._KEEPING.discard)
        await asyncio.sleep(0)
        await rand_commits.stop_keeping()
        assert task.cancelled() and task not in rand_commits._KEEPING
        await rand_commits.stop_keeping()                  # nothing left: nothing to do

    asyncio.run(run())


# ── S5: states recorded from the previous release ────────────────────────────────────────────────────────────

def _recorded(name: str) -> dict:
    fx = json.loads((FIXTURES / f"{name}.json").read_text())
    assert fx["recorded_from"] == PREVIOUS_TAG, "these states come from the previous release's code, not this tree's"
    return fx


def _player_rec(sess: dict, who: str, fx: dict) -> dict:
    mine = sess["config"]["rand"]["commits"][who]
    return {"s": "11" * 32, "nonce": "22" * 32, "seat": mine["seat"], "hash": mine["hash"],
            "seen_all_at": rand.round_time(fx["game_round"]) - 100}


@pytest.mark.parametrize("name", ["spillway", "tesseract"])
@pytest.mark.parametrize("skew, measured", [(0.0, 0.0), (6.0, 3.0), (-6.0, -6.0)])
def test_a_game_recorded_from_the_previous_release_is_read_with_no_stop(name, skew, measured):
    """Every snapshot of a game that release's relay took, read in order by each player with one secret record, on
    a clock that is right, six seconds ahead (measured as three) and six behind. The players of the recording are
    honest and their clocks run slow, so every round is the nearest that relay takes: with the clock ahead this is
    the game the per-turn sight used to stop."""
    fx = _recorded(name)
    rnd = fx["game_round"]
    advised: dict[str, int] = {}
    for who in fx["snapshots"][0]["session"]["participants"]:
        rec = _player_rec(fx["snapshots"][0]["session"], who, fx)
        advised[who] = 0
        for snap in fx["snapshots"]:
            sess = copy.deepcopy(snap["session"])
            served = copy.deepcopy(sess["state"]["data"])
            now = snap["at"] + skew
            where = (name, who, skew, snap["note"])
            mine = rand_client._commits(sess)[who]
            assert rand_client.identity_problem(sess, rec, mine) == "", where
            checked: dict = {}
            view = rand_client.private_view(sess, who, rec, now=now, fetch=_as_recorded, clock_ahead=lambda: measured,
                                            checked=checked)
            assert not STOPS & set(view), (where, view)
            advised[who] += "unverified_draw" in view
            _, overlay, why = rand_client.checked_beacons(sess, rec, None, _as_recorded, now,
                                                          own=(rnd, _as_recorded(rnd)))
            assert why == "", (where, why)
            module = rand_client.module_of(sess)()
            again, why = module.draw_check(rand_game.session_data(sess), lambda r, read=False, at=snap["at"]: (
                bytes.fromhex(_as_recorded(r)) if round_gate.published(r, at) else b""), now)
            assert why == "", (where, why)
            if round_gate.published(rnd, now):               # (six seconds slow, the first read waits for the deal)
                assert again == overlay == checked, where
            for key, value in overlay.items():              # like with like: what that relay showed is what is drawn here
                assert value == served[key], (where, key)
        assert "turn_stop" not in rec, (name, who, skew)
        if skew <= 0:
            assert not advised[who] and "unverified_draw" not in rec, (name, who)
    if skew > 0:        # every player who watched another's turn: the nearest rounds read as advice, and the game goes on
        assert sum(1 for n in advised.values() if n) >= 2, advised


def test_dealt_blotto_recorded_from_the_previous_release_is_committed_on():
    fx = _recorded("blotto_dealt")
    shown = 0
    for snap in fx["snapshots"]:
        for skew in (0.0, 6.0, -6.0):
            sess = copy.deepcopy(snap["session"])
            weights = sess["state"]["data"].get("weights")
            assert rand_client.served_draw_problem(sess, fetch=_as_recorded, now=snap["at"] + skew) == "", snap["note"]
            assert sess["state"]["data"].get("weights") == weights, "the weights that relay showed are the beacon's"
            shown += bool(weights)
        module = rand_client.module_of(snap["session"])()
        assert module.creation_round(snap["session"]["state"]["data"]) == fx["weights_round"]
    assert shown == 6, "shown before the round is stored, and after"


# ── S5: Tesseract across a seal phase the clock closed ───────────────────────────────────────────────────────

@pytest.mark.parametrize("skew", [0.0, -45.0, 45.0])
def test_tesseract_across_a_seal_phase_the_clock_closed_reads_the_same_with_a_client_clock_either_way(beacon_chain, skew):
    """`c` never seals round 1: the phase closes on the clock and the round comes from the deadline. A client whose
    clock is 45 s slow still reads the phase as open by its own time; one 45 s fast reads later deadlines as near.
    Neither may read the board differently from the relay, or take the closed phase for a round named late. The
    relay's clock is the test beacon's (`SV.Game`), the client's is that one with the skew."""
    SV.set_rounds(beacon_chain)
    game = SV.Game(TS.TesseractModule(), SV.PLAYERS3, config={"players": 3, "move_time_limit_s": 60})
    moves = {p: {"push": {"XY>X": 2 + i}} for i, p in enumerate(("a", "b"))}
    rec = game.rec("a")
    measured = max(0.0, skew)

    def read():
        sess = game.served()
        checked: dict = {}
        view = rand_client.private_view(sess, "a", rec, now=game.now + skew, fetch=SV._fetch, checked=checked,
                                        clock_ahead=lambda: measured)
        assert not STOPS & set(view), (skew, view)
        return sess["state"]["data"]["board"], checked.get("board"), view

    start = game.now
    for p in ("a", "b"):
        game.now += 1
        game.act(p, "seal", game.mod.fill_move("seal", {"commitment": commit_reveal.commitment(moves[p], "ab" * 16),
                                                         "epoch": 1}, game.state.data, game.now))
    read()                                                  # b has sealed, c has not: a watches the open phase
    game.now = start + 50
    read()                                                  # ten seconds left, by the relay's clock
    deadline = TS.flow(rand_game.session_data(game.served()), game.now)["deadline"]
    game.now = deadline + 2                                 # the clock closed the seal phase: c is silent
    board, own, _ = read()
    assert board["phase"] == "open"
    for p in ("a", "b"):
        game.now += 1
        game.act(p, "open", {"move": moves[p], "nonce": "ab" * 16, "epoch": 1})
    r1 = game.mod.beacon_round(game.state)
    assert r1 == rand.round_at(deadline) + rand.MIN_TURN_LEAD_ROUNDS, "the round is the deadline's, not the seals'"
    game.now = rand.round_time(r1) + 1
    board, own, view = read()                               # resolved for this answer, the round not stored yet
    game.state = game.mod.with_beacon(game.state, r1, beacon_chain.sig(r1))
    board, own, view = read()
    assert len(board["done"]) == 1 and board["done"][0]["round"] == r1
    assert own is not None and own["done"] == board["done"] and own["opening"] == board["opening"], skew
    assert own["widths"] == board["widths"] and own["mix"] == board["mix"]
    assert "turn_stop" not in rec and "unverified_draw" not in view, "a phase the clock closed names no round late"
