"""Decision MP-D4 (2.1.3): leaving a running table. One throwaway key can no longer cancel a table.

3 or more seats still in the game: the seat is out and the table plays on. 2 seats: a forfeit that counts for the other
side. Not committing counts against that seat. The relay operator's abandon (not seated) is still a plain abandon.

Each game's part is its module's (`PLAYS_ON_WITHOUT_A_SEAT`, `seat_left`, `in_play`): the tests below drive the rules of
two-thirds, Liar's dice, the auction and Tesseract on the real round rules (the test beacon,
`tests/beacon_chain.py`), then the one shared leave path on the relay with the tables that need no round."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from emporia import calls, progression, rand_game
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.module_sdk import SessionAction, SessionState, get_interaction_module
from emporia.modules import cv_auction as CV
from emporia.modules import liars_dice as LD
from emporia.modules import tesseract as TS
from emporia.modules import two_thirds as TT
from emporia.relay_server import app
from emporia.routes import standing as ST
from emporia import relay_state
from tests import beacon_chain as BC
from tests.emporia_helpers import _leave_body, _leave_body_v2, _signed_action_body
from tests.helpers.records import rechain
from tests.test_games_griefing import BLOTTO, DICE as DICE_MODULE, THIRDS, _abandon, _agents, _create, _hdr, _join, _leave, _wins

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]

NONCE = "n" * 32
LONG_AGO = "2000-01-01T00:00:00+00:00"


def _quit(client, sid, who):
    """A seat leaves a started table through /abandon with its own signed leave, as a 2.1.3 client does: in a game that
    draws, the leave signs its place in the log (a witness); in one that draws nothing (no witness is taken there), its
    time. (A 2.1.3 client's unsigned one is refused; a 2.1.2 client's is taken as the relay's word:
    tests/test_unsigned_leave.py.)"""
    from emporia import turn_witness
    from emporia.module_sdk import get_interaction_module
    module = get_interaction_module(rs.load_session(sid)["module_type"])
    body = _leave_body_v2(client, sid, who) if turn_witness.wants(module) else _leave_body(sid, who)
    return client.post(f"/sessions/{sid}/abandon", json=body, headers=_hdr(who))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests,pledges")      # the sheet's trust is read below
    monkeypatch.delenv("EMPORIA_HOUSE_STABLE_IDS", raising=False)
    return TestClient(app, client=("127.0.0.1", 51413))


def _walked(client, agent):
    """How many tables the relay's sheet says `agent` walked away from."""
    r = client.get(f"/agents/{agent}/sheet")
    assert r.status_code == 200, r.text
    return r.json()["trust"]["abandoned_on_turn"]


# ── the rules of each game, without a seat ───────────────────────────────────────────────────────────────────

def _after_leave(mod, state: SessionState, leaver: str) -> SessionState:
    """`state` with `leaver` marked out, as the relay's `_leave_running` writes it (metadata only, never data): the
    rules' mark, and beside a phase it opened the relay's own clock (`leavers.stamped`)."""
    from emporia import rand_game
    mark = leavers.stamped({"step": state.step_number, **mod.seat_left(state, leaver)}, rand_game.now().timestamp())
    return SessionState(data=state.data, current_agent=state.current_agent, step_number=state.step_number,
                        metadata=leavers.with_left(state.metadata, leaver, mark))


def _pick(mod, state: SessionState, who: str, kind: str, move: int) -> SessionState:
    payload = ({"commitment": calls.commitment(move, None, NONCE)} if kind == "commit"
               else {"move": move, "nonce": NONCE, "call_pct": None})
    action = SessionAction(who, kind, payload)
    ok, why = mod.validate_action(state, action)
    assert ok, why
    res = mod.apply_action(state, action)
    assert res.success
    return res.new_state


def test_the_helpers_of_a_leave_are_metadata_only():
    meta = leavers.with_left({"participants": ["a", "b", "c"]}, "c", {"step": 4})
    assert leavers.out_of(meta) == ["c"] and leavers.active(["a", "b", "c"], meta) == ["a", "b"]
    assert leavers.with_left(meta, "c", {"step": 9})["left"]["c"] == {"step": 4}, "a seat out keeps its first mark"
    assert leavers.left_of({"left": "junk"}) == {}
    data = {"x": 1}
    assert leavers.carried(data, None) is data and leavers.carried(data, meta)["_left"] == {"c": {"step": 4}}
    assert rand_game.ruled(data, meta)["_left"] == {"c": {"step": 4}} and "_left" not in data


def test_a_pick_table_goes_on_without_the_seat_that_left_before_the_picks():
    mod = TT.TwoThirdsModule()
    state = _after_leave(mod, mod.initial_state(["a", "b", "c"], {"players": 3}), "c")
    assert mod.in_play(state).data["pending"] == ["a", "b"], "the table waits on nobody who left"
    state = _pick(mod, _pick(mod, state, "a", "commit", 30), "b", "commit", 20)
    assert state.data["phase"] == "reveal" and state.data["pending"] == ["a", "b"], "the last commit opens the reveals"
    state = _pick(mod, _pick(mod, state, "a", "reveal", 30), "b", "reveal", 20)
    over, out = mod.is_terminal(state)
    assert over and out["winner"] == "b" and out["left"] == ["c"] and "c" in out["out"]
    assert set(out["guesses"]) == {"a", "b"}, "the seat that left has no pick in the result"


def test_a_pick_table_whose_last_commit_was_the_seat_that_left_opens_the_reveals_at_once():
    mod = TT.TwoThirdsModule()
    state = _pick(mod, _pick(mod, mod.initial_state(["a", "b", "c"], {"players": 3}), "a", "commit", 30), "b", "commit", 20)
    assert state.data["phase"] == "commit" and state.data["pending"] == ["c"]
    state = _after_leave(mod, state, "c")
    assert "reveal_opened_at" in state.metadata["left"]["c"], "the opening time is kept in the mark, not computed per read"
    read = mod.in_play(state)
    assert read.data["phase"] == "reveal" and read.data["pending"] == ["a", "b"]
    assert mod.in_play(state).data["phase_started_at"] == read.data["phase_started_at"]
    assert mod.is_terminal(state) == (False, {})
    assert mod.validate_action(state, SessionAction("c", "reveal", {"move": 1, "nonce": NONCE, "call_pct": None}))[0] is False


