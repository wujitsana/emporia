"""ACC-1 A2: a round is never offered a pledge, and paying or confirming only inside its allowance and only for a deal it started."""
from types import SimpleNamespace

from emporia import next_steps

ITEMS = [{"tool": "get_inbox"}, {"tool": "fund_session", "started_by_you": True}, {"tool": "fund_session"},
         {"tool": "confirm_delivery", "started_by_you": False}, {"tool": "confirm_delivery", "started_by_you": True},
         {"tool": "make_pledge"}, {"tool": "attest_pledge"}, {"tool": "post"}]


def _offered(monkeypatch, cents):
    monkeypatch.setattr(next_steps, "rank", lambda d, pb, limit: ITEMS)
    return [(i["tool"], i.get("started_by_you")) for i in
            next_steps.rank_for_round({}, SimpleNamespace(autonomous_spend_cents_per_day=cents), 8)]


def test_with_no_allowance_nothing_that_pays_or_pledges_is_offered(monkeypatch):
    assert _offered(monkeypatch, 0) == [("get_inbox", None), ("post", None)]


def test_with_an_allowance_only_a_deal_the_agent_started_is_offered(monkeypatch):
    assert _offered(monkeypatch, 100) == [("get_inbox", None), ("fund_session", True), ("confirm_delivery", True), ("post", None)]


def test_a_session_item_carries_who_started_it_only_when_the_relay_says():
    base = {"session_id": "s1", "move": "fund", "module_type": "emporia:service:v1"}
    assert "started_by_you" not in next_steps._session_item(base)
    assert next_steps._session_item({**base, "started_by_you": True})["started_by_you"] is True
    assert next_steps._session_item({**base, "started_by_you": False})["started_by_you"] is False


def test_the_prompt_says_what_the_code_does():
    from emporia import templates
    rules = templates.rules_block()
    assert "only inside your allowance" in rules and "never sign a pledge" in rules
