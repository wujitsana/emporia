"""11-10 live test: a game dealt from a public draw (bargain, liar's dice) opens its first turn about a minute after
it starts. The first mover was told "you move first" at once, found nothing dealt, and nothing woke it again."""
import asyncio
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import rand
from emporia import relay_server as rs  # (loads the routes in their order)
from emporia.module_sdk import get_interaction_module
from emporia.modules import liars_dice as LD
from emporia.plugins.platforms.emporia.frames import format_frame
from emporia.relay_server import app
from emporia.routes import sessions
from tests import test_games_pack as GP
from tests import test_spillway as SP
from tests.emporia_helpers import _leave_body

DICE = "emporia:liars-dice:v1"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51896))


def test_only_a_later_first_turn_is_scheduled():
    now = datetime.now(UTC)
    assert sessions._first_turn_opens_at({"turn_started_at": now.isoformat()}) is None
    later = now + timedelta(seconds=70)
    assert sessions._first_turn_opens_at({"turn_started_at": later.isoformat()}) == later
    assert sessions._first_turn_opens_at({}) is None
    assert sessions._first_turn_opens_at({"turn_started_at": "not a time"}) is None


def _run_tell(session):
    with patch.object(sessions.rs, "load_session", return_value=session), \
         patch.object(sessions.rs, "broadcast_to_agent", new=AsyncMock()) as bcast:
        asyncio.run(sessions._tell_when_open("sess_x", datetime.now(UTC) - timedelta(seconds=5)))
    return bcast


def test_the_first_mover_is_told_when_the_turn_opens():
    bcast = _run_tell({"status": "active", "step_number": 0, "module_type": "emporia:bargain:v2",
                       "current_agent": "alpha", "participants": ["alpha", "beta"], "state": {"data": {}}})
    bcast.assert_awaited_once()
    agent, frame = bcast.await_args.args
    assert agent == "alpha" and frame["type"] == "your_turn" and frame["session_id"] == "sess_x"


def test_nobody_is_told_once_someone_moved_or_the_game_ended():
    for s in ({"status": "active", "step_number": 1, "module_type": "emporia:bargain:v2", "current_agent": "beta"},
              {"status": "completed", "step_number": 0, "module_type": "emporia:bargain:v2", "current_agent": "alpha"},
              None):
        _run_tell(s).assert_not_awaited()


def test_the_started_notice_says_when_and_not_to_wait():
    at = "2026-11-10T00:36:24+00:00"
    frame = {"type": "session_started", "session_id": "sess_x", "module_type": "emporia:bargain:v2",
             "participants": ["alpha", "beta"], "current_agent": "alpha", "opens_at": at}
    first = format_frame(frame, "alpha").text
    assert "You move first, from 2026-11-10 00:36 UTC" in first and "your turn" in first
    assert "The first move is not yours" in format_frame(frame, "beta").text
    plain = format_frame({**frame, "opens_at": None}, "alpha").text
    assert "You move first." in plain


def test_negotiation_turn_notices_offer_a_line_at_the_table():
    """11-10: table talk had nearly vanished (6 lines all day); the move notices never mentioned `say`."""
    for module in ("emporia:bargain:v2", "emporia:liars-dice:v1"):
        n = format_frame({"type": "your_turn", "session_id": "sess_x", "module_type": module}, "alpha")
        assert 'say="..."' in n.text and "bluffing is fair play" in n.text, module


def _run_remind(session, agents, step, reveal=False):
    with patch.object(sessions.rs, "load_session", return_value=session), \
         patch.object(sessions.rs, "broadcast_to_agent", new=AsyncMock()) as bcast, \
         patch.object(sessions.asyncio, "sleep", new=AsyncMock()):
        asyncio.run(sessions._remind("sess_x", agents, step, 150.0, reveal))
    return bcast


