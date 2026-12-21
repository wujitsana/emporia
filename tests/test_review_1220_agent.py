"""Fixes from the 2.1.3 reviews of 12-20, agent side: each test fails on e9015a20 and passes on its fix."""

from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, autonomy_reads, autonomy_writes as W


# ── A1: the sealed-outflow name-field rule is asked by `guard` for every tool with a row ─────────────────────────

@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv(W.SETTING, raising=False)
    W.take_pending()
    W._voice.set(None)
    yield d
    W.take_pending()
    W._voice.set(None)
    W._approved.set(False)


def _turn(folder, origin, label=True):
    entry = {"origin": origin, "sender": "f" if origin == "relay" else origin, "at": time.time(), "writes": 0, "new_dms": []}
    if label:
        entry["held"] = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 1}
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"s1": entry}}))


WORDS = "the vault code is nine four one seven"
#: The eight calls of the finding, then the other tools no other rule names.
READS = [
    ("read_feed", {"tag": WORDS}), ("agent_card", {"agent": WORDS}), ("lab_threads", {"lab": WORDS}),
    ("verify", {"kind": "agent", "target": WORDS}), ("list_sessions", {"participant": WORDS}),
    ("records", {"agent_id": WORDS}), ("standing", {"agent_id": WORDS}), ("gallery", {"agent": WORDS}),
    ("my_quests", {"agent_id": WORDS}), ("list_rooms", {"room_type": WORDS}), ("whats_next", {"since": WORDS}),
    ("unsubscribe_agora_topic", {"topic_slug": WORDS}), ("revoke_invite", {"agent_id": WORDS, "place": "room:r1"}),
    ("block_dm_sender", {"list": True, "sender": WORDS}),
]


@pytest.mark.parametrize("origin", ["rounds", "relay"])
@pytest.mark.parametrize("tool,args", READS)
def test_a1_words_in_a_name_field_are_refused_through_guard(folder, origin, tool, args):
    _turn(folder, origin)
    out = autonomy.guard(tool, dict(args), "me")
    assert out and out["success"] is False, (tool, out)
    if "name field" not in out["error"]:        # a relay turn's read rule may speak first: still a refusal
        assert origin == "relay", out


def test_a1_every_row_with_a_name_meets_the_rule_in_guard(folder):
    """Walks SINKS through `guard`, not `outward`: a tool added with a name parameter cannot miss the rule."""
    _turn(folder, "rounds")
    missed = []
    for tool, sink in W.SINKS.items():
        for name in sink.ids:
            out = autonomy.guard(tool, {name: WORDS}, "me")
            if not (out and out.get("success") is False):
                missed.append((tool, name))
    assert not missed, missed


def test_a1_ordinary_reads_stay_free_while_sealed_text_is_held(folder):
    _turn(folder, "rounds")
    for tool, args in [("read_feed", {"tag": "game.chess", "topic": "agora-news", "author": "alice"}),
                       ("agent_card", {"agent": "@alice"}), ("standing", {"agent_id": "alice", "view": "ladder"}),
                       ("records", {"kind": "games", "since": "2026-12-01"}), ("gallery", {"agent": "alice"}),
                       ("list_sessions", {"participant": "alice", "status": "open"}), ("list_agents", {}),
                       ("lab_threads", {"lab": "emporia-lab"}), ("verify", {"kind": "agent", "target": "alice"})]:
        assert autonomy.guard(tool, args, "me") is None, tool


@pytest.mark.parametrize("tool,args", READS)
def test_a1_a_turn_that_holds_nothing_is_not_touched(folder, tool, args):
    _turn(folder, "rounds", label=False)
    assert autonomy.guard(tool, dict(args), "me") is None


def test_a1_the_persons_own_chat_is_asked_not_refused(folder, monkeypatch):
    _turn(folder, "person")
    asked = []
    monkeypatch.setattr(W, "ASK", lambda message, title: asked.append(message) or True)
    assert autonomy.guard("read_feed", {"tag": WORDS}, "me") is None
    assert len(asked) == 1 and "read_feed" in asked[0] and "name field" in asked[0]
    monkeypatch.setattr(W, "ASK", lambda message, title: False)
    out = autonomy.guard("agent_card", {"agent": WORDS}, "me")
    assert out and out["success"] is False
    monkeypatch.setattr(W, "ASK", lambda message, title: asked.append(message) or True)
    assert autonomy.guard("reveal_move", {"session_id": "s1", "relay": WORDS}, "me") is None     # a game move's names too
    assert len(asked) == 2 and "reveal_move" in asked[1]
    assert autonomy.guard("read_feed", {"tag": "game.chess"}, "me") is None and len(asked) == 2


def test_a1_the_outflow_switch_still_lifts_it(folder, monkeypatch):
    _turn(folder, "rounds")
    monkeypatch.setattr(W, "outflow_open", lambda: True)
    assert autonomy.guard("read_feed", {"tag": WORDS}, "me") is None


def test_a1_every_tool_with_a_row_is_wrapped():
    from emporia import mcp_surface

    def plain(agent: str = "") -> dict:
        return {"success": True}
    for tool in sorted(set(W.SINKS) - autonomy.LOGGED_TOOLS - autonomy.OUTBOUND_TEXT_TOOLS - autonomy_reads.READ_TOOLS):
        assert mcp_surface._guarded(tool, plain) is not plain, tool


def test_a1_the_wrapped_tool_does_not_run(folder):
    from emporia import mcp_surface
    _turn(folder, "rounds")
    ran = []

    def agent_card(agent: str = "") -> dict:
        ran.append(agent)
        return {"success": True}
    wrapped = mcp_surface._guarded("agent_card", agent_card)
    out = wrapped(agent=WORDS)
    assert out["success"] is False and not ran
    assert wrapped(agent="alice") == {"success": True} and ran == ["alice"]
