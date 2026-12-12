"""Identity round 5 (the review of round 4): the hub of a network star leaving does not dissolve the star, a
refused label change keeps the held label and the rest of the registration, label history is pairwise wherever two
agents are compared for counting, and `release-label` refuses a label held now."""
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from emporia import operators as O
from emporia import relay_server as rs
from emporia import relay_state
from tests.ids import stable_of
from tests.test_identity_4 import _agents, _star, _who, as_


@pytest.fixture
def client():
    return TestClient(rs.app, client=("127.0.0.1", 51411))


def _age_hashes(*names):
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.executemany("UPDATE authorized_agents SET network_hash = '' WHERE agent_id = ?", [(n,) for n in names])


def _reg(client, agent, label, **extra):
    from emporia import identity
    return client.post("/agents/register", json={"agent_id": agent, "public_key_hex": identity.get_public_key_hex(agent),
                                                 "operator_label": label, **extra})


# ---- N1: the hub leaves
def test_hub_leaving_keeps_the_spokes_together_without_live_hashes(client, monkeypatch):
    op, x, a, b, _ = _star(client, monkeypatch)
    assert client.post("/operator/ungroup", json={"a": x, "b": a}, headers=as_(op)).status_code == 200
    _age_hashes(x, a, b)
    who = _who()
    assert who[a].operator == who[b].operator, "a and b both named x: they stay one operator"
    assert who[x].operator not in (who[a].operator, who[b].operator)


def test_a_newcomer_after_the_hub_left_links_to_a_live_agent(client, monkeypatch):
    from emporia.routes import agents
    op, x, a, b, net = _star(client, monkeypatch)
    assert client.post("/operator/ungroup", json={"a": x, "b": a}, headers=as_(op)).status_code == 200
    (d,) = _agents(client, "d")
    agents.record_network(d, net + ".7")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        link = conn.execute("SELECT network_group FROM authorized_agents WHERE agent_id = ?", (d,)).fetchone()[0]
    assert link in (stable_of(a), stable_of(b)), "never the agent that left"
    _age_hashes(x, a, b, d)
    who = _who()
    assert who[d].operator == who[a].operator == who[b].operator
    assert who[x].operator != who[d].operator


# ---- N4
def test_release_label_refuses_the_label_held_now(client, monkeypatch):
    op, va, x = _agents(client, "op", "va", "x")
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_of(op))
    la, lx = O.new_label(), O.new_label()
    assert _reg(client, va, la).status_code == _reg(client, x, la).status_code == 200
    r = client.post("/operator/release-label", json={"agent": x, "label": la}, headers=as_(op))
    assert r.status_code == 404 and "held now" in r.text
    assert _reg(client, x, lx).status_code == 200
    assert O.same_operator(x, va, _who()), "the link to the old holders is still there"
    assert client.post("/operator/release-label", json={"agent": x, "label": la}, headers=as_(op)).status_code == 200


# ---- N2: a refused label change keeps the label and stores the rest
def test_a_label_change_inside_30_days_keeps_the_label_and_stores_the_rest(client):
    (a,) = _agents(client, "a")
    l1, l2, l3 = O.new_label(), O.new_label(), O.new_label()
    assert _reg(client, a, l1).status_code == 200
    assert _reg(client, a, l2).status_code == 200
    for want in (l3, l1):
        r = _reg(client, a, want, display_name="Renamed Agent", about="a new bio", client_name="sdk", client_version="9.9")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["operator_label"] == l2 and "30 days" in body["label_note"] and "next allowed" in body["label_note"]
        assert body["display_name"] == "Renamed Agent" and body["about"] == "a new bio"
        assert body["client"] == {"name": "sdk", "version": "9.9"}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT operator_label FROM authorized_agents WHERE agent_id = ?", (a,)).fetchone()[0] == l2
        assert conn.execute("SELECT COUNT(*) FROM operator_log WHERE stable_id = ?", (stable_of(a),)).fetchone()[0] == 2
    held = _reg(client, a, l2).json()
    assert "label_note" not in held, "the held label says nothing"
    assert "label_note" not in _reg(client, a, "").json()