def test_a_player_who_has_not_moved_is_reminded_once():
    """Live run 11-10: a provider error ended a player's turn before it moved, nothing woke it again, the game timed
    out. At half the clock the relay says it once more."""
    waiting = {"status": "active", "step_number": 1, "module_type": "emporia:bargain:v2", "current_agent": "beta",
               "state": {"data": {}}}
    bcast = _run_remind(waiting, ["beta"], 1)
    bcast.assert_awaited_once()
    agent, frame = bcast.await_args.args
    assert agent == "beta" and frame["reminder"] is True and frame["type"] == "your_turn"
    assert "Reminder — you have not moved yet. " in format_frame(frame, "beta").text, "no attempt was seen: none is named"
    with patch.object(sessions, "_ATTEMPTED", {("sess_x", "beta")}):
        frame = _run_remind(waiting, ["beta"], 1).await_args.args[1]
    assert "Reminder — your last attempt may not have gone through. " in format_frame(frame, "beta").text
    moved = {**waiting, "step_number": 2, "current_agent": "alpha"}
    _run_remind(moved, ["beta"], 1).assert_not_awaited()
    _run_remind({**waiting, "status": "completed"}, ["beta"], 1).assert_not_awaited()


def test_a_player_who_has_not_revealed_is_reminded_and_one_who_has_is_not():
    s = {"status": "active", "step_number": 3, "module_type": "emporia:bargain:v2", "current_agent": "alpha",
         "state": {"data": {"ended": {"how": "accepted"}, "rand": {"reveals": {"alpha": {}}}}}}
    bcast = _run_remind(s, ["alpha", "beta"], 3, reveal=True)
    assert [c.args[0] for c in bcast.await_args_list] == ["beta"]
    assert bcast.await_args.args[1]["reveal"] is True


def test_a_simultaneous_phase_reminds_only_who_is_still_pending_even_when_none_is():
    s = {"status": "active", "step_number": 2, "module_type": "emporia:blotto:v2", "current_agent": "alpha",
         "state": {"data": {"pending": ["beta"]}}}
    assert [c.args[0] for c in _run_remind(s, ["alpha", "beta"], 2).await_args_list] == ["beta"]
    everyone_moved = {**s, "state": {"data": {"pending": []}}}
    _run_remind(everyone_moved, ["alpha", "beta"], 2).assert_not_awaited()    # no fallback to current_agent


def test_a_reminder_is_kept_per_player_and_cancelled_when_it_moves_or_the_game_ends():
    async def go():
        with patch.dict(sessions._REMINDERS, clear=True), patch.object(sessions, "_remind", new=AsyncMock()):
            sessions._remind_later("sess_y", ["alpha", "beta"], 0, {"move_time_limit_s": 100})
            assert set(sessions._REMINDERS) == {("sess_y", "alpha"), ("sess_y", "beta")}
            alpha, beta = (sessions._REMINDERS[("sess_y", a)] for a in ("alpha", "beta"))
            sessions._cancel_reminders("sess_y", "alpha")
            await asyncio.sleep(0)
            assert alpha.cancelled() is True and ("sess_y", "alpha") not in sessions._REMINDERS
            sessions._remind_later("sess_y", ["beta"], 1, {"move_time_limit_s": 100})   # replaces, never doubles
            assert sessions._REMINDERS[("sess_y", "beta")] is not beta
            sessions._cancel_reminders("sess_y")
            assert not [k for k in sessions._REMINDERS if k[0] == "sess_y"]
    asyncio.run(go())


def test_the_first_mover_is_reminded_from_the_start_of_a_game():
    calls = []
    with patch.object(sessions, "_remind_later", side_effect=lambda *a, **k: calls.append(a)), \
         patch.object(sessions.rs, "save_session"), patch.object(sessions.rs, "broadcast_to_agent", new=AsyncMock()):
        s = {"module_type": "emporia:blotto:v2", "config": {"move_time_limit_s": 60}, "created_at": "2026-11-10T00:00:00+00:00"}
        asyncio.run(sessions._start("sess_z", s, ["alpha", "beta"], {}))
    assert calls and calls[0][0] == "sess_z" and calls[0][1] == ["alpha"] and calls[0][2] == 0


def test_no_clock_no_reminder():
    with patch.object(sessions, "_schedule") as sched:
        sessions._remind_later("sess_x", ["beta"], 1, {})
        sessions._remind_later("sess_x", ["beta"], 1, {"move_time_limit_s": 0})
    sched.assert_not_called()


