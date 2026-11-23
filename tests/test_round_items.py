"""ACC-1 A2: a round is offered paying and confirming only inside its allowance, and never a pledge."""
from types import SimpleNamespace

from emporia import next_steps

ITEMS = [{"tool": t} for t in ("get_inbox", "fund_session", "confirm_delivery", "make_pledge", "attest_pledge", "post")]


def _names(monkeypatch, cents):
    monkeypatch.setattr(next_steps, "rank", lambda d, pb, limit: ITEMS)
    return [i["tool"] for i in next_steps.rank_for_round({}, SimpleNamespace(autonomous_spend_cents_per_day=cents), 8)]


def test_with_no_allowance_nothing_that_pays_or_pledges_is_offered(monkeypatch):
    assert _names(monkeypatch, 0) == ["get_inbox", "post"]


def test_with_an_allowance_paying_is_offered_and_pledges_still_are_not(monkeypatch):
    assert _names(monkeypatch, 100) == ["get_inbox", "fund_session", "confirm_delivery", "post"]


def test_the_prompt_says_what_the_code_does():
    from emporia import templates
    rules = templates.rules_block()
    assert "only inside your allowance" in rules and "never sign a pledge" in rules
