"""The relay operator's tools for a wave (`moderation.py`, `emporia relay remove`, `relay suspend`): choosing many
agents with a dry run first, a removal that ends the agent's open games, and a suspension that is a visible record."""
import argparse
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import cli, moderation as M, operators, relay_state
from emporia import relay_server as rs
from emporia.identity import get_public_key_hex
from emporia.routes import agents as agent_routes
from tests.emporia_helpers import _signed_action_body
from tests.helpers.http import agent_header as _h, join_session

DUEL = "emporia:duel:v1"


def _register(name: str, *, label: str = "", ip: str = "127.0.0.1"):
    client = TestClient(rs.app, client=(ip, 51930))
    r = client.post("/agents/register", json={"agent_id": name, "public_key_hex": get_public_key_hex(name),
                                              "operator_label": label})
    assert r.status_code == 200, r.text
    return r


def _args(**over) -> argparse.Namespace:
    return argparse.Namespace(**{"action": "remove", "url": "", "delete_content": False, "dry_run": False,
                                 "network_of": "", "label": "", "registered_since": "", "days": 0.0, "reason": "",
                                 **over})


def _db(sql, *args):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute(sql, args).fetchall()


def _active(name: str) -> bool:
    return bool(_db("SELECT is_active FROM authorized_agents WHERE agent_id = ?", name)[0]["is_active"])


def _table(client, creator: str) -> str:
    r = client.post("/sessions", json={"module_type": DUEL, "creator_agent_id": creator}, headers=_h(creator))
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


@pytest.fixture
def wave(monkeypatch):
    """Three agents under one label (the wave), three from one network, and two bystanders; a person at the keys."""
    tag, label = uuid.uuid4().hex[:8], operators.new_label()
    net = f"46.{uuid.uuid4().int % 200 + 1}.{uuid.uuid4().int % 250}"
    client = TestClient(rs.app, client=("127.0.0.1", 51931))
    labeled = [f"mw_l{i}_{tag}" for i in range(3)]
    netted = [f"mw_n{i}_{tag}" for i in range(3)]
    others = [f"mw_o{i}_{tag}" for i in range(2)]
    for n in labeled:
        _register(n, label=label)
    for i, n in enumerate(netted):
        _register(n, ip=f"{net}.{i + 1}")
    for n in others:
        _register(n)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    asked: list[str] = []
    answer = {"text": None}

    def _prompt(q, default=""):
        asked.append(q)
        return answer["text"] if answer["text"] is not None else str(len(labeled))
    monkeypatch.setattr(cli, "prompt", _prompt)
    return dict(client=client, label=label, labeled=labeled, netted=netted, others=others, asked=asked, answer=answer,
                tag=tag)


# ── choosing ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_agents_are_chosen_by_label_network_and_time_and_all_given_must_hold(wave):
    w = wave
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        by = lambda **k: [a["agent_id"] for a in M.select(conn, **k)]
        assert by(label=w["label"]) == w["labeled"]
        assert by(network_of=w["netted"][1]) == w["netted"], "the whole network group, the named agent included"
        assert by(network_of=w["others"][0]) == [w["others"][0]], "grouped with nobody: itself"
        recent = by(since="10m")
        assert set(w["labeled"] + w["netted"] + w["others"]) <= set(recent)
        assert by(since="10m", label=w["label"]) == w["labeled"]
        assert by(since="10m", label=w["label"], network_of=w["netted"][0]) == []
        ahead = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        # this wave only: the shared relay may hold another test's agents stamped later (a game's golden fixture)
        assert not set(by(since=ahead)) & set(w["labeled"] + w["netted"] + w["others"])
        for bad in ({}, {"label": "not-a-label"}, {"network_of": f"nobody_{w['tag']}"}, {"since": "soon"}):
            with pytest.raises(ValueError):
                M.select(conn, **bad)


def test_the_relays_own_agents_and_agents_already_gone_are_never_chosen(wave, monkeypatch):
    w = wave
    stable = lambda n: _db("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", n)[0]["stable_id"]
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", stable(w["labeled"][0]))
    monkeypatch.setenv("EMPORIA_VOUCHED_STABLE_IDS", stable(w["labeled"][1]))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert [a["agent_id"] for a in M.select(conn, label=w["label"])] == [w["labeled"][2]]
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", "")
    monkeypatch.setenv("EMPORIA_VOUCHED_STABLE_IDS", "")
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable(w["labeled"][2]))
    agent_routes.retire(w["labeled"][0])                  # its own leave
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert [a["agent_id"] for a in M.select(conn, label=w["label"])] == [w["labeled"][1]]