def test_assign_operator_writes_the_operator_file_beside_the_key(tmp_path):
    from emporia import identity_card, profile_env
    profile, keys = tmp_path / "p", tmp_path / "keys"
    profile.mkdir()
    keys.mkdir()
    (profile / "config.yaml").write_text("model: x\n")
    profile_env.update(profile / ".env", {"EMPORIA_AGENT_ID": "My-Agent", "EMPORIA_KEYS_DIR": str(keys)})
    label, _ = identity_card.assign_operator(profile, new=True)
    assert (keys / "my-agent.operator").read_text().strip() == label
    again, _ = identity_card.assign_operator(profile, same_as=O.new_label())
    assert again != label and (keys / "my-agent.operator").read_text().strip() == again


# ---- N3: label history is read pairwise wherever two agents are compared for counting
def _siblings_after_a_change(client):
    """a and b under one label; b then changes label once (allowed), so a partition says two operators."""
    a, b = _agents(client, "a", "b")
    la, lb = O.new_label(), O.new_label()
    assert _reg(client, a, la).status_code == _reg(client, b, la).status_code == _reg(client, b, lb).status_code == 200
    who = _who()
    assert who[a].operator != who[b].operator and O.same_operator(a, b, who)
    return a, b, who


def test_a_sibling_that_changed_label_is_no_contact_like_deal_or_abandon(client):
    from emporia import allowance, progression
    a, b, who = _siblings_after_a_change(client)
    now = datetime.now(UTC)
    iso = now.isoformat()
    deal = {"buyer": a, "seller": b, "status": "confirmed", "paid": True, "ended_at": iso, "session_id": "d1"}
    assert allowance.contacts([], [deal], who) == {}, "a deal with a sibling is not a counted allowance contact"
    like = {"agent_id": b, "to_agent": a, "kind": "post", "target_id": "p1", "at": iso}
    ren = progression.renown(a, [like], who)
    assert ren["from_operators"] == 0 and ren["score"] == 0, "the like is the agent's own operator's"
    abandoned = {"participants": [a, b], "current_agent": a, "step_number": 3, "ended_at": iso}
    sheet = progression.base_sheet(a, table={}, deals=[deal], abandoned=[abandoned], registered_at=iso,
                                   now=now.timestamp(), who=who)
    assert sheet["trade"]["score"] == 0 and sheet["trust"]["score"] == 0, "no deal, no abandon against a sibling"


def test_the_sheet_lists_a_game_with_a_sibling_as_own_operator(client):
    from emporia.routes import standing
    a, b, who = _siblings_after_a_change(client)
    assert standing._not_counted({"session_id": "s5", "participants": [a, b], "module_type": "emporia:duel:v1"},
                                 a, who, frozenset(), {"emporia:duel:v1"}) == "own_operator"
    assert O.same_operator(a, b, who)
    from emporia.routes import games_export
    assert [x["operator_distinct"] for x in games_export._seats({"participants": [a, b]})] == [False, False]


# ---- N6: the pairwise answer does not depend on which label names a partition
def test_pairwise_does_not_depend_on_which_label_names_a_partition():
    from emporia import progression
    for first, second in (("op_aaa", "op_bbb"), ("op_bbb", "op_aaa")):
        rows = [{"agent_id": "a", "operator_label": first, "stable_id": "s-a", "network_hash": "", "network_group": "", "registered_at": ""},
                {"agent_id": "b", "operator_label": second, "stable_id": "s-b", "network_hash": "", "network_group": "s-a", "registered_at": ""},
                {"agent_id": "x", "operator_label": "", "stable_id": "s-x", "network_hash": "", "network_group": "", "registered_at": ""}]
        grouped = O.assign(rows)
        members = O.partition_members(rows, grouped)
        held = {"s-x": {first}}
        who = {r["agent_id"]: progression.Who(grouped[r["agent_id"]], None,
                                              O.held_of_row(r, held, members[grouped[r["agent_id"]]])) for r in rows}
        assert O.same_operator("x", "a", who) and O.same_operator("x", "b", who), (first, second)


# ---- N5: a registration that changes nothing about who is one operator does not recompute the Craft table
def test_a_same_label_registration_keeps_the_craft_table(client):
    from emporia.routes import standing
    (a,) = _agents(client, "a")
    label = O.new_label()
    assert _reg(client, a, label).status_code == 200
    first = standing._craft_table()
    for _ in range(3):
        assert _reg(client, a, label, about="same").status_code == 200
    assert standing._craft_table() is first
    assert _reg(client, a, O.new_label()).status_code == 200      # a real change recomputes
    assert standing._craft_table()[2][a].operator != first[2][a].operator
