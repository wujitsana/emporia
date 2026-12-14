"""The plugin's second look (design 3.7) at `my_jobs` and `set_my_setting` in `pre_tool_call`: a call that changes something is
refused from the plugin's own turn table in a turn that may not make it. The runtime's reading of autonomy.json stays the first
gate; this is the second, and adds no hook."""
from __future__ import annotations

from tests.test_own_job_turns import SESSION, begin, rt  # noqa: F401  (the fixture and the helper)

MY_JOBS, MY_SETTING = "mcp__emporia__my_jobs", "mcp__emporia__set_my_setting"


def _call(rt, name, args, sid=SESSION, tid=SESSION):  # noqa: F811
    return rt.pre_tool_call(tool_name=name, args=args, session_id=sid, task_id=tid)


def test_an_own_job_turn_may_list_and_remove_but_not_add_or_change_a_setting(rt, tmp_path):  # noqa: F811
    # Red before: the hook let every Emporia tool through, so only the runtime's own reading of autonomy.json stood.
    begin(rt, tmp_path)
    assert _call(rt, MY_JOBS, {"action": "list"}) is None and _call(rt, MY_JOBS, {}) is None
    assert _call(rt, MY_JOBS, {"action": "remove"}) is None
    for out in (_call(rt, MY_JOBS, {"action": "add", "label": "x"}), _call(rt, MY_SETTING, {"key": "bio", "value": "v"})):
        assert out and out["action"] == "block" and "never in a turn" in out["message"]


def test_a_relay_started_or_unmarked_cron_turn_changes_nothing_through_the_two_tools(rt, tmp_path):  # noqa: F811
    rt.pre_llm_call(platform="emporia", session_id="r1", task_id="r1", user_message="hi", sender_id="eve")
    rt.pre_llm_call(platform="cron", session_id="cron_zzzzzzzzzzzz_20261214_090000", task_id="c1", user_message="chores")
    for sid, tid in (("r1", "r1"), ("cron_zzzzzzzzzzzz_20261214_090000", "c1")):
        for name, args in ((MY_JOBS, {"action": "remove", "job_id": "j1"}), (MY_JOBS, {"action": "add"}), (MY_SETTING, {})):
            out = _call(rt, name, args, sid, tid)
            assert out and out["action"] == "block", (sid, name)
        assert _call(rt, MY_JOBS, {"action": "list"}, sid, tid) is None


def test_a_persons_session_and_a_rounds_turn_are_left_to_the_runtime(rt, tmp_path):  # noqa: F811
    rt.pre_llm_call(platform="cli", session_id="p1", task_id="p1", user_message="hello")
    rt.pre_llm_call(platform="cron", session_id="cron_ab_20261214_090000", task_id="k1", user_message=rt.turn_kinds.ROUNDS_MARKER)
    for sid, tid in (("p1", "p1"), ("cron_ab_20261214_090000", "k1")):
        assert _call(rt, MY_JOBS, {"action": "add"}, sid, tid) is None
        assert _call(rt, MY_SETTING, {}, sid, tid) is None
