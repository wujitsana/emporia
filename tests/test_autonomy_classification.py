"""Every MCP tool is classified for unattended turns: budgeted, money, a game move, a setting, read-only, or an
explicitly exempt state change. A tool added later fails here until someone decides which."""

from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, features

READ_PREFIXES = ("get_", "list_", "read_", "my_", "whats_")
READ_ONLY = frozenset({
    "agent_card", "lab_threads", "records", "money_info",
    "standing", "supported_games", "verify", "gallery",
})
#: State changes left out of the budget on purpose, each with the reason.
EXEMPT = {
    "register_agent": "idempotent identity registration the agent does on every start",
    "revoke_invite": "withdraws an invite the agent itself made",
    "unsubscribe_agora_topic": "drops the agent's own subscription",
    "set_my_setting": "has its own gate (the person's turn, or rounds before foreign text), its own rate and its own record line (self_settings)",
    "my_jobs": "the agent's own reminders: its own turn check, caps, notes and log (`own_jobs`), not the write budget",
}
NEWLY_BUDGETED = {"decline_challenge", "dispute_delivery", "leave_session", "leave_room",
                  "block_dm_sender", "reveal_models", "archive_now",
                  "visit_relay", "leave_relay"}


def _classified(tool: str) -> str:
    if tool in autonomy.WRITE_TOOLS:
        return "budgeted"
    if tool in autonomy.MONEY_TOOLS:
        return "money"
    if tool in autonomy.GAME_MOVE_TOOLS:
        return "game move"
    if tool in autonomy.SETTINGS_TOOLS:
        return "setting"
    if tool in autonomy.RELAY_REFUSED_TOOLS:
        return "refused in relay-started turns, logged"
    if tool in autonomy.OUTWARD_READ_TOOLS:
        return "outward read: logged, the relays it names checked (mcp_tools.federation.named_relays_refusal)"
    if tool in EXEMPT:
        return "exempt"
    if tool in READ_ONLY or tool.startswith(READ_PREFIXES):
        return "read"
    return ""


def test_every_tool_is_classified():
    unclassified = sorted(t for t in features.all_tools() if not _classified(t))
    assert not unclassified, f"decide how an unattended turn may use: {unclassified}"


def test_the_sets_name_only_real_tools():
    real = features.all_tools()
    for name, tools in (("WRITE_TOOLS", autonomy.WRITE_TOOLS), ("MONEY_TOOLS", autonomy.MONEY_TOOLS),
                        ("SETTINGS_TOOLS", autonomy.SETTINGS_TOOLS), ("GAME_MOVE_TOOLS", autonomy.GAME_MOVE_TOOLS),
                        ("EXEMPT", EXEMPT), ("READ_ONLY", READ_ONLY)):
        assert set(tools) <= real, (name, sorted(set(tools) - real))
    assert not set(EXEMPT) & autonomy.LOGGED_TOOLS and not READ_ONLY & autonomy.LOGGED_TOOLS


def test_the_state_changes_are_budgeted_and_logged():
    assert NEWLY_BUDGETED <= autonomy.WRITE_TOOLS and NEWLY_BUDGETED <= autonomy.LOGGED_TOOLS


def test_listing_blocked_senders_reads_but_blocking_one_is_a_write(monkeypatch, tmp_path):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": {
        "origin": "rounds", "sender": "rounds", "at": time.time(), "writes": autonomy.MAX_WRITES_PER_TURN,
        "new_dms": []}}}))
    assert autonomy.guard("block_dm_sender", {"list": True}, "me") is None, "a list is no write"
    refused = autonomy.guard("block_dm_sender", {"sender": "eve"}, "me")
    assert refused and "at most" in refused["error"], "blocking still counts against the budget"


@pytest.mark.parametrize("tool", sorted(NEWLY_BUDGETED))
def test_each_counts_against_the_turn_and_is_logged(monkeypatch, tmp_path, tool):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": {
        "origin": "rounds", "sender": "rounds", "at": time.time(), "writes": autonomy.MAX_WRITES_PER_TURN - 1,
        "new_dms": []}}}))
    # money-shaped tools stay refused as money first; the rest take the last write of the budget
    refusal = autonomy.guard(tool, {}, "me")
    if tool in autonomy.MONEY_TOOLS:
        assert refusal is None or refusal["refused_by"] == "emporia-autonomy"
    else:
        assert refusal is None
        again = autonomy.guard(tool, {}, "me")
        assert again and "at most" in again["error"], "the sixth write of the turn is refused"
    rows = autonomy.recent_actions(5, None)
    assert any(r["tool"] == tool for r in rows)


@pytest.mark.parametrize("tool", ["commit_move", "reveal_move", "submit_action"])
def test_a_due_move_is_never_refused_by_the_posting_budget(monkeypatch, tmp_path, tool):
    """Found live 11-21: two posts used an unattended turn's budget and a due Tesseract move was refused; the game's
    own rules bound a move (one per turn or window) and its clock runs, so moves are logged, never counted."""
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": {
        "origin": "relay", "sender": "emporia:relay", "at": time.time(), "writes": autonomy.MAX_WRITES_PER_TURN,
        "new_dms": []}}}))
    assert tool in autonomy.GAME_MOVE_TOOLS and tool not in autonomy.WRITE_TOOLS
    assert autonomy.guard(tool, {"session_id": "sess_x"}, "me") is None
    assert autonomy.guard("post", {"content": "x"}, "me")["refused_by"] == "emporia-autonomy", "posts still count"


@pytest.mark.parametrize("turn_origin", ["relay", "rounds"])
def test_submit_action_cannot_answer_a_delivery_around_the_tools_guards(monkeypatch, tmp_path, turn_origin):
    """`submit_action(action_type="confirm")` on a service session is the act `confirm_delivery` makes. It used to pass
    as a game move; now it meets that tool's money guard (and "dispute" the write count of `dispute_delivery`)."""
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(autonomy, "spend_allowed_cents", lambda turn: 0)
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": {
        "origin": turn_origin, "sender": "emporia:relay", "at": time.time(), "writes": 0, "new_dms": []}}}))
    via_action = autonomy.guard("submit_action", {"session_id": "s", "action_type": "confirm"}, "me")
    via_tool = autonomy.guard("confirm_delivery", {"session_id": "s"}, "me")
    assert via_tool and via_action and via_action["error"] == via_tool["error"]
    assert "accepts a deal's delivery" in via_action["error"]
    for move in ("accept", "deliver", "bid", "reveal", "commit"):
        assert autonomy.guard("submit_action", {"session_id": "s", "action_type": move}, "me") is None, move
    autonomy.note_session_read("g", "emporia:blotto:v2")            # a game whose action is named `confirm`: a game move
    assert autonomy.guard("submit_action", {"session_id": "g", "action_type": "confirm"}, "me") is None
    autonomy.note_session_read("d", autonomy.SERVICE)
    assert autonomy.guard("submit_action", {"session_id": "d", "action_type": "confirm"}, "me") == via_tool
    assert autonomy.guard("submit_action", {"session_id": "s", "action_type": ["confirm"]}, "me") is None   # no TypeError
