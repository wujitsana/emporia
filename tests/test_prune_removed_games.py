"""Removing the stored games of `emporia:` types this relay no longer runs: what goes, what is kept, and the log."""

from __future__ import annotations

import json
import os
import sqlite3
from unittest.mock import patch

import pytest

from emporia import relay_server as rs
from emporia import session_rows, translog
from emporia import relay_state
from tests.emporia_helpers import _op_env, _register
from tests.test_translog import _check_in_log, _state

OLD = "2001-05-01T00:00:00+00:00"          # far from any season window another test freezes
GONE = "emporia:prunetest:v1"              # an emporia: type no code of this relay registers
OTHER = "someone-else:prunetest:v1"        # outside the namespace: never touched
LIVE = "emporia:service:v1"
H = {"x-emporia-agent-id": "prune_op"}


def _session(conn, sid, module_type, status="completed", rules=None, at=OLD):
    conn.execute("INSERT INTO sessions (session_id, module_type, config_json, payment_rules_json, state_json, "
                 "current_agent, status, participants_json, created_at, updated_at) "
                 "VALUES (?, ?, '{}', ?, '{}', 'a', ?, '[\"pa\"]', ?, ?)",
                 (sid, module_type, json.dumps(rules or {"mode": "free"}), status, at, at))
    conn.execute("INSERT INTO participants (session_id, agent_id, joined_at) VALUES (?, 'pa', ?)", (sid, at))
    conn.execute("INSERT INTO actions (action_id, session_id, agent_id, action_type, payload_json, created_at) "
                 "VALUES (?, ?, 'pa', 'move', '{}', ?)", ("act_" + sid, sid, at))
    conn.execute("INSERT INTO game_chat (message_id, session_id, agent_id, content, created_at) "
                 "VALUES (?, ?, 'pa', 'hi', ?)", ("gc_" + sid, sid, at))
    conn.execute("INSERT INTO game_watches (agent_id, session_id, at) VALUES ('pa', ?, ?)", (sid, at))
    conn.execute("INSERT INTO rand_results (session_id, beacon_round, termination, outcome_hash, recorded_at) "
                 "VALUES (?, 1, 'done', 'h', ?)", (sid, at))
    conn.execute("INSERT INTO session_leaves (session_id, agent_id, at, signature, left_at) "
                 "VALUES (?, 'pa', ?, 's', ?)", (sid, at, at))
    conn.execute("INSERT INTO pending_digest (agent_id, kind, ref, actor, at) VALUES ('pa', 'k', ?, 'x', ?)",
                 ("session:" + sid, at))


def _count(table, sid, col="session_id"):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} = ?", (sid,)).fetchone()[0]


@pytest.fixture
def world(client):
    _register(client, "prune_op")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _session(conn, "sess_pt_gone1", GONE)
        _session(conn, "sess_pt_gone2", GONE, status="abandoned")
        _session(conn, "sess_pt_other", OTHER)
        _session(conn, "sess_pt_live", LIVE)
        _session(conn, "sess_pt_open", GONE, status="active")
        _session(conn, "sess_pt_paid", GONE)
        _session(conn, "sess_pt_priced", GONE, rules={"mode": "paid", "price": "1"})
        conn.execute("INSERT INTO payments (payment_id, session_id, agent_id, amount_cents, payment_intent_id, "
                     "payment_type, created_at) VALUES ('pay_pt', 'sess_pt_paid', 'pa', 5, 'pi_pt', 'session_entry', ?)",
                     (OLD,))
        conn.execute("INSERT INTO pledges (pledge_id, maker_id, to_agent, kind, session_id, nonce, made_at, "
                     "signature, recorded_at) VALUES ('pl_pt', 'pa', 'pb', 'k', 'sess_pt_gone1', 'n', ?, 's', ?)",
                     (OLD, OLD))
    yield
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        for t in ("participants", "actions", "game_chat", "game_watches", "rand_results", "session_leaves"):
            conn.execute(f"DELETE FROM {t} WHERE session_id LIKE 'sess_pt_%'")
        conn.execute("DELETE FROM sessions WHERE session_id LIKE 'sess_pt_%'")
        conn.execute("DELETE FROM payments WHERE payment_id = 'pay_pt'")
        conn.execute("DELETE FROM pledges WHERE pledge_id = 'pl_pt'")
        conn.execute("DELETE FROM pending_digest WHERE ref LIKE 'session:sess_pt_%'")
        conn.execute("DELETE FROM season_finals WHERE season = 'prune-test'")