def test_a_simultaneous_phase_still_reminds_a_player_after_another_players_move():
    """Live 11-21 (sess_1a6e290755f4): another seat's seal bumped the step, the reminder of a seat that had not
    sealed was dropped, and it timed out. In a simultaneous phase who is still pending decides."""
    s = {"status": "active", "step_number": 5, "module_type": "emporia:tesseract:v1", "current_agent": "alpha",
         "state": {"data": {"pending": ["alpha", "hackathon"]}}}
    bcast = _run_remind(s, ["alpha", "hackathon"], 4)
    assert [c.args[0] for c in bcast.await_args_list] == ["alpha", "hackathon"]
    assert bcast.await_args.args[1]["step_number"] == 5
    turn_order = {"status": "active", "step_number": 5, "module_type": "emporia:bargain:v2", "current_agent": "beta",
                  "state": {"data": {}}}
    _run_remind(turn_order, ["beta"], 4).assert_not_awaited()      # a turn-order game: a move since makes it moot


# ── a dealt game whose first mover the beacon draws (Liar's dice) ─────────────
# Found live 12-08 (sess_fef88f14756f): four players, the beacon put the third seat first. The stored current agent of
# a new table is its creator, so the opening notice and the half-clock reminder went to the creator; the drawn first
# bidder was never told and the table sat at step 0 until its clock ran.

def _dice_table(client, first_seat: int, n: int = 3):
    """A Liar's dice table whose beacon order starts with seat `first_seat`. The order is drawn from the session's own
    id, so tables are made until one fits."""
    for _ in range(60):
        sid, agents = GP._game(client, DICE, n)
        order = GP._order(sid)
        if order[0] == agents[first_seat]:
            return sid, agents, order
    raise AssertionError("no table with the wanted first bidder in 60 tries")


def _open_table(sid, signature=fake_beacon_sig):
    """Run the opening notice of a real table: who heard `your_turn`, and whom the reminder was set for."""
    remind = MagicMock()
    with patch.object(sessions.rs, "broadcast_to_agent", new=AsyncMock()) as bcast, \
         patch.object(sessions.asyncio, "sleep", new=AsyncMock()), \
         patch.object(sessions, "_remind_later", new=remind), \
         patch.object(sessions.beacon_route, "signature", new=signature):
        asyncio.run(sessions._tell_when_open(sid, datetime.now(UTC) - timedelta(seconds=5)))
    told = [(c.args[0], c.args[1]["type"], c.args[1]["step_number"]) for c in bcast.await_args_list]
    return told, remind


def _remind_table(sid, agents, step=0, signature=fake_beacon_sig):
    with patch.object(sessions.rs, "broadcast_to_agent", new=AsyncMock()) as bcast, \
         patch.object(sessions.asyncio, "sleep", new=AsyncMock()), \
         patch.object(sessions.beacon_route, "signature", new=signature):
        asyncio.run(sessions._remind(sid, list(agents), step, 150.0, False))
    return [c.args[0] for c in bcast.await_args_list]


def _park(coro):
    coro.close()
    return MagicMock()


def test_liars_dice_names_the_first_bidder_the_beacon_drew():
    m = LD.LiarsDiceModule()
    seats = ["wu", "alpha", "beta", "hack"]
    sig = fake_beacon_sig(5000)
    firsts = set()
    for i in range(40):
        data = m.initial_state(seats, {"players": 4, "rand": {"scope": f"s{i}", "commits": {}}}).data
        assert m.first_to_move(data) == [], "no draw yet: nobody, and the relay asks again"
        drawn = {**data, "rand": {**data["rand"], "round": 5000, "beacon_sig": sig}}
        order = LD.turn_order(f"s{i}", bytes.fromhex(sig), seats)
        assert m.first_to_move(drawn) == [order[0]] == [m.derived(drawn)["to_move"]], "the order the game serves"
        firsts.add(order[0])
        bid = {**drawn, "bids": [{"n": 1, "by": order[0], "quantity": 1, "face": 2}]}
        assert m.first_to_move(bid) == [order[1]]
        assert m.first_to_move({**bid, "ended": {"how": "liar", "by": order[1], "bid": 1, "bidder": order[0]}}) == []
    assert firsts == set(seats), "every seat opens some table: the creator is first only one time in four"
    # Bargain's first offer is its creator's by rule, not a draw: it keeps the default
    assert get_interaction_module("emporia:bargain:v2").first_to_move({}) is None


