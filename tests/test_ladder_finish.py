"""quests:v10: a ladder game's places come from the Craft ladder as it stood when that game ended, so records read
the same on every read: a later loss never changes the places an earlier win earned."""

from __future__ import annotations

import emporia.relay_server  # noqa: F401  (routes import in a cycle: the relay first)
from emporia import quest_engine as E
from emporia.routes import standing

MOD = "emporia:blotto:v2"


def _g(sid, at, winner, a="me", b="rival"):
    return {"session_id": sid, "module_type": MOD, "participants": [a, b], "winner": winner, "ended_at": at}


def _finish(monkeypatch, games):
    monkeypatch.setattr(standing, "craft_table", lambda: ({}, games, None))
    standing._FINISH_RANKS.clear()
    game = {"session_id": "s1", "module_type": MOD, "participants": ["me", "rival"], "ended_at": "2026-12-01T10:00:00+00:00",
            "challenge": {"kind": "ladder", "ladder": {"rank_from": 2, "rank_to": 1, "places": 1}}}
    standing._ladder_finish(game)
    return game["ladder_finish"]


def test_a_later_loss_does_not_change_the_places_a_ladder_win_earned(monkeypatch):
    win = _g("s1", "2026-12-01T10:00:00+00:00", "me")
    before = _finish(monkeypatch, [win])
    later = [win, _g("s2", "2026-12-02T10:00:00+00:00", "rival"), _g("s3", "2026-12-03T10:00:00+00:00", "rival")]
    after = _finish(monkeypatch, later)
    assert before == after and before["rank_now"] == 1
    assert E.ladder_places(after) == 1
