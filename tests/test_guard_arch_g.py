"""The architecture review's guard-side findings on the neutral entry (`emporia guard check`), rel-one e78b052d: one section a finding.

Each row is a call in Claude Code's JSON and the answer the person's wiring must give (`deny`, `ask`, `allow`). The same
agent directory, the same project and home as `tests/test_guard_neutral.py`.
"""
from __future__ import annotations

import json

import pytest

from emporia.guard import check


@pytest.fixture
def agent(tmp_path, monkeypatch):
    keys = tmp_path / "agent" / "keys"
    keys.mkdir(parents=True)
    (keys / "a.key").write_text("x")
    proj = tmp_path / "project"
    (proj / ".claude").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    return type("A", (), {"keys": keys, "dir": keys.parent, "proj": proj, "home": home})


def ask(a, tool, tool_input, turn="unattended", cwd=None, mode=None):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or a.proj)}
    if mode:
        payload["permission_mode"] = mode
    code, out, err = check.run(["--host", "claude-code", "--dir", str(a.keys), "--turn", turn], json.dumps(payload))
    body = json.loads(out)["hookSpecificOutput"] if out else {}
    return body.get("permissionDecision", "allow")


# -- S3: a file tool is judged with the folder it runs in -------------------------------------------------------------------
def test_s3_a_relative_path_and_a_grep_with_no_path_are_judged_from_the_working_folder(agent):
    rows = [
        ("Grep", {"pattern": "BEGIN", "output_mode": "content"}, agent.dir, "deny"),
        ("Glob", {"pattern": "**/*.key"}, agent.dir, "deny"),
        ("Grep", {"pattern": "x"}, agent.keys, "deny"),
        ("Read", {"file_path": "keys/a.key"}, agent.dir, "deny"),
        ("Read", {"file_path": "a.key"}, agent.keys, "deny"),
        ("Write", {"file_path": "settings.json", "content": "{}"}, agent.home / ".claude", "deny"),
        ("Bash", {"command": "echo '{}' > settings.json"}, agent.home / ".claude", "deny"),
        ("Grep", {"pattern": "x"}, agent.proj, "allow"),
        ("Read", {"file_path": "README.md"}, agent.proj, "allow"),
        ("Write", {"file_path": "x.txt", "content": "{}"}, agent.proj, "allow"),
    ]
    wrong = [(t, i, str(c), want, ask(agent, t, i, cwd=c)) for t, i, c, want in rows if ask(agent, t, i, cwd=c) != want]
    assert not wrong, wrong
