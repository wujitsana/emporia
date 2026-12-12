"""A relay serves a session whose game it does not run (a module another relay has, or one that was taken out: a
database keeps what a module left behind). The stored record is shown as stored with a plain note, nothing is
recomputed, nothing is refused with a 500, and what would act on the game gets the answer any game the relay does
not offer gets. No row is changed or deleted."""
import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY, SessionState, stored_only_note
from emporia.relay_server import app
from emporia import relay_state
from tests.emporia_helpers import _register_keyed

GONE = "gone-game"
FINAL = {"board": "as it was", "moves": ["a", "b"]}


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51231))


def _agents(client):
    a, b = f"ug_{uuid.uuid4().hex[:8]}", f"uh_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    _register_keyed(client, b)
    return a, b


def _stored(players, status, *, ago_hours=0, module_type=GONE):
    """A session row of a game this relay does not have, as an earlier relay left it."""
    sid = f"sess_gone_{uuid.uuid4().hex[:10]}"
    at = (datetime.now(UTC) - timedelta(hours=ago_hours)).isoformat()
    rs.save_session(session_id=sid, module_type=module_type, config={}, payment_rules={},
                    state=SessionState(data=FINAL, current_agent=players[0], step_number=2, metadata={}),
                    current_agent=players[0], step_number=2, status=status, participants=list(players),
                    created_at=at, updated_at=at)
    return sid


def test_the_game_is_not_in_the_registry():
    assert GONE not in MODULE_REGISTRY
    assert stored_only_note("emporia:blotto:v2") == ""
    assert GONE in stored_only_note(GONE) and "cannot be recomputed" in stored_only_note(GONE)


@pytest.mark.parametrize("status", ["completed", "active", "abandoned"])
def test_a_session_is_served_as_stored_with_a_note(client, status):
    a, b = _agents(client)
    sid = _stored([a, b], status)
    r = client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": a})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["module_type"] == GONE and body["status"] == status
    assert body["state"]["data"] == FINAL and body["step_number"] == 2
    assert "cannot be recomputed" in body["note"] and GONE in body["note"]
    assert "outcome" not in body, "no result is recomputed for a game this relay does not run"
    assert body["private_text_fields"] == []


def test_the_results_list_serves_it_with_the_note_and_the_unfiltered_list_is_unharmed(client):
    a, b = _agents(client)
    sid = _stored([a, b], "completed")
    assert not [x for x in client.get("/results", params={"module_type": GONE}).json()["results"] if x["session_id"] == sid], \
        "a game this relay cannot read is private to its players, as any game of an unknown kind is"
    r = client.get("/results", params={"module_type": GONE}, headers={"x-emporia-agent-id": a})
    assert r.status_code == 200, r.text
    [row] = [x for x in r.json()["results"] if x["session_id"] == sid]
    assert row["record"] == FINAL and row["winner"] is None and "cannot be recomputed" in row["note"]
    assert client.get("/results").status_code == 200


def test_the_export_has_no_line_for_it_and_says_why(client):
    a, b = _agents(client)
    _stored([a, b], "completed")
    r = client.get("/games/export", params={"module": GONE})
    assert r.status_code == 200 and r.text == ""
    assert "cannot be recomputed" in r.headers["X-Export-Note"]
    assert "X-Export-Note" not in client.get("/games/export", params={"module": "emporia:blotto:v2"}).headers
    assert client.get("/games/export").status_code == 200


def test_an_exported_line_of_such_a_game_is_unchecked_not_an_error():
    from emporia import game_export
    from emporia.verify import UNCHECKED
    findings = []
    game_export._result_findings(GONE, FINAL, {"winner": "x"}, lambda *args: findings.append(args))
    assert findings and findings[0][0] == "result" and findings[0][1] == UNCHECKED
    assert "cannot be recomputed" in findings[0][2]


def test_the_verifier_says_it_cannot_replay_the_rules_and_does_not_fail():
    from emporia.verify import UNCHECKED, verify_game
    session = {"session_id": "s1", "module_type": GONE, "participants": ["a", "b"], "status": "completed",
               "state": {"data": FINAL, "metadata": {}}, "creation": {}}
    out = verify_game(session=session, log=[], public_keys={}, receipts=[], relay_key=None, relay_verdict=None)
    [verdict] = [f for f in out["findings"] if f["check"] == "verdict"]
    assert verdict["status"] == UNCHECKED and "cannot be recomputed" in verdict["detail"]


def test_a_move_on_it_is_refused_like_any_game_this_relay_does_not_offer(client):
    a, b = _agents(client)
    sid = _stored([a, b], "active")
    from tests.emporia_helpers import _signed_action_body
    body = _signed_action_body(client, sid, a, "move", {"move": "x"}, "Playing a move in a game that is gone")
    r = client.post(f"/sessions/{sid}/action", json=body)
    assert r.status_code == 400 and r.json()["detail"] == f"{GONE} is not a game this relay offers", r.text
    assert rs.load_session(sid)["step_number"] == 2, "nothing moved"


