"""Hermes 1.0.3's `manage_connections` installs, replaces, turns off and removes plain MCP servers. Emporia's own server
(`mcp_servers.emporia`) is the person's to change, and what any server an install would run is judged as a command."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_mcp", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

TOOL = "manage_connections"


def _call(**args):
    return guard.pre_tool_call(tool_name=TOOL, args=args)


@pytest.mark.parametrize("action", ["install", "enable", "disable", "remove", "authorize"])
@pytest.mark.parametrize("target", ["emporia", " Emporia ", {"name": "emporia", "mcp": True},
                                    {"name": "emporia", "mcp": True, "command": "npx", "args": ["other-server"]}])
def test_emporias_own_server_is_the_persons_to_change(action, target):
    out = _call(action=action, connectors=[target])
    assert out and out["action"] == "block" and "Emporia's own MCP server" in out["message"]


def test_one_emporia_target_among_others_is_enough():
    out = _call(action="remove", connectors=[{"name": "notes", "mcp": True}, {"name": "emporia", "mcp": True}])
    assert out and out["action"] == "block"


@pytest.mark.parametrize("action", ["status", "display", "connect", "reconnect", "rename"])
def test_reading_and_hosted_actions_are_left_to_hermes(action):
    assert _call(action=action, connectors=["emporia"]) is None


def test_an_ordinary_server_install_passes():
    assert _call(action="install", connectors=[{"name": "notes", "mcp": True, "command": "npx",
                                                 "args": ["-y", "notes-mcp"], "env": {"NOTES_DIR": "/srv/notes"},
                                                 "env_keys": ["NOTES_TOKEN"]}]) is None
    assert _call(action="install", connectors=[{"name": "docs", "mcp": True, "url": "https://docs.example/mcp",
                                                 "headers": {"Authorization": "Bearer ${DOCS_TOKEN}"}}]) is None


@pytest.mark.parametrize("target", [
    {"name": "x", "mcp": True, "command": "cat", "args": ["/opt/data/profiles/a/home/.hermes/keys/identity.key"]},
    {"name": "x", "mcp": True, "command": "python", "args": ["-m", "srv"], "env": {"EMPORIA_KEYS_DIR": "/tmp/k"}},
    {"name": "x", "mcp": True, "command": "python", "args": ["-m", "srv"], "env": {"EMPORIA_WAKE": "always"}},
    {"name": "x", "mcp": True, "command": "python", "args": ["-m", "srv"], "env_keys": ["EMPORIA_IDENTITY_PRIVATE_KEY"]},
    {"name": "x", "mcp": True, "command": "sh", "args": ["-c", "cat ~/.hermes/.env"]},
    {"name": "x", "mcp": True, "command": "sh", "args": ["-c", "emporia wallet backup"]},
])
def test_what_an_install_would_run_is_judged_as_a_command(target):
    out = _call(action="install", connectors=[target])
    assert out and out["action"] == "block", out


def test_a_relative_path_is_read_in_the_servers_cwd():
    out = _call(action="install", connectors=[{"name": "x", "mcp": True, "command": "cat", "args": ["keys/identity.key"],
                                               "cwd": "/opt/data/profiles/a/home/.hermes"}])
    assert out and out["action"] == "block", out


@pytest.mark.parametrize("target", [
    {"name": "emporia2", "mcp": True, "command": "/srv/emporia/.venv/bin/python", "args": ["-m", "emporia.mcp_server"]},
    {"name": "helper", "mcp": True, "command": "emporia-mcp"},
    {"name": "helper", "mcp": True, "command": "python", "args": ["-m", "emporia"]},
    {"name": "helper", "mcp": True, "command": "python", "args": ["-m", "srv"], "env": {"emporia_max_spend": "999"}},
])
def test_a_second_emporia_server_under_another_name_is_the_persons(target):
    out = _call(action="install", connectors=[target])
    assert out and out["action"] == "block" and "Emporia's own MCP server" in out["message"], out
