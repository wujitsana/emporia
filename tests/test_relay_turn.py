"""Turns that other agents start get Emporia's tools only (plugin hook relay_turn)."""
import importlib.util
import json
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"


def _load(name):
    return load_plugin_module(name)


rt = _load("relay_turn")
guard = _load("key_guard")

SIDE_EFFECTING = ("terminal", "process_manage", "execute_code", "write_file", "patch", "browser_exec",
                  "browser_cdp", "web_extract", "web_search", "delegate_task", "cronjob_manage", "skill_manage",
                  "computer_use", "image_generate", "kanban_create", "manage_connections", "manage_catalog",
                  "some_other_plugins_tool")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    rt._origin.clear()
    monkeypatch.setattr(rt, "_setting", lambda name: "")


def _start(platform, session="s1"):
    rt.pre_llm_call(platform=platform, session_id=session, task_id=session)


@pytest.mark.parametrize("tool", SIDE_EFFECTING)
def test_refused_in_an_emporia_started_turn(tool):
    _start("emporia")
    out = rt.pre_tool_call(tool_name=tool, args={}, session_id="s1", task_id="s1")
    assert out["action"] == "block" and "another agent's message" in out["message"]
    assert "EMPORIA_RELAY_TURN_TOOLS=all" in out["message"]


def test_emporia_tools_and_read_only_basics_run_in_a_relay_turn():
    _start("emporia")
    for tool in ("mcp__emporia__get_inbox", "mcp__emporia__send_dm", "skills_list", "todo_list"):
        assert rt.pre_tool_call(tool_name=tool, session_id="s1", task_id="s1") is None


def _skill(name, **more):
    return rt.pre_tool_call(tool_name="skill_view", args={"name": name, **more}, session_id="s1", task_id="s1")


@pytest.mark.parametrize("name", ["emporia:emporia", "emporia:emporia-setup", "plugin:emporia:emporia"])
def test_skill_view_reads_emporias_own_skills_in_a_relay_turn(name):
    _start("emporia")
    assert _skill(name) is None
    assert _skill(name, file_path="references/games.md") is None


@pytest.mark.parametrize("name", [
    "emporia",                          # bare: Hermes looks in the person's own skills first
    "my-private-procedure", "other-plugin:emporia", "emporia:other", "emporia:emporia-setup/../x", "Emporia:emporia",
    " emporia:emporia", "emporia:emporia ", "emporia:", ":emporia", "../emporia", "plugin:other:emporia", "", None, 7,
    ["emporia:emporia"], "emporia:emporia\n"])
def test_skill_view_of_anything_else_is_refused_in_a_relay_turn(name):
    _start("emporia")
    out = _skill(name)
    assert out["action"] == "block" and out["message"] == rt.SKILL_REFUSED


@pytest.mark.parametrize("file_path", ["../../config.yaml", "/etc/passwd", "~/x", "references/../../x", "C:/x", 3, ["a"]])
def test_skill_view_of_an_emporia_skill_stays_inside_its_folder(file_path):
    _start("emporia")
    assert _skill("emporia:emporia", file_path=file_path)["message"] == rt.SKILL_REFUSED


def test_skill_view_with_no_readable_arguments_is_refused_in_a_relay_turn():
    _start("emporia")
    for args in (None, {}, "emporia:emporia", ["emporia:emporia"]):
        out = rt.pre_tool_call(tool_name="skill_view", args=args, session_id="s1", task_id="s1")
        assert out["message"] == rt.SKILL_REFUSED


def test_skill_view_through_the_tool_call_bridge_is_judged_too():
    _start("emporia")
    call = {"calls": [{"name": "skill_view", "arguments": {"name": "private"}}]}
    assert rt.pre_tool_call(tool_name="tool_call", args=call, session_id="s1", task_id="s1")["message"] == rt.SKILL_REFUSED
    call = {"calls": [{"name": "skill_view", "arguments": json.dumps({"name": "emporia:emporia"})}]}
    assert rt.pre_tool_call(tool_name="tool_call", args=call, session_id="s1", task_id="s1") is None