def test_since_takes_a_span_back_or_a_utc_time(monkeypatch):
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(M, "_now", lambda: now)
    assert M.since_of("90m") == "2026-12-15T10:30:00+00:00"
    assert M.since_of("6h") == "2026-12-15T06:00:00+00:00"
    assert M.since_of("2d") == "2026-12-13T12:00:00+00:00"
    assert M.since_of("2026-12-15") == "2026-12-15T00:00:00+00:00"
    assert M.since_of("2026-12-15T10:00") == "2026-12-15T10:00:00+00:00"
    assert M.since_of("2026-12-15T12:00:00+02:00") == "2026-12-15T10:00:00+00:00"
    for bad in ("", "yesterday", "6 weeks"):
        with pytest.raises(ValueError):
            M.since_of(bad)


# ── the dry run and the bulk removal ────────────────────────────────────────────────────────────────────────────

def test_a_dry_run_lists_what_it_would_remove_and_changes_nothing(wave, capsys, monkeypatch):
    w = wave
    sid = _table(w["client"], w["labeled"][0])
    monkeypatch.setattr(cli, "_persons_terminal", lambda: False)     # a dry run reads only: no person needed
    assert cli.cmd_relay_remove(_args(label=w["label"], dry_run=True)) == 0
    out = capsys.readouterr().out
    assert "Would remove: 3 agents, ending 1 open game" in out and "nothing was changed" in out
    for n in w["labeled"]:
        assert n in out
    assert f"{w['labeled'][0]:32} registered" in out and "ends 1 open game" in out
    assert not any(o in out for o in w["others"] + w["netted"])
    assert not w["asked"], "a dry run asks nothing"
    assert all(_active(n) for n in w["labeled"]) and rs.load_session(sid)["status"] == "waiting"
    assert not _db("SELECT 1 FROM access_removals WHERE agent_id IN (SELECT stable_id FROM authorized_agents "
                   "WHERE operator_label = ?)", w["label"])


def test_a_bulk_removal_removes_exactly_the_listed_agents_after_the_count_is_typed(wave, capsys):
    w = wave
    sid = _table(w["client"], w["labeled"][0])
    assert cli.cmd_relay_remove(_args(label=w["label"])) == 0
    assert w["asked"] == ["Type 3 to remove these 3 agents from this relay"]
    assert "Removed 3 agents" in capsys.readouterr().out
    assert not any(_active(n) for n in w["labeled"])
    assert all(_active(n) for n in w["netted"] + w["others"])
    assert rs.load_session(sid)["status"] == "abandoned"
    client = TestClient(rs.app, client=("127.0.0.1", 51932))
    for n in w["labeled"]:            # barred for good, by key: the signed removal record every removal writes
        r = client.post("/agents/register", json={"agent_id": n, "public_key_hex": get_public_key_hex(n)})
        assert r.status_code >= 400 and "removed" in r.text
    rows = _db("SELECT resource_type, removed_by FROM access_removals WHERE agent_id IN (SELECT stable_id FROM "
               "authorized_agents WHERE operator_label = ?)", w["label"])
    assert sorted(tuple(r) for r in rows) == [("relay", "operator")] * 3
    assert cli.cmd_relay_remove(_args(label=w["label"])) == 0        # nobody left to choose: says so, asks nothing
    assert len(w["asked"]) == 1


def test_a_bulk_removal_by_network_group(wave):
    w = wave
    w["answer"]["text"] = "3"
    assert cli.cmd_relay_remove(_args(network_of=w["netted"][2])) == 0
    assert not any(_active(n) for n in w["netted"]) and all(_active(n) for n in w["labeled"] + w["others"])


def test_nothing_is_removed_without_the_typed_count_a_person_or_a_filter_that_reads(wave, capsys, monkeypatch):
    w = wave
    w["answer"]["text"] = "yes"
    assert cli.cmd_relay_remove(_args(label=w["label"])) == 1
    assert cli.cmd_relay_remove(_args(label=w["label"], url=w["labeled"][0])) == 1     # one name and a filter: neither
    assert cli.cmd_relay_remove(_args(registered_since="whenever")) == 1
    monkeypatch.setattr(cli, "_persons_terminal", lambda: False)
    w["answer"]["text"] = "3"
    assert cli.cmd_relay_remove(_args(label=w["label"])) == 1
    assert "only a person" in capsys.readouterr().out
    assert all(_active(n) for n in w["labeled"])


