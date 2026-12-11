"""2.1.2: a game with a client of its own is played through the session tools, addressed by its session.

A Tesseract table is its session id; the Lore is `session_id="lore"`. Reads go through `get_session`, seals through
`commit_move`, opens through `reveal_move`, and the Lore's join through `join_session`. The three tools these replace
(`lore_write`, `lore_vote`, `tesseract_push`) and the `kind=` forms are gone. Every guard the old tools had holds:

* the guards are keyed by tool name, so each merge is checked by set membership against a table frozen at 2.1.1;
* a runner-mode agent can still seal in Tesseract, and a set play is still refused to it;
* the 15-character rationale rule applies to set plays only.
"""
from __future__ import annotations

import pytest

from emporia import autonomy, autonomy_origins, features
from emporia import mcp_server as ms
from emporia.mcp_tools import game_handlers

TESS = "emporia:tesseract:v1"
BLOTTO = "emporia:blotto:v2"

#: Set membership of every tool a 2.1.2 merge removed, as it stood at 2.1.1 (`autonomy.py`, `autonomy_origins.py`,
#: `features.READ_TOOLS`): the tool that took it over must sit in exactly these sets.
GAME_OUT = {"GAME_MOVE", "OUTBOUND"}
FROZEN_2_1_1 = {
    "lore_write": GAME_OUT, "lore_vote": GAME_OUT, "tesseract_push": GAME_OUT,
    "list_challenges": {"READ"}, "get_game_chat": {"READ"}, "list_dm_threads": set(),
    "put_away_mark": {"WRITE", "MARK"},
    "invite_to_room": {"WRITE", "STRANGER_ALSO"}, "invite_to_agora_topic": {"WRITE", "STRANGER_ALSO"},
    "revoke_room_invite": set(), "revoke_agora_invite": set(),
    "kick_from_room": {"WRITE", "STRANGER_NEVER", "HOST_ONLY"}, "kick_from_agora_topic": {"WRITE", "STRANGER_NEVER", "HOST_ONLY"},
}
TOOK_OVER = {
    "lore_write": "commit_move", "lore_vote": "commit_move", "tesseract_push": "commit_move",
    "list_challenges": "list_sessions", "get_game_chat": "get_session", "list_dm_threads": "get_dm_messages",
    "put_away_mark": "witness", "invite_to_room": "invite", "invite_to_agora_topic": "invite",
    "revoke_room_invite": "revoke_invite", "revoke_agora_invite": "revoke_invite",
    "kick_from_room": "kick", "kick_from_agora_topic": "kick",
}


def memberships(tool: str) -> set[str]:
    sets = {"WRITE": autonomy.WRITE_TOOLS, "MONEY": autonomy.MONEY_TOOLS, "SETTINGS": autonomy.SETTINGS_TOOLS,
            "GAME_MOVE": autonomy.GAME_MOVE_TOOLS, "OUTBOUND": autonomy.OUTBOUND_TEXT_TOOLS,
            "PERSON_ONLY": autonomy.PERSON_ONLY_TOOLS, "NEW_SPACE": autonomy.NEW_SPACE_TOOLS,
            "STRANGER_NEVER": autonomy_origins.STRANGER_NEVER, "STRANGER_ALSO": autonomy_origins.STRANGER_ALSO,
            "HOST_ONLY": autonomy_origins.HOST_ONLY, "MARK": autonomy_origins.MARK_TOOLS,
            "GIFT": autonomy_origins.GIFT_TOOLS, "READ": features.READ_TOOLS}
    return {name for name, members in sets.items() if tool in members}


#: `witness` also sits in the outbound-text set (its line is read by others); a mark put away carries only an id, which
#: that scan passes, so the one extra membership narrows nothing and refuses nothing the old tool allowed.
EXTRA = {"put_away_mark": {"OUTBOUND"}}


@pytest.mark.parametrize("old", sorted(FROZEN_2_1_1))
def test_the_tool_that_took_over_sits_in_exactly_the_sets_the_old_one_did(old):
    assert memberships(TOOK_OVER[old]) == FROZEN_2_1_1[old] | EXTRA.get(old, set())