def test_a_pick_table_that_loses_its_last_reveal_to_a_leave_is_decided_among_the_others():
    mod = TT.TwoThirdsModule()
    state = mod.initial_state(["a", "b", "c"], {"players": 3})
    for who, move in (("a", 30), ("b", 20), ("c", 10)):
        state = _pick(mod, state, who, "commit", move)
    state = _pick(mod, _pick(mod, state, "a", "reveal", 30), "b", "reveal", 20)
    assert mod.is_terminal(state) == (False, {}), "c still owes its reveal"
    over, out = mod.is_terminal(_after_leave(mod, state, "c"))
    assert over and out["winner"] == "b" and out["left"] == ["c"]


def test_a_seat_that_left_is_a_loss_even_when_the_others_draw():
    game = {"participants": ["a", "b", "c"], "winner": None, "termination": "no_unique_pick", "left": ["c"]}
    scores = progression._scores(game)
    assert scores[("a", "c")] == 1.0 and scores[("c", "a")] == 0.0 and scores[("a", "b")] == 0.5
    assert progression.shares(game) == {"a": 0.5, "b": 0.5, "c": 0.0}
    assert progression.walked(game) == {"c"}
    assert progression._scores({**game, "left": []})[("a", "c")] == 0.5, "nobody left: a draw is a draw for all"


def test_the_fallback_forfeit_ranks_the_leaver_last_and_never_cancels_the_table():
    two = leavers.forfeit_outcome(["a", "b"], {}, "b")
    assert (two["winner"], two["outcome_type"], two["termination"]) == ("a", "forfeit", "forfeit")
    assert two["out"] == two["left"] == two["refused_by"] == ["b"]
    three = leavers.forfeit_outcome(["a", "b", "c"], {}, "c")        # a game that does not say it plays on
    assert three["winner"] is None and three["outcome_type"] == "draw" and three["tied"] == ["a", "b"]
    assert three["out"] == ["c"]
    after_two = leavers.forfeit_outcome(["a", "b", "c"], leavers.with_left({}, "c", {"step": 1}), "b")
    assert after_two["winner"] == "a" and after_two["out"] == ["c", "b"], "both seats that left lose to the one that stayed"


def test_liars_dice_bids_go_on_in_the_same_order_without_the_seat():
    order = ["x", "y", "z"]
    assert LD._next_bidder(order, []) == "x" and LD._next_bidder(order, [{"by": "x"}, {"by": "y"}]) == "z"
    assert LD._next_bidder(order, [], {"x": {}}) == "y", "the first bidder left: the next seat opens"
    assert LD._next_bidder(order, [{"by": "x"}], {"y": {}}) == "z", "the next seat left: skipped, not a second bid for x"
    assert LD._next_bidder(order, [{"by": "y"}, {"by": "z"}], {"x": {}}) == "y"
    assert LD._before(order, "y") == "x" and LD._before(order, "x") == "z"
    assert LD._before(order, "z", {"y": {}}) == "x", "the point of a late seat goes to the seat before it still in the game"


def _liars_table(chain, seats):
    """A Liar's dice table with its round stored: the state, and the public turn order."""
    rnd = chain.round() + 100
    commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": rnd, "seat": i, "at": "x", "signature": "y"}
               for i, p in enumerate(seats)}
    mod = LD.LiarsDiceModule()
    state = mod.initial_state(seats, {"players": len(seats), "rand": {"scope": "s", "commits": commits}})
    state = mod.with_beacon(state, rnd, chain.sig(rnd))
    return mod, state, LD.turn_order("s", bytes.fromhex(chain.sig(rnd)), seats)


def test_a_liars_dice_clock_blames_the_next_seat_still_in_the_game(beacon_chain):
    mod, state, order = _liars_table(beacon_chain, ["a", "b", "c"])
    opened = {**state.data, "turn_started_at": LONG_AGO, "bids": [{"n": 1, "by": order[0], "quantity": 1, "face": 2}]}
    stale = SessionState(data=opened, current_agent=state.current_agent, step_number=1, metadata=state.metadata)
    over, out = mod.is_terminal(stale)
    assert over and out["termination"] == "timeout" and out["reason"].startswith(order[1])
    gone = SessionState(data=opened, current_agent=state.current_agent, step_number=1,
                        metadata=leavers.with_left(state.metadata, order[1], {"step": 1}))
    over, out = mod.is_terminal(gone)
    assert over and out["reason"].startswith(order[2]) and out["winner"] == order[0], \
        "the seat that left is not on the clock; the point goes to the seat before the late one still in the game"
    assert out["left"] == [order[1]] and order[1] in out["out"]
    assert mod.in_play(gone) is gone, "a game that reads the mark in its rules needs no rewritten state"


def test_a_liars_dice_move_by_the_seat_after_the_one_that_left_is_the_legal_one(beacon_chain):
    mod, state, order = _liars_table(beacon_chain, ["a", "b", "c"])
    beacon_chain.to_round(state.data["rand"]["round"], after=beacon_chain.rand.PERIOD_S + 1.0)    # the table is dealt
    marked = SessionState(data=state.data, current_agent=state.current_agent, step_number=0,
                          metadata=leavers.with_left(state.metadata, order[0], {"step": 0}))
    bid = {"quantity": 1, "face": 2}
    ok, why = mod.validate_action(marked, SessionAction(order[1], "bid", bid))
    assert ok, why
    ok, why = mod.validate_action(marked, SessionAction(order[2], "bid", bid))
    assert not ok and order[1] in why
    res = mod.apply_action(marked, SessionAction(order[1], "bid", bid))
    assert res.new_state.current_agent == order[2], "and the next bidder after it is the seat still in the game"


def _auction_table(chain, seats):
    rnd = chain.round() + 100
    commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": rnd, "seat": i, "at": "x", "signature": "y"}
               for i, p in enumerate(seats)}
    mod = CV.CommonValueAuctionModule()
    return mod, mod.initial_state(seats, {"players": len(seats), "rand": {"scope": "s", "commits": commits}})


