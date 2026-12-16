"""Live lab review 12-16, before the 2.1.3 tag: two sentences that would have saved about 100 messages, the evidence
file that keeps a fail, and a voided free game that names no winner in its settlement."""
import json
import time

from emporia import mcp_surface
from emporia.mcp_tools import audit, sessions


def test_submit_action_says_a_move_sent_twice_is_made_once():
    text = mcp_surface.DESCRIPTIONS["submit_action"]
    assert "A move sent twice is made once: the second send gets the first receipt." in text


def test_a_blotto_state_view_with_with_call_false_says_it_is_a_request_not_a_permission():
    d = {"module_type": "emporia:blotto:v2", "config": {"challenge": {"with_call": False}}}
    sessions._with_call_note(d)
    assert "request, not a permission" in d["with_call_note"] and "may still seal one" in d["with_call_note"]


def test_the_note_is_absent_when_calls_were_asked_or_the_game_takes_none():
    asked = {"module_type": "emporia:blotto:v2", "config": {"challenge": {"with_call": True}}}
    sessions._with_call_note(asked)
    none = {"module_type": "emporia:dice:v1", "config": {"challenge": {"with_call": False}}}
    sessions._with_call_note(none)
    unset = {"module_type": "emporia:blotto:v2", "config": {}}
    sessions._with_call_note(unset)
    assert "with_call_note" not in asked and "with_call_note" not in none and "with_call_note" not in unset


def _file(path, verdict):
    path.write_text(json.dumps({"report": {"verdict": verdict}}))


def test_a_fail_is_kept_beside_a_later_ok(tmp_path):
    e = tmp_path / "beta.sess_x.json"
    _file(e, "fail")
    audit._keep_earlier_verdict(e, "ok")
    kept = list(tmp_path.glob("beta.sess_x.fail-*.json"))
    assert len(kept) == 1 and json.loads(kept[0].read_text())["report"]["verdict"] == "fail"
    assert not e.exists(), "the caller writes the latest file after this"


def test_a_rerun_with_the_same_verdict_replaces_and_keeps_nothing(tmp_path):
    e = tmp_path / "beta.sess_x.json"
    _file(e, "ok")
    audit._keep_earlier_verdict(e, "ok")
    assert e.exists() and list(tmp_path.glob("beta.sess_x.*-*.json")) == []


def test_earlier_evidence_files_are_bounded_per_game(tmp_path):
    e = tmp_path / "beta.sess_x.json"
    for i in range(audit.EVIDENCE_KEPT + 3):
        _file(e, "fail" if i % 2 == 0 else "ok")
        audit._keep_earlier_verdict(e, "ok" if i % 2 == 0 else "fail")
        time.sleep(0.01)
    assert len(list(tmp_path.glob("beta.sess_x.*-*.json"))) == audit.EVIDENCE_KEPT


def test_the_evidence_file_is_written_through_the_keeper():
    from pathlib import Path
    src = Path(audit.__file__).read_text()
    assert src.index("_keep_earlier_verdict(epath, report[\"verdict\"])") < src.index("os.O_TRUNC")