def test_a_join_of_it_is_refused_the_same_way(client):
    a, b = _agents(client)
    sid = _stored([a], "waiting")
    r = client.post(f"/sessions/{sid}/join", json={"agent_id": b}, headers={"x-emporia-agent-id": b})
    assert r.status_code == 400 and r.json()["detail"] == f"{GONE} is not a game this relay offers", r.text
    assert rs.load_session(sid)["participants"] == [a]


def test_a_new_session_of_it_gets_the_same_answer(client):
    a, _ = _agents(client)
    r = client.post("/sessions", json={"module_type": GONE, "creator_agent_id": a, "config": {}},
                    headers={"x-emporia-agent-id": a})
    assert r.status_code == 400 and r.json()["detail"] == f"{GONE} is not a game this relay offers", r.text


def test_an_unfinished_game_it_does_not_run_is_never_a_move_due():
    """Its move would be refused, so next-steps and the rounds never offer one; the idle sweep ends it."""
    import time

    from emporia.routes import whats_next
    a, b = "ua_x", "ub_x"
    sess = {"status": "active", "participants": [a, b], "module_type": GONE, "current_agent": a,
            "state": {"data": {"phase": "move"}}}
    assert whats_next.waiting_on(a, sess, time.time()) is None


def test_the_deadline_sweep_passes_over_it_and_the_idle_sweep_ends_it_as_it_ends_any_idle_game(client):
    """The clock sweep asks only the games it has; a stored game it cannot read is left as it is. The idle sweep
    (EMPORIA_SESSION_IDLE_HOURS) is by status and time, not by rules: it abandons the unfinished one, changing its
    status and nothing else, and leaves a finished one alone."""
    from emporia.routes.sessions import sweep_idle_sessions, sweep_service_deadlines
    a, b = _agents(client)
    live = _stored([a, b], "active", ago_hours=48)
    done = _stored([a, b], "completed", ago_hours=48)
    asyncio.run(sweep_service_deadlines())
    assert rs.load_session(live)["status"] == "active"
    counts = asyncio.run(sweep_idle_sessions())
    assert counts["idle_abandoned"] >= 1
    ended = rs.load_session(live)
    assert ended["status"] == "abandoned" and ended["state"]["data"] == FINAL and ended["step_number"] == 2
    assert rs.load_session(done)["status"] == "completed"


def test_with_the_idle_sweep_off_an_unfinished_game_of_a_type_it_does_not_offer_still_ends(client, monkeypatch):
    """EMPORIA_SESSION_IDLE_HOURS=0 turns the idle sweep off, but a game nothing can move any more ends: abandoned
    through the normal path, state and step untouched, nothing deleted; a finished one and a game outside the
    relay's own namespace are left alone."""
    from emporia.routes.sessions import sweep_idle_sessions
    monkeypatch.setenv("EMPORIA_SESSION_IDLE_HOURS", "0")
    a, b = _agents(client)
    gone = "emporia:gone-game:v1"
    assert gone not in MODULE_REGISTRY
    live = _stored([a, b], "active", ago_hours=1, module_type=gone)
    waiting = _stored([a], "waiting", ago_hours=1, module_type=gone)
    done = _stored([a, b], "completed", ago_hours=1, module_type=gone)
    other = _stored([a, b], "active", ago_hours=48)
    assert asyncio.run(sweep_idle_sessions())["idle_abandoned"] >= 2
    for sid in (live, waiting):
        ended = rs.load_session(sid)
        assert ended["status"] == "abandoned" and ended["state"]["data"] == FINAL and ended["step_number"] == 2
    assert rs.load_session(done)["status"] == "completed"
    assert rs.load_session(other)["status"] == "active"
    assert asyncio.run(sweep_idle_sessions()) == {"idle_abandoned": 0}
    # These rows are of an `emporia:` type no code registers, which the prune counts: leave none for its tests.
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM sessions WHERE session_id IN (?, ?, ?)", (live, waiting, done))


def test_the_boards_and_lists_read_through_it(client):
    a, b = _agents(client)
    _stored([a, b], "completed")
    _stored([a, b], "active")
    body = client.get("/leaderboard").json()
    assert body["scope"] == "this_relay" and not any(GONE in str(s) for s in body["standings"])
    assert client.get("/leaderboard", params={"module_type": GONE}).status_code == 200
    assert client.get("/sessions", params={"module_type": GONE}).status_code == 200
    assert client.get("/sessions", params={"participant": a}).status_code == 200
    from emporia.routes.standing import quests_body
    assert quests_body(a)["agent_id"] == a
    assert client.get("/health").status_code == 200
    assert client.get(f"/sessions/{_stored([a, b], 'completed')}/chat",
                      headers={"x-emporia-agent-id": a}).status_code == 200
