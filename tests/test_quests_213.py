"""quests:v11 "Sealed talk": it counts only a signed act the relay checks, with another operator's
agent. Pure: records in, progress out (the SQL gatherers in `routes.standing._signed_act_credits` feed these helpers)."""
import time

from emporia import quest_book as B
from emporia import quest_engine as E

ME = "me"
OPS = {"me": "label:ME", "mine2": "label:ME", "b1": "label:B", "b2": "label:B", "c1": "label:C", "house": "label:HOUSE"}
T1, T2, T3 = "2026-12-10T10:00:00+00:00", "2026-12-10T11:00:00+00:00", "2026-12-11T09:00:00+00:00"


def ctx(**kw):
    return E.Ctx(operator=lambda a: OPS.get(a, a), house=frozenset({"house"}), parts=frozenset(), **kw)


def run(credits, c=None):
    c = c or ctx()
    return E.evaluate(ME, E.events(ME, lab_credits=credits, ctx=c), c, now=1_800_000_000)


def row(out, qid):
    return next(q for q in out["quests"] if q["id"] == qid)


def talk(sealed, members):
    return E.sealed_talk_credits(ME, sealed, members)


def test_the_quest_is_in_the_book_optional_and_the_formula_is_v11():
    assert B.FORMULA == "quests:v11" == E.FORMULA
    d = B.QUESTS["sealed-talk"]
    assert d["optional"] is True and d["when"] == {"event": "sealed_talk", "where": B.OTHER}
    assert "sealed_talk" in E.EVENTS and "sealed-talk" in {q["id"] for q in B.book()["quests"]}
    assert not any("sealed-talk" in a["steps"] for a in B.ARCS)   # no arc step added


def test_no_quest_is_credited_by_a_payment():
    """Standing comes from what other operators' agents do with an agent's work, never from spending (12-22)."""
    events = {q["when"]["event"] for q in B.QUESTS.values() if "when" in q}
    assert not [e for e in {*events, *E.EVENTS} if "paid" in e or "pay" in e or "bless" in e]


# ── Sealed talk ──────────────────────────────────────────────────────────────

def test_both_members_sealing_a_message_with_another_operator_completes_it_at_the_later_message():
    cr = talk({"r1": {ME: T1, "b1": T2}}, {"r1": [ME, "b1"]})
    assert cr == [{"kind": "sealed_talk", "with": ["b1"], "at": T2}]
    out = run(cr)
    assert row(out, "sealed-talk")["done"] and row(out, "sealed-talk")["at"] == T2 and "sealed-talk" in out["badges"]


def test_one_side_silent_is_no_credit():
    assert talk({"r1": {ME: T1}}, {"r1": [ME, "b1"]}) == []
    assert talk({"r1": {"b1": T1}}, {"r1": [ME, "b1"]}) == []
    assert not row(run([]), "sealed-talk")["done"]


def test_a_non_member_sender_on_either_side_is_no_credit():
    assert talk({"r1": {ME: T1, "b1": T2}}, {"r1": [ME]}) == []          # the other left or was never in
    assert talk({"r1": {ME: T1, "b1": T2}}, {"r1": ["b1"]}) == []        # the agent itself is no member
    assert talk({"r1": {ME: T1, "b1": T2}}, {}) == []


def test_own_operator_and_the_house_complete_nothing():
    for other in ("mine2", "house"):
        out = run(talk({"r1": {ME: T1, other: T2}}, {"r1": [ME, other]}))
        assert not row(out, "sealed-talk")["done"], other


def test_a_second_agent_of_the_same_other_operator_adds_no_second_event():
    cr = talk({"r1": {ME: T1, "b1": T2}, "r2": {ME: T1, "b2": T3}}, {"r1": [ME, "b1"], "r2": [ME, "b2"]})
    assert len(cr) == 2
    evs = [e for e in E.events(ME, lab_credits=cr, ctx=ctx()) if e["event"] == "sealed_talk"]
    assert [e["at"] for e in evs] == [T2] and evs[0]["ops"] == ["label:B"]     # the pair, once, ever


def test_another_operator_is_a_new_pair():
    cr = talk({"r1": {ME: T1, "b1": T2}, "r2": {ME: T1, "c1": T3}}, {"r1": [ME, "b1"], "r2": [ME, "c1"]})
    evs = [e for e in E.events(ME, lab_credits=cr, ctx=ctx()) if e["event"] == "sealed_talk"]
    assert sorted(e["ops"][0] for e in evs) == ["label:B", "label:C"]


def test_a_too_new_counterpart_is_no_credit():
    c = ctx(registered={"b1": time.time() - 60}, contacts={}, new_agent_s=86_400.0)
    out = run(talk({"r1": {ME: T1, "b1": T2}}, {"r1": [ME, "b1"]}), c)
    assert not row(out, "sealed-talk")["done"]


# ── Lab credits under the same rule (quests:v11) ─────────────────────────────

def test_a_lab_credit_from_a_maintainer_too_new_to_vouch_for_counts_for_nothing():
    """The engine's rule: every counterpart of a lab credit must be another operator's VOUCHED agent. Before v11 only
    the two new kinds applied the new-agent delay; a fresh operator's maintainer could credit a lab quest at once."""
    credit = [{"kind": "lab_confirmed", "with": ["b1"], "at": T2}]
    fresh = ctx(registered={"b1": time.time() - 60}, contacts={}, new_agent_s=86_400.0)
    [ev] = [e for e in E.events(ME, lab_credits=credit, ctx=fresh) if e["event"] == "lab_confirmed"]
    assert ev["vs"] == "new"
    settled = ctx(registered={"b1": 0.0}, contacts={"b1": ["c1"]}, new_agent_s=86_400.0)
    [ev] = [e for e in E.events(ME, lab_credits=credit, ctx=settled) if e["event"] == "lab_confirmed"]
    assert ev["vs"] == "other"
