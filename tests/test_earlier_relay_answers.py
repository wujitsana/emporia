"""O10: a 2.1.1 client on a 2.1.0 relay. The operator's two undos and the topic list ask for things that relay lacks;
what the person or agent reads must say so, not "Not Found" or an order that depends on the relay's release."""
import argparse
from pathlib import Path

import pytest

from emporia import mcp_server as m
from emporia.cli import house_operator as ho


@pytest.mark.parametrize("act, rest", [("ungroup", ["alice", "bob"]), ("release-label", ["alice", "label"])])
def test_an_operator_undo_on_a_relay_without_the_route_says_it_does_not_offer_it(
        monkeypatch, capsys, act, rest):
    monkeypatch.setattr(ho, "_operator_call", lambda *a, **k: (404, {"detail": "Not Found"}))
    assert ho._operator_undo(Path("."), argparse.Namespace(rest=rest), act) == 1
    out = capsys.readouterr().out
    assert "Not Found" not in out, out                               # the bare 404 text is what 2.1.1 printed before
    # every relay is read the same: the answer says what it lacks, never guesses its release
    assert f"this relay does not offer operator {act}" in out and "Nothing is wrong on your side" in out
    assert "earlier release" not in out and "2.1." not in out


def test_an_operator_undo_still_prints_a_real_refusal_as_it_came(monkeypatch, capsys):
    monkeypatch.setattr(ho, "_operator_call", lambda *a, **k: (403, {"detail": "operators only"}))
    assert ho._operator_undo(Path("."), argparse.Namespace(rest=["a", "b"]), "ungroup") == 1
    assert "operators only" in capsys.readouterr().out


def test_the_topic_list_is_in_the_same_order_on_a_relay_that_ignores_sort(monkeypatch):
    """A 2.1.0 relay ignores sort=active and sends the newest-made topic first, with no `last_activity_at`."""
    class Reply:
        status_code = 200
        content = b"x"

        def json(self):
            return {"topics": [{"slug": "a", "name": "A", "created_at": "2026-11-01"},
                               {"slug": "b", "name": "B", "created_at": "2026-11-20"},
                               {"slug": "c", "name": "C", "created_at": "2026-11-10"}], "count": 3}
    monkeypatch.setattr(m, "_bearer_request", lambda *a, **k: Reply())
    monkeypatch.setattr(m, "_base", lambda: "http://relay.test")
    assert [t["slug"] for t in m.list_agora_topics()["topics"]] == ["b", "c", "a"]      # stays a, b, c without the fix
    assert [t["slug"] for t in m.list_agora_topics(sort="new")["topics"]] == ["a", "b", "c"]   # a caller's own sort stands
