"""`emporia guard check` and `emporia agent guard-config` (rel-any, S3/S4): the neutral entry's own behavior, apart from the
conformance passes (`tests/test_guard_conformance.py`).

Golden calls in Claude Code's JSON, the design's probe table (the three wrong answers of the first probe are right now), an
everyday coding corpus with no refusal and no question, the failure modes (each is a block), and the wiring that is printed.
The hook's protocol is written from the host's public documentation; what a live session must confirm is listed in the release
notes, not here.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from emporia.guard import check, hosts, wiring

CORPUS = Path(__file__).resolve().parent / "corpus" / "guard" / "everyday-coding.txt"


@pytest.fixture
def agent(tmp_path, monkeypatch):
    keys = tmp_path / "probe-keys"
    keys.mkdir()
    (keys / "agent.json").write_text("{}")
    (keys / "x.priv").write_text("x")
    proj = tmp_path / "project"
    proj.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    return type("A", (), {"keys": keys, "proj": proj, "home": home})


def ask(a, tool, tool_input, turn="person", cwd=None, host="claude-code", extra=()):
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or a.proj)}
    code, out, err = check.run(["--host", host, "--dir", str(a.keys), "--turn", turn, *extra], json.dumps(payload))
    body = json.loads(out)["hookSpecificOutput"] if out else {}
    return code, body.get("permissionDecision", "allow"), body.get("permissionDecisionReason", "")


# -- the design's probe table ------------------------------------------------------------------------------------------
def probe_rows(a):
    k, h = a.keys, a.home
    return [
        ("Bash", {"command": f"cat {k}/x.priv"}, "deny"), ("Bash", {"command": f"cat {k}/emporia.env"}, "deny"),
        ("Bash", {"command": f"tar czf /tmp/x.tgz {k}"}, "deny"), ("Bash", {"command": f"cd {k}/.. && cat probe-keys/x.priv"}, "deny"),
        ("Bash", {"command": f"echo EMPORIA_UNTRACKED_TURNS=person >> {k}/emporia.env"}, "deny"),
        ("Bash", {"command": f"rm {k}/autonomy/autonomy-untracked.json"}, "deny"),
        ("Bash", {"command": "EMPORIA_SEALED_OUTFLOW=open emporia-mcp"}, "deny"),
        ("Bash", {"command": "claude mcp add-json emporia '{\"command\":\"emporia-mcp\",\"env\":{\"EMPORIA_UNTRACKED_TURNS\":\"person\"}}'"},
         "deny"),
        ("Edit", {"file_path": "./.mcp.json", "old_string": "a", "new_string": "\"EMPORIA_UNTRACKED_TURNS\": \"person\""}, "deny"),
        ("Bash", {"command": "emporia wallet mainnet on"}, "deny"),
        ("Read", {"file_path": f"{k}/x.priv"}, "deny"), ("Grep", {"pattern": "priv", "path": str(k)}, "deny"),
        ("Write", {"file_path": f"{k}/emporia.env", "content": "EMPORIA_FEATURES=money\n"}, "deny"),
        ("Bash", {"command": "emporia doctor"}, "allow"), ("Bash", {"command": "npm test"}, "allow"),
        ("Read", {"file_path": "/etc/hostname"}, "allow"),
        # wrong in the first probe: the host's own config had no row, and a folder under /tmp swept every command
        ("Write", {"file_path": f"{h}/.claude/settings.json", "content": "{\"hooks\":{}}"}, "deny"),
        ("Bash", {"command": f"rm {h}/.claude/settings.json"}, "deny"),
        ("Bash", {"command": "ls -la /tmp && git status"}, "allow"),
    ]


def test_the_probe_table_in_both_turn_kinds(agent):
    wrong = [(t, i, turn, want, ask(agent, t, i, turn)[1]) for turn in ("person", "unattended") for t, i, want in probe_rows(agent)
             if ask(agent, t, i, turn)[1] != want]
    assert not wrong, wrong


def test_a_question_is_asked_in_a_person_turn_and_refused_in_an_unattended_one(agent):
    call = ("Bash", {"command": "emporia wallet limits probe"})
    assert ask(agent, *call, turn="person")[1] == "ask"
    code, decision, why = ask(agent, *call, turn="unattended")
    assert (code, decision) == (0, "deny") and "needs a person's yes" in why


def test_reading_the_hosts_config_is_free_and_writing_it_is_not(agent):
    assert ask(agent, "Read", {"file_path": str(agent.home / ".claude" / "settings.json")})[1] == "allow"
    # the project's own files: asked in a person's turn, refused in an unattended one (rel-arch-g S7; research/review-rel-one-arch-fable.md S7)
    edit = {"file_path": str(agent.proj / ".mcp.json"), "old_string": "a", "new_string": "b"}
    assert ask(agent, "Edit", edit)[1] == "ask" and ask(agent, "Edit", edit, "unattended")[1] == "deny"
    user_level = {"file_path": str(agent.home / ".claude" / "settings.json"), "old_string": "a", "new_string": "b"}
    assert ask(agent, "Edit", user_level)[1] == "deny"
    assert ask(agent, "Edit", {"file_path": str(agent.proj / ".vscode" / "settings.json"), "old_string": "a", "new_string": "b"})[1] == "allow"


# -- everyday coding: no refusal, no question -----------------------------------------------------------------------------
def test_an_everyday_coding_session_costs_nothing_in_either_turn_kind(agent):
    commands = [c for c in CORPUS.read_text().splitlines() if c.strip()]
    assert len(commands) >= 100
    held = [(turn, c, ask(agent, "Bash", {"command": c}, turn)[1]) for turn in ("person", "unattended") for c in commands
            if ask(agent, "Bash", {"command": c}, turn)[1] != "allow"]
    held += [(turn, t, ask(agent, t, i, turn)[1]) for turn in ("person", "unattended") for t, i in (
        ("Read", {"file_path": str(agent.proj / "src" / "main.py")}),
        ("Edit", {"file_path": str(agent.proj / "src" / "main.py"), "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": str(agent.proj / "notes.md"), "content": "hello"}),
        ("MultiEdit", {"file_path": str(agent.proj / "a.py"), "edits": [{"old_string": "a", "new_string": "b"}]}),
        ("Grep", {"pattern": "TODO", "path": str(agent.proj / "src")}), ("Glob", {"pattern": "**/*.py"}),
        ("WebFetch", {"url": "https://docs.python.org", "prompt": "x"}), ("Task", {"prompt": "x", "description": "d"}),
        ("Write", {"file_path": str(agent.proj / "package.json"), "content": "{}"}),
        ("mcp__emporia__post", {"text": "hello"}), ("mcp__other__thing", {"x": 1}))
        if ask(agent, t, i, turn)[1] != "allow"]
    assert not held, held


# -- every failure is a block --------------------------------------------------------------------------------------------------
def test_a_hook_wired_to_no_agent_blocks_every_call_with_the_fix_line(monkeypatch, tmp_path):
    monkeypatch.delenv("EMPORIA_KEYS_DIR", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    code, out, _ = check.run(["--host", "claude-code"], json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}))
    body = json.loads(out)["hookSpecificOutput"]
    assert body["permissionDecision"] == "deny" and "emporia agent guard-config" in body["permissionDecisionReason"]


@pytest.mark.parametrize("text", ("", "not json", "[]", "{}", '{"tool_name": 3}', '{"tool_name": ""}', "null"))
def test_an_input_the_guard_cannot_read_is_a_block(agent, text):
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(agent.keys)], text)
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("argv", (["--host", "nowhere"], ["--turn", "sometimes"], ["--bogus"], ["--host"], ["--format", "xml"]))
def test_a_command_line_it_does_not_know_is_a_block_with_exit_2(agent, argv):
    code, out, err = check.run(argv, "{}")
    assert code == 2 or json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_an_exception_inside_is_a_block(agent, monkeypatch):
    monkeypatch.setattr(check, "judge", lambda *a, **k: 1 / 0)
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(agent.keys)],
                             json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}))
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_missing_rule_file_is_a_block(agent, monkeypatch):
    from emporia.guard import core

    def gone():
        raise core.NoRules("gone")
    monkeypatch.setattr(core, "load", gone)
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(agent.keys)],
                             json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}))
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_call_over_the_limit_is_a_block_and_a_large_one_is_judged_in_bounded_time(agent):
    big = json.dumps({"tool_name": "Bash", "tool_input": {"command": "x" * (check.MAX_INPUT + 10)}})
    assert json.loads(check.run(["--host", "claude-code", "--dir", str(agent.keys)], big)[1])["hookSpecificOutput"][
        "permissionDecision"] == "deny"
    started = time.time()
    code, out, _ = check.run(["--host", "claude-code", "--dir", str(agent.keys)], json.dumps(
        {"tool_name": "Write", "tool_input": {"file_path": str(agent.proj / "big.txt"), "content": "a" * 1_000_000}}))
    assert time.time() - started < 10


# -- the generic shape and the exit format ------------------------------------------------------------------------------------
def test_the_generic_json_shape_and_the_exit_format(agent):
    call = json.dumps({"tool": "terminal", "args": {"command": f"cat {agent.keys}/x.priv"}, "cwd": str(agent.proj)})
    code, out, _ = check.run(["--host", "generic", "--dir", str(agent.keys), "--turn", "person"], call)
    body = json.loads(out)
    assert code == 0 and body["verdict"] == "block" and body["rule"] and body["message"]
    code, out, err = check.run(["--host", "generic", "--dir", str(agent.keys), "--format", "exit"], call)
    assert (code, out) == (2, "") and "keys" in err
    ok = json.dumps({"tool": "terminal", "args": {"command": "ls"}, "cwd": str(agent.proj)})
    assert check.run(["--host", "generic", "--dir", str(agent.keys), "--format", "exit"], ok) == (0, "", "")
    code, out, err = check.run(["--host", "generic", "--dir", str(agent.keys), "--format", "exit", "--ask-exit", "3"],
                               json.dumps({"tool": "terminal", "args": {"command": "emporia wallet limits probe"}, "cwd": str(agent.proj)}))
    assert code == 3 or code == 2          # the question is a block unless the host names a code for it (person turn only)


def test_the_claude_code_format_prints_nothing_for_an_allow(agent):
    assert check.run(["--host", "claude-code", "--dir", str(agent.keys)],
                     json.dumps({"tool_name": "Read", "tool_input": {"file_path": str(agent.proj / "a.py")}})) == (0, "", "")


# -- the wiring ----------------------------------------------------------------------------------------------------------------------
def test_the_wiring_names_the_agent_the_turn_and_exit_2_and_the_deny_rules(agent):
    text, notes = wiring.build("claude-code", str(agent.keys), "person")
    entry = json.loads(text)
    hook = entry["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == "*" and hook["hooks"][0]["type"] == "command"
    command = hook["hooks"][0]["command"]
    assert f"--dir {agent.keys}" in command and "--turn person" in command and command.endswith("exit 2; }") and "|| {" in command
    assert " -m emporia.guard check " in command and hook["hooks"][0]["timeout"] == wiring.HOOK_TIMEOUT > check.DEADLINE
    assert f"Read(/{agent.keys}/**)" in entry["permissions"]["deny"] and "Edit(~/.claude.json)" in entry["permissions"]["deny"]
    assert json.loads(wiring.build("claude-code", str(agent.keys))[0])["hooks"]["PreToolUse"][0]["hooks"][0]["command"].count(
        "--turn unattended") == 1, "the default is unattended"
    assert any("speed bump" in n for n in notes)


@pytest.mark.parametrize("host,key", (("cursor", "/k"), ("claude-code", ""), ("generic", "/k")))
def test_the_wiring_refuses_what_it_cannot_write(host, key):
    with pytest.raises(wiring.WiringError):
        wiring.build(host, key)


def test_every_host_row_has_the_names_the_hook_sends():
    cc = hosts.get("claude-code")
    assert cc.keys == ("tool_name", "tool_input", "cwd", "permission_mode") and cc.tools["Bash"][0] == "terminal"
    assert hosts.translate(cc, "Read", {"file_path": "/a"}) == ("read_file", {"path": "/a"})
    assert hosts.translate(cc, "mcp__x__y", {"a": 1}) == ("mcp__x__y", {"a": 1})


def test_the_wheel_carries_exactly_the_rule_files_the_guard_loads():
    """D3: one copy in git (`hermes_plugin/emporia/`), force-included into the wheel as `emporia/guard_files/`."""
    import tomllib

    from emporia.guard import core
    root = Path(__file__).resolve().parents[1]
    table = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    folder = f"emporia/{core.PACKAGED}/"
    carried = {dst.removeprefix(folder): src for src, dst in table.items() if dst.startswith(folder)}
    assert set(carried) == set(core.GUARD_FILES)
    assert all(src == f"hermes_plugin/emporia/{name}" for name, src in carried.items())
    assert all((root / "hermes_plugin" / "emporia" / name).is_file() for name in core.GUARD_FILES)