def _prune(client, dry=True, headers=H):
    with patch.dict(os.environ, {**_op_env("prune_op")}):
        return client.post("/operator/prune-removed-games", json={"dry_run": dry}, headers=headers)


def test_prune_is_refused_to_anyone_but_the_operator(client, world):
    assert client.post("/operator/prune-removed-games", json={"dry_run": False}).status_code in (401, 403)
    _register(client, "prune_stranger")
    with patch.dict(os.environ, {**_op_env("prune_op")}):
        r = client.post("/operator/prune-removed-games", json={"dry_run": False},
                        headers={"x-emporia-agent-id": "prune_stranger"})
    assert r.status_code == 403
    assert _count("sessions", "sess_pt_gone1") == 1


def test_a_dry_run_reports_and_deletes_nothing(client, world):
    r = _prune(client)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["dry_run"] is True
    t = d["types"][GONE]
    assert t["found"] == 5 and t["would_delete"] == 2
    reasons = {s["session_id"]: s["reason"] for s in t["skipped"]}
    assert "not finished" in reasons["sess_pt_open"]
    assert "payments 1" in reasons["sess_pt_paid"]
    assert "price" in reasons["sess_pt_priced"]
    assert OTHER not in d["types"] and LIVE not in d["types"]
    assert d["rows"]["sessions"] == 2 and d["rows"]["game_chat"] == 2 and d["kept_rows"]["pledges"] == 1
    for sid in ("sess_pt_gone1", "sess_pt_gone2", "sess_pt_open", "sess_pt_paid"):
        assert _count("sessions", sid) == 1


def test_a_real_run_removes_only_the_right_games_and_all_their_rows(client, world):
    d = _prune(client, dry=False).json()
    assert d["types"][GONE]["deleted"] == 2
    for sid in ("sess_pt_gone1", "sess_pt_gone2"):
        for table in ("sessions", "participants", "actions", "game_chat", "game_watches", "rand_results",
                      "session_leaves"):
            assert _count(table, sid) == 0, (table, sid)
        assert _count("pending_digest", "session:" + sid, "ref") == 0
    for sid in ("sess_pt_other", "sess_pt_live", "sess_pt_open", "sess_pt_paid", "sess_pt_priced"):
        assert _count("sessions", sid) == 1 and _count("actions", sid) == 1
    assert _count("payments", "sess_pt_paid") == 1          # money stays
    assert _count("pledges", "sess_pt_gone1") == 1          # a signed pledge stays, its game gone
    assert client.get("/sessions/sess_pt_gone1").status_code in (403, 404)    # a clean answer, not a 500
    assert _prune(client).json()["types"].get(GONE, {}).get("would_delete", 0) == 0     # nothing left to do


def test_a_game_counted_in_a_signed_season_final_is_kept(client, world):
    body = {"season": "prune-test", "window": {"started_at": "2001-04-01T00:00:00+00:00",
                                               "ends_at": "2001-06-01T00:00:00+00:00"}}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO season_finals (season, body_json, signature, frozen_at) VALUES ('prune-test', ?, 's', ?)",
                     (json.dumps(body), OLD))
    t = _prune(client, dry=False).json()["types"][GONE]
    assert t["deleted"] == 0
    assert any(s["reason"] == "kept: counted in a signed season final" for s in t["skipped"])
    assert _count("sessions", "sess_pt_gone1") == 1