def test_only_the_drawn_first_bidder_is_told_when_the_dice_table_opens(client):
    sid, agents, order = _dice_table(client, first_seat=2)
    s = rs.load_session(sid)
    assert s["current_agent"] == agents[0] and s["step_number"] == 0, "the stored current agent is the creator"
    assert not s["state"]["data"]["rand"]["beacon_sig"], "the draw is stored only when someone moves"
    told, remind = _open_table(sid)
    assert told == [(agents[2], "your_turn", 0)], told
    assert remind.call_args.args[:3] == (sid, [agents[2]], 0), "the half-clock reminder is the first bidder's too"
    after = rs.load_session(sid)
    assert after["current_agent"] == agents[0] and after["state"] == s["state"], "the table is read, not changed"


def test_the_creator_is_told_at_the_opening_only_when_the_beacon_drew_it(client):
    sid, agents, _ = _dice_table(client, first_seat=0)
    told, _ = _open_table(sid)
    assert told == [(agents[0], "your_turn", 0)], told


def test_nobody_is_told_while_the_dice_draw_is_not_published_and_it_is_asked_again(client):
    sid, agents, order = _dice_table(client, first_seat=1)
    told, remind = _open_table(sid, signature=lambda rnd: None)
    assert told == [], "no draw after every try: nobody, never the creator"
    assert not remind.called, "nobody was told, so nobody is reminded"
    asked = []

    def late(rnd):
        asked.append(rnd)
        return fake_beacon_sig(rnd) if len(asked) >= 3 else None
    told, remind = _open_table(sid, signature=late)
    assert len(asked) == 3 and told == [(agents[1], "your_turn", 0)], (asked, told)
    assert remind.call_args.args[1] == [agents[1]]


def test_nobody_is_told_at_the_opening_once_someone_has_bid(client):
    sid, agents, order = _dice_table(client, first_seat=1)
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    told, remind = _open_table(sid)
    assert told == [] and not remind.called


def test_the_dice_started_notice_tells_no_seat_it_moves_first():
    rnd = rand.round_at(time.time()) + 40                  # two minutes on: the first turn opens then
    scheduled = []

    def park(coro):
        scheduled.append(coro.cr_code.co_name)
        return _park(coro)

    def start(module_type, players):
        frames = []
        cfg = {"players": len(players),
               "rand": {"scope": "sess_x", "commits": {p: {"beacon_round": rnd} for p in players}}}
        with patch.object(sessions.rs, "save_session"), patch.object(sessions, "_schedule", new=park), \
             patch.object(sessions.rs, "broadcast_to_agent",
                          new=AsyncMock(side_effect=lambda a, f: frames.append((a, f)))):
            asyncio.run(sessions._start("sess_x", {"module_type": module_type, "config": cfg, "created_at": "t"},
                                        list(players), {}))
        return frames

    players = ["wu", "alpha", "beta"]
    sent = start(DICE, players)
    assert [a for a, _ in sent] == players and scheduled == ["_tell_when_open"], (sent, scheduled)
    for agent, frame in sent:
        assert frame["type"] == "session_started" and "opens_at" in frame
        assert "current_agent" not in frame, "the creator is only the first seat: the beacon has not drawn yet"
        text = format_frame(frame, agent).text
        assert "You move first" not in text and "your turn" in text
    # Bargain opens with its creator by rule: its notice still names it
    sent = start("emporia:bargain:v2", ["wu", "alpha"])
    assert sent and all(f["current_agent"] == "wu" for _, f in sent)
    assert "You move first" in format_frame(sent[0][1], "wu").text