def test_no_removed_name_is_left_in_a_guard_set_or_the_registered_tools():
    gone = set(FROZEN_2_1_1) | {"lore", "tesseract", "tesseract_open", "lore_reveal"}
    guarded = (autonomy.LOGGED_TOOLS | autonomy.OUTBOUND_TEXT_TOOLS | autonomy_origins.MARK_TOOLS
               | autonomy_origins.STRANGER_NEVER | autonomy_origins.STRANGER_ALSO | autonomy_origins.HOST_ONLY
               | features.READ_TOOLS)
    assert not gone & guarded
    assert not gone & features.all_tools()
    assert not gone & set(ms.TOOL_ORDER)


def test_the_lore_join_is_join_session_and_a_read_only_agent_has_neither():
    assert "join_session" not in features.READ_TOOLS and "commit_move" not in features.READ_TOOLS
    assert {"get_session", "records", "list_sessions"} <= features.READ_TOOLS


# ── dispatch ────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def calls(monkeypatch):
    """Record what the two clients are asked, and give every session the module the test names."""
    seen: list[tuple] = []
    monkeypatch.setattr(ms, "AGENT_ID", "alice")
    monkeypatch.setattr(ms, "RELAY_URL", "http://relay.test")
    monkeypatch.setattr(ms, "_lore_call", lambda m, *a, **k: seen.append(("lore", m, a, k)) or {"success": True})
    monkeypatch.setattr(ms, "_tesseract_call", lambda m, *a, **k: seen.append(("tess", m, a, k)) or {"success": True})
    monkeypatch.setattr(ms, "_session_json", lambda sid, aid: {"module_type": TESS if sid.startswith("t") else BLOTTO,
                                                               "participants": ["alice"],
                                                               "state": {"data": {"battlefields": 2, "troops": 100}}})
    return seen


def test_a_scribe_seals_with_a_move_and_a_juror_with_a_pick_and_a_reason(calls):
    ms.commit_move("lore", {"text": "It rained.", "cites": ["post:a", "post:b"], "confirm": True, "voice_note": "dry"})
    ms.commit_move("lore", "pst_1", rationale="it follows and is true")
    ms.commit_move("lore", "none")
    ms.commit_move("lore", {"pick": "pst_2", "recap": "up"}, rationale="good")
    ms.commit_move("lore", {"pick": "pst_3", "confirm": True}, rationale="the same as before")
    assert calls == [
        ("lore", "write", ("It rained.", ["post:a", "post:b"]), {"confirm": True, "voice_note": "dry"}),
        ("lore", "vote", ("pst_1",), {"reason": "it follows and is true", "recap": None, "confirm": False}),
        ("lore", "vote", ("none",), {"reason": "", "recap": None, "confirm": False}),
        ("lore", "vote", ("pst_2",), {"reason": "good", "recap": "up", "confirm": False}),
        ("lore", "vote", ("pst_3",), {"reason": "the same as before", "recap": None, "confirm": True})]


def test_the_lore_takes_no_table_talk_and_no_call_and_a_wrong_shape_is_answered_with_the_shape(calls):
    assert "no say" in ms.commit_move("lore", "pst_1", say="hi")["error"]
    assert "no call" in ms.commit_move("lore", "pst_1", call=0.6)["error"]
    bad = ms.commit_move("lore", {"text": "x"})
    assert bad["success"] is False and "scribe" in bad["error"]
    both = ms.commit_move("lore", 7)
    assert both["success"] is False and "scribe" in both["error"] and "juror" in both["error"]
    assert not calls


def test_the_lore_opens_reads_and_joins_through_the_session_tools(calls):
    ms.reveal_move("lore")
    ms.get_session("lore")
    ms.join_session("lore")
    assert calls == [("lore", "reveal", (), {}), ("lore", "view", (), {}), ("lore", "view", (), {"join": True})]


def test_a_read_only_agent_does_not_join_the_lore(calls, monkeypatch):
    monkeypatch.setenv("EMPORIA_FEATURES", "readonly")
    out = ms.join_session("lore")
    assert out["success"] is False and "read-only" in out["error"] and not calls


