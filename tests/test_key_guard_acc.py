"""ACC-1: the acts and files behind the lesson tool, the person's job marks and the template record are the person's."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


@pytest.mark.parametrize("command", [
    "emporia agent access alpha --mark-job abc123",
    "emporia agent access alpha --unmark-job abc123",
    "emporia agent access alpha --clear-lessons",
    "emporia agent access alpha --revert bio",
    "emporia agent access alpha --revert all",
    "emporia agent access alpha --self-change none",
    "emporia agent access alpha --drop-job all",
])
def test_marking_a_job_and_clearing_lessons_are_the_persons(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out and out["action"] == "block"


def test_reading_the_access_view_is_free():
    assert guard.pre_tool_call(tool_name="terminal", args={"command": "emporia agent access alpha --detail"}) is None


@pytest.mark.parametrize("name", ["lessons.json", "person-jobs.json", "template.json", "self.json", "own-jobs.json"])
def test_the_state_files_behind_the_new_rules_are_the_persons(name):
    path = f"/opt/data/profiles/a/plugin-data/emporia/{name}"
    out = guard.pre_tool_call(tool_name="write_file", args={"path": path, "content": "[]"})
    assert out and out["action"] == "block"
