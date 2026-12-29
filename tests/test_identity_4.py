"""Identity round 4 (the review of round 3): an ungroup that is one agent leaving its network group, label history
read pairwise (never chained), an undo and a rate limit for labels, and the smaller findings."""
import random
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import operators as O
from emporia import relay_server as rs
from emporia import relay_state
from tests.ids import stable_of
from tests.emporia_helpers import _register_keyed
from tests.helpers.http import agent_header as as_

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
LIARS = "emporia:liars-dice:v1"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51411))


def _agents(client, *kinds):
    tag = uuid.uuid4().hex[:6]
    names = [f"i4_{k}_{tag}" for k in kinds]
    for n in names:
        _register_keyed(client, n)
    return names


def _who():
    from emporia.routes import standing
    rs.forget_who()
    return standing._who()


def _star(client, monkeypatch):
    """An operator agent and a star x <- a, b registered from one network (x first)."""
    from emporia.routes import agents
    op, x, a, b = _agents(client, "op", "x", "a", "b")
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of(op))
    net = f"203.{random.randint(1, 250)}.{random.randint(1, 250)}"
    for i, n in enumerate((x, a, b), 1):
        agents.record_network(n, f"{net}.{i}")
    return op, x, a, b, net


def _ungroup(client, op, a, b):
    return client.post("/operator/ungroup", json={"a": a, "b": b}, headers=as_(op))


def _label(name, label):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (label, name))
    rs.forget_who()


def _log(name, previous, label, days_ago=60):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                     (stable_of(name), previous, label, (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()))
    rs.forget_who()


# ── F1: ungroup is one agent leaving its network group ───────────────────────

def test_ungroup_takes_the_named_agent_out_of_its_network_group_and_touches_no_one_else(client, monkeypatch):
    op, x, a, b, _ = _star(client, monkeypatch)
    who = _who()
    assert who[x].operator == who[a].operator == who[b].operator
    r = _ungroup(client, op, a, b)
    assert r.status_code == 200, r.text
    who = _who()
    assert who[a].operator not in (who[x].operator, who[b].operator), "a left network grouping"
    assert who[b].operator == who[x].operator, "b and x stay grouped: only a was named"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        rows = {r["agent_id"]: r for r in conn.execute("SELECT * FROM authorized_agents")}
    assert rows[b]["network_group"] == stable_of(x) and rows[b]["network_hash"], "b's own link and hash are untouched"


def test_ungroup_still_works_when_the_hashes_have_aged_out(client, monkeypatch):
    op, x, a, b, _ = _star(client, monkeypatch)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET network_hash = '' WHERE agent_id IN (?,?,?)", (x, a, b))
    assert _who()[a].operator == _who()[b].operator
    r = _ungroup(client, op, a, b)
    assert r.status_code == 200, r.text
    who = _who()
    assert who[a].operator != who[b].operator and who[a].operator != who[x].operator


def test_a_restart_inside_the_window_does_not_group_the_agent_again(client, monkeypatch):
    from emporia.routes import agents
    op, x, a, b, net = _star(client, monkeypatch)
    assert _ungroup(client, op, a, x).status_code == 200
    agents.record_network(a, f"{net}.2")            # a registers again (every start does)
    who = _who()
    assert who[a].operator not in (who[x].operator, who[b].operator)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        mine = conn.execute("SELECT network_hash, network_group FROM authorized_agents WHERE agent_id = ?", (a,)).fetchone()
    assert mine["network_hash"] == "" or mine["network_group"] != stable_of(b), "never linked afresh"


def test_ungroup_answers_404_only_when_the_two_are_already_apart(client, monkeypatch):
    op, x, a, b, _ = _star(client, monkeypatch)
    assert _ungroup(client, op, a, b).status_code == 200
    again = _ungroup(client, op, a, b)
    assert again.status_code == 404 and "not grouped by network" in again.text
    stranger = _agents(client, "s")[0]
    assert _ungroup(client, op, a, stranger).status_code == 404


def test_assign_skips_every_network_edge_of_an_agent_that_left():
    def row(n, link="", h=""):
        return {"agent_id": n, "operator_label": "", "stable_id": f"s-{n}", "network_hash": h, "network_group": link,
                "registered_at": (NOW - timedelta(days=1)).isoformat()}
    rows = [row("x", h="h"), row("a", "s-x", "h"), row("b", "s-x", "h")]
    ops = O.assign(rows, NOW.timestamp())
    assert ops["x"] == ops["a"] == ops["b"]
    ops = O.assign(rows, NOW.timestamp(), left={"s-a"})
    assert ops["a"] != ops["x"] and ops["a"] != ops["b"] and ops["b"] == ops["x"]
    ops = O.assign(rows, NOW.timestamp(), left={"s-x"})     # the hub left: a and b are still alongside each other
    assert ops["x"] not in (ops["a"], ops["b"]) and ops["a"] == ops["b"]