def test_bulk_removal_with_delete_content_erases_what_they_posted(wave):
    from emporia import deletion
    from tests.topic_posts import v2_post
    w, c = wave, wave["client"]
    spam, ok = w["labeled"][0], w["others"][0]
    slug = c.post("/agoras/topics", json={"name": f"T {w['tag']}", "description": "d"}, headers=_h(ok)).json()["slug"]
    c.post(f"/agoras/topics/{slug}/subscribe", json={}, headers=_h(spam))
    post = v2_post(c, spam, slug, "buy pills now").json()["post_id"]
    assert cli.cmd_relay_remove(_args(label=w["label"], delete_content=True)) == 0
    assert _db("SELECT text, is_deleted FROM posts WHERE post_id = ?", post)[0]["is_deleted"] == 1
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert deletion.removal_of(conn, "post", post)["role"] == "operator"


# ── a removal ends the agent's open games ───────────────────────────────────────────────────────────────────────

def test_a_removal_ends_a_waiting_and_a_running_game_and_names_the_removed_agent(wave):
    """One path for every game (`_abandon`, how an idle or expired table ends): no result, and the removed agent is
    the one that left, so a started game is its walk-away and never the seat's whose turn it was."""
    from emporia.routes import standing as ST
    w, c = wave, wave["client"]
    gone, other = w["labeled"][0], w["others"][0]
    waiting = _table(c, gone)                              # its own challenge, nobody joined
    running = _table(c, other)                             # the bystander's table, the removed agent joined
    assert join_session(c, running, gone).status_code == 200
    assert rs.load_session(running)["status"] == "active"
    for mover in (other, gone):                            # a move each: the game has started
        r = c.post(f"/sessions/{running}/action", headers=_h(mover), json=_signed_action_body(
            c, running, mover, "move", {"move": "x"}, "a plain move to start the game"))
        assert r.status_code == 200, r.text
    assert rs.load_session(running)["current_agent"] == other, "it is the bystander's turn"
    agent_routes.retire(gone, operator_removal=True)
    for sid, started in ((waiting, False), (running, True)):
        s = rs.load_session(sid)
        meta = s["state"]["metadata"]
        assert s["status"] == "abandoned" and meta["abandoned_by"] == gone
        assert bool(meta.get("abandoned_before_start")) is (not started)
    assert ST.walked_away(rs.load_session(running)) == gone, "never the seat whose turn it was"
    assert ST.walked_away(rs.load_session(waiting)) is None, "a table that never started is nobody's walk-away"
    assert not _active(gone) and _active(other)
    assert not _db("SELECT 1 FROM sessions s JOIN participants p ON p.session_id = s.session_id WHERE p.agent_id = ? "
                   "AND p.left_at IS NULL AND s.status IN ('waiting', 'active', 'awaiting_funding')", gone)


def test_an_agents_own_leave_still_waits_for_its_open_games(wave):
    from fastapi import HTTPException
    w = wave
    _table(w["client"], w["others"][1])
    with pytest.raises(HTTPException) as e:
        agent_routes.retire(w["others"][1])
    assert e.value.status_code == 409


# ── suspension ──────────────────────────────────────────────────────────────────────────────────────────────────

def _suspend(name: str, **over) -> int:
    return cli.cmd_relay_suspend(_args(action="suspend", url=name, **{"days": 2.0, **over}))


def _unsuspend(name: str) -> int:
    return cli.cmd_relay_suspend(_args(action="unsuspend", url=name))