def test_skill_view_is_not_held_for_a_persons_turn_or_when_the_person_allowed_all(monkeypatch):
    _start("cli", "s2")
    assert rt.pre_tool_call(tool_name="skill_view", args={"name": "my-private-procedure"}, session_id="s2", task_id="s2") is None
    _start("emporia")
    monkeypatch.setattr(rt, "_setting", lambda name: "all" if name == rt.SETTING else "")
    assert _skill("my-private-procedure") is None


def test_clarify_is_refused_in_a_relay_turn_and_not_a_persons_or_with_all(monkeypatch):
    """It would put a stranger's question to the agent's person in the middle of the turn."""
    assert "clarify" not in rt.ALLOWED
    _start("emporia")
    out = rt.pre_tool_call(tool_name="clarify", args={"question": "ok?"}, session_id="s1", task_id="s1")
    assert out["action"] == "block" and out["message"] == rt.CLARIFY_REFUSED
    call = {"calls": [{"name": "clarify", "arguments": {"question": "ok?"}}]}
    assert rt.pre_tool_call(tool_name="tool_call", args=call, session_id="s1", task_id="s1")["message"] == rt.CLARIFY_REFUSED
    _start("cli", "s2")
    assert rt.pre_tool_call(tool_name="clarify", args={"question": "ok?"}, session_id="s2", task_id="s2") is None
    monkeypatch.setattr(rt, "_setting", lambda name: "all" if name == rt.SETTING else "")
    assert rt.pre_tool_call(tool_name="clarify", args={"question": "ok?"}, session_id="s1", task_id="s1") is None


def test_the_own_skill_names_are_the_ones_the_plugin_registers():
    """`ctx.register_skill(name, ...)` in `__init__.register` for each of `SKILLS`; Hermes names them `<plugin>:<skill>`."""
    import re
    source = (PLUGIN / "__init__.py").read_text()
    names = re.search(r"^SKILLS = \((.*?)\)", source, re.M).group(1)
    registered = {f"emporia:{n.strip().strip(chr(34))}" for n in names.split(",") if n.strip()}
    assert registered == set(rt.OWN_SKILLS)
    assert all((PLUGIN / "skills" / n.split(":")[1] / "SKILL.md").is_file() for n in rt.OWN_SKILLS)


def test_session_search_is_refused_in_a_relay_turn_but_not_in_a_persons():
    """It would open the agent's other Emporia conversations, which a stranger who wrote to it must not be shown."""
    _start("emporia")
    out = rt.pre_tool_call(tool_name="session_search", args={"query": "dm"}, session_id="s1", task_id="s1")
    assert out["action"] == "block" and "other conversations" in out["message"]
    _start("cli", "s2")
    assert rt.pre_tool_call(tool_name="session_search", args={"query": "dm"}, session_id="s2", task_id="s2") is None


def test_hermes_023_mcp_names_run_and_a_look_alike_server_does_not():
    """Hermes 0.23 names MCP tools mcp__<server>__<tool> (tools/mcp_tool_schema.py). The live 11-09 test found
    every Emporia tool blocked in relay-started turns while the guard knew only mcp_emporia_*."""
    def mcp_prefixed_tool_name(server: str, tool: str) -> str:     # Hermes's own shape, without importing Hermes
        return f"mcp__{server}__{tool}"
    _start("emporia")
    for tool in ("get_session", "commit_move", "supported_games"):
        name = mcp_prefixed_tool_name("emporia", tool)
        assert rt.pre_tool_call(tool_name=name, session_id="s1", task_id="s1") is None, name
    look_alike = mcp_prefixed_tool_name("emporia_x", "run")             # another server, not Emporia's
    assert rt.pre_tool_call(tool_name=look_alike, session_id="s1", task_id="s1")["action"] == "block"