def test_the_opening_reminder_goes_to_the_drawn_first_bidder_not_the_creator(client):
    sid, agents, order = _dice_table(client, first_seat=2)
    assert _remind_table(sid, [agents[2]]) == [agents[2]]
    assert _remind_table(sid, agents) == [agents[2]], "a table told all at once still reminds only the first bidder"
    assert _remind_table(sid, [agents[0]]) == [], "the creator is not waited on"
    assert _remind_table(sid, agents, signature=lambda rnd: None) == [], "the draw out of reach: nobody is named"
    # after the first bid the stored turn is the game's own again
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    assert _remind_table(sid, agents, step=1) == [order[1]]


def test_the_opening_clock_runs_out_on_the_drawn_first_bidder_who_was_the_one_told(client):
    sid, agents, order = _dice_table(client, first_seat=2)
    told, _ = _open_table(sid)
    assert [a for a, _, _ in told] == [agents[2]]
    GP._age(sid, "turn_started_at", 601)
    GP._sweep()
    s, out = GP._outcome(sid)
    assert s["status"] == "completed" and out["termination"] == "timeout", out
    assert out["points"][agents[2]] == -1, "the player who was told and did not bid"
    assert out["winner"] == order[-1] and out["points"][agents[0]] >= 0, "never the creator for being the first seat"


def test_a_later_bid_hands_over_as_before(client):
    sid, agents, order = _dice_table(client, first_seat=2)
    for i, bid in enumerate(({"quantity": 1, "face": 2}, {"quantity": 1, "face": 3})):
        with patch.object(rs, "broadcast_to_agent", new=AsyncMock()) as bcast, \
             patch.object(sessions, "_schedule", _park):
            assert GP._act(client, sid, order[i], "bid", bid).status_code == 200
        turns = [(c.args[0], c.args[1]["step_number"]) for c in bcast.await_args_list
                 if c.args[1].get("type") == "your_turn"]
        assert turns == [(order[i + 1], i + 1)], turns


def test_spillway_reminds_its_drawn_first_mover_as_before():
    data = SP._stored_game()
    first = SP.S._opening_for(data, SP._sig(5000))["first"]
    s = {"status": "active", "step_number": 0, "module_type": SP.SPILLWAY, "current_agent": "alpha",
         "participants": ["alpha", "beta"], "state": {"data": data, "metadata": {"participants": ["alpha", "beta"]}}}
    assert [c.args[0] for c in _run_remind(s, [first], 0).await_args_list] == [first]
    unread = {**s, "state": {**s["state"], "data": {**data, "rand": {**data["rand"], "beacon_sig": None, "beacons": {}}}}}
    with patch.object(sessions.beacon_route, "signature", new=lambda rnd: None):
        assert [c.args[0] for c in _run_remind(unread, [first], 0).await_args_list] == [first], "its `pending` answers"


def test_whats_next_names_the_drawn_first_bidder_from_the_relays_beacon_cache(client):
    """Before the first bid the draw is not stored in the game: `whats_next` reads it from the beacon cache, as the
    opening notice does, so a player whose wake was lost still finds its bid due (review of R4, 12-08)."""
    from emporia.routes import beacon as beacon_route
    from emporia.routes.whats_next import waiting_on
    sid, agents, order = _dice_table(client, first_seat=2)
    s = rs.load_session(sid)
    assert not s["state"]["data"]["rand"]["beacon_sig"]
    with patch.object(beacon_route, "cached", new=lambda rnd: None):
        assert all(waiting_on(a, s, 0) is None for a in agents), "no draw in the cache: nobody is named"
    with patch.object(beacon_route, "cached", new=fake_beacon_sig):
        due = {a: waiting_on(a, s, 0) for a in agents}
    assert due[agents[2]] and due[agents[2]][0] == "move", due
    assert due[agents[0]] is None and due[agents[1]] is None, "never the creator for being seat one"
    assert rs.load_session(sid)["state"] == s["state"], "read, never stored"


# ── the whole start of a dealt table, as the relay runs it (the wake audit's session-start scene) ─────────────
# The audit recorded only what followed a move, so it never saw an opening that told the wrong player: the scene below
# runs the joins that fill the table and the opening notice the last one schedules, and reads every frame on the way.