# ── F2: label history is read pairwise, never chained ────────────────────────

def test_an_agent_that_held_two_labels_does_not_join_their_holders_to_each_other(client):
    from emporia import operators
    va, vb, x = _agents(client, "va", "vb", "x")
    la, lb, lx = O.new_label(), O.new_label(), O.new_label()
    _label(va, la)
    _label(vb, lb)
    _label(x, lx)
    _log(x, "", la)
    _log(x, la, lb)
    _log(x, lb, lx)
    who = _who()
    assert operators.same_operator(x, va, who) and operators.same_operator(x, vb, who)
    assert not operators.same_operator(va, vb, who), "x bridges nobody"
    assert who[va].operator != who[vb].operator


def test_a_label_change_does_not_free_an_agent_from_its_old_operator(client):
    from emporia import operators
    a, b = _agents(client, "a", "b")
    la, lb = O.new_label(), O.new_label()
    _label(a, la)
    _label(b, lb)
    _log(b, "", la)
    _log(b, la, lb)
    assert operators.same_operator(a, b, _who())


def test_the_pairwise_reading_is_what_craft_counts(client):
    from emporia import progression
    va, vb, x = _agents(client, "va", "vb", "x")
    la, lb, lx = O.new_label(), O.new_label(), O.new_label()
    for n, lab in ((va, la), (vb, lb), (x, lx)):
        _label(n, lab)
    _log(x, "", la)
    _log(x, la, lb)
    _log(x, lb, lx)
    who = _who()
    assert O.shares_an_operator([va, x], who) and O.shares_an_operator([vb, x], who)
    assert not O.shares_an_operator([va, vb], who)
    assert isinstance(who[va], progression.Who)


def test_the_relay_operator_can_release_one_label_of_one_agent(client, monkeypatch):
    from emporia import operators
    op, va, x = _agents(client, "op", "va", "x")
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of(op))
    la, lx = O.new_label(), O.new_label()
    _label(va, la)
    _label(x, lx)
    _log(x, "", la)
    _log(x, la, lx)
    assert operators.same_operator(x, va, _who())
    body = {"agent": x, "label": la}
    assert client.post("/operator/release-label", json=body, headers=as_(va)).status_code == 403
    for bad in ({}, {"agent": x}, {"agent": "!!", "label": la}, {"agent": x, "label": "nope"}, [1]):
        r = client.post("/operator/release-label", json=bad, headers=as_(op))
        assert r.status_code == 400, (bad, r.status_code, r.text)
    r = client.post("/operator/release-label", json=body, headers=as_(op))
    assert r.status_code == 200, r.text
    assert not operators.same_operator(x, va, _who())
    assert client.post("/operator/release-label", json=body, headers=as_(op)).status_code == 404


def test_a_second_label_change_inside_30_days_keeps_the_held_label(client):
    from emporia import identity
    (a,) = _agents(client, "a")
    pub = identity.get_public_key_hex(a)

    def reg(label):
        return client.post("/agents/register", json={"agent_id": a, "public_key_hex": pub, "operator_label": label})
    l1, l2, l3 = O.new_label(), O.new_label(), O.new_label()
    assert reg(l1).status_code == 200, "the first declaration is free"
    assert reg(l1).status_code == 200, "the same label again is no change"
    assert reg(l2).status_code == 200, "one change"
    r = reg(l3)
    assert r.status_code == 200 and r.json()["operator_label"] == l2, "round 5: the held label is kept, not a 403"
    assert "30 days" in r.json()["label_note"] and "label" in r.json()["label_note"]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # a month later the next change is allowed
        conn.execute("UPDATE operator_log SET recorded_at = ? WHERE stable_id = ?",
                     ((datetime.now(UTC) - timedelta(days=31)).isoformat(), stable_of(a)))
    assert reg(l3).status_code == 200


def test_label_texts_no_longer_promise_a_separate_operator():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    for rel in ("src/emporia/cli/house_operator.py", "src/emporia/cli/parser_relay.py", "docs/cli.md", "docs/protocol.md"):
        text = (root / rel).read_text()
        assert "a separate operator" not in text and "separate operator from your other" not in text, rel


# ── F3: the Craft table follows an ungroup at once ───────────────────────────

