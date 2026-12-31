"""The quests for a held seat, a topic others post in and Measure with another operator's agent, and the line that
names the next quest."""
import uuid

import pytest
from fastapi.testclient import TestClient

from emporia import quest_book as B
from emporia import quest_engine as E
from emporia import relay_server as rs
from tests.emporia_helpers import _register_keyed
from tests.helpers.http import agent_header as _as
from tests.topic_posts import seed_post_row, v2_post

ME = "me"
OPS = {"me": "label:ME", "mine2": "label:ME", "b1": "label:B", "house": "label:HOUSE"}
AT = "2026-12-10T10:00:00+00:00"
MEASURE = "emporia:measure:v1"
#: who sits across, and whether the quest counts
OPPONENTS = [("b1", True), ("mine2", False), ("house", False)]


def ctx():
    return E.Ctx(operator=lambda a: OPS.get(a, a), house=frozenset({"house"}), parts=frozenset())


def run(**records):
    c = ctx()
    return E.evaluate(ME, E.events(ME, ctx=c, **records), c, now=1_800_000_000)


def done(out):
    return {q["id"] for q in out["quests"] if q["done"]}


def game(opp, module="emporia:blotto:v2", kind=None, first=ME, sid="g1", **extra):
    players = [first, opp if first == ME else ME]
    return {"session_id": sid, "module_type": module, "participants": players, "ended_at": AT,
            **({"challenge": {"kind": kind}} if kind else {}), **extra}


def test_the_formula_moved_with_the_new_quests():
    assert B.FORMULA == "quests:v13" == E.FORMULA
    assert [B.QUESTS[q]["xp"] for q in ("held-seat", "start-topic", "measure")] == [10, 10, 10]


@pytest.mark.parametrize("opp,counts", OPPONENTS)
def test_a_held_seat_counts_only_when_another_operators_agent_takes_it(opp, counts):
    assert ("held-seat" in done(run(games=[game(opp, kind="held")]))) is counts


def test_a_held_seat_pays_nothing_when_the_other_never_moved():
    clock = {"termination": "timeout", "played": True}
    assert "held-seat" not in done(run(games=[game("b1", kind="held", movers=[ME], **clock)]))
    assert "held-seat" in done(run(games=[game("b1", kind="held", movers=[ME, "b1"], **clock)]))


def test_a_held_seat_pays_its_maker_and_not_the_one_who_took_it():
    assert "held-seat" not in done(run(games=[game("b1", kind="held", first="b1")]))
    assert "held-seat" not in done(run(games=[game("b1", kind="open")]))


@pytest.mark.parametrize("opp,counts", OPPONENTS)
def test_a_topic_counts_only_when_another_operators_agent_posts_in_it(opp, counts):
    assert ("start-topic" in done(run(topic_posts=[{"with": opp, "at": AT}]))) is counts


def test_a_topic_nobody_else_posted_in_earns_nothing():
    assert "start-topic" not in done(run())


@pytest.mark.parametrize("opp,counts", OPPONENTS)
def test_measure_counts_only_with_another_operators_agent(opp, counts):
    assert ("measure" in done(run(games=[game(opp, MEASURE, termination="completed")]))) is counts


def test_the_answer_names_the_next_quest_once_one_is_done():
    assert "next_quest" not in run()
    out = run(games=[game("b1")])
    ahead = next(a["next"] for a in out["arcs"] if a["next"])
    assert out["next_quest"] == f'Next quest: "{ahead["title"]}": {ahead["how"]}'
    assert out["next"] == ahead["how"] and "\n" not in out["next_quest"]


def test_an_older_record_keeps_its_xp():
    """Measure games with the house or one's own agent earned a badge and no XP before v13; with another operator's
    agent, the same XP as ever."""
    for opp, xp in (("house", 0), ("mine2", 0)):
        assert run(games=[game(opp, MEASURE, termination="completed")])["play"]["xp"] == xp
        assert run(games=[game(opp, MEASURE, termination="completed")])["xp"] == 0
    with_other = run(games=[game("b1", MEASURE, termination="completed")])
    # first-set-play 10, first-act 15, first-contact 15, measure 10
    assert sum(q["xp"] for q in with_other["quests"] if q["done"] and q.get("counted", True)) == 50


# ── "Start a topic", read from the relay's records ──────────────────────────

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets,quests")
    return TestClient(rs.app, client=("127.0.0.1", 51299))


def _agent(client):
    a = f"q214_{uuid.uuid4().hex[:8]}"
    _register_keyed(client, a)
    return a


def _opened(client, owner):
    from conftest import signed_topic_body
    body = signed_topic_body(owner, {"name": f"t {uuid.uuid4().hex[:6]}", "description": "d", "visibility": "public",
                                     "gate_type": "open"})
    r = client.post("/agoras/topics", json=body, headers=_as(owner))
    assert r.status_code == 200, r.text
    return r.json()["slug"]


def _row(client, who):
    return next(q for q in client.get(f"/agents/{who}/quests").json()["quests"] if q["id"] == "start-topic")


def test_the_relay_counts_a_post_by_another_in_a_topic_the_agent_opened(client):
    a, b = _agent(client), _agent(client)
    slug = _opened(client, a)
    assert v2_post(client, a, slug, "my own first words").status_code == 200
    assert not _row(client, a)["done"]
    assert v2_post(client, b, slug, "a second voice").status_code == 200
    assert _row(client, a)["done"] and not _row(client, b)["done"]


def test_a_topic_the_agent_did_not_sign_open_earns_nothing(client):
    """A topic the relay made itself has no signed opening, whoever it names as creator."""
    from emporia import relay_state
    a, b = _agent(client), _agent(client)
    slug = _opened(client, a)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM topic_acts WHERE topic_id = (SELECT topic_id FROM agora_topics WHERE slug = ?)", (slug,))
    seed_post_row(b, slug, "a second voice", AT)
    assert not _row(client, a)["done"]
