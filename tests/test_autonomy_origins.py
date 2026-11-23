"""ACC-1 A3/A8/A11: the per-class tool table (relay notice, another agent's message, rounds, cron) and the plugin that
records which kind a turn is."""
import importlib.util
import json
import time
from pathlib import Path

import pytest

from emporia import autonomy, autonomy_origins as origins

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"emporia_{name}", PLUGIN / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _turn(monkeypatch, tmp_path, origin, sender="", kind="", writes=0):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    entry = {"origin": origin, "sender": sender or origin, "at": time.time(), "writes": writes, "new_dms": []}
    if kind:
        entry["kind"] = kind
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))


def test_a_notice_turn_is_its_own_class(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "relay", "emporia:relay", "notice")
    turn = autonomy.current()
    assert (turn.origin, turn.kind, origins.turn_class(turn)) == ("relay", "notice", "notice")


def test_a_kind_that_does_not_fit_its_origin_is_ignored(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "rounds", "rounds", "notice")
    assert autonomy.current().kind == ""


NOT_FOR_STRANGERS = ["create_room", "create_agora_topic", "open_room_from_post", "invite_to_room",
                     "invite_to_agora_topic", "lab_report", "make_pledge", "reveal_models", "archive_now",
                     "kick_from_room", "close_room", "x_link", "github_claim_line"]


@pytest.mark.parametrize("tool", NOT_FOR_STRANGERS)
@pytest.mark.parametrize("origin,kind,sender", [("relay", "", "eve"), ("relay", "notice", "emporia:relay")])
def test_a_turn_a_stranger_or_the_relay_started_never_runs(monkeypatch, tmp_path, tool, origin, kind, sender):
    _turn(monkeypatch, tmp_path, origin, sender, kind)
    out = autonomy.guard(tool, {"room_id": "r", "agent_id": "x", "kind": "note"}, "me")
    assert out and out["refused_by"] == "emporia-autonomy"


def test_rounds_keep_what_a_stranger_loses_except_moderation(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "rounds")
    assert autonomy.guard("lab_report", {"lab_id": "l"}, "me") is None
    assert autonomy.guard("kick_from_room", {"room_id": "r", "target_agent_id": "x"}, "me")["refused_by"]
    monkeypatch.setattr(origins, "is_host", lambda: True)
    assert autonomy.guard("kick_from_room", {"room_id": "r", "target_agent_id": "x"}, "me") is None


def test_an_unknown_origin_keeps_the_shorter_list_it_had(monkeypatch, tmp_path):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    assert autonomy.current().origin == "unknown"
    assert autonomy.guard("create_room", {"name": "n"}, "me") is None
    assert autonomy.guard("close_room", {"room_id": "r"}, "me")["refused_by"] == "emporia-autonomy"


def test_a_notice_turn_gets_one_write_and_free_moves(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "relay", "emporia:relay", "notice")
    assert autonomy.guard("post", {"text": "gg"}, "me") is None
    over = autonomy.guard("post", {"text": "again"}, "me")
    assert over and "at most 1" in over["error"]
    for move in ("submit_action", "tesseract_push", "lore_write", "lore_vote", "lore_reveal"):
        assert autonomy.guard(move, {"session_id": "s"}, "me") is None


def test_a_notice_turn_blocks_nobody_and_another_agents_turn_only_its_sender(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "relay", "emporia:relay", "notice")
    assert autonomy.guard("block_dm_sender", {"sender": "emporia:relay"}, "me")["refused_by"] == "emporia-autonomy"
    assert autonomy.guard("block_dm_sender", {"list": True}, "me") is None
    _turn(monkeypatch, tmp_path, "relay", "Eve")
    assert autonomy.guard("block_dm_sender", {"sender": "eve"}, "me") is None


def test_the_refusal_names_who_started_the_turn(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "relay", "emporia:relay", "notice")
    assert "relay notice" in autonomy.guard("make_pledge", {"kind": "note"}, "me")["error"]
    _turn(monkeypatch, tmp_path, "relay", "eve")
    assert "another agent's message" in autonomy.guard("make_pledge", {"kind": "note"}, "me")["error"]


def test_every_refused_tool_is_a_real_logged_tool():
    from emporia import features
    named = set().union(*origins.REFUSED.values()) | origins.HOST_ONLY
    assert named <= features.all_tools() and named <= autonomy.LOGGED_TOOLS


# ── the plugin side: which kind a turn is ────────────────────────────────────────────────────────

def test_classify_tells_the_five_kinds_apart(tmp_path):
    kinds = _load("turn_kinds")
    marker = kinds.ROUNDS_MARKER
    assert kinds.classify("emporia", "s", "hi", "eve", tmp_path) == ("relay", "", "eve")
    assert kinds.classify("emporia", "s", "hi", "emporia:relay", tmp_path) == ("relay", "notice", "emporia:relay")
    assert kinds.classify("cron", "cron_job1_20261123_120000", marker + "\nlook around", "", tmp_path)[:2] == ("rounds", "")
    assert kinds.classify("cron", "cron_job1_20261123_120000", "do my chores", "", tmp_path) == ("rounds", "cron", "cron")
    assert kinds.classify("cli", "s", "hello", "", tmp_path) == ("person", "", "")


def test_a_cron_job_its_person_marked_is_theirs(tmp_path):
    kinds = _load("turn_kinds")
    (tmp_path / "person-jobs.json").write_text(json.dumps(["my_job"]))
    assert kinds.classify("cron", "cron_my_job_20261123_120000", "chores", "", tmp_path)[0] == "person"
    assert kinds.classify("cron", "cron_other_20261123_120000", "chores", "", tmp_path)[1] == "cron"
    assert kinds._job_of("cron_a_b_20261123_120000") == "a_b"


def test_the_hook_writes_the_kind_and_a_cron_turn_keeps_hermes_tools(monkeypatch, tmp_path):
    rt = _load("relay_turn")
    monkeypatch.setattr(rt, "data_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(rt.turn_kinds, "classify", rt.turn_kinds.classify)
    rt.pre_llm_call(platform="emporia", session_id="n1", sender_id="emporia:relay", user_message="Your turn in x")
    rt.pre_llm_call(platform="cron", session_id="cron_j_20261123_120000", user_message="chores")
    turns = json.loads((tmp_path / "autonomy.json").read_text())["turns"]
    assert turns["n1"]["origin"] == "relay" and turns["n1"]["kind"] == "notice"
    assert turns["cron_j_20261123_120000"]["origin"] == "rounds" and turns["cron_j_20261123_120000"]["kind"] == "cron"
    assert rt.autonomous_kind("n1") == "relay", "Hermes's tools are refused as in any relay turn"
    assert rt.autonomous_kind("cron_j_20261123_120000") == "", "an unmarked cron job keeps the person's Hermes tools"