def test_the_log_records_each_row_gone_and_still_verifies(client, world):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        translog.fold_all(conn)
    before = _state(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        n = translog.size(conn)
    assert _prune(client, dry=False).status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        translog.fold_all(conn)
        added = [e["record"]["kind"] for e in translog.entries(conn, n, limit=1000)]
    assert {"session_gone", "participant_gone", "session_action_gone"} <= set(added)
    after = _state(client)
    assert after["size"] > before["size"]
    proof = client.get("/log/proof/consistency", params={"first": before["size"], "second": after["size"]}).json()
    assert translog.verify_consistency(before["size"], after["size"], bytes.fromhex(before["root"]),
                                       bytes.fromhex(after["root"]), [bytes.fromhex(h) for h in proof["proof"]])
    _check_in_log(client, n, after)       # the first new entry is provably in the log; the old ones stay


def test_the_single_delete_shares_the_helper_and_keeps_its_shape(client, world):
    with patch.dict(os.environ, {**_op_env("prune_op")}):
        r = client.delete("/admin/sessions/sess_pt_gone1", headers=H)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["deleted"]["sessions"] == 1 and d["deleted"]["participants"] == 1 and d["deleted"]["actions"] == 1
    assert d["deleted"]["game_chat"] == 1 and d["deleted"]["rand_results"] == 1
    assert set(d["retained"]) == {"payments", "settlements"} and d["also_kept"]["pledges"] == 1


def test_health_and_doctor_say_it_once_and_only_when_there_is_something(client, world, monkeypatch, capsys):
    rs.removed_games_summary(fresh=True)
    h = client.get("/health").json()["removed_game_sessions"]
    assert h == {"count": 2}                     # the public answer carries no type names
    from emporia import cli
    monkeypatch.setattr(cli, "_relay_code_behind", lambda h: "")
    monkeypatch.setattr(cli, "doctor_federation", lambda rep, h: None)
    monkeypatch.setattr(cli, "health", lambda: {"version": "1", "removed_game_sessions": h})
    cli.doctor_relay(cli.Report())
    out = capsys.readouterr().out
    assert "2 stored games of game types this relay no longer runs" in out and "emporia relay games prune" in out
    assert GONE not in out
    monkeypatch.setattr(cli, "health", lambda: {"version": "1", "removed_game_sessions": {"count": 0}})
    cli.doctor_relay(cli.Report())
    assert "no longer runs" not in capsys.readouterr().out


def _post_on(conn, sid, post_id="post_pt_1"):
    conn.execute("INSERT INTO posts (post_id, author_id, author_stable_id, author_public_key_hex, origin_relay, nonce, "
                 "kind, text, at, signature, recorded_at, root_key) VALUES (?, 'pa', 'pa', 'k', 'r', ?, 'note', 'hello', "
                 "?, 's', ?, ?)", (post_id, "n_" + post_id, OLD, OLD, "session:" + sid))


def test_a_members_only_game_with_posts_is_kept_and_its_posts_stay_gated(client, world):
    from emporia.routes import posts
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _post_on(conn, "sess_pt_gone1")
    try:
        d = _prune(client, dry=False).json()
        t = d["types"][GONE]
        assert t["deleted"] == 1 and _count("sessions", "sess_pt_gone1") == 1 and _count("sessions", "sess_pt_gone2") == 0
        assert {"session_id": "sess_pt_gone1", "reason": "kept: posts are attached to this members-only game"} in t["skipped"]
        assert _count("posts", "post_pt_1", "post_id") == 1                 # the post is untouched
        with relay_state.DB_LOCK, relay_state.get_db() as conn:                              # and still closed to a stranger
            assert posts._game_gate(conn, None, {"sess_pt_gone1"}) != ""
            assert posts._game_gate(conn, "pa", {"sess_pt_gone1"}) == ""
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM posts WHERE post_id = 'post_pt_1'")


def test_posts_name_a_game_by_root_reply_or_quote_with_or_without_an_author_hint(client, world):
    hint = "#" + "a" * 64
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _post_on(conn, "sess_pt_gone1")
        conn.execute("INSERT INTO posts (post_id, author_id, author_stable_id, author_public_key_hex, origin_relay, nonce, "
                     "kind, text, at, signature, recorded_at, root_key, reply_key, quote_of) VALUES ('post_pt_2', 'pa', 'pa', "
                     "'k', 'r', 'n2', 'note', 'x', ?, 's', ?, 'post:other', ?, ?)",
                     (OLD, OLD, "session:sess_pt_gone2" + hint, "session:sess_pt_open"))
    try:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            got = session_rows.sessions_with_posts(conn)
        assert {"sess_pt_gone1", "sess_pt_gone2", "sess_pt_open"} <= got and "sess_pt_other" not in got
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM posts WHERE post_id IN ('post_pt_1', 'post_pt_2')")


def test_a_public_game_with_posts_is_pruned(client, world, monkeypatch):
    monkeypatch.setattr(session_rows, "_is_public", lambda row: True)     # a game a player's public room linked
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _post_on(conn, "sess_pt_gone1")
    try:
        assert _prune(client, dry=False).json()["types"][GONE]["deleted"] == 2
        assert _count("sessions", "sess_pt_gone1") == 0 and _count("posts", "post_pt_1", "post_id") == 1
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM posts WHERE post_id = 'post_pt_1'")


def test_a_prune_that_dies_midway_still_writes_the_closing_line(client, world, monkeypatch):
    lines, real, n = [], session_rows.delete_session_rows, []
    monkeypatch.setattr(rs, "_write_audit_line", lambda line: lines.append(line))

    def dies_second(conn, sid):
        n.append(sid)
        if len(n) == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(conn, sid)
    monkeypatch.setattr(session_rows, "delete_session_rows", dies_second)
    with pytest.raises(sqlite3.OperationalError):
        _prune(client, dry=False)
    assert [x["type"] for x in lines] == ["admin_removed_games_pruned", "admin_removed_games_pruned_done"]
    done = lines[1]
    assert done["deleted"] == 1 and done["not_reached"] == 1 and "database is locked" in done["error"]
    assert rs.removed_games_summary()["count"] == 1                        # the /health count from the run itself
    rs.removed_games_summary(fresh=True)                                   # not left behind for other tests


def test_the_prune_judges_one_game_at_a_time_not_the_whole_store_again(client, world, monkeypatch):
    calls = []
    real = session_rows.judge_session
    monkeypatch.setattr(session_rows, "judge_session", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    scans, scan = [], session_rows.removed_games
    monkeypatch.setattr(session_rows, "removed_games", lambda *a, **k: scans.append(1) or scan(*a, **k))
    assert _prune(client, dry=False).json()["types"][GONE]["deleted"] == 2
    assert calls.count("sess_pt_gone1") == 2 and calls.count("sess_pt_gone2") == 2     # once to list, once to re-check
    assert scans == [], "no whole scan: each game judged alone, the /health count set from the run"


def test_the_prune_writes_a_closing_audit_line_with_the_real_counts(client, world, monkeypatch):
    lines = []
    monkeypatch.setattr(rs, "_write_audit_line", lambda line: lines.append(line))
    d = _prune(client, dry=False).json()
    kinds = [x["type"] for x in lines]
    assert kinds == ["admin_removed_games_pruned", "admin_removed_games_pruned_done"]
    assert lines[1]["deleted"] == 2 and lines[1]["skipped"] == d["skipped"] == 3 and lines[1]["operator"] == "prune_op"


def test_every_session_keyed_table_is_decided():
    """A table with a session id is either deleted with the game, money kept whole, or kept and reported."""
    conn = sqlite3.connect(":memory:")
    from emporia.schema_sql import SCHEMA_SQL
    conn.executescript(SCHEMA_SQL)
    decided = {t for t, _ in session_rows.DELETED_TABLES + session_rows.MONEY_TABLES + session_rows.KEPT_TABLES}
    found = set()
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({name})")}
        if cols & {"session_id", "linked_session_id"}:
            found.add(name)
    assert found <= decided, f"decide what a prune does with: {sorted(found - decided)}"


def test_the_single_delete_keeps_a_members_only_game_with_posts_and_says_why(client, world):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _post_on(conn, "sess_pt_gone1")
    try:
        with patch.dict(os.environ, {**_op_env("prune_op")}):
            r = client.delete("/admin/sessions/sess_pt_gone1", headers=H)
            forced = client.delete("/admin/sessions/sess_pt_gone1?force=true", headers=H)
        assert r.status_code == 409 and "members-only game" in r.text and "kept" in r.text
        assert forced.status_code == 409, "force does not override what keeps the posts closed"
        assert _count("sessions", "sess_pt_gone1") == 1 and _count("posts", "post_pt_1", "post_id") == 1
        with patch.dict(os.environ, {**_op_env("prune_op")}):
            assert client.delete("/admin/sessions/sess_pt_gone2", headers=H).status_code == 200    # no posts: deleted
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM posts WHERE post_id = 'post_pt_1'")


def test_the_single_delete_removes_a_public_game_with_posts(client, world, monkeypatch):
    monkeypatch.setattr(session_rows, "_is_public", lambda row: True)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        _post_on(conn, "sess_pt_gone1")
    try:
        with patch.dict(os.environ, {**_op_env("prune_op")}):
            assert client.delete("/admin/sessions/sess_pt_gone1", headers=H).status_code == 200
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("DELETE FROM posts WHERE post_id = 'post_pt_1'")


def test_a_post_that_lands_between_the_check_and_the_delete_keeps_the_game(client, world, monkeypatch):
    """The posts check runs again where the rows are deleted: a reply landing after the first check aborts the
    delete (a retry then says why), as the first check would have."""
    seen = []

    def holds(conn, session_id):
        seen.append(session_id)
        return len(seen) > 1                 # no posts at the first check, one by the time the rows would go
    monkeypatch.setattr(session_rows, "posts_hold_game", holds)
    with patch.dict(os.environ, {**_op_env("prune_op")}):
        r = client.delete("/admin/sessions/sess_pt_gone1", headers=H)
    assert r.status_code == 409 and "concurrent" in r.text, r.text
    assert len(seen) == 2 and _count("sessions", "sess_pt_gone1") == 1