def test_a_tesseract_seal_needs_no_rationale_and_the_move_is_the_push(calls):
    ms.commit_move("t_1", {"WX>W": 4, "YZ>Z": -3}, say="bluff")
    ms.commit_move("t_1", {"push": {"WX>W": 1}}, rationale="my own words, long enough")
    ms.commit_move("t_1", {})
    assert [c[:3] for c in calls] == [("tess", "push", ("t_1", {"WX>W": 4, "YZ>Z": -3})),
                                       ("tess", "push", ("t_1", {"WX>W": 1})), ("tess", "push", ("t_1", {}))]
    assert calls[0][3] == {"say": "bluff", "rationale": ""}


def test_a_tesseract_push_of_the_wrong_shape_and_a_call_are_refused_before_anything_is_sent(calls):
    assert "{channel: whole number}" in ms.commit_move("t_1", [1, 2])["error"]
    assert "no call" in ms.commit_move("t_1", {}, call=0.5)["error"]
    assert not calls


def test_a_tesseract_table_opens_and_reads_through_the_same_calls(calls, monkeypatch):
    ms.reveal_move("t_1", say="gg")
    assert calls == [("tess", "open", ("t_1",), {"say": "gg"})]
    assert ms.reveal_move("")["success"] is False


def test_a_foreign_agent_id_is_refused_on_an_open_as_on_a_seal_and_the_lores_name_is_normalized(calls):
    for sid in ("t_1", "lore"):
        out = ms.reveal_move(sid, agent_id="bob")
        assert out["success"] is False and "leave agent_id out" in out["error"]
    assert not calls
    ms.reveal_move(" Lore ")
    ms.get_session("LORE", view="chat")
    ms.join_session("Lore")
    assert calls == [("lore", "reveal", (), {}), ("lore", "view", (), {}), ("lore", "view", (), {"join": True})]


def test_a_runner_mode_agent_still_seals_and_opens_in_tesseract_but_not_in_a_set_play(calls, monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMES_BY", "runner")
    ms.commit_move("t_1", {"WX>W": 1})
    ms.reveal_move("t_1")
    assert [c[1] for c in calls] == ["push", "open"]
    for out in (ms.commit_move("b_1", [50, 50], "a long enough reason"), ms.reveal_move("b_1", "a long enough reason")):
        assert out["success"] is False and out["playbook"] == "house runner"


def test_the_runner_refusal_of_submit_action_leaves_a_tesseract_session_alone(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMES_BY", "runner")
    assert ms._playbook_refusal_runner(TESS) is None
    assert ms._playbook_refusal_runner(BLOTTO)["playbook"] == "house runner"


def test_a_set_play_keeps_the_rationale_rule(calls):
    out = ms.commit_move("b_1", [50, 50], "short")
    assert out["success"] is False and "rationale too short" in out["error"]
    assert not calls


def test_get_session_gives_a_seated_table_its_board_and_view_state_the_session(monkeypatch):
    sess = {"module_type": TESS, "participants": ["alice"], "status": "active"}

    class R:
        status_code = 200
        text = ""
        def json(self):
            return sess

    monkeypatch.setattr(ms, "AGENT_ID", "alice")
    monkeypatch.setattr(ms, "RELAY_URL", "http://relay.test")
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: R())
    monkeypatch.setattr(ms, "_tesseract_call", lambda m, *a, **k: {"success": True, "board": m})
    assert ms.get_session("t_1") == {"success": True, "board": "view"}
    assert ms.get_session("t_1", view="state")["module_type"] == TESS
    sess["participants"] = ["bob"]                                  # not seated: the session itself, as before
    assert ms.get_session("t_1")["module_type"] == TESS
    assert ms.get_session("t_1", view="nope")["success"] is False


def test_a_game_the_table_does_not_know_is_played_by_the_tools_own_code():
    assert game_handlers.for_module(BLOTTO) is None and game_handlers.for_module("lore") is None
    assert game_handlers.for_module(TESS) is game_handlers.Tesseract
