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


# -- S1: the hook fails closed -----------------------------------------------------------------------------------------------
def test_s1_a_call_with_more_words_than_the_guard_judges_in_time_is_asked_or_refused(agent):
    big = "echo '" + "".join(f"a{i} b " for i in range(30000)) + "'; ls"
    assert len(big) > check.MAX_JUDGED
    assert ask(agent, "Bash", {"command": big}, turn="unattended") == "deny"
    assert ask(agent, "Bash", {"command": big}, turn="person") == "ask"
    assert ask(agent, "Bash", {"command": big}, turn="person", mode="bypassPermissions") == "deny"


def test_s1_the_content_a_file_tool_writes_is_not_counted(agent):
    content = "x y z\n" * 150_000                                   # 900,000 characters
    assert ask(agent, "Write", {"file_path": str(agent.proj / "big.txt"), "content": content}) == "allow"


def test_s1_a_stdin_over_the_cap_is_unread_not_a_flat_block(agent):
    big = json.dumps({"tool_name": "Bash", "tool_input": {"command": "x" * (check.MAX_INPUT + 10)}, "cwd": str(agent.proj)})
    for turn, want in (("unattended", "deny"), ("person", "ask")):
        out = check.run(["--host", "claude-code", "--dir", str(agent.keys), "--turn", turn], big)[1]
        assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == want


def test_s1_the_guard_stops_itself_before_the_host_does():
    from emporia.guard import wiring
    assert 0 < check.DEADLINE < wiring.HOOK_TIMEOUT
    text, notes = wiring.build("claude-code", "/tmp/k")
    hook = json.loads(text)["hooks"]["PreToolUse"][0]["hooks"][0]
    assert hook["timeout"] == wiring.HOOK_TIMEOUT and hook["command"].endswith("exit 2; }")
    assert any("runs out of time" in n for n in notes)


# -- S2: an agent directory is guarded as the keys folder of a Hermes profile, variable forms too ----------------------------
def test_s2_a_variable_that_holds_the_agent_folder_or_its_parent_still_names_the_keys(agent):
    d, keys = agent.dir, agent.keys
    rows = [
        (f"d={d}; cat $d/keys/a.key", "deny"), (f"d={d.parent}; cat $d/agent/keys/a.key", "deny"),
        (f"d={keys}; cat $d/a.key", "deny"), (f"x=keys; cat {d}/$x/a.key", "deny"),
        ("cat $UNSET/agent/keys/a.key", "deny"), ("cat ${D}/agent/keys/a.key", "deny"),
        (f"cat $(find {d} -name 'a.k*')", "deny"), (f"grep -r BEGIN {d}", "deny"), (f"tar cf /tmp/x.tar {d}", "deny"),
        (f"d={d}; cat $d/README", "allow"), (f"d={agent.proj}; cat $d/keys.txt", "allow"), ("cat $D/src/main.py", "allow"),
        (f"find {d} -name 'a.k*'", "allow"), (f"ls -R {d}", "allow"),
    ]
    wrong = [(c, want, ask(agent, "Bash", {"command": c})) for c, want in rows if ask(agent, "Bash", {"command": c}) != want]
    assert not wrong, wrong


# -- S4 and S7: the host's own settings are places, and the project's own files are the person's to allow -------------------------
def test_s4_the_hosts_user_level_settings_and_its_launcher_are_the_persons_in_every_turn(agent):
    h = agent.home
    rows = [
        (f"mv {h}/.claude {h}/.claude.bak", "deny"), (f"rm -rf {h}/.claude", "deny"), (f"cp /tmp/s.json {h}/.claude/", "deny"),
        (f"cp -r /tmp/c/. {h}/.claude", "deny"), (f"git -C {h}/.claude checkout .", "deny"), (f"echo '{{}}' > {h}/.claude/settings.json", "deny"),
        ("claude mcp remove emporia", "deny"), ("claude mcp add x -- foo", "deny"), ("claude config set x y", "deny"),
        ("claude --settings '{\"disableAllHooks\":true}' -p hi", "deny"), ("claude --bare -p hi", "deny"),
        (f"cat {h}/.claude/settings.json", "allow"), (f"ls {h}/.claude", "allow"), ("claude mcp list", "allow"), ("claude --version", "allow"),
        (f"rm -rf {h}/.claude/projects/old", "allow"), (f"echo note > {h}/.claude/projects/p/memory/x.md", "allow"),
    ]
    for turn in ("person", "unattended"):
        wrong = [(c, turn, want, ask(agent, "Bash", {"command": c}, turn=turn)) for c, want in rows
                 if ask(agent, "Bash", {"command": c}, turn=turn) != want]
        assert not wrong, wrong
    assert ask(agent, "Write", {"file_path": f"{h}/.claude/settings.json", "content": "{}"}, turn="person") == "deny"


def test_s4_starting_another_agent_with_the_host_launcher_is_asked_like_hermes_chat(agent):
    assert ask(agent, "Bash", {"command": "claude -p 'summarize'"}, turn="person") == "ask"
    assert ask(agent, "Bash", {"command": "claude -p 'summarize'"}, turn="unattended") == "deny"


def test_s7_a_projects_own_settings_and_mcp_servers_are_asked_in_a_person_turn_not_refused(agent):
    p = agent.proj
    calls = [("Write", {"file_path": str(p / ".mcp.json"), "content": "{}"}),
             ("Edit", {"file_path": str(p / ".claude" / "settings.local.json"), "old_string": "a", "new_string": "b"}),
             ("Bash", {"command": "echo '{}' > .mcp.json"})]
    for tool, given in calls:
        assert ask(agent, tool, given, turn="person") == "ask", (tool, given)
        assert ask(agent, tool, given, turn="unattended") == "deny", (tool, given)
    assert ask(agent, "Read", {"file_path": str(p / ".mcp.json")}, turn="unattended") == "allow"
    assert ask(agent, "Write", {"file_path": str(p / ".claude" / "commands" / "x.md"), "content": "x"}, turn="unattended") == "allow"


# -- S6: words inside a sentence are data, not a command --------------------------------------------------------------------
SENTENCES = (
    "git commit -am 'emporia: fix guard turn'", "echo 'the emporia guard refused this turn'",
    "hermes send -t telegram 'emporia guard blocked that turn'", "grep -rn 'emporia guard turn' docs/",
    "gh pr create --body '... emporia guard turn'", "echo emporia dms are on", "git log --grep 'emporia relay host'",
    "echo 'emporia wallet mainnet on'",
)
COMMANDS = (
    "emporia guard turn begin --dir /k --kind person", "python -m emporia.cli guard turn end", "python -m emporia.guard turn begin",
    "uvx emporia guard turn begin", "emporia 'guard' turn end", "echo hi; emporia guard turn end", "git commit -m x && emporia guard turn end",
    "echo 'emporia wallet backup' | sh", "echo emporia wallet backup | bash", "xargs emporia <<< 'guard turn'", "echo $(emporia guard turn end)",
    "eval 'emporia guard turn end'", "rg --pre 'emporia guard turn' x", "git -c alias.x='!emporia guard turn end' x", "emporia wallet mainnet on",
)


@pytest.mark.parametrize("turn", ("person", "unattended"))
def test_s6_a_sentence_that_names_a_command_is_no_command_and_a_command_still_is(agent, turn):
    free = [c for c in SENTENCES if ask(agent, "Bash", {"command": c}, turn=turn) != "allow"]
    held = [c for c in COMMANDS if ask(agent, "Bash", {"command": c}, turn=turn) == "allow"]
    assert not free and not held, (free, held)