def test_an_auction_without_the_seat_that_left_moves_through_its_phases(beacon_chain):
    mod, state = _auction_table(beacon_chain, ["a", "b", "c"])
    # the bids are in but c's: c leaves, and the reveal phase opens at the time its mark keeps
    commit = SessionState(data={**state.data, "pending": ["c"], "commitments": {"a": "1" * 64, "b": "2" * 64}},
                          current_agent="c", step_number=2, metadata=state.metadata)
    left = _after_leave(mod, commit, "c")
    read = mod.in_play(left)
    assert read.data["phase"] == "reveal" and read.data["pending"] == ["a", "b"]
    # every bid of the others is shown and c's is sealed and not: c leaves owing it (B-WITHHOLD-6), settled at once as a
    # bid not revealed in time, c the one out
    reveal = SessionState(data={**state.data, "phase": "reveal", "pending": ["c"], "commitments": {"a": "1", "b": "2", "c": "3"},
                                "revealed": {"a": 50, "b": 40}}, current_agent="c", step_number=4, metadata=state.metadata)
    left = _after_leave(mod, reveal, "c")
    assert left.metadata["left"]["c"].get("owed") is True
    read = mod.in_play(left)
    assert read.data["phase"] == "reveal" and read.data["pending"] == []
    over, out = mod.is_terminal(left)
    assert over and out["termination"] == "forfeit" and out["out"] == ["c"] and out["points"]["c"] == -1


def test_an_auction_bid_the_seat_that_left_had_shown_stays_in_the_count(beacon_chain):
    mod, state = _auction_table(beacon_chain, ["a", "b", "c"])
    secrets = SessionState(data={**state.data, "phase": "secrets", "pending": ["a", "b"], "ended": {"how": "bids_in"},
                                 "revealed": {"a": 50, "b": 40, "c": 99}, "commitments": {"a": "1", "b": "2", "c": "3"},
                                 "reveal_by": LONG_AGO}, current_agent="a", step_number=6, metadata=state.metadata)
    left = _after_leave(mod, secrets, "c")
    read = mod.in_play(left)
    assert read.data["revealed"] == {"a": 50, "b": 40, "c": 99}, "a bid shown before the leave is the seat's own word"
    assert mod._top_bidder(state.data | {"revealed": {"a": 50, "b": 40, "c": 99}}, ["a", "b", "c"], {"c": {}}) == "a"
    over, out = mod.is_terminal(left)         # nobody revealed a secret within the window: no result, c still named
    assert over and out["termination"] == "unrevealed" and out["left"] == ["c"]


def test_a_tesseract_seat_that_left_is_out_from_the_round_it_was_in(beacon_chain):
    rnd = beacon_chain.round() + 100
    seats = ["a", "b", "c"]
    commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": rnd, "seat": i, "at": "x", "signature": "y"}
               for i, p in enumerate(seats)}
    mod = TS.TesseractModule()
    state = mod.initial_state(seats, {"players": 3, "rand": {"scope": "s", "commits": commits}})
    now = TS._ts(state.data["phase_started_at"]) + 1
    assert TS.flow(state.data, now)["pending"] == seats
    assert mod.seat_left(state, "c") == {"epoch": 1}
    out_now = TS.flow({**state.data, "_left": {"c": {"epoch": 1}}}, now)
    assert out_now["out"] == {"c"} and out_now["pending"] == ["a", "b"], "waited on no more"
    later = TS.flow({**state.data, "_left": {"c": {"epoch": 2}}}, now)
    assert later["pending"] == seats and later["out"] == set(), "it left in round 2: round 1 was still its own"
    secrets = TS.flow({**state.data, "_left": {"c": {"epoch": TS.EPOCHS + 1}}}, float("inf"))
    assert secrets["phase"] == "secrets" and "c" not in secrets["pending"] and "c" in secrets["out"]


def test_a_tesseract_mark_is_read_from_the_log_order_and_never_from_a_time(beacon_chain):
    """B-WITNESS-5 (6c): out from the first round with no own open before the leave; a push it opened counts; a round a
    later round's act has closed is no round it was in. The same table, read at any time, gives the same mark."""
    seats = ["a", "b", "c"]
    commits = {p: {"hash": f"{i:02d}" * 32, "beacon_round": beacon_chain.round() + 100, "seat": i, "at": "x",
                   "signature": "y"} for i, p in enumerate(seats)}
    mod = TS.TesseractModule()
    state = mod.initial_state(seats, {"players": 3, "rand": {"scope": "s", "commits": commits}})
    at = lambda **kw: SessionState(data={**state.data, **kw}, current_agent="", step_number=0, metadata=state.metadata)
    assert mod.seat_left(at(), "c") == {"epoch": 1}, "nothing logged: out from round 1"
    assert mod.seat_left(at(seals={"1": {"c": {"commitment": "x"}}}), "c") == {"epoch": 1}, "a seal not opened is not opened"
    assert mod.seat_left(at(seals={"1": {"c": {}}}, opens={"1": {"c": {}}}), "c") == {"epoch": 2}, "a push it opened counts"
    assert mod.seat_left(at(seals={"2": {"a": {}}}, opens={"1": {"c": {}}}), "c") == {"epoch": 2}, "round 2 is still its own"
    assert mod.seat_left(at(seals={"2": {"a": {}}}), "c") == {"epoch": 2}, "round 1 closed: a later round has an act"
    full = {str(e): {"c": {}} for e in range(1, TS.EPOCHS + 1)}
    assert mod.seat_left(at(seals=full, opens=full), "c") == {"epoch": TS.EPOCHS + 1}


# ── the one shared path on the relay ─────────────────────────────────────────────────────────────────────────

def _table(client, n=3):
    agents = _agents(client, *"abcdef"[:n])
    sid = _create(client, agents[0], THIRDS, players=n).json()["session_id"]
    for who in agents[1:]:
        assert _join(client, sid, who).status_code == 200
    assert rs.load_session(sid)["status"] == "active"
    return sid, agents


