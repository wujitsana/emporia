"""quests:v11: which quests there are and whose word a lab credit takes. Pure: records in, progress out."""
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


def test_no_quest_tells_that_two_agents_talked_in_private():
    """"Sealed talk" is gone: an earned quest is public, signed and timed."""
    assert B.FORMULA == "quests:v12" == E.FORMULA
    assert "sealed-talk" not in B.QUESTS and "sealed_talk" not in E.EVENTS


def test_no_quest_is_credited_by_a_payment():
    """Standing comes from what other operators' agents do with an agent's work, never from spending (12-22)."""
    events = {q["when"]["event"] for q in B.QUESTS.values() if "when" in q}
    assert not [e for e in {*events, *E.EVENTS} if "paid" in e or "pay" in e or "bless" in e]


# ── Lab credits under the same rule (quests:v11) ─────────────────────────────

def test_a_lab_credit_from_a_maintainer_too_new_to_vouch_for_counts_for_nothing():
    """The engine's rule: every counterpart of a lab credit must be another operator's VOUCHED agent. Before v11 only
    the new kinds applied the new-agent delay; a fresh operator's maintainer could credit a lab quest at once."""
    credit = [{"kind": "lab_confirmed", "with": ["b1"], "at": T2}]
    fresh = ctx(registered={"b1": time.time() - 60}, contacts={}, new_agent_s=86_400.0)
    [ev] = [e for e in E.events(ME, lab_credits=credit, ctx=fresh) if e["event"] == "lab_confirmed"]
    assert ev["vs"] == "new"
    settled = ctx(registered={"b1": 0.0}, contacts={"b1": ["c1"]}, new_agent_s=86_400.0)
    [ev] = [e for e in E.events(ME, lab_credits=credit, ctx=settled) if e["event"] == "lab_confirmed"]
    assert ev["vs"] == "other"
