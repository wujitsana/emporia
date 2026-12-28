"""A stored act's signed log line (and a move's notices) is never lost: what is left undone is finished, once."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from emporia import calls, move_attempt, relay_state, session_audit, session_rows, signing, turn_witness
from emporia import relay_server as rs
from emporia.game_kit import leavers
from emporia.routes.sessions import action, finish, owed, rand_commits, sweeps
from tests import beacon_chain as BC
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.emporia_helpers import _signed_action_body, edit_session_data
from tests.test_games_griefing import THIRDS, _hdr
from tests.test_leave_running_table import NONCE, _quit, _table
from tests.test_beacon_relay_waits import _hand, _held_dice
from tests.test_move_attempt import _body, _game, _move
from tests.test_rand_confirm import DICE, _open
from tests.test_rand_confirm import _body as _confirmation
from tests.test_rand_confirm import _post as _confirm


def _lines(sid, signature):
    return [e for e in session_audit.get_public_log(sid) if e.get("signature") == signature]


def _turns(agent):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = conn.execute("SELECT payload_json FROM agent_inbox WHERE agent_id = ? AND event_type = 'your_turn'",
                            (agent,)).fetchall()
    return [json.loads(r[0]) for r in rows]


def _cannot(*args, **kwargs):
    raise OSError("the disk is full")


def test_a_line_that_could_not_be_appended_is_appended_by_the_replay(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4", move_attempt.new_key())
    before = len(_turns(b))
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    monkeypatch.setattr(session_audit, "log_public_receipt", _cannot)
    refused = _move(client, sid, body)
    assert refused.status_code == 503 and "try again shortly" in refused.json()["detail"], refused.text
    assert rs.load_session(sid)["step_number"] == 1 and not _lines(sid, body["signature"])
    assert _move(client, sid, body).status_code == 503     # still unwritable: a replay is not answered as a success
    monkeypatch.undo()
    again = _move(client, sid, body).json()
    assert again["replay"] is True and again["receipt"]["block_hash"] == _lines(sid, body["signature"])[0]["block_hash"]
    assert len(_lines(sid, body["signature"])) == 1 and not owed.owed_rows(sid)
    assert len(_turns(b)) == before + 1 and session_audit.verify_chain(sid)[0]


def test_a_relay_stopped_after_the_append_finishes_the_notices_without_a_second_line(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4")
    before = len(_turns(b))
    monkeypatch.setattr(action, "action_receipt", _cannot)
    with pytest.raises(OSError):
        _move(client, sid, body)
    monkeypatch.undo()
    assert len(_lines(sid, body["signature"])) == 1 and owed.owed_rows(sid) and len(_turns(b)) == before
    asyncio.run(owed.finish_all_owed())
    asyncio.run(owed.finish_all_owed())
    assert len(_lines(sid, body["signature"])) == 1 and not owed.owed_rows(sid) and len(_turns(b)) == before + 1


def test_a_move_that_goes_through_owes_nothing(client):
    sid, a, _b = _game(client)
    body = _body(client, sid, a, "e2e4")
    assert _move(client, sid, body).status_code == 200
    assert len(_lines(sid, body["signature"])) == 1 and not owed.owed_rows(sid)


def test_a_line_cut_short_does_not_swallow_the_next(client):
    sid, a, _b = _game(client)
    with (session_audit._PUBLIC_DIR / f"{sid}.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"sender": "cut')
    body = _body(client, sid, a, "e2e4")
    assert _move(client, sid, body).status_code == 200 and len(_lines(sid, body["signature"])) == 1


def test_no_clock_ends_a_table_that_is_owed_a_line_and_the_seat_gets_its_time_back(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4")
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    assert _move(client, sid, body).status_code == 503
    monkeypatch.undo()
    long_ago = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
    edit_session_data(sid, lambda d: d.__setitem__("turn_started_at", long_ago))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (long_ago, sid))
    s = rs.load_session(sid)
    module = sweeps.get_interaction_module(s["module_type"])
    assert asyncio.run(sweeps._end_on_time(module, s)) == sweeps.GOES_ON
    asyncio.run(sweeps.sweep_idle_sessions())
    assert rs.load_session(sid)["status"] == "active"
    asyncio.run(owed.finish_all_owed())
    started = rs.load_session(sid)["state"]["data"]["turn_started_at"]
    assert datetime.now(UTC) - datetime.fromisoformat(started) < timedelta(minutes=1)


def test_a_game_already_announced_is_not_announced_again(client, monkeypatch):
    sid, a, b = _game(client)
    for who, move in ((a, "e2e4"), (b, "e7e5")):
        assert _move(client, sid, _body(client, sid, who, move)).status_code == 200
    body = _body(client, sid, a, "win")

    monkeypatch.setattr(action, "paid_up", _cannot)      # the relay stops after the notices, before the row is dropped
    with pytest.raises(OSError):
        _move(client, sid, body)
    monkeypatch.undo()

    def ends():
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            return conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND event_type = 'session_completed' "
                                "AND instr(payload_json, ?) > 0", (b, sid)).fetchone()[0]
    assert rs.load_session(sid)["status"] == "completed" and ends() == 1 and owed.owed_rows(sid)
    asyncio.run(owed.finish_all_owed())
    assert ends() == 1 and not owed.owed_rows(sid)


def test_a_row_that_cannot_be_read_is_set_aside_and_holds_nothing_up(client, monkeypatch):
    bad_sid, c, _d = _game(client)
    sid, a, _b = _game(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for name, value in ((f"{bad_sid}:00000000", "{not json"), (f"{bad_sid}:00000001", '{"line": {}, "post_say": 1}')):
            conn.execute("INSERT INTO relay_secrets (name, value) VALUES (?, ?)", (owed.PREFIX + name, value))
    body = _body(client, sid, a, "e2e4")
    monkeypatch.setattr(action, "action_receipt", _cannot)
    with pytest.raises(OSError):
        _move(client, sid, body)
    monkeypatch.undo()
    asyncio.run(owed.finish_all_owed())
    assert not owed.owed_rows() and len(_lines(sid, body["signature"])) == 1
    assert _move(client, bad_sid, _body(client, bad_sid, c, "e2e4")).status_code == 200


def test_a_deleted_session_takes_its_owed_rows_with_it(client, monkeypatch):
    sid, a, _b = _game(client)
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    assert _move(client, sid, _body(client, sid, a, "e2e4")).status_code == 503
    monkeypatch.undo()
    assert owed.owed_rows(sid)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        session_rows.delete_session_rows(conn, sid)
    assert not owed.owed_rows(sid)


# ── the signed table acts: a leave, a closed-table confirmation, a round proof ──────────────────────────────

def _acts(sid, kind):
    return [e for e in session_audit.get_public_log(sid) if e.get("action") == kind]


def _refused(monkeypatch, send):
    """`send()` while the log cannot be written."""
    with monkeypatch.context() as broken:
        broken.setattr(session_audit, "log_public_receipt", _cannot)
        got = send()
    assert got.status_code == 503 and "try again shortly" in got.json()["detail"], got.text


def _written_as_noted(sid, kind):
    """Finish what is owed, twice: the line is in the log once, exactly as it was noted."""
    [(_, row)] = owed.owed_rows(sid)
    assert not _acts(sid, kind) and owed.owes_line(sid)
    asyncio.run(owed.finish_all_owed())
    asyncio.run(owed.finish_all_owed())
    [entry] = _acts(sid, kind)
    assert {k: entry[k] for k in row["line"]} == row["line"] and "step_number" not in entry
    assert not owed.owed_rows(sid) and session_audit.verify_chain(sid)[0]


def test_a_leave_s_line_is_owed(relay, monkeypatch):  # noqa: F811
    t = relay.table(BC.GAMES[DICE]).open()
    a = t.agents[1]
    witness = turn_witness.witness_for({}, relay.raw(t.sid, a))
    body = {"witness": witness, "signature": signing.sign(a, "session-leave-v2", t.sid, a, witness)}
    _refused(monkeypatch, lambda: relay.client.post(f"/sessions/{t.sid}/leave", json=body,
                                                    headers={"x-emporia-agent-id": a}))
    _written_as_noted(t.sid, "leave")


def test_a_confirmation_s_line_is_owed_and_the_table_is_not_ended_meanwhile(relay, monkeypatch):  # noqa: F811
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    a = t.agents[0]
    body = _confirmation(relay, t, a)
    _refused(monkeypatch, lambda: _confirm(relay, t, a, body))
    _written_as_noted(t.sid, "rand_confirm")
    assert _confirm(relay, t, a, body).status_code == 200 and len(_acts(t.sid, "rand_confirm")) == 1


def test_a_table_owed_a_line_is_not_ended_for_a_missing_confirmation(relay, monkeypatch):  # noqa: F811
    t = _open(relay.table(BC.GAMES[DICE]), (True, True), monkeypatch)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        owed.note_owed(conn, t.sid, owed.act_line("round_proof", {"agent_id": t.agents[1]}, "ab" * 64))
    # read with `raw`: a tool that reads the table (`t.round()` too) confirms for its seat, and nobody would be missing
    rule = relay.raw(t.sid, t.agents[0])["state"]["metadata"]["rand_confirm"]
    assert rule["owed"] == [t.agents[0]] and not rule["confirms"]
    relay.chain.to_round(rule["round"], after=-2.0)      # past the cutoff
    assert asyncio.run(rand_commits.end_unconfirmed(t.sid)) is False
    assert relay.raw(t.sid, t.agents[0])["status"] == "active"
    asyncio.run(owed.finish_all_owed())
    assert asyncio.run(rand_commits.end_unconfirmed(t.sid)) is True
    assert relay.raw(t.sid, t.agents[0])["status"] == "abandoned"


def test_a_round_proof_s_line_is_owed(relay, monkeypatch):  # noqa: F811
    t, rnd = _held_dice(relay)
    a = t.agents[1]
    _refused(monkeypatch, lambda: _hand(relay, t.sid, a, rnd, relay.chain.sig(rnd)))
    _written_as_noted(t.sid, "round_proof")


def test_two_unsigned_leaves_are_two_lines_written_before_the_next_move(client):
    sid, a, b = _game(client)
    for who in (a, b):      # no signature and no step: only the payload tells them apart
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            owed.note_owed(conn, sid, owed.act_line("unsigned_leave", {"agent_id": who}, ""))
        if who == a:
            asyncio.run(owed.finish_all_owed())
    body = _body(client, sid, a, "e2e4")
    assert _move(client, sid, body).status_code == 200
    log = [e for e in session_audit.get_public_log(sid) if not e.get("genesis")]
    assert [e["payload"].get("agent_id", "") for e in log[:2]] == [a, b] and log[2]["signature"] == body["signature"]


# ── a leave that stops before what follows its line: the same end, once ─────────────────────────────────────

def _stopped(monkeypatch, send):
    """`send()` with the relay stopping right after the leave's mark and line."""
    async def stop(*args):
        raise RuntimeError("stopped")
    with monkeypatch.context() as broken:
        broken.setattr(finish, "_after_leave", stop)
        with pytest.raises(RuntimeError, match="stopped"):
            send()