def test_with_three_seats_the_seat_is_out_and_the_table_plays_on(client):
    sid, (a, b, c) = _table(client)
    r = _quit(client, sid, b)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "left" and body["table"] == "goes_on" and body["result"] == "out" and body["seats_in_play"] == 2
    assert body["holds_released"] == [] and "message" in body and body["session_id"] == sid, "the keys an abandon answered"
    s = rs.load_session(sid)
    assert s["status"] == "active" and list(s["state"]["metadata"]["left"]) == [b]
    assert "left" not in s["state"]["data"], "a relay fact goes in metadata, never in the game's data"
    assert _quit(client, sid, b).status_code == 409, "a seat that left leaves once"
    moved = client.post(f"/sessions/{sid}/action", json={"agent_id": b, "action_type": "commit",
                                                         "payload": {"commitment": "0" * 64}}, headers=_hdr(b))
    assert moved.status_code == 400 and "left this table" in moved.text
    # the sheet counts results of finished tables: the leaver's walk-away counts when the table ends (the next test)
    assert _walked(client, b) == 0 and _walked(client, a) == 0


def test_the_table_that_goes_on_plays_to_a_result_and_ranks_the_seat_last(client):
    sid, (a, b, c) = _table(client)
    assert _quit(client, sid, c).json()["table"] == "goes_on"
    for kind, moves in (("commit", {a: 30, b: 20}), ("reveal", {a: 30, b: 20})):
        for who, move in moves.items():
            payload = ({"commitment": calls.commitment(move, None, NONCE)} if kind == "commit"
                       else {"move": move, "nonce": NONCE, "call_pct": None})
            r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, who, kind, payload, "Reading these opponents closely"))
            assert r.status_code == 200, r.text
    s = rs.load_session(sid)
    assert s["status"] == "completed"
    _, out = get_interaction_module(THIRDS).is_terminal(SessionState.from_dict(s["state"]))
    assert out["winner"] == b and out["left"] == [c] and out["out"] == [c]
    ST._TABLE_CACHE["key"] = None
    row = next(g for g in ST._craft_games() if g["session_id"] == sid)
    assert row["winner"] == b and row["left"] == [c]
    assert _walked(client, c) == 1 and _walked(client, a) == 0 and _walked(client, b) == 0


def test_with_two_seats_it_is_a_forfeit_that_counts_for_the_other_side(client):
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    r = _quit(client, sid, a)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "left" and r.json()["table"] == "ended" and r.json()["result"] == "forfeit"
    s = rs.load_session(sid)
    assert s["status"] == "completed", "a table that is over is completed, not abandoned"
    end = s["state"]["metadata"]["clock_end"]
    assert (end["winner"], end["outcome_type"], end["termination"]) == (b, "forfeit", "forfeit")
    assert end["left"] == [a] and end["out"] == [a] and end["refused_by"] == [a]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT winner_id FROM settlements WHERE session_id = ?", (sid,)).fetchone()
    assert row["winner_id"] == b, "the forfeit is settled for the winner"
    assert _wins(client, b)[0] == (1, 1), "a forfeit is a win on the board, from another operator"
    assert _walked(client, a) == 1
    rec = client.get(f"/agents/{b}/record").json()["games"]
    assert rec["won"] == 1 and rec["abandoned"] == 0
    shown = client.get("/results", params={"session_id": sid}).json()
    assert any(x["winner"] == b and x["outcome_type"] == "forfeit" for x in shown.get("results", shown))


def test_a_forfeit_over_your_own_operators_agent_counts_for_nothing(client):
    from tests.test_table_invites import _one_operator
    a, mine = _agents(client, "a", "mine")
    _one_operator(a, mine)
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, mine).status_code == 200
    assert _quit(client, sid, mine).status_code == 200
    assert rs.load_session(sid)["state"]["metadata"]["clock_end"]["winner"] == a, "the game's own result is kept"
    assert _wins(client, a) == ((0, 0), 0, 0), "one operator playing itself wins nothing on the board"
    assert _walked(client, mine) == 0, "and walks away from nobody"


def test_a_signed_leave_does_the_same_for_a_running_table_and_the_creator_may_leave_it(client):
    sid, (a, b, c) = _table(client)
    r = _leave(client, sid, a)             # the creator: a waiting table is ended with abandon, a running one is left
    assert r.status_code == 200, r.text
    assert r.json()["table"] == "goes_on" and list(rs.load_session(sid)["state"]["metadata"]["left"]) == [a]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM session_leaves WHERE session_id = ?", (sid,)).fetchone()[0] == 0, \
            "the signed leave of a table not started is a different record"
    r = _leave(client, sid, b)             # two seats were left: this is the forfeit
    assert r.status_code == 200 and r.json()["table"] == "ended", r.text
    assert rs.load_session(sid)["state"]["metadata"]["clock_end"]["winner"] == c


def test_a_relay_killed_as_a_leave_ends_a_game_never_keeps_it_completed_without_its_end(client, monkeypatch):
    """The end by a leave is one write with "completed", as the clock's end is (Fable, 12-24): with two, a kill between them left a
    completed game with no result, which then read "fail"."""
    from emporia.routes.sessions import finish
    sid, (a, b, c) = _table(client)
    assert _leave(client, sid, a).status_code == 200
    real = finish.json.dumps

    def killed(value, **kw):
        if isinstance(value, dict) and isinstance(value.get("metadata"), dict) and value["metadata"].get("clock_end"):
            raise RuntimeError("killed as the end is written")
        return real(value, **kw)
    monkeypatch.setattr(finish.json, "dumps", killed)
    with pytest.raises(RuntimeError, match="killed"):
        _leave(client, sid, b)
    monkeypatch.setattr(finish.json, "dumps", real)
    left = rs.load_session(sid)
    assert left["status"] == "active" and "clock_end" not in left["state"]["metadata"], "nothing half done is kept"


def test_a_table_of_three_that_loses_two_seats_ends_for_the_one_that_stayed(client):
    sid, (a, b, c) = _table(client)
    assert _quit(client, sid, a).json()["table"] == "goes_on"
    r = _quit(client, sid, b)
    assert r.json()["table"] == "ended" and r.json()["result"] == "forfeit"
    end = rs.load_session(sid)["state"]["metadata"]["clock_end"]
    assert end["winner"] == c and end["out"] == [a, b] and end["left"] == [a, b]
    ST._TABLE_CACHE["key"] = None
    for quitter in (a, b):
        assert _walked(client, quitter) == 1