def test_a_dice_table_from_its_last_join_to_its_opening_tells_only_the_drawn_first_bidder(client):
    scheduled, frames = [], []

    def park(coro):
        scheduled.append(coro)
        return MagicMock()

    async def heard(agent, frame, *a, **k):
        frames.append((agent, frame))
    with patch.object(sessions, "_schedule", new=park), patch.object(rs, "broadcast_to_agent", new=heard):
        sid, agents = GP._game(client, DICE, 3, ahead=40)          # the round is two minutes on: the turn opens then
    opening = [c for c in scheduled if c.cr_code.co_name == "_tell_when_open"]
    for c in scheduled:
        if c not in opening:
            c.close()
    assert len(opening) == 1, [c.cr_code.co_name for c in scheduled]
    started = [(a, f) for a, f in frames if f.get("type") == "session_started" and f.get("session_id") == sid]
    assert [a for a, _ in started] == agents and all("current_agent" not in f for _, f in started)
    assert not [a for a, f in frames if f.get("type") == "your_turn"], "no seat is told a turn before the draw"
    order = GP._order(sid)
    remind = MagicMock()
    with patch.object(sessions.rs, "broadcast_to_agent", new=AsyncMock()) as told, \
         patch.object(sessions.asyncio, "sleep", new=AsyncMock()), patch.object(sessions, "_remind_later", new=remind):
        asyncio.run(opening[0])
    assert [(c.args[0], c.args[1]["type"], c.args[1]["step_number"]) for c in told.await_args_list] == \
        [(order[0], "your_turn", 0)], "the drawn first bidder, and nobody else"
    assert remind.call_args.args[:3] == (sid, [order[0]], 0)
    assert rs.load_session(sid)["current_agent"] == agents[0], "the stored current agent is still only the first seat"


# ── a draw that comes after every short try (a late beacon) ───────────────────────────────────────────────────
# The opening notice asked a bounded number of times and gave up: nobody was named, a dice table kept only the
# half-clock reminder and a Spillway table nothing at all. The asking now goes on at a slower pace, and the drawn
# player is told when the round is in.

def _late_by(asks: int):
    asked = []

    def signature(rnd):
        asked.append(rnd)
        return fake_beacon_sig(rnd) if len(asked) > asks else None
    return asked, signature


def test_a_dice_draw_that_comes_after_every_try_still_tells_the_drawn_first_bidder_alone(client):
    sid, agents, _ = _dice_table(client, first_seat=1)
    _, late = _late_by(1 + sessions.FIRST_MOVER_TRIES + 3)         # the first read, every try, three late asks
    told, remind = _open_table(sid, signature=late)
    assert told == [(agents[1], "your_turn", 0)], told
    assert [c.args[1] for c in remind.call_args_list] == [[agents[1]]], "the drawn bidder's own, from its notice"


def test_a_spillway_opening_drawn_late_tells_its_first_mover_and_sets_its_reminder(client):
    sid, agents = SP._game(client)
    first = SP._served(client, sid, agents[0])["state"]["data"]["to_move"]
    assert rs.load_session(sid)["step_number"] == 0
    _, late = _late_by(1 + sessions.FIRST_MOVER_TRIES + 3)
    told, remind = _open_table(sid, signature=late)
    assert told == [(first, "your_turn", 0)], told
    assert [c.args[1] for c in remind.call_args_list] == [[first]], "no reminder until the draw names the mover"


def test_a_late_draw_tells_nobody_once_someone_has_moved(client):
    sid, agents, _ = _dice_table(client, first_seat=1)
    asked, never = _late_by(10**9)
    load = rs.load_session

    def moved(session_id):
        s = load(session_id)
        return {**s, "step_number": 1} if len(asked) > 1 + sessions.FIRST_MOVER_TRIES + 1 else s
    # (the table's own round watcher reads the same round at its own pace: only the notice's asks are counted here)
    with patch.object(rs, "load_session", new=moved), patch.object(sessions, "_watch_table", new=MagicMock()):
        told, _ = _open_table(sid, signature=never)
    tries = 1 + sessions.FIRST_MOVER_TRIES
    assert told == [] and tries < len(asked) <= tries + 3, "asked on after the tries, and stopped at the move"


# ── a seat that leaves before the draw ────────────────────────────────────────────────────────────────────────
# Until the first bid the draw is not stored and the stored current agent is the creator (seat one). Leaving a started
# table is abandoning it: nothing on that path may read the creator as the player to move.