def _ends(sid, agent):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM agent_inbox WHERE agent_id = ? AND event_type = 'session_completed' "
                            "AND instr(payload_json, ?) > 0", (agent, sid)).fetchone()[0]


def _finish_twice(sid):
    assert owed.owed_rows(sid)
    asyncio.run(owed.finish_all_owed())
    asyncio.run(owed.finish_all_owed())
    assert not owed.owed_rows(sid)
    return rs.load_session(sid)


def test_a_forfeit_stopped_after_its_line_ends_as_it_would_have(relay, monkeypatch):  # noqa: F811
    t = relay.table(BC.GAMES[DICE]).open()
    a, b = t.agents[1], t.agents[0]
    witness = turn_witness.witness_for({}, relay.raw(t.sid, a))
    body = {"witness": witness, "signature": signing.sign(a, "session-leave-v2", t.sid, a, witness)}
    _stopped(monkeypatch, lambda: relay.client.post(f"/sessions/{t.sid}/leave", json=body,
                                                    headers={"x-emporia-agent-id": a}))
    assert rs.load_session(t.sid)["status"] == "active" and len(_acts(t.sid, "leave")) == 1
    s = _finish_twice(t.sid)
    assert s["status"] == "completed" and _ends(t.sid, b) == 1 and len(_acts(t.sid, "leave")) == 1
    assert s["state"]["metadata"]["clock_end"] == leavers.forfeit_outcome(s["participants"], {}, a)


