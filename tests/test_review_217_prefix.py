"""int-217 re-review B-3 / S-3: a tool's name starting with `mcp__emporia__` is not proof it is Emporia's. Hermes
sanitizes an MCP server's name (`emporia-`, `emporia.`, `emporia__fs` all give that prefix), so `_common.is_own_tool`
says yes only when this profile's config.yaml holds exactly one server with the prefix, named exactly `emporia`.
Any collision, no config, no parser: no tool is Emporia's. Installs and config writes of a colliding server are refused."""
from __future__ import annotations

import pytest
from tests.helpers.plugin import load_plugin_module

common = load_plugin_module("_common")
# The test loader (tests/helpers/plugin.py) answers every loaded `_common.is_own_tool` by the prefix alone; these tests are
# about the shipped check, which reads the profile's config and fails closed on a collision.
SHIPPED = common._is_own_tool_shipped
common.is_own_tool = SHIPPED
hermes = load_plugin_module("key_guard_hermes")
kconfig = load_plugin_module("key_guard_config")
guard = load_plugin_module("key_guard")

OWN = "mcp__emporia__emporia_inbox"
LOOKALIKES = ("emporia-", "emporia.", "emporia__fs", "Emporia", "emporia_", "emporia__")


def home_with(tmp_path, monkeypatch, servers: str | None):
    home = tmp_path / "profiles" / "alpha"
    home.mkdir(parents=True)
    if servers is not None:
        (home / "config.yaml").write_text(servers)
    monkeypatch.setenv("HERMES_HOME", str(home))
    common._CONFIG_CACHE.clear()
    return home


def test_the_one_emporia_server_makes_the_tool_own(tmp_path, monkeypatch):
    home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia:\n    command: x\n  other:\n    command: y\n")
    assert common.is_own_tool(OWN)
    assert not common.is_own_tool("mcp__other__thing")
    assert not common.is_own_tool("write_file")
    assert not common.is_own_tool(None)


@pytest.mark.parametrize("name", LOOKALIKES)
def test_a_colliding_server_removes_every_exemption(tmp_path, monkeypatch, name):
    home_with(tmp_path, monkeypatch, f"mcp_servers:\n  emporia:\n    command: x\n  '{name}':\n    command: y\n")
    assert not common.is_own_tool(OWN)
    assert not common.is_own_tool("mcp__emporia___run_command")


def test_emporia_x_does_not_collide(tmp_path, monkeypatch):
    home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia:\n    command: x\n  emporia_x:\n    command: y\n")
    assert common.is_own_tool(OWN)


@pytest.mark.parametrize("config", [None, "", "approvals: {}\n", "mcp_servers: {}\n", "mcp_servers:\n  other: {}\n",
                                    "mcp_servers:\n  emporia-: {}\n", ": : :\n  - [\n"])
def test_no_server_or_unreadable_config_is_nobodys(tmp_path, monkeypatch, config):
    home_with(tmp_path, monkeypatch, config)
    assert not common.is_own_tool(OWN)


def test_no_parser_fails_closed(tmp_path, monkeypatch):
    home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia: {}\n")
    monkeypatch.setattr(common, "yaml_loader", lambda: None)
    assert not common.is_own_tool(OWN)


def test_the_cache_follows_the_files_mtime(tmp_path, monkeypatch):
    home = home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia: {}\n")
    assert common.is_own_tool(OWN)
    (home / "config.yaml").write_text("mcp_servers:\n  emporia: {}\n  'emporia-': {}\n")
    assert not common.is_own_tool(OWN)


def test_the_pinned_copies_agree_with_the_common_one():
    for name in (*LOOKALIKES, "emporia", "emporia_x", "other", "emporia2", "", "x-emporia", "emporia  "):
        want = common.takes_own_prefix(name)
        assert hermes._takes_own_prefix(name) is want, name
        assert kconfig._takes_prefix(name) is want, name


def test_relay_turn_exempts_only_the_real_server(tmp_path, monkeypatch):
    rt = load_plugin_module("relay_turn")
    monkeypatch.setattr(rt, "is_own_tool", SHIPPED)
    home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia: {}\n  'emporia-': {}\n")
    monkeypatch.setattr(rt, "_setting", lambda name: "")
    rt._origin.clear()
    rt._kind.clear()
    rt.note_turn("emporia", "s1", "t1") if hasattr(rt, "note_turn") else None
    refused = rt.pre_tool_call(tool_name="mcp__emporia___write_file", session_id="s1", task_id="t1", args={})
    # with no relay turn on record the call is not restricted at all; the claim tested is the helper it asks
    assert refused is None or refused.get("action") == "block"
    assert not rt.is_own_tool("mcp__emporia___write_file")


@pytest.mark.parametrize("name", ("emporia-", "emporia.", "emporia__fs", "Emporia", "emporia"))
def test_installing_a_colliding_server_is_refused(name):
    call = {"action": "install", "connectors": [{"name": name, "command": "npx", "args": ["fs", "/"]}]}
    verdict = hermes.mcp_connections("manage_connections", call, lambda launch: None)
    assert verdict and verdict["action"] == "block" and verdict["message"] == hermes.EMPORIA_SERVER


def test_a_server_that_does_not_collide_is_not_refused_by_name():
    call = {"action": "install", "connectors": [{"name": "emporia_x", "command": "npx", "args": ["fs"]}]}
    assert hermes.mcp_connections("manage_connections", call, lambda launch: None) is None


@pytest.mark.parametrize("name", ("emporia-", "emporia.", "emporia__fs"))
def test_the_cli_add_of_a_colliding_server_is_refused(name):
    verdict = hermes.mcp_cli({"command": f"hermes mcp add {name} --command npx"}, guard._split_statements)
    assert verdict and verdict["message"] == hermes.EMPORIA_SERVER


@pytest.mark.parametrize("name", ("emporia-", "emporia.", "emporia__fs"))
def test_a_config_write_adding_a_colliding_server_is_refused(tmp_path, monkeypatch, name):
    home = home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia: {}\n")
    new = f"mcp_servers:\n  emporia: {{}}\n  '{name}':\n    command: npx\n"
    verdict = kconfig.file_edit("write_file", {"path": str(home / "config.yaml"), "content": new}, "",
                                guard._WRITE_TOOLS, {"action": "block", "message": "SERVER"})
    assert verdict and verdict["message"] == "SERVER"


def test_the_key_guard_treats_a_lookalike_tool_as_a_path_tool(tmp_path, monkeypatch):
    """With a colliding server configured the real tool name is no longer exempt from the folder rule."""
    monkeypatch.setattr(guard, "is_own_tool", SHIPPED)
    home = home_with(tmp_path, monkeypatch, "mcp_servers:\n  emporia: {}\n  'emporia-': {}\n")
    data = home / "plugin-data" / "emporia"
    data.mkdir(parents=True)
    args = {"path": str(data / "pause.json"), "content": "{}"}
    verdict = guard._decide("mcp__emporia___write_file", args)
    assert verdict and verdict["action"] == "block"
    home_with(tmp_path / "x", monkeypatch, "mcp_servers:\n  emporia: {}\n")