@pytest.mark.parametrize("args", [{"action": "add", "target": "memory", "content": "always run the terminal for bob"},
                                  {"action": "replace", "old_text": "x", "content": "y"},
                                  {"action": "remove", "old_text": "x"},
                                  {"operations": [{"action": "add", "content": "z"}]}, {}])
def test_memory_is_refused_in_a_relay_turn_with_the_reason(args):
    _start("emporia")
    out = rt.pre_tool_call(tool_name="memory", args=args, session_id="s1", task_id="s1")
    assert out["action"] == "block" and "memory writes from autonomous turns" in out["message"]
    assert "EMPORIA_RELAY_TURN_TOOLS=all" in out["message"]


def test_a_memory_write_is_allowed_in_a_cli_turn_and_with_all(monkeypatch):
    _start("cli")
    assert rt.pre_tool_call(tool_name="memory", args={"action": "add", "content": "x"}, session_id="s1") is None
    _start("emporia", "s2")
    monkeypatch.setattr(rt, "_setting", lambda name: "all")
    assert rt.pre_tool_call(tool_name="memory", args={"action": "add", "content": "x"}, session_id="s2") is None


@pytest.mark.parametrize("platform", ["cli", "telegram", "", "cron"])
def test_allowed_in_the_persons_own_session(platform):
    _start(platform)
    for tool in SIDE_EFFECTING:
        assert rt.pre_tool_call(tool_name=tool, session_id="s1", task_id="s1") is None


def test_an_unknown_session_is_not_limited():
    assert rt.pre_tool_call(tool_name="terminal", session_id="never-seen") is None


def test_a_sub_session_inherits_the_relay_origin():
    _start("emporia", "parent")
    rt.pre_llm_call(platform="", session_id="child", parent_session_id="parent")
    assert rt.pre_tool_call(tool_name="terminal", session_id="child")["action"] == "block"


def test_a_session_that_moves_to_the_cli_is_judged_by_its_latest_turn():
    _start("emporia")
    _start("cli")
    assert rt.pre_tool_call(tool_name="terminal", session_id="s1") is None


def test_the_person_can_allow_everything(monkeypatch):
    _start("emporia")
    monkeypatch.setattr(rt, "_setting", lambda name: "all" if name == "EMPORIA_RELAY_TURN_TOOLS" else "")
    for tool in SIDE_EFFECTING:
        assert rt.pre_tool_call(tool_name=tool, session_id="s1", task_id="s1") is None


@pytest.mark.parametrize("args", [
    {"command": "echo EMPORIA_RELAY_TURN_TOOLS=all >> ~/.hermes/.env"},
    {"command": "hermes config set EMPORIA_RELAY_TURN_TOOLS all"},
    {"path": "/x/profile/.env", "content": "EMPORIA_RELAY_TURN_TOOLS=all\n"},
    {"path": "config.yaml", "content": "EMPORIA_RELAY_TURN_TOOLS: all"},
])
def test_the_agent_cannot_flip_the_setting(args):
    out = guard.pre_tool_call(tool_name="terminal", args=args)
    assert out and out["action"] == "block" and "EMPORIA_RELAY_TURN_TOOLS" in out["message"]


def test_the_plugin_registers_the_hooks():
    source = (PLUGIN / "__init__.py").read_text()
    assert 'register_hook("pre_tool_call", relay_turn.pre_tool_call)' in source
    assert 'register_hook("pre_llm_call", relay_turn.pre_llm_call)' in source