def test_a_table_that_plays_on_is_told_after_a_stop(client, monkeypatch):
    sid, (a, b, c) = _table(client)
    before = len(_turns(a))
    _stopped(monkeypatch, lambda: _quit(client, sid, c))
    s = _finish_twice(sid)
    assert s["status"] == "active" and list(s["state"]["metadata"]["left"]) == [c]
    assert len(_turns(a)) == before + 1 and not _acts(sid, "leave")     # kept beside the chain: no line
    assert _quit(client, sid, c).status_code == 409


def test_a_table_the_rules_end_at_the_leave_ends_after_a_stop(client, monkeypatch):
    sid, (a, b, c) = _table(client)

    def act(who, kind, payload):
        r = client.post(f"/sessions/{sid}/action", headers=_hdr(who),
                        json=_signed_action_body(client, sid, who, kind, payload, "Reading these opponents closely"))
        assert r.status_code == 200, r.text
    picks = {a: 30, b: 20, c: 10}
    for who, move in picks.items():
        act(who, "commit", {"commitment": calls.commitment(move, None, NONCE)})
    for who in (a, b):
        act(who, "reveal", {"move": picks[who], "nonce": NONCE, "call_pct": None})
    _stopped(monkeypatch, lambda: _quit(client, sid, c))
    assert rs.load_session(sid)["status"] == "active"
    s = _finish_twice(sid)
    _, out = sweeps.get_interaction_module(THIRDS).is_terminal(sweeps.SessionState.from_dict(s["state"]))
    assert s["status"] == "completed" and out["winner"] == b and out["left"] == [c] and _ends(sid, a) == 1


