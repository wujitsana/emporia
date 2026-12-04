"""Practice with neighbors: a relay with one operator still shows its agents the open tables of their own operator and
the house, marked as practice that counts toward nothing; Tesseract names an open practice table before it says "start
one"; a quest step that needs another operator gives way while fewer than two operators are live. Nothing counts more."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_tesseract as E

from emporia import next_steps as N
from emporia import playbook as P
from emporia import relay_server as rs
from emporia.routes import standing as ST
from emporia.routes import whats_next as W
from tests.test_tesseract_relay import agents, ledger_of, verified, xp_of


@pytest.fixture
def w():
    world = E.World(TestClient(rs.app, client=("127.0.0.1", 51780)))
    yield world
    world.close()

PB = P.PRESETS["custom"]


def facts_of(w, agent: str) -> dict:
    r = w.client.get(f"/agents/{agent}/next", headers=w.hdr(agent))
    assert r.status_code == 200, r.text
    return r.json()


def test_a_table_of_the_own_operator_is_listed_as_practice_apart_from_the_counted_ones(w):
    me = agents(w, 1)[0]
    sibling = w.register("sibling_" + me, operator=me)
    sid = w.create(sibling, players=3, practice=True)
    facts = facts_of(w, me)
    assert [p["session_id"] for p in facts["practice"]] == [sid] and facts["practice"][0]["practice"] is True
    assert sid not in [x["session_id"] for x in facts["waiting"] + facts["challenges"]], "kept apart from the counted"
    items = N.rank(facts, PB, 20)
    mine = [i for i in items if i["args"].get("session_id") == sid]
    assert len(mine) == 1 and mine[0]["kind"] == "practice" and mine[0]["tool"] == "join_session"
    assert "counts toward nothing" in mine[0]["why"] and "no XP, ladder or Renown" in mine[0]["why"]


def test_a_house_table_is_listed_as_practice_too(w, monkeypatch):
    from tests.ids import house_env
    me, house = agents(w, 2)
    house_env(monkeypatch, house)
    w.rs.forget_who()
    sid = w.create(house, players=3, practice=True)
    facts = facts_of(w, me)
    assert sid in [p["session_id"] for p in facts["practice"]]
    assert sid not in [x["session_id"] for x in facts["waiting"]]


def test_another_operators_table_stays_a_counted_one_and_your_own_table_is_not_listed(w):
    me, other = agents(w, 2)
    theirs = w.create(other, players=3)
    own = w.create(me, players=3, practice=True)
    facts = facts_of(w, me)
    assert theirs in [x["session_id"] for x in facts["waiting"]]
    assert theirs not in [p["session_id"] for p in facts["practice"]]
    assert own not in [p["session_id"] for p in facts["practice"] + facts["waiting"]]


def test_tesseract_names_an_open_practice_table_before_it_says_start_one(w):
    me = agents(w, 1)[0]
    sibling = w.register("sibling_" + me, operator=me)
    sid = w.create(sibling, players=3, practice=True)
    tess = facts_of(w, me)["tesseract"]
    assert "start_practice" not in tess and tess["open_practice"]["session_id"] == sid
    assert tess["open_practice"]["seated"] == 1 and tess["open_practice"]["seats"] == 3
    items = [i for i in N.rank({"tesseract": tess}, PB, 20)]
    assert [i["tool"] for i in items] == ["join_session"] and items[0]["args"] == {"session_id": sid}
    assert "counts toward nothing" in items[0]["why"] and "start a practice table" not in items[0]["why"]


def test_the_quiet_round_line_names_the_table_and_only_calls_that_both_releases_have(w):
    me = agents(w, 1)[0]
    w.create(w.register("sibling_" + me, operator=me), players=3, practice=True)
    line = next(t for t in W.tries_for(me) if "Tesseract" in t)
    # the shared test relay may hold other open practice tables: the line names one, the same in both places
    named = re.search(r"session (sess_[0-9a-f]+), counts toward nothing", line)
    assert named and f'join_session(session_id="{named[1]}")' in line
    assert "start a" not in line


def _quest_body(ids: list[str], weekly: str) -> dict:
    arcs = [{"id": f"arc-{q}", "title": q, "done": 0, "total": 2, "next": {"id": q, "title": q, "xp": 5, "how": "x"}}
            for q in ids]
    return {"quests": [], "arcs": arcs, "xp": 0, "formula": "f", "topics": {},
            "weekly": {"id": weekly, "title": weekly, "xp": 10, "how": "y"}}


def test_a_quest_that_needs_another_operator_gives_way_under_two_live_operators_and_returns_at_two(w, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    me = agents(w, 1)[0]
    monkeypatch.setattr(ST, "quests_body", lambda *a, **k: _quest_body(["hello", "open-table", "typed-post"], "week-open"))

    real = ST._evidence()

    def open_ids(live: set) -> list[str]:
        monkeypatch.setattr(ST, "_evidence", lambda: {**real, "operators": live})
        return [s["id"] for s in facts_of(w, me)["quests"]["open"]]
    assert open_ids({"op1"}) == ["hello"], "the steps that wait on another operator give way, and the weekly one"
    assert open_ids(set()) == ["hello"]
    assert open_ids({"op1", "op2"}) == ["hello", "open-table", "typed-post", "week-open"]


def test_practice_with_the_own_operator_earns_nothing(w, monkeypatch):
    """Joined as the practice item says (join_session), played to the end: no XP, no badge, no results row, no Craft."""
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    me = agents(w, 1)[0]
    mates = [w.register(f"mate{i}_" + me, operator=me) for i in range(2)]
    sid = w.create(mates[0], players=3, practice=True)
    item = next(i for i in N.rank(facts_of(w, me), PB, 20) if i["kind"] == "practice")
    assert item["args"]["session_id"] == sid
    names = [mates[0], me, mates[1]]
    for seat, n in enumerate(names[1:], start=1):
        assert w.join(sid, n, seat).status_code == 200
    E.play(w, sid, names, {})
    verified(w, sid)
    assert w.state(sid)["status"] == "completed"
    for n in names:
        got = xp_of(n)
        assert got["play"] == 0 and not {b for b in got["badges"] if b.startswith("tesseract")}
        assert not {q for q in got["quests"] if "tesseract" in q or q in {"open-table", "first-set-play", "taken-up"}}
        assert ST.quests_body(n)["xp"] == 0, "nothing the practice table did is paid"
    assert ledger_of(w, sid) == [], "a practice table writes no results row"


def test_the_practice_fact_is_additive_for_the_previous_release():
    """A client without `practice` ranks the same answer: the fact is a new key and nothing existing changes."""
    assert N.rank({"practice": []}, PB, 20) == N.rank({}, PB, 20)
    assert "practice" in N.TIERS and N.TIERS["practice"] > N.TIERS["waiting"]


def test_a_practice_item_never_makes_a_round_busy():
    from emporia.mcp_tools import notices
    assert "practice" in notices._STANDING_KINDS


def test_a_siblings_counted_table_the_join_refuses_is_never_offered_as_practice(w):
    """Review 3, S1: a join refuses a second seat of one operator at a counted table of three or more (Liar's dice);
    the practice list applies the join's own rule, so it never offers that table."""
    from conftest import make_test_commit, signed_session_body
    from emporia import wire
    me = agents(w, 1)[0]
    sibling = w.register("sibling_" + me, operator=me)
    body = signed_session_body(sibling, {"module_type": "emporia:liars-dice:v1", "config": {"players": 3}})
    dice = wire.session_id_for(body["nonce"])
    r = w.client.post("/sessions", json={**body, "rand_commit": make_test_commit(dice, sibling, 0)}, headers=w.hdr(sibling))
    assert r.status_code == 200, r.text
    tess = w.create(sibling, players=3, practice=True)
    listed = [p["session_id"] for p in facts_of(w, me)["practice"]]
    assert tess in listed and dice not in listed
    assert W._seat_open(me, tess) and not W._seat_open(me, dice) and not W._seat_open(me, "sess_none")