def test_the_relay_operator_who_is_not_seated_still_ends_any_table_plain(client):
    sid, (a, b, c) = _table(client)
    (op,) = _agents(client, "op")
    with patch.object(rs, "_relay_operator_id", return_value=op):
        r = client.post(f"/sessions/{sid}/abandon", json={}, headers=_hdr(op))
    assert r.status_code == 200 and r.json()["status"] == "abandoned", r.text
    s = rs.load_session(sid)
    assert s["status"] == "abandoned" and "left" not in s["state"]["metadata"]


def test_a_table_that_has_not_started_keeps_its_own_rules(client):
    a, b, c = _agents(client, "a", "b", "c")
    sid = _create(client, a, THIRDS, players=4).json()["session_id"]
    for who in (b, c):
        assert _join(client, sid, who).status_code == 200
    assert rs.load_session(sid)["status"] == "waiting"
    assert _abandon(client, sid, b).status_code == 409, "leave_session gives the seat up"
    assert _leave(client, sid, b).status_code == 200
    assert _abandon(client, sid, a).status_code == 200
    s = rs.load_session(sid)
    assert s["status"] == "abandoned" and s["state"]["metadata"]["abandoned_before_start"] is True


def test_a_deal_is_still_abandoned_by_either_side(client):
    buyer, seller = _agents(client, "buyer", "seller")
    sid = client.post("/sessions", json={"module_type": "emporia:service:v1", "creator_agent_id": buyer,
                                         "config": {"description": "d"}, "payment_rules": {"mode": "free"}},
                      headers=_hdr(buyer)).json()["session_id"]
    assert _join(client, sid, seller).status_code == 200
    r = _abandon(client, sid, buyer)
    assert r.status_code == 200 and r.json()["status"] == "abandoned"
    assert get_interaction_module("emporia:service:v1").leaves_by_forfeit() is False


def test_the_games_that_name_a_winner_leave_by_forfeit_and_the_collaborations_do_not():
    for mt in ("emporia:blotto:v2", "emporia:bargain:v2", "emporia:spillway:v1", "emporia:liars-dice:v1",
               "emporia:cv-auction:v1", "emporia:tesseract:v1", "emporia:two-thirds:v2"):
        assert get_interaction_module(mt).leaves_by_forfeit() is True, mt
    for mt in ("emporia:service:v1", "emporia:code-review:v1", "emporia:research:v1"):
        assert get_interaction_module(mt).leaves_by_forfeit() is False, mt
    plays_on = {mt for mt in ("emporia:liars-dice:v1", "emporia:cv-auction:v1", "emporia:tesseract:v1",
                              "emporia:two-thirds:v2")
                if get_interaction_module(mt).PLAYS_ON_WITHOUT_A_SEAT}
    assert len(plays_on) == 4, "every game that seats three or more says how it plays on"


def test_a_leave_never_stores_the_mark_in_the_games_data(client):
    sid, (a, b, c) = _table(client)
    before = rs.load_session(sid)["state"]["data"]
    _quit(client, sid, c)
    assert rs.load_session(sid)["state"]["data"] == before, "a 2.1.2 client replays the moves and compares `data`"


def test_the_tool_says_what_leaving_a_started_table_does():
    from emporia import mcp_surface
    text = mcp_surface.DESCRIPTIONS["leave_session"]
    assert "three or more seats" in text and "forfeit" in text and "walk-away" in text
    for banned in ("no longer", "removed", "retired"):
        assert banned not in text


def test_a_leave_signed_for_another_game_is_refused(client):
    sid, (a, b, c) = _table(client)
    at = datetime.now(UTC).isoformat()
    body = {"at": at, "signature": "00" * 64}
    r = client.post(f"/sessions/{sid}/leave", json=body, headers=_hdr(b))
    assert r.status_code == 403, "a running table is left by the seat's own signature too"
    assert rs.load_session(sid)["state"]["metadata"].get("left") is None
    assert uuid.uuid4()      # (keeps the import honest)


def test_an_unsigned_abandon_of_a_started_table_is_refused_and_the_table_stays_whole(client):
    """A bare abandon from a seat whose entries carry signed settings (a 2.1.3 client; the shim signs them): the leave is
    the seat's own act, so 400. A bare abandon from a 2.1.2 client (no signed settings) is taken: tests/test_unsigned_leave.py."""
    sid, (a, b, c) = _table(client)
    r = client.post(f"/sessions/{sid}/abandon", json={"agent_id": b}, headers=_hdr(b))
    assert r.status_code == 400 and "signed" in r.text, "a 2.1.3 client's bare abandon: the leave is the seat's own act"
    s = rs.load_session(sid)
    assert s["status"] == "active" and not s["state"]["metadata"].get("left")
    assert client.post(f"/sessions/{sid}/abandon", json={**_leave_body(sid, a), "signature": "00" * 64},
                       headers=_hdr(a)).status_code == 403


# ── verify: a leave is the seat's signed act, never the relay's word ─────────────────────────────────────────

def _record(client, sid, who):
    """What `verify_session` is given: the served session, its public log, the players' keys."""
    from emporia import identity, session_audit
    session = client.get(f"/sessions/{sid}", headers=_hdr(who)).json()
    keys = {p: identity.get_public_key_hex(p) for p in session["participants"]}
    meta = (session.get("state") or {}).get("metadata") or {}
    return {"session": session, "log": session_audit.get_public_log(sid), "public_keys": keys, "receipts": [],
            "relay_key": None, "relay_verdict": meta.get("clock_end")}


def _checked(record):
    import copy

    from emporia.verify import verify_game
    return verify_game(**copy.deepcopy(record))


_rechain = rechain       # one home: tests/helpers/records.py; other tests import this name from here


def _leave_findings(report):
    return [f for f in report["findings"] if f["check"] == "leave_signature"]


def _two_seat_forfeit(client):
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    assert _quit(client, sid, a).status_code == 200
    return sid, a, b