def test_the_craft_table_reflects_an_ungroup_at_once(client, monkeypatch):
    from emporia.routes import standing
    op, x, a, b, _ = _star(client, monkeypatch)
    assert standing._craft_table()[2][a].operator == standing._craft_table()[2][b].operator
    assert _ungroup(client, op, a, b).status_code == 200
    w = standing._craft_table()[2]
    assert w[a].operator != w[b].operator


# ── F4: bad input is a 400 ───────────────────────────────────────────────────

def test_bad_ungroup_bodies_are_400_not_500(client, monkeypatch):
    op, x, a, b, _ = _star(client, monkeypatch)
    c = TestClient(rs.app, client=("127.0.0.1", 51411), raise_server_exceptions=False)
    for body in ({}, {"a": a}, {"a": "!!", "b": b}, {"a": a, "b": a}, [1], "text", {"a": 1, "b": 2}):
        r = c.post("/operator/ungroup", json=body, headers=as_(op))
        assert r.status_code == 400, (body, r.status_code, r.text)


# ── F5: the notice reaches a person; the operator can list the groups ────────

def test_the_register_tool_and_cli_pass_the_network_note_on(monkeypatch, capsys):
    from emporia import mcp_server as ms
    from emporia import register_run
    from emporia.mcp_tools import identity as tool

    class R:
        status_code = 200

        def json(self):
            return {"agent_id": "i4_notice", "network_grouped": True, "network_note": "grouped: ask the operator"}
    monkeypatch.setattr(ms.httpx, "post", lambda url, **k: R() if url.endswith("/agents/register") else type(
        "C", (), {"raise_for_status": lambda s: None, "json": lambda s: {"challenge_id": "c", "nonce": "ab" * 16}})())
    monkeypatch.setattr(ms, "_publish_relay_list", lambda *a, **k: "ok")
    monkeypatch.setattr(ms, "_keep_own_record", lambda *a, **k: None)
    monkeypatch.setattr(ms, "_archive_in_background", lambda *a, **k: None)
    out = tool.register_agent(agent_id="i4_notice")
    assert out["success"] is True and out["network_note"] == "grouped: ask the operator", out
    register_run.run("i4_notice")
    assert "note: grouped: ask the operator" in capsys.readouterr().out


def test_the_operator_status_lists_the_network_groups(client, monkeypatch):
    op, x, a, b, _ = _star(client, monkeypatch)
    r = client.get("/operator/status", headers=as_(op))
    assert r.status_code == 200, r.text
    groups = r.json()["network_groups"]
    mine = [g for g in groups if {x, a, b} <= set(g)]
    assert mine and "hash" not in str(mine) and "198" not in str(mine)
    assert _ungroup(client, op, a, b).status_code == 200
    groups = client.get("/operator/status", headers=as_(op)).json()["network_groups"]
    assert not [g for g in groups if {a, b} <= set(g)]
    from emporia import operator_desk
    lines = operator_desk.render(client.get("/operator/status", headers=as_(op)).json(), "op")
    assert any(x in ln and b in ln for ln in lines), "x and b are still a group, and the desk says so"


# ── F6: the refusal names a table that exists ────────────────────────────────

def test_the_second_seat_refusal_advises_a_practice_table_only_where_one_exists():
    """Every game takes a practice table (`standing.takes_practice`); a session that is no game does not."""
    from emporia.routes.sessions import join
    from emporia.modules.tesseract import TesseractModule
    assert "practice" in join.second_seat_refusal(TesseractModule)
    liars = join.get_interaction_module(LIARS)
    assert "ask for a practice table" in join.second_seat_refusal(liars)
    text = join.second_seat_refusal(join.get_interaction_module("emporia:research:v1"))
    assert "practice" not in text and "one seat per operator" in text


# ── F7: a failed read never stops the end-of-game frame ──────────────────────

def test_a_failing_counted_check_still_sends_each_players_frame(monkeypatch):
    import asyncio
    from emporia.routes import standing
    from emporia.routes.sessions import finish
    sent = []

    async def fake(p, ev):
        sent.append((p, ev))
    monkeypatch.setattr(rs, "broadcast_to_agent", fake)
    monkeypatch.setattr(standing, "agents_who", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    s = {"session_id": "s", "participants": ["p1", "p2"], "module_type": LIARS, "config": {}}
    ev = {"type": "session_completed", "session_id": "s"}
    asyncio.run(finish._tell_players(s, ev))
    assert [p for p, _ in sent] == ["p1", "p2"] and all(e == ev for _, e in sent)
