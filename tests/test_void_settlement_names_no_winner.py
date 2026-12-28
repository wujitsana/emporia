"""A voided free game writes no settlement winner (live lab, 11-21: `winner_id` alpha beside `termination void`).

What keeps it: a void is made with no winner (`rand_game`, `beacon_resettle`: `final_outcome(None, "draw", "void")`),
and `_finish_session` now also drops any winner from a draw or a void before it writes the row, whatever the result
carried. The second case forces a result that names one.
"""
# ruff: noqa: F811  (the `relay` fixture is imported and asked for by name)
from emporia import relay_server  # noqa: F401  (first: the relay's routes load through it)
from emporia import relay_state
from emporia.routes.sessions import finish
from tests.test_beacon_contract import relay, wakes  # noqa: F401  (the fixtures)
from tests.test_beacon_relay_waits import _voided_dice


def _winners(sid):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return [r["winner_id"] for r in conn.execute("SELECT winner_id FROM settlements WHERE session_id = ?", (sid,))]


def test_a_voided_free_game_writes_no_settlement_winner(relay):
    t, _, s = _voided_dice(relay)
    assert s["status"] == "completed"
    rows = _winners(t.sid)
    assert rows and all(w is None for w in rows)


def test_a_void_whose_result_names_a_winner_still_writes_none(relay, monkeypatch):
    monkeypatch.setattr(finish, "counted_winner", lambda outcome: "alpha")     # the result of the lab's game, as it read
    t, _, _ = _voided_dice(relay)
    rows = _winners(t.sid)
    assert rows and all(w is None for w in rows)