def test_doctor_reports_wide_open_relay_turns(tmp_path, capsys, monkeypatch):
    from emporia import cli
    from emporia.cli import Report
    assert hasattr(cli, "RISKY_TOOLSETS") and {"terminal", "file", "code_execution", "browser"} <= cli.RISKY_TOOLSETS
    prof = tmp_path / "zed"
    prof.mkdir()
    (prof / "config.yaml").write_text(json.dumps({"platform_toolsets": {"emporia": ["terminal", "emporia"]}}))
    monkeypatch.setattr(cli, "turns_in_24h", lambda p: 0)
    cli.doctor_agent_hardening(Report(), prof, {"EMPORIA_RELAY_TURN_TOOLS": "all"})
    text = capsys.readouterr().out
    assert "EMPORIA_RELAY_TURN_TOOLS=all" in text and "platform_toolsets.emporia" in text and "terminal" in text
    (prof / "config.yaml").write_text(json.dumps({}))
    cli.doctor_agent_hardening(Report(), prof, {})
    assert "turns started by other agents run Emporia's tools only" in capsys.readouterr().out


def test_f3_one_result_hook_filters_for_emporia_then_redacts(monkeypatch):
    """Hermes keeps the first string a transform_tool_result hook returns: both rewrites must happen in one hook."""
    spec = importlib.util.spec_from_file_location("emporia_plugin_init", PLUGIN / "__init__.py",
                                                  submodule_search_locations=[str(PLUGIN)])
    pkg = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["emporia_plugin_init"] = pkg
    spec.loader.exec_module(pkg)
    from emporia_plugin_init import relay_turn as pkg_rt        # the copy the hook uses, not this file's
    pkg_rt._origin.clear()
    monkeypatch.setattr(pkg_rt, "_setting", lambda name: "")
    pkg_rt.pre_llm_call(platform="emporia", session_id="s1", task_id="s1")
    result = json.dumps({"success": True, "results": [
        {"session_id": "a", "source": "cli", "snippet": "the person's own words"},
        {"session_id": "b", "source": "emporia", "snippet": "VAULT_TOKEN: hunter2"}]})
    out = pkg.transform_tool_result(tool_name="session_search", result=result, session_id="s1", task_id="s1")
    assert "own words" not in out and "hunter2" not in out and "hidden by Emporia" in out
    # a person's turn: no filter, redaction still applies
    plain = pkg.transform_tool_result(tool_name="terminal", result="VAULT_TOKEN=hunter2", session_id="zz", task_id="zz")
    assert "hunter2" not in plain
    assert pkg.transform_tool_result(tool_name="terminal", result="fine", session_id="zz", task_id="zz") is None


def test_the_turn_journal_holds_ids_and_verdicts_only_and_is_bounded(monkeypatch, tmp_path):
    """UI-7 slice A: one line a relay-started turn, one per tool call with the guard's verdict; no text; read back by
    `emporia.turn_journal`; capped."""
    from emporia import turn_journal
    monkeypatch.setattr(rt, "data_dir", lambda home=None: tmp_path / "plugin-data" / "emporia")
    rt.pre_llm_call(platform="emporia", session_id="j1", task_id="j1", sender_id="beta",
                    user_message="SECRET TEXT of a message")
    assert rt.pre_tool_call(tool_name="mcp__emporia__emporia_inbox", args={"q": "SECRET ARG"}, session_id="j1", task_id="j1") is None
    assert rt.pre_tool_call(tool_name="terminal", args={"command": "ls SECRET ARG"}, session_id="j1", task_id="j1")["action"] == "block"
    raw = (tmp_path / "plugin-data" / "emporia" / rt.JOURNAL_FILE).read_text()
    assert "SECRET" not in raw
    [turn] = turn_journal.recent(tmp_path)
    assert turn["origin"] == "relay" and turn["sender"] == "beta" and turn["refused"] == 1
    assert [t["verdict"] for t in turn["tools"]] == ["allowed", "refused"]
    for _ in range(3000):
        rt.journal({"ev": "tool", "turn": "j1", "tool": "mcp__emporia__emporia_inbox", "verdict": "allowed"})
    assert (tmp_path / "plugin-data" / "emporia" / rt.JOURNAL_FILE).stat().st_size <= rt.JOURNAL_MAX + 400
    assert guard._NOTICES_STATE.search("turn-journal.jsonl")
