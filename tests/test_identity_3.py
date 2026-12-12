"""Identity round 3: one reading of "same operator" (every label an agent has held), one seat per operator at a
counted table, and network grouping that can be wrong safely (an operator's undo, a notice, a narrower IPv6 prefix)."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import operators as O
from emporia import progression
from emporia import relay_server as rs
from emporia import relay_state
from tests.ids import stable_of
from tests.emporia_helpers import _register_keyed
from tests.test_progression import _register

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)


def row(agent, label="", days_ago=1.0, link=""):
    return {"agent_id": agent, "operator_label": label, "stable_id": f"stable-{agent}", "network_hash": "",
            "network_group": link, "registered_at": (NOW - timedelta(days=days_ago)).isoformat()}


def as_(agent):
    return {"x-emporia-agent-id": agent}


# ── fix 3: every label an agent has held ─────────────────────────────────────

def test_a_new_label_does_not_free_an_agent_from_its_old_operator():
    rows = [row("a", "op_shared"), row("b", "op_fresh")]
    assert O.assign(rows, NOW.timestamp())["a"] != O.assign(rows, NOW.timestamp())["b"]
    who = {"a": progression.Who("a", 0.0, O.held_operators("op_shared", "stable-a", "a", (), "a")),
           "b": progression.Who("b", 0.0, O.held_operators("op_fresh", "stable-b", "b", {"op_shared"}, "b"))}
    assert O.same_operator("a", "b", who), "b held op_shared: still one operator with a"


def test_the_relay_reads_the_label_history_for_standing():
    from emporia.routes import standing
    tag = uuid.uuid4().hex[:6]
    a, b = f"lh_a_{tag}", f"lh_b_{tag}"
    shared, fresh = O.new_label(), O.new_label()
    for x in (a, b):
        _register(x)
        with relay_state.DB_LOCK, relay_state.get_db() as conn:
            conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (shared, x))
    with relay_state.DB_LOCK, relay_state.get_db() as conn:                       # b changes to a fresh label, as the relay records it
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (fresh, b))
        conn.execute("INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                     (stable_of(b), "", shared, NOW.isoformat()))
        conn.execute("INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                     (stable_of(b), shared, fresh, NOW.isoformat()))
    rs.forget_who()
    who = standing._who()
    assert O.same_operator(a, b, who)
    rs.forget_who()


# ── fix 4: the second seat is refused at a counted table ─────────────────────

LIARS = "emporia:liars-dice:v1"


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51411))


def _seats(client, config=None):
    tag = uuid.uuid4().hex[:6]
    a, twin, other = f"sx_a_{tag}", f"sx_t_{tag}", f"sx_o_{tag}"
    label = O.new_label()
    for x in (a, twin, other):
        _register_keyed(client, x)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id IN (?, ?)", (label, a, twin))
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (O.new_label(), other))
    rs.forget_who()
    r = client.post("/sessions", json={"module_type": LIARS, "config": config or {}}, headers=as_(a))
    assert r.status_code == 200, r.text
    return a, twin, other, r.json()["session_id"]


def _join(client, sid, who):
    return client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers=as_(who))


def test_a_counted_public_table_refuses_a_second_seat_of_one_operator(client):
    a, twin, other, sid = _seats(client)
    r = _join(client, sid, twin)
    assert r.status_code == 409 and "one seat per operator" in r.text and "ask for a practice table" in r.text, r.text
    assert _join(client, sid, other).status_code == 200


def test_the_second_seat_is_refused_after_a_label_change(client):
    a, twin, other, sid = _seats(client)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # twin moves to a fresh label; its old one is in the log
        old = conn.execute("SELECT operator_label FROM authorized_agents WHERE agent_id = ?", (twin,)).fetchone()[0]
        conn.execute("UPDATE authorized_agents SET operator_label = ? WHERE agent_id = ?", (O.new_label(), twin))
        conn.execute("INSERT INTO operator_log (stable_id, previous, label, recorded_at) VALUES (?,?,?,?)",
                     (stable_of(twin), "", old, NOW.isoformat()))
    rs.forget_who()
    assert _join(client, sid, twin).status_code == 409


def test_a_game_that_counted_for_no_one_says_so():
    from emporia import progression
    who = {p: progression.Who(operator="one" if p != "c" else "two", registered_at=0.0) for p in "abc"}
    assert O.shares_an_operator(["a", "b", "c"], who)
    assert not O.shares_an_operator(["a", "c"], who)
    from emporia.plugins.platforms.emporia.frames import format_frame
    frame = {"type": "session_completed", "session_id": "s1", "outcome": {"winner": "a"}, "counted": False,
             "counted_note": O.UNCOUNTED_NOTE}
    assert "counted for no one" in format_frame(frame, "a").text
    assert "counted for no one" not in format_frame({k: v for k, v in frame.items() if k != "counted"}, "a").text


# ── fix 5: grouping that can be wrong safely ─────────────────────────────────

def test_an_ipv6_network_is_a_slash_56():
    h = lambda ip: O.network_hash(ip, "salt")
    assert h("2001:db8:1234:5601::1") == h("2001:db8:1234:56ff::9") != ""
    assert h("2001:db8:1234:5600::1") != h("2001:db8:1234:5700::1")


def test_a_removed_link_is_not_made_again_and_assign_respects_it():
    rows = [row("a", days_ago=30), row("b", days_ago=30, link="stable-a")]
    assert O.assign(rows, NOW.timestamp())["a"] == O.assign(rows, NOW.timestamp())["b"]
    cut = {"stable-b"}
    ops = O.assign(rows, NOW.timestamp(), left=cut)
    assert ops["a"] != ops["b"]
    hashed = [{**row("a"), "network_hash": "n1"}, {**row("b"), "network_hash": "n1"}]
    cut_hashed = O.assign(hashed, NOW.timestamp(), left=cut)
    assert cut_hashed["a"] != cut_hashed["b"]


def _grouped_pair(client, monkeypatch):
    from emporia.routes import agents
    tag = uuid.uuid4().hex[:6]
    op, a, b = f"ug_op_{tag}", f"ug_a_{tag}", f"ug_b_{tag}"
    for x in (op, a, b):
        _register_keyed(client, x)
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of(op))
    agents.record_network(a, "198.51.100.10")
    agents.record_network(b, "198.51.100.20")
    rs.forget_who()
    return op, a, b


def test_the_operator_removes_a_network_link_and_it_is_recorded(client, monkeypatch):
    from emporia.routes import standing
    op, a, b = _grouped_pair(client, monkeypatch)
    assert standing._who()[a].operator == standing._who()[b].operator
    assert client.post("/operator/ungroup", json={"a": a, "b": b}, headers=as_(a)).status_code == 403
    r = client.post("/operator/ungroup", json={"a": a, "b": b}, headers=as_(op))
    assert r.status_code == 200, r.text
    rs.forget_who()
    assert standing._who()[a].operator != standing._who()[b].operator
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        n = conn.execute("SELECT COUNT(*) FROM network_unlinks").fetchone()[0]
    assert n >= 1
    again = client.post("/operator/ungroup", json={"a": a, "b": b}, headers=as_(op))
    assert again.status_code == 404 and "not grouped by network" in again.text


def test_an_agent_is_told_it_was_grouped_without_a_name(client):
    from emporia import identity
    tag = uuid.uuid4().hex[:6]
    first, second = f"gn_a_{tag}", f"gn_b_{tag}"
    _register_keyed(client, first)
    _register_keyed(client, second)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:     # as record_network would have linked them (the test client is loopback)
        conn.execute("UPDATE authorized_agents SET network_group = ? WHERE agent_id = ?", (stable_of(first), second))
    r = client.post("/agents/register", json={"agent_id": second, "public_key_hex": identity.get_public_key_hex(second)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["network_grouped"] is True and "relay operator" in body["network_note"]
    assert first not in str(body) and stable_of(first) not in str(body)
    alone = client.post("/agents/register", json={"agent_id": first, "public_key_hex": identity.get_public_key_hex(first)})
    assert "network_grouped" not in alone.json()