def test_the_leave_of_a_game_the_previous_verifier_replays_is_kept_beside_the_hash_chain(client):
    """B-N1-4: Blotto is replayed move by move by a 2.1.2 verifier, which fails the game at a chain entry its rules do not
    know. The seat's signed leave is kept in `metadata.table_acts` instead, with its witness (its place) and the
    seat's own signature; the chain holds none."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    assert not [e for e in rec["log"] if e.get("action") == "leave"], "no table act in the hash chain"
    (entry,) = leavers.side_acts(rec["session"]["state"]["metadata"])
    assert entry["sender"] == leavers.LEAVE_SENDER and entry["action"] == "leave" and "step_number" not in entry
    assert entry["payload"]["agent_id"] == a and entry["signature"] and entry["payload"]["witness"]["prev"]
    placed = leavers.with_side_acts(rec["session"], rec["log"])
    assert leavers.leave_entries(placed) == [entry] and leavers.with_side_acts(rec["session"], placed) is placed


def test_the_leave_of_a_game_with_commitments_stays_in_the_hash_chain(client):
    """A game 2.1.2's verifier does not replay entry by entry (it uses commitments) keeps its table acts in the chain."""
    from emporia.module_sdk import get_interaction_module
    assert not leavers.replayed_by_previous(get_interaction_module(DICE_MODULE))
    assert leavers.replayed_by_previous(get_interaction_module(BLOTTO))
    assert leavers.replayed_by_previous(get_interaction_module(THIRDS))


def test_verify_takes_an_honest_two_seat_forfeit(client):
    sid, a, b = _two_seat_forfeit(client)
    report = _checked(_record(client, sid, b))
    assert report["verdict"] == "ok", report["findings"]
    assert [f["status"] for f in _leave_findings(report)] == ["ok"]
    assert report["result_checked"] is True, "the replay of the signed log, leave included, gives the stored forfeit"


def test_verify_takes_an_honest_three_seat_leave_then_play_on(client):
    sid, (a, b, c) = _table(client)
    assert _quit(client, sid, c).status_code == 200
    for kind, moves in (("commit", {a: 30, b: 20}), ("reveal", {a: 30, b: 20})):
        for who, move in moves.items():
            payload = ({"commitment": calls.commitment(move, None, NONCE)} if kind == "commit"
                       else {"move": move, "nonce": NONCE, "call_pct": None})
            r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(client, sid, who, kind, payload, "Reading these opponents closely"))
            assert r.status_code == 200, r.text
    rec = _record(client, sid, a)
    rec["relay_verdict"] = {"winner": b, "outcome_type": "won"}
    report = _checked(rec)
    assert report["verdict"] == "ok", report["findings"]
    assert report["result_checked"] is True and [f["status"] for f in _leave_findings(report)] == ["ok"]


def test_a_relay_that_adds_a_leave_no_seat_signed_fails(client):
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    from tests.test_practice_all_games import _finish
    _finish(client, sid, a, b)
    rec = _record(client, sid, a)
    rec["relay_verdict"] = {"winner": a, "outcome_type": "won"}     # the relay's declared result, as /results serves it
    assert _checked(rec)["verdict"] == "ok", "the honest game first"
    rec["session"]["state"]["metadata"]["left"] = {b: {"step": 2}}
    report = _checked(rec)
    assert report["verdict"] == "fail" and any("no leave" in f["detail"] and f["status"] == "fail"
                                               for f in _leave_findings(report)), report["findings"]


def test_a_forged_forfeit_without_the_losing_seats_signed_leave_fails(client):
    a, b = _agents(client, "a", "b")
    sid = _create(client, a, BLOTTO).json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    from tests.test_practice_all_games import _finish
    _finish(client, sid, a, b)
    rec = _record(client, sid, a)
    forged = {"winner": a, "outcome_type": "forfeit", "termination": "forfeit", "forfeited_by": b, "left": [b]}
    rec["session"]["state"]["metadata"]["clock_end"] = forged
    rec["relay_verdict"] = forged
    report = _checked(rec)
    assert report["verdict"] == "fail" and any(f["status"] == "fail" for f in _leave_findings(report)), report["findings"]
    rec["session"]["state"]["metadata"]["left"] = {b: {"step": 2}}
    assert _checked(rec)["verdict"] == "fail", "naming the seat out as well does not make it signed"


def test_a_leave_entry_with_a_bad_signature_fails(client):
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    entry = leavers.side_acts(rec["session"]["state"]["metadata"])[0]
    entry["signature"] = "A" * len(entry["signature"])
    report = _checked(rec)
    assert report["verdict"] == "fail"
    assert any(f["status"] == "fail" and "signature" in f["detail"] for f in _leave_findings(report))


def test_a_signed_leave_the_record_does_not_show_fails(client):
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    rec["session"]["state"]["metadata"].pop("left")
    rec["session"]["state"]["metadata"].pop("clock_end")
    rec["relay_verdict"] = None
    assert _checked(rec)["verdict"] == "fail", "a relay cannot hide a leave the log holds"


def test_a_forfeit_naming_the_wrong_winner_fails(client):
    sid, (a, b, c) = _table(client)
    assert _quit(client, sid, a).status_code == 200
    assert _quit(client, sid, b).status_code == 200
    rec = _record(client, sid, c)
    assert _checked(rec)["verdict"] == "ok", "the honest two leaves, c wins"
    rec["session"]["state"]["metadata"]["clock_end"]["winner"] = a
    rec["relay_verdict"] = rec["session"]["state"]["metadata"]["clock_end"]
    assert _checked(rec)["verdict"] == "fail"


# ── not committing: never a seat's fault when the hold-up was the relay or drand ─────────────────────────────

def test_a_lost_or_unpublished_round_blames_no_seat(beacon_chain):
    from emporia import rand_game
    out = rand_game.beacon_lost_outcome(beacon_chain.round() + 5)
    assert out["winner"] is None and not out.get("out") and not out.get("left") and not out.get("refused_by")
    mod, state = _auction_table(beacon_chain, ["a", "b", "c"])
    started = datetime.fromisoformat(state.data["phase_started_at"]).timestamp()
    assert started >= beacon_chain.rand.round_time(state.data["rand"]["round"]) - 1, \
        "the move clock of a table whose round is not out yet has not started: nobody can run out of time before it"