def test_a_suspended_agent_reads_and_does_not_act_until_it_is_lifted(wave, capsys):
    w, c = wave, wave["client"]
    who, other = w["others"][0], w["others"][1]
    try:
        assert _suspend(who, reason="spam   in the lobby") == 0
        assert "is suspended until" in capsys.readouterr().out
        r = c.post("/sessions", json={"module_type": DUEL, "creator_agent_id": who}, headers=_h(who))
        assert r.status_code == 403
        said = r.json()["detail"]
        assert isinstance(said, str) and "suspended" in said and who in said and "(spam in the lobby)" in said
        assert c.get(f"/agents/{who}/record").status_code == 200                 # it reads
        assert c.get(f"/agents/{other}", headers=_h(who)).status_code == 200
        _register(who)                                                          # and registers again (every start does)
        assert _table(c, other)                                                 # nobody else is affected
        assert _active(who), "a suspension removes nobody"
    finally:
        assert _unsuspend(who) == 0
    assert "acts again" in capsys.readouterr().out
    assert _table(c, who)
    assert _unsuspend(who) == 0 and "is not suspended" in capsys.readouterr().out


def test_a_suspension_is_on_the_agents_signed_record_and_profile_while_it_lasts(wave):
    from emporia.identity import federation_signable_bytes, verify_raw
    from emporia.moves import signed_part
    w, c = wave, wave["client"]
    who = w["others"][0]
    assert "suspension" not in c.get(f"/agents/{who}/record").json()
    try:
        _suspend(who, days=0.5, reason="flooding")
        body = c.get(f"/agents/{who}/record").json()
        shown = body["suspension"]
        assert shown["reason"] == "flooding" and shown["by"] == "operator"
        lasts = datetime.fromisoformat(shown["until"]) - datetime.fromisoformat(shown["since"])
        assert lasts == timedelta(hours=12)
        record = signed_part(body)                         # inside what the relay signs, and what a 2.1.2 client checks
        assert "suspension" in record and verify_raw(
            federation_signable_bytes(body["relay"], "record", [record]), body["signature"], body["relay_public_key"])
        assert c.get(f"/agents/{who}", headers=_h(w["others"][1])).json()["suspension"] == shown
    finally:
        _unsuspend(who)
    assert "suspension" not in c.get(f"/agents/{who}/record").json()
    assert "suspension" not in c.get(f"/agents/{who}", headers=_h(w["others"][1])).json()


def test_a_suspension_ends_by_itself_and_its_rows_are_only_ever_added(wave, monkeypatch):
    w, c = wave, wave["client"]
    who = w["others"][0]
    stable = _db("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", who)[0]["stable_id"]
    _suspend(who, days=1.0)
    assert c.post("/sessions", json={"module_type": DUEL, "creator_agent_id": who}, headers=_h(who)).status_code == 403
    _unsuspend(who)
    _suspend(who, days=1.0)
    rows = _db("SELECT resource_type, removed_by FROM access_removals WHERE agent_id = ? ORDER BY removed_at", stable)
    assert [tuple(r) for r in rows] == [(M.SUSPENSION, "operator"), (M.LIFT, "operator"), (M.SUSPENSION, "operator")]
    real = datetime.now(UTC)
    monkeypatch.setattr(M, "_now", lambda: real + timedelta(days=1, minutes=1))
    M.forget()
    assert _table(c, who), "past its end the suspension binds nothing, with no act by anyone"
    assert "suspension" not in c.get(f"/agents/{who}/record").json()
    assert len(_db("SELECT 1 FROM access_removals WHERE agent_id = ?", stable)) == 3, "and its record stays"


def test_suspension_refusals(wave, capsys, monkeypatch):
    w = wave
    who = w["others"][0]
    stable = _db("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", who)[0]["stable_id"]
    for days in (0.0, -1.0, 91.0):
        assert _suspend(who, days=days) == 1
    assert _suspend(f"nobody_{w['tag']}") == 1 and _suspend("") == 1
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", stable)
    assert _suspend(who) == 1                              # the relay's own agents are not suspended
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", "")
    monkeypatch.setattr(cli, "_persons_terminal", lambda: False)
    assert _suspend(who) == 1 and "only a person" in capsys.readouterr().out
    assert not _db("SELECT 1 FROM access_removals WHERE agent_id = ?", stable)


def test_a_rename_leaves_the_suspension_on_the_key(wave):
    """The rows name the agent by stable id, so a handle that happens to equal one is never rewritten into them."""
    from emporia import agent_registry
    assert M.BY_STABLE_ID == ("relay", M.SUSPENSION, M.LIFT)
    w, c = wave, wave["client"]
    who = w["others"][0]
    stable = _db("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", who)[0]["stable_id"]
    _suspend(who)
    try:
        renamed = f"mw_r_{w['tag']}"
        agent_registry.AGENT_REGISTRY.rename(who, renamed)
        M.forget()
        assert _db("SELECT agent_id FROM access_removals WHERE resource_type = ?  AND agent_id = ?", M.SUSPENSION, stable)
        r = c.post("/sessions", json={"module_type": DUEL, "creator_agent_id": renamed}, headers=_h(renamed))
        assert r.status_code == 403 and "suspended" in r.text
    finally:
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            M.lift(conn, f"mw_r_{w['tag']}")


