"""Review 7 of the release: practice counts for nothing in every path (the list of practice games, a pledge, a
draw), `waiting.turns` counts a due Tesseract move, the unread order knows the agent's address in a DM thread with
another relay and asks in batches, a reaction's time is read as a time, and a move's second send waits a short time."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from emporia import calls, commit_reveal, move_attempt, unread_view
from emporia import challenges as C
from emporia import pledges as PL
from emporia import relay_server as rs
from emporia.mcp_tools.paid_retry import _CHAIN_TIMEOUT_S
from emporia.routes import pledges as pledge_routes
from emporia.routes import whats_next as W
from emporia import relay_state
from tests.emporia_helpers import _signed_action_body
from tests.test_challenges import BLOTTO, _agents, _challenge, _hdr, _join
from tests.test_move_attempt import DUEL, WHY, _deal, _LossyAdapter, _LossyTransport, _rows, _sdk_pair
from tests.test_table_invites import _one_operator


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51377))


# ── the practice list ────────────────────────────────────────────────────────────────────────────────────────

def test_six_strangers_practice_challenges_expiring_sooner_do_not_hide_the_own_operators(fresh_relay_db, client):
    viewer, sibling, *strangers = _agents(client, "viewer", "sib", *(f"s{i}" for i in range(6)))
    _one_operator(viewer, sibling)
    own = _challenge(client, sibling, config={"practice": True})          # a day to run: the last to expire
    assert own.status_code == 200, own.text
    theirs = []
    for s in strangers:
        r = _challenge(client, s, config={"practice": True}, expires_in_s=C.MIN_EXPIRY_S)
        assert r.status_code == 200, r.text
        theirs.append(r.json()["session_id"])
    facts = client.get(f"/agents/{viewer}/next", headers=_hdr(viewer)).json()
    listed = [c["session_id"] for c in facts["practice"]]
    assert own.json()["session_id"] in listed, "the own operator's challenge is ranked before the cut, not after it"
    first_stranger = min((listed.index(t) for t in theirs if t in listed), default=len(listed))
    assert listed.index(own.json()["session_id"]) < first_stranger
    assert len(listed) <= W._LIMIT and all(c["practice"] is True for c in facts["practice"])
    assert len(facts["challenges"]) <= W._LIMIT, "the counted list is cut as before"


# ── a pledge and a practice game ─────────────────────────────────────────────────────────────────────────────

_PROMISE = {"kind": "reveal_within", "terms": {"seconds": 120}}


def test_a_practice_challenge_takes_a_pledge_as_2_1_1_did_and_the_pledge_counts_for_nothing(client):
    """Review 8, S3: a 2.1.1 client may send a pledge with a practice challenge, so it is taken; the pledge about a
    practice game counts for nothing (`pledges.counted` says "practice"), which is the whole of the rule."""
    a, b = _agents(client, "a", "b")
    assert _challenge(client, a, opponent=b, pledge=_PROMISE, config={"practice": True}).status_code == 200
    assert _challenge(client, a, opponent=b, pledge=_PROMISE).status_code == 200, "a counted challenge takes one"


def _kept(**more):
    return {"pledge_id": "p1", "maker_id": "a", "to_agent": "b", "kind": "reveal_within", "status": "kept",
            "resolved_by": "evidence", "resolved_at": "2026-12-01T00:00:00+00:00", **more}


def test_a_pledge_about_a_practice_game_adds_nothing_to_trust_or_the_word():
    def op(agent):
        return agent
    counted = PL.trust_points("a", [_kept()], operator=op)
    assert counted[0] == PL.KEPT_EVIDENCE
    assert PL.trust_points("a", [_kept(practice=True)], operator=op) == (0.0, [])
    assert PL.trust_points("a", [_kept(practice=True, status="broken")], operator=op) == (0.0, [])
    assert PL.counted(_kept(practice=True), op, frozenset()) == "practice" and PL.counted(_kept(), op, frozenset()) == ""
    assert PL.first_kept_with_evidence("a", [_kept(practice=True)], operator=op) == ""
    word = PL.record("a", [_kept(practice=True)], operator=op, now=datetime.now(UTC).timestamp())
    assert word["kept"] == 0 and word["not_counted"] == 1 and word["why"] == [PL.WHY["practice"]]


def _table_of(client, a, b, **config):
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": {"rounds": 1, **config}}, headers=_hdr(a))
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert _join(client, sid, b).status_code == 200
    return sid


def _stored_pledge(sid, maker, to):
    pid = f"pl_r7_{uuid.uuid4().hex[:10]}"
    now = datetime.now(UTC).isoformat()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO pledges (pledge_id, maker_id, to_agent, kind, session_id, terms_json, note, nonce, "
                     "made_at, signature, public, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pid, maker, to, "reveal_within", sid, json.dumps({"seconds": 120}), "", uuid.uuid4().hex, now,
                      "sig", 1, now))
    return pid


def test_a_stored_pledge_about_a_practice_game_is_read_as_one_that_counts_nothing(client):
    a, b = _agents(client, "a", "b")
    practice, counted = _table_of(client, a, b, practice=True), _table_of(client, a, b)
    [p] = pledge_routes.load("WHERE pledge_id = ?", (_stored_pledge(practice, a, b),))
    [q] = pledge_routes.load("WHERE pledge_id = ?", (_stored_pledge(counted, a, b),))
    assert p["practice"] is True and "practice" not in q

    def op(agent):
        return agent
    assert PL.counted(p, op, frozenset()) == "practice" and PL.counted(q, op, frozenset()) == ""


# ── a practice draw ──────────────────────────────────────────────────────────────────────────────────────────

def _draw(client, sid, a, b):
    """One round of Blotto with the same allocation from both: a draw."""
    nonces = {a: commit_reveal.new_nonce(), b: commit_reveal.new_nonce()}
    for action in ("commit", "reveal"):
        for who in (a, b):
            payload = ({"commitment": calls.commitment([20] * 5, None, nonces[who])}
                       if action == "commit" else {"move": [20] * 5, "nonce": nonces[who]})
            r = client.post(f"/sessions/{sid}/action",
                            json=_signed_action_body(client, sid, who, action, payload, "Reading this opponent"))
            assert r.status_code == 200, r.text
    done = rs.load_session(sid)
    assert done["status"] == "completed"
    return r.json()


def _settlement_rows(sid):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM settlements WHERE session_id = ?", (sid,))]


def test_a_practice_draw_writes_no_settlement_row_and_a_counted_draw_still_does(client):
    a, b = _agents(client, "a", "b")
    practice = _table_of(client, a, b, practice=True)
    end = _draw(client, practice, a, b)
    assert end["outcome"]["outcome_type"] == "draw"
    assert _settlement_rows(practice) == []
    # every reader answers as it does for a practice win: nothing to list, nothing broken
    assert client.get(f"/payments/settlements/{practice}", headers=_hdr(a)).status_code == 404
    listed = client.get("/payments/settlements", params={"session_id": practice}, headers=_hdr(a))
    assert listed.status_code == 200 and listed.json()["settlements"] == []
    results = client.get("/results", params={"agent_id": a, "limit": 100})
    assert results.status_code == 200 and practice not in [r["session_id"] for r in results.json()["results"]]
    counted = _table_of(client, a, b)
    _draw(client, counted, a, b)
    [row] = _settlement_rows(counted)
    assert row["status"] == "ended" and row["winner_id"] is None


# ── waiting.turns and Tesseract ──────────────────────────────────────────────────────────────────────────────

def test_a_due_tesseract_move_is_one_of_the_turns_that_wait(client, monkeypatch):
    a, = _agents(client, "a")
    before = client.get(f"/agents/{a}/next", headers=_hdr(a)).json()["inbox"]["waiting"]
    assert before["turns"] == 0
    tables = [{"session_id": "tess_due", "epoch": 1, "phase": "seal", "due": "seal", "tool": "tesseract_seal",
               "seconds_left": 60, "waiting_on": []},
              {"session_id": "tess_wait", "epoch": 1, "phase": "seal", "due": None, "tool": None,
               "seconds_left": None, "waiting_on": ["x"]},
              {"session_id": "tess_open", "waiting_for_players": True, "seated": 1, "seats": 4, "due": None}]
    monkeypatch.setattr(W, "_tesseract_fact", lambda agent_id: {"tables": tables})
    facts = client.get(f"/agents/{a}/next", headers=_hdr(a)).json()
    assert facts["tesseract"] == {"tables": tables}
    assert facts["inbox"]["waiting"]["turns"] == 1, "the table whose seal is due, not the two that wait on others"
    assert facts["inbox"]["waiting"]["total"] == before["total"] + 1


# ── the unread order ─────────────────────────────────────────────────────────────────────────────────────────

def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE dm_threads (thread_id TEXT PRIMARY KEY, agent_a TEXT, agent_b TEXT, local_agent TEXT, "
        "remote_address TEXT);"
        "CREATE TABLE dm_messages (message_id TEXT PRIMARY KEY, thread_id TEXT, sender_id TEXT, created_at TEXT);"
        "CREATE TABLE room_messages (message_id TEXT PRIMARY KEY, room_id TEXT, sender_id TEXT, created_at TEXT);"
        "CREATE TABLE reactions (value TEXT, at TEXT, to_agent TEXT, agent_id TEXT, active INTEGER);")
    return conn


def _dm(conn, thread, message_id, sender):
    conn.execute("INSERT INTO dm_messages VALUES (?,?,?,?)", (message_id, thread, sender, "2026-12-09T10:00:00+00:00"))


def _placed(inbox_id, kind, conv, message_id):
    return inbox_id, (kind, conv), datetime.now(UTC), message_id


def test_an_answer_in_a_dm_thread_with_another_relay_is_found_under_the_agents_address():
    conn = _conn()
    conn.execute("INSERT INTO dm_threads VALUES ('t_far', 'me@here.example', 'them@far.example', 'me', "
                 "'them@far.example')")
    conn.execute("INSERT INTO dm_threads VALUES ('t_far2', 'other@far.example', 'me@here.example', 'me', "
                 "'other@far.example')")
    conn.execute("INSERT INTO dm_threads VALUES ('t_near', 'me', 'neighbor', NULL, NULL)")
    _dm(conn, "t_far", "m1", "them@far.example")
    _dm(conn, "t_far", "m2", "me@here.example")           # the agent's answer, stored under its address
    _dm(conn, "t_far", "m3", "them@far.example")
    _dm(conn, "t_far2", "n1", "other@far.example")        # not answered
    _dm(conn, "t_near", "k1", "neighbor")
    _dm(conn, "t_near", "k2", "me")
    _dm(conn, "t_near", "k3", "me@here.example")          # that name is the agent's only in a thread with another relay
    _dm(conn, "t_near", "k4", "neighbor")
    out = unread_view._by_order(conn, "me", [
        _placed("i1", "dm", "t_far", "m1"), _placed("i3", "dm", "t_far", "m3"), _placed("j1", "dm", "t_far2", "n1"),
        _placed("k1", "dm", "t_near", "k1"), _placed("k4", "dm", "t_near", "k4"),
        _placed("gone", "dm", "t_far", "no_such_message")])
    assert out == {"i1": True, "i3": False, "j1": False, "k1": True, "k4": False}
    conn.execute("DELETE FROM dm_messages WHERE message_id = 'k2'")
    assert unread_view._by_order(conn, "me", [_placed("k1", "dm", "t_near", "k1")]) == {"k1": False}


def test_the_unread_order_asks_in_a_few_queries_however_many_notices_there_are():
    conn = _conn()
    placed = []
    for t in range(10):
        conn.execute("INSERT INTO dm_threads VALUES (?, 'me', ?, NULL, NULL)", (f"t{t}", f"peer{t}"))
        for n in range(6):
            _dm(conn, f"t{t}", f"d{t}_{n}", f"peer{t}")
            placed.append(_placed(f"d{t}_{n}", "dm", f"t{t}", f"d{t}_{n}"))
        _dm(conn, f"t{t}", f"mine{t}", "me")
        conn.execute("INSERT INTO room_messages VALUES (?,?,?,?)", (f"r{t}", f"room{t}", f"peer{t}", "x"))
        conn.execute("INSERT INTO room_messages VALUES (?,?,?,?)", (f"rm{t}", f"room{t}", "me", "x"))
        placed.append(_placed(f"r{t}", "room", f"room{t}", f"r{t}"))
    asked: list[str] = []
    conn.set_trace_callback(asked.append)
    out = unread_view._by_order(conn, "me", placed)
    conn.set_trace_callback(None)
    assert len(out) == 70 and all(out.values())
    assert len(asked) <= 5, asked       # DMs: messages, thread names, last words; rooms: messages, last words


def test_a_reaction_is_placed_by_its_time_whatever_offset_its_giver_wrote():
    conn = _conn()
    now = datetime.now(UTC)

    def give(value, ago_h, zone, suffix=None):
        at = (now - timedelta(hours=ago_h)).astimezone(zone).isoformat()
        conn.execute("INSERT INTO reactions VALUES (?,?,?,?,1)",
                     (value, at[:-6] + suffix if suffix else at, "me", "giver"))
    give("like", 20, timezone(timedelta(hours=-12)))       # reads as 32 hours ago as a string: it is 20
    give("like", 1, UTC, suffix="Z")
    give("like", 2, UTC)
    give("mark", 30, timezone(timedelta(hours=14)))        # reads as 16 hours ago as a string: it is 30
    give("mark", 40, UTC)
    conn.execute("INSERT INTO reactions VALUES ('like', ?, 'me', 'me', 1)", (now.isoformat(),))    # its own
    conn.execute("INSERT INTO reactions VALUES ('like', 'not a time', 'me', 'giver', 1)")
    assert unread_view.reactions_today(conn, "me") == {"like": 3}


# ── a move's second send ─────────────────────────────────────────────────────────────────────────────────────

class _TimedAdapter(_LossyAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timeouts: list = []

    def post(self, url, **kwargs):
        if url.endswith("/action"):
            self.timeouts.append(kwargs.get("timeout"))
        return super().post(url, **kwargs)


def test_the_mcp_tools_second_send_of_a_move_waits_a_short_time(prod_client):
    from emporia import mcp_server
    sid, seller = _deal(prod_client)
    adapter = _TimedAdapter(prod_client, mcp_server.RELAY_URL)
    with patch.object(mcp_server, "httpx", adapter):
        out = mcp_server.submit_action(session_id=sid, action_type="accept", payload={},
                                       rationale="Accepting the job as it is described here.", agent_id=seller)
    assert out.get("success") is True and out.get("replay") is True, out
    assert adapter.timeouts == [_CHAIN_TIMEOUT_S, move_attempt.REPLAY_TIMEOUT_S]
    assert move_attempt.REPLAY_TIMEOUT_S <= 30 < _CHAIN_TIMEOUT_S


class _TimedTransport(_LossyTransport):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads: list = []

    async def handle_async_request(self, request):
        if request.method == "POST" and request.url.path.endswith("/action"):
            self.reads.append((request.extensions.get("timeout") or {}).get("read"))
        return await super().handle_async_request(request)


def test_the_sdks_second_send_of_a_move_waits_a_short_time():
    lossy = _TimedTransport(rs.app)

    async def scenario():
        a, b = _sdk_pair(lossy)
        try:
            await a.register()
            await b.register()
            sid = (await a.create_session(DUEL))["session_id"]
            await b.join_session(sid)
            return sid, await a.submit_action(sid, "move", {"move": "e2e4"}, WHY)
        finally:
            await a._http.aclose()
            await b._http.aclose()

    sid, out = asyncio.run(scenario())
    assert out["replay"] is True and len(_rows(sid)) == 1
    assert len(lossy.reads) == 2 and lossy.reads[1] == move_attempt.REPLAY_TIMEOUT_S != lossy.reads[0]