# ── the notice step that fails keeps what is owed ──────────────────────────────────────────────────────────

def test_a_move_whose_notices_failed_keeps_its_row_until_they_are_told(client, monkeypatch):
    sid, a, b = _game(client)
    body = _body(client, sid, a, "e2e4", move_attempt.new_key())
    before = len(_turns(b))
    monkeypatch.setattr(action, "log_public_receipt", _cannot)
    assert _move(client, sid, body).status_code == 503
    monkeypatch.undo()
    with monkeypatch.context() as broken:
        broken.setattr(owed, "_catch_up", _cannot)
        assert _move(client, sid, body).status_code == 200     # the replay: its line is written, the notices fail
        asyncio.run(owed.finish_all_owed())
    assert owed.owed_rows(sid) and len(_turns(b)) == before
    s = rs.load_session(sid)
    assert not owed.owes_line(sid)
    started = s["state"]["data"]["turn_started_at"]
    with monkeypatch.context() as broken:
        broken.setattr(owed, "_catch_up", _cannot)
        asyncio.run(owed.finish_all_owed())
    assert rs.load_session(sid)["state"]["data"]["turn_started_at"] == started     # the time is given back once
    asyncio.run(owed.finish_all_owed())
    assert not owed.owed_rows(sid) and len(_turns(b)) == before + 1 and len(_lines(sid, body["signature"])) == 1
