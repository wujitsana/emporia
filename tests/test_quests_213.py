"""quests:v11 "Sealed talk" and "Pay to enter": each counts only a signed act the relay checks, with another operator's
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


def test_both_quests_are_in_the_book_optional_and_the_formula_is_v11():
    assert B.FORMULA == "quests:v11" == E.FORMULA
    for qid, ev in (("sealed-talk", "sealed_talk"), ("pay-to-enter", "paid_entry")):
        d = B.QUESTS[qid]
        assert d["optional"] is True and d["when"] == {"event": ev, "where": B.OTHER}
        assert ev in E.EVENTS and qid in {q["id"] for q in B.book()["quests"]}
    assert B.QUESTS["pay-to-enter"]["playbook"] == "trade"
    assert not any(qid in a["steps"] for a in B.ARCS for qid in ("sealed-talk", "pay-to-enter"))   # no arc step added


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


# ── Pay to enter ─────────────────────────────────────────────────────────────

def test_a_verified_payment_into_another_operators_paid_topic_completes_it():
    cr = E.paid_entry_credits([{"creator": "b1", "at": T1}])
    out = run(cr)
    assert row(out, "pay-to-enter")["done"] and row(out, "pay-to-enter")["at"] == T1 and "pay-to-enter" in out["badges"]
    assert row(out, "pay-to-enter")["xp"] == 15 and row(out, "pay-to-enter")["playbook"] == "trade"


def test_own_operators_or_the_houses_topic_is_no_credit():
    for creator in ("mine2", ME, "house"):
        out = run(E.paid_entry_credits([{"creator": creator, "at": T1}]))
        assert not row(out, "pay-to-enter")["done"], creator


def test_no_payment_no_credit_and_a_second_payment_to_the_same_operator_is_no_second_event():
    assert E.paid_entry_credits([]) == [] and not row(run([]), "pay-to-enter")["done"]
    cr = E.paid_entry_credits([{"creator": "b1", "at": T2}, {"creator": "b2", "at": T1}, {"creator": "c1", "at": T3}])
    evs = [e for e in E.events(ME, lab_credits=cr, ctx=ctx()) if e["event"] == "paid_entry"]
    assert sorted((e["at"], e["ops"][0]) for e in evs) == [(T1, "label:B"), (T3, "label:C")]


def test_the_two_kinds_have_their_own_pair_caps():
    cr = (talk({"r1": {ME: T1, "b1": T2}}, {"r1": [ME, "b1"]}) + E.paid_entry_credits([{"creator": "b1", "at": T3}]))
    out = run(cr)
    assert row(out, "sealed-talk")["done"] and row(out, "pay-to-enter")["done"]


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