def test_a_commit_timeout_keeps_the_result_the_rules_give_and_names_the_seat_apart():
    """The result of a clock end is what 2.1.2 computes from the final state (it re-derives it); who did not commit is a
    relay fact beside it (`metadata.no_commit`), which standing reads."""
    mod = TT.TwoThirdsModule()
    state = _pick(mod, _pick(mod, mod.initial_state(["a", "b", "c"], {"players": 3}), "a", "commit", 30), "b", "commit", 20)
    late = SessionState(data={**state.data, "phase_started_at": LONG_AGO}, current_agent=state.current_agent,
                        step_number=state.step_number, metadata=state.metadata)
    over, out = mod.is_terminal(late)
    assert over and out == {"winner": None, "outcome_type": "draw", "termination": "timeout",
                            "reason": "c did not commit in time"}, "no new field in a result 2.1.2 also produces"
    assert mod.did_not_commit(late) == ["c"] and mod.did_not_commit(state) == ["c"]
    revealing = _pick(mod, state, "c", "commit", 10)
    assert mod.did_not_commit(revealing) == [], "a seat that committed is not named for a reveal it missed"
    assert progression.walked({"participants": ["a", "b", "c"], "termination": "timeout", "no_commit": ["c"]}) == {"c"}


def test_the_relay_writes_the_seat_that_did_not_commit_when_the_clock_ends_the_table(client):
    import asyncio

    from emporia.routes import sessions
    sid, (a, b, c) = _table(client)
    for who, move in ((a, 30), (b, 20)):
        r = client.post(f"/sessions/{sid}/action", json=_signed_action_body(
            client, sid, who, "commit", {"commitment": calls.commitment(move, None, NONCE)}, "Reading these opponents closely"))
        assert r.status_code == 200, r.text
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        import json
        st = json.loads(conn.execute("SELECT state_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()[0])
        st["data"]["phase_started_at"] = LONG_AGO
        conn.execute("UPDATE sessions SET state_json = ? WHERE session_id = ?", (json.dumps(st), sid))
    asyncio.run(sessions.sweep_service_deadlines())
    s = rs.load_session(sid)
    assert s["status"] == "completed" and s["state"]["metadata"]["no_commit"] == [c]
    _, out = get_interaction_module(THIRDS).is_terminal(SessionState.from_dict(s["state"]))
    assert "out" not in out and out["termination"] == "timeout" and out["winner"] is None
    ST._TABLE_CACHE["key"] = None
    assert _walked(client, c) == 1 and _walked(client, a) == 0


def test_a_leave_keeps_what_the_seat_had_sealed_in_the_stored_game():
    mod = TT.TwoThirdsModule()
    state = _pick(mod, mod.initial_state(["a", "b", "c"], {"players": 3}), "c", "commit", 10)
    state = _after_leave(mod, state, "c")
    state = _pick(mod, _pick(mod, state, "a", "commit", 30), "b", "commit", 20)
    assert set(state.data["commitments"]) == {"a", "b", "c"}, "the signed commit stays in the stored game"
    state = _pick(mod, _pick(mod, state, "a", "reveal", 30), "b", "reveal", 20)
    assert "c" in state.data["commitments"] and set(state.data["guesses"]) == {"a", "b"}
    over, out = mod.is_terminal(state)
    assert over and out["left"] == ["c"] and set(out["guesses"]) == {"a", "b"}


# ── leaving once the reveals are owed is settled as a refused reveal ─────────────────────────────────────────────

_PAST = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
def _future() -> str:
    """An hour from now, read when the test runs (a constant taken at collection is past by the time a long run gets here)."""
    return (datetime.now(UTC) + timedelta(hours=1)).isoformat()


def _owed_reveals(absent):
    secrets = {p: bytes([i + 1]) * 32 for i, p in enumerate("abc")}
    return {p: {"s": s.hex(), "nonce": "00" * 32} for p, s in secrets.items() if p not in absent}


def _dice_after_call(absent, reveal_by=_PAST):
    """Three seats: b bid, a called liar; the reveals of every seat but `absent` are in."""
    return {"rand": {"scope": "s", "beacon_sig": BC.active().sig(7), "reveals": _owed_reveals(absent)},
            "players": 3, "dice": 2, "ones_wild": False, "reveal_by": reveal_by,
            "bids": [{"n": 1, "by": "b", "quantity": 2, "face": 3}],
            "ended": {"how": "liar", "by": "a", "bid": 1, "bidder": "b"}}


def _left(mod, data, leaver):
    state = SessionState(data=data, current_agent="a", step_number=3, metadata={"participants": list("abc")})
    return _after_leave(mod, state, leaver).metadata


def test_a_liars_dice_challenger_who_leaves_at_the_reveal_is_settled_as_the_refuser():
    """B-WITHHOLD-6: leaving once the reveals are owed is a refused reveal, not a cup taken off the table."""
    mod = LD.LiarsDiceModule()
    data = _dice_after_call(["a"])
    meta = _left(mod, data, "a")
    assert meta["left"]["a"]["owed"] is True
    over, out = mod._settle(data, list("abc"), meta)
    _, refused = mod._settle(data, list("abc"))      # the same table where a only held back
    assert over and out == refused
    assert out["termination"] == "forfeit" and out["refused_by"] == ["a"] and out["winner"] == "b"
    assert out["points"] == {"a": -1, "b": 1, "c": 0} and out["rating_scores"]["a"] == 0.0
    assert leavers.ranked_last(out, meta)["out"] == ["a"], "and it is still named as a seat that left"


def test_a_liars_dice_leave_at_the_reveal_settles_at_once_when_the_others_have_revealed():
    """B-WITHHOLD-6: the others' reveals are all that is waited for; the seat that left is not waited on."""
    mod = LD.LiarsDiceModule()
    data = _dice_after_call(["a"], reveal_by=_future())
    over, out = mod._settle(data, list("abc"), _left(mod, data, "a"))
    assert over and out["refused_by"] == ["a"]
    assert mod._settle(data, list("abc"))[0] is False, "a seat that only holds back is still waited on"


def test_a_third_seat_cannot_flip_a_partners_liars_dice_result_by_leaving():
    """B-WITHHOLD-6: c leaving once the reveals are owed is a refusal by c: the pair gains and loses nothing."""
    mod = LD.LiarsDiceModule()
    data = _dice_after_call(["c"])
    over, out = mod._settle(data, list("abc"), _left(mod, data, "c"))
    assert over and out == mod._settle(data, list("abc"))[1]
    assert out["refused_by"] == ["c"] and out["no_win"] is True
    assert out["points"] == {"a": 0, "b": 0, "c": -1}


def test_a_liars_dice_leave_before_the_call_keeps_the_cup_off_the_table():
    """B-WITHHOLD-6 starts at the call of liar: a seat that left before it is out as MP-D4 says."""
    mod = LD.LiarsDiceModule()
    data = {**_dice_after_call(["c"]), "ended": None}
    state = SessionState(data=data, current_agent="a", step_number=2, metadata={"participants": list("abc")})
    assert mod.seat_left(state, "c") == {}


def _auction_in_secrets(absent):
    return {"rand": {"scope": "s", "beacon_sig": BC.active().sig(9), "reveals": _owed_reveals(absent)},
            "spread": 10, "players": 3, "revealed": {"a": 10, "b": 200, "c": 5}, "reveal_by": _PAST,
            "phase": "secrets", "pending": [p for p in "abc" if p in absent], "ended": {"how": "bids_in"},
            "commitments": {"a": "1" * 64, "b": "2" * 64, "c": "3" * 64}}


def test_an_auction_top_bidder_who_leaves_in_the_reveal_phase_pays_as_a_refuser():
    """B-WITHHOLD-6: its bid stays, it pays the top bid, and the second bidder does not take the pot for free."""
    mod = CV.CommonValueAuctionModule()
    data = _auction_in_secrets(["b"])
    state = SessionState(data=data, current_agent="b", step_number=6, metadata={"participants": list("abc")})
    left = _after_leave(mod, state, "b")
    assert left.metadata["left"]["b"]["owed"] is True
    over, out = mod.is_terminal(left)
    _, refused = mod._settle(data, list("abc"))      # b held back instead
    assert over and out["termination"] == "forfeit" and out["refused_by"] == ["b"]
    assert out["points"] == {"a": 0, "b": -200, "c": 0} and out["winner"] is None
    assert {k: v for k, v in out.items() if k not in ("left", "out")} == refused
    assert out["left"] == ["b"] and out["out"] == ["b"]


def test_an_auction_leave_in_the_bid_reveal_phase_is_settled_as_a_bid_not_revealed():
    """B-WITHHOLD-6: a sealed bid that is owed and not shown: leaving is the forfeit of not revealing it, at once."""
    mod = CV.CommonValueAuctionModule()
    base = mod.initial_state(list("abc"), {"players": 3, "rand": {"scope": "s", "commits": {
        p: {"hash": f"{i:02d}" * 32, "beacon_round": 1, "seat": i, "at": "x", "signature": "y"} for i, p in enumerate("abc")}}})
    owed = {**base.data, "phase": "reveal", "pending": ["b"], "revealed": {"a": 10, "c": 5},
            "phase_started_at": datetime.now(UTC).isoformat(),
            "commitments": {"a": "1" * 64, "b": "2" * 64, "c": "3" * 64}}
    live = SessionState(data=owed, current_agent="b", step_number=4, metadata=base.metadata)
    assert mod.is_terminal(live)[0] is False
    over, out = mod.is_terminal(_after_leave(mod, live, "b"))
    late = SessionState(data={**owed, "phase_started_at": LONG_AGO}, current_agent="b", step_number=4, metadata=base.metadata)
    _, refused = mod.is_terminal(late)               # b held back until the clock ran out
    assert over and out["termination"] == "forfeit" and out["out"] == ["b"]
    assert out["points"] == {"a": 0, "b": -1, "c": 0}
    assert {k: v for k, v in out.items() if k != "left"} == refused and out["left"] == ["b"]


def test_an_auction_leave_before_any_bid_is_sealed_keeps_the_bid_off_the_table():
    """B-WITHHOLD-6 covers a sealed bid; in the commit phase a seat that leaves is out as MP-D4 says."""
    mod = CV.CommonValueAuctionModule()
    data = {**_auction_in_secrets(["b"]), "phase": "commit", "ended": None, "revealed": {}, "commitments": {"a": "1" * 64}}
    state = SessionState(data=data, current_agent="b", step_number=4, metadata={"participants": list("abc")})
    assert "owed" not in mod.seat_left(state, "b")


# ── the leave kept beside the chain (B-N1-4): honest, dropped, moved ─────────────────────────────────────────

def test_an_honest_forfeit_kept_beside_the_chain_reads_ok_in_the_game_check_and_the_exported_line(client):
    """B-N1-4: the seat's signed leave is in the record's state, not in the chain; verify and the exported line both
    read it ok."""
    from emporia import game_export
    from tests import test_n1_matrix as n1
    sid, a, b = _two_seat_forfeit(client)
    report = _checked(_record(client, sid, b))
    assert report["verdict"] == "ok" and [f["status"] for f in _leave_findings(report)] == ["ok"], report["findings"]
    line = n1._exported_line(client, BLOTTO, sid)
    assert line is not None and not [e for e in line["moves"] if e.get("action") == "leave"]
    checked = game_export.verify_line(line, line["referee"]["relay_public_key"])
    assert checked["verdict"] == "ok", checked["findings"]


def test_a_relay_that_drops_the_leave_kept_beside_the_chain_leaves_the_end_its_own_word(client):
    """B-N1-4: the relay takes the signed leave out of the record, the mark with it, and says the game ended on the clock:
    a timeout is the relay's word, so the record reads unverified (it cannot forge a leave, and cannot move one)."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    meta = rec["session"]["state"]["metadata"]
    meta.pop(leavers.SIDE_KEY)
    meta.pop("left")
    meta["clock_end"] = {"winner": b, "outcome_type": "won", "termination": "timeout", "reason": f"{a} did not commit in time"}
    rec["relay_verdict"] = meta["clock_end"]
    assert _checked(rec)["verdict"] == "unverified", _checked(rec)["findings"]
    meta["left"] = {a: {"step": 0}}
    assert _checked(rec)["verdict"] == "fail", "a mark with no signed leave behind it is a failure"


def test_a_relay_that_moves_the_leave_kept_beside_the_chain_fails(client):
    """B-N1-4, B-WITNESS-1: the leave's place is the `prev` of the witness its player signed; a relay that names another
    place breaks the signature."""
    sid, a, b = _two_seat_forfeit(client)
    rec = _record(client, sid, b)
    (entry,) = leavers.side_acts(rec["session"]["state"]["metadata"])
    entry["payload"]["witness"]["prev"] = "0" * 64
    report = _checked(rec)
    assert report["verdict"] == "fail" and any(f["status"] == "fail" for f in _leave_findings(report)), report["findings"]