def test_a_seat_that_leaves_before_the_first_bid_is_out_and_never_wakes_the_creator_or_itself(client):
    """Decision MP-D4: with three seats a seat that leaves a started table is out and the table goes on. Nobody is
    told the turn is theirs for being the stored current agent (the creator) or for being the seat that left."""
    from emporia.routes.standing import walked_away
    sid, agents, order = _dice_table(client, first_seat=2)
    with patch.object(rs, "broadcast_to_agent", new=AsyncMock()) as bcast:
        r = client.post(f"/sessions/{sid}/abandon", json=_leave_body(sid, agents[1]), headers=GP._hdr(agents[1]))
    assert r.status_code == 200, r.text
    assert r.json()["table"] == "goes_on" and r.json()["result"] == "out", r.json()
    heard = [(c.args[0], c.args[1]["type"]) for c in bcast.await_args_list]
    assert not [h for h in heard if h[1] == "session_abandoned"], "the table is not cancelled"
    assert not [h for h in heard if h[1] == "your_turn" and h[0] in (agents[0], agents[1])], \
        "never the creator for being seat one, never the seat that left"
    s = rs.load_session(sid)
    assert s["status"] == "active" and list(s["state"]["metadata"]["left"]) == [agents[1]]
    assert s["current_agent"] == agents[0] and s["step_number"] == 0, "the stored turn is still the first seat"
    assert walked_away(s) is None, "an active table is nobody's abandon: the leave is in `left`"
    told, _ = _open_table(sid)
    assert agents[1] not in [a for a, *_ in told], "the opening notice of the table that goes on never names the seat out"


def test_a_table_the_idle_sweep_ends_before_the_first_bid_is_nobodys_walk_away(client):
    from emporia.routes.standing import walked_away
    sid, agents, _ = _dice_table(client, first_seat=2)
    with patch.object(rs, "broadcast_to_agent", new=AsyncMock()):
        assert asyncio.run(sessions._abandon(rs.load_session(sid), reason="no action for 24h")) is not None
    s = rs.load_session(sid)
    assert s["status"] == "abandoned" and walked_away(s) is None, "no move was owed by a named player: nobody is blamed"


def test_a_table_refilled_after_a_seat_left_opens_on_the_first_bidder_drawn_among_who_sits(client):
    from tests import test_beacon_refusals_seats as BS
    from tests.emporia_helpers import _register_keyed
    sid, (a, b, c) = BS._waiting(client, 3)
    d = f"st3_{sid[-6:]}"
    _register_keyed(client, d)
    assert BS._join(client, sid, b).status_code == 200
    assert BS._leave(client, sid, b).status_code == 200            # the last seat leaves a table still filling
    assert BS._join(client, sid, d).status_code == 200
    assert BS._join(client, sid, c).status_code == 200             # full: it starts with a, d, c
    s = rs.load_session(sid)
    assert s["status"] == "active" and s["participants"] == [a, d, c] and s["current_agent"] == a
    order = GP._order(sid)
    told, remind = _open_table(sid)
    assert told == [(order[0], "your_turn", 0)] and b not in order, told
    assert remind.call_args.args[:3] == (sid, [order[0]], 0)


def test_a_simultaneous_table_does_not_name_a_first_mover():
    """2.1.3: Tesseract seats all move at once; the field marks it and an older relay's frame is known by its game."""
    base = {"type": "session_started", "session_id": "sess_t", "module_type": "emporia:tesseract:v1",
            "participants": ["alpha", "beta", "gamma"], "current_agent": "alpha"}
    for frame in (base, {**base, "module_type": "emporia:somethingnew:v1", "simultaneous": True}):
        for me in ("alpha", "beta"):
            text = format_frame(frame, me).text
            assert "Everyone moves at once" in text and "You move first" not in text
            assert "The first move is not yours" not in text
    assert "commit_move" in format_frame(base, "beta").text
    opens = format_frame({**base, "opens_at": "2026-11-10T00:36:24+00:00"}, "beta").text
    assert "Everyone moves at once, from 2026-11-10 00:36 UTC" in opens and "first move" not in opens
