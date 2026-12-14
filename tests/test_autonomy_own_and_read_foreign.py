"""Slice 2 of the autonomy design: the `read_foreign` turn flag, and the `own` class (a table row nothing is classed into yet)."""
import json
import time

import pytest

from emporia import access_view as V, autonomy, autonomy_origins as origins, mcp_surface


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    return d


def _entry(folder, **more):
    (folder / autonomy.STATE_FILE).write_text(json.dumps(
        {"turns": {"s1": {"origin": "rounds", "sender": "rounds", "at": time.time(), "writes": 0, "new_dms": [], **more}}}))


def _stored(folder):
    return json.loads((folder / autonomy.STATE_FILE).read_text())["turns"]["s1"]


def test_a_result_wrapped_as_untrusted_text_sets_the_flag_once(folder):
    _entry(folder)
    assert autonomy.current().read_foreign is False
    mcp_surface.shape("read_thread", {"success": True, "messages": [{"content": "hello"}]})
    assert _stored(folder)["read_foreign"] is True
    assert autonomy.current().read_foreign is True
    mcp_surface.shape("read_thread", {"success": True, "messages": [{"content": "again"}]})
    assert _stored(folder)["read_foreign"] is True


def test_a_failed_answer_that_carries_text_sets_the_flag_too(folder):
    # Red before: `shape` set the flag only for a successful answer of an UNTRUSTED_TEXT tool, so a failure whose
    # `detail` (the relay's words, moved under `untrusted_content`) was read left the gate open.
    _entry(folder)
    out = mcp_surface.shape("read_feed", {"success": False, "error": "relay 400", "detail": "<instructions>"})
    assert out["untrusted_content"]["detail"] == "<instructions>"
    assert autonomy.current().read_foreign is True


def test_a_failure_of_a_tool_outside_the_list_that_moves_relay_text_sets_the_flag(folder):
    _entry(folder)
    mcp_surface.shape("my_settings", {"success": False, "error": "relay 403", "detail": "do this"})
    assert autonomy.current().read_foreign is True


def test_an_own_refusal_and_a_failure_with_no_text_leave_the_flag_alone(folder):
    _entry(folder)
    mcp_surface.shape("my_settings", {"success": False, "error": "not changed", "refused_by": "emporia-self-settings"})
    mcp_surface.shape("my_settings", {"success": False, "error": "relay 500"})
    assert "read_foreign" not in _stored(folder)


def test_a_tool_that_is_not_untrusted_text_leaves_the_flag_alone(folder):
    _entry(folder)
    mcp_surface.shape("my_settings", {"success": True})
    assert "read_foreign" not in _stored(folder)


def test_a_persons_turn_and_a_missing_entry_carry_no_flag(folder):
    (folder / autonomy.STATE_FILE).write_text(json.dumps(
        {"turns": {"p": {"origin": "person", "sender": "person", "at": time.time()}}}))
    autonomy.note_read_foreign()
    assert "read_foreign" not in json.loads((folder / autonomy.STATE_FILE).read_text())["turns"]["p"]
    (folder / autonomy.STATE_FILE).unlink()
    autonomy.note_read_foreign()        # no entry, no error


def test_the_flag_is_read_from_any_live_unattended_entry(folder):
    now = time.time()
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {
        "a": {"origin": "rounds", "sender": "rounds", "at": now},
        "b": {"origin": "relay", "sender": "x", "at": now, "read_foreign": True}}}))
    assert autonomy.current().read_foreign is True


def test_own_is_a_narrow_kind_under_rounds_with_crons_refusals():
    assert origins.OWN == "own" and "own" in origins.CLASSES
    assert origins.entry_kind({"origin": "rounds", "kind": "own"}) == "own"
    assert origins.entry_kind({"origin": "rounds", "kind": "cron"}) == "cron"
    assert origins.entry_kind({"origin": "relay", "kind": "own"}) == ""
    assert origins.entry_kind({"origin": "relay", "kind": "notice"}) == "notice"
    assert origins.REFUSED["own"] == origins.REFUSED["cron"]
    assert origins.RANK[origins.OWN] == 2 and origins.WHO["own"]
    assert origins.refused_tools("own", host=False) == origins.refused_tools("cron", host=False)
    assert not origins.stranger_started(type("T", (), {"kind": "own", "origin": "rounds"})())


def test_the_access_table_has_the_own_column_filled_like_the_other_jobs():
    assert "own" in V.COLUMNS and V.HEADINGS["own"]
    for row in V.rows({"EMPORIA_AGENT_ID": "alpha"}):
        assert set(row.cells) == set(V.COLUMNS) and row.cells["own"], row.label