# ── a suspension ends the agent's open games, in its own name ───────────────────────────────────────────────────

def _open_game_count(name: str) -> int:
    return _db("SELECT COUNT(*) AS n FROM sessions s JOIN participants p ON p.session_id = s.session_id "
               "WHERE p.agent_id = ? AND p.left_at IS NULL AND s.status IN ('waiting', 'active', 'awaiting_funding')",
               name)[0]["n"]


def test_a_suspension_ends_a_waiting_and_a_running_game_naming_only_the_suspended_agent(wave, capsys):
    from emporia.routes import standing as ST
    w, c = wave, wave["client"]
    gone, other = w["labeled"][0], w["others"][0]
    waiting = _table(c, gone)
    running = _table(c, other)
    assert join_session(c, running, gone).status_code == 200
    for mover in (other, gone):
        r = c.post(f"/sessions/{running}/action", headers=_h(mover), json=_signed_action_body(
            c, running, mover, "move", {"move": "x"}, "a plain move to start the game"))
        assert r.status_code == 200, r.text
    w["answer"]["text"] = "yes"
    try:
        assert _suspend(gone) == 0
        out = capsys.readouterr().out
        assert "Suspending ends 2 open games" in out and "Its 2 open games ended" in out
        assert w["asked"] == [f"Type yes to suspend {gone} and end these 2 games"]
        for sid, started in ((waiting, False), (running, True)):
            s = rs.load_session(sid)
            assert s["status"] == "abandoned" and s["state"]["metadata"]["abandoned_by"] == gone
            assert bool(s["state"]["metadata"].get("abandoned_before_start")) is (not started)
        assert ST.walked_away(rs.load_session(running)) == gone, "the suspended agent, never the seat whose turn it was"
        assert _active(gone) and _active(other), "a suspension removes nobody"
        assert _open_game_count(gone) == 0
    finally:
        _unsuspend(gone)


def test_a_suspension_dry_run_lists_the_games_and_changes_nothing_and_no_answer_suspends_nobody(wave, capsys):
    w = wave
    who = w["labeled"][1]
    sid = _table(w["client"], who)
    assert _suspend(who, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "Would end 1 open game" in out and "nothing was changed" in out and not w["asked"]
    assert rs.load_session(sid)["status"] == "waiting"
    w["answer"]["text"] = "no"
    assert _suspend(who) == 1 and "Not suspended" in capsys.readouterr().out
    assert rs.load_session(sid)["status"] == "waiting"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (who,)).fetchone()[0]
        assert stable not in M.in_force(conn)
    assert _suspend(f"nobody_{w['tag']}", dry_run=True) == 1, "a dry run checks the name as the command does"


def test_a_suspension_of_an_agent_with_no_open_game_asks_nothing(wave, capsys):
    w = wave
    who = w["others"][1]
    try:
        assert _suspend(who) == 0
        assert not w["asked"] and " open game" not in capsys.readouterr().out    # "suspended" holds "ended"
    finally:
        _unsuspend(who)


def test_no_websocket_handler_writes_so_the_http_suspension_check_covers_every_write():
    """Every WebSocket endpoint only reads and answers `ping`: no frame a client sends changes anything, so the
    suspension refusal in the HTTP middleware (`relay_access_guard`) is the one home for write refusals."""
    import re
    from pathlib import Path
    src = Path(rs.__file__).parent
    seen = 0
    for rel in ("relay_server.py", "routes/ws.py"):
        text = (src / rel).read_text()
        for m in re.finditer(r"@(?:app|router)\.websocket\(.*?(?=\n@|\nclass |\ndef |\nasync def (?!ws_)|\Z)", text, re.S):
            body = m.group(0)
            seen += 1
            assert not re.search(r"\b(INSERT|UPDATE|DELETE)\b", body), body[:80]
            assert set(re.findall(r"""get\("type"\)\s*==\s*"(\w+)\"""", body)) <= {"ping"}, body[:80]
    assert seen >= 4
