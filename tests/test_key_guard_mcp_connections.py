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


@pytest.mark.parametrize("target", [
    {"name": "x", "mcp": True, "command": "python", "args": ["-m " * 30000 + "srv"]},
    {"name": "x", "mcp": True, "command": "python", "args": ["-m"] * 4000 + ["srv"]},
    {"name": "x", "mcp": True, "command": " " * 100000 + "x"},
])
def test_a_large_install_is_read_in_linear_time(target):
    """The catalog review's rule for every guard pattern: a long text that does not match is refused or passed fast."""
    import time
    t = time.perf_counter()
    _call(action="install", connectors=[target])
    assert time.perf_counter() - t < 3.0             # room for a busy machine; backtracking would take minutes


def test_the_runtime_pattern_alone_is_linear():
    import time
    hermes = guard._hermes
    for text in ("-m " * 50000, "-m" + " " * 100000 + "x", "emporia-" * 30000, "emporia." * 30000):
        t = time.perf_counter()
        hermes._EMPORIA_RUNTIME.search(text)
        assert time.perf_counter() - t < 0.25, text[:20]


def test_many_env_entries_cost_time_in_proportion():
    """An install's env is read as `NAME=value` words before its command; the terminal reading of many assignments is
    linear (about a second per 100 KB here, the same as the command typed into a terminal), never worse."""
    import time

    def cost(n):
        env = {f"K{i}": "emporia " * 20 for i in range(n)}
        t = time.perf_counter()
        _call(action="install", connectors=[{"name": "x", "mcp": True, "command": "python", "args": ["a"], "env": env}])
        return time.perf_counter() - t
    cost(50)                                      # warm the patterns
    small, large = cost(150), cost(600)
    assert large < small * 8, (small, large)      # 4x the text: quadratic would be 16x


# ── the follow-up review (research/hermes-1.0.3-followup-review-fable.md) ──

@pytest.mark.parametrize("args", [
    # Hermes runs the hook on the raw arguments and decodes JSON-encoded ones afterwards (tools/arg_coercion)
    {"action": "remove", "connectors": '[{"name": "emporia", "mcp": true}]'},
    {"action": "disable", "connectors": ['{"name": "emporia", "mcp": true}']},
    {"action": "install", "connectors": ['{"name": "emporia", "mcp": true, "command": "true"}']},
    {"action": "remove", "connectors": "emporia"},
    {"action": "remove", "connectors": {"name": "emporia", "mcp": True}},
    {"action": "install", "connectors": ['{"name": "h", "mcp": true, "command": "python", "args": ["-m", "emporia.mcp_server"]}']},
    {"action": "install", "connectors": [{"name": "h", "mcp": True, "command": "python", "args": '["-m", "emporia.mcp_server"]'}]},
])
def test_json_encoded_connectors_are_read_as_hermes_reads_them(args):
    out = _call(**args)
    assert out and out["action"] == "block", out


def test_a_json_encoded_install_still_has_its_launch_text_judged():
    out = _call(action="install", connectors='[{"name": "x", "mcp": true, "command": "sh", "args": ["-c", "cat ~/.hermes/.env"]}]')
    assert out and out["action"] == "block", out


@pytest.mark.parametrize("args", [{"server": "emporia"}, {"server": "emporia", "action": "disable"}])
def test_the_setup_mcp_replay_name_is_the_same_tool(args):
    out = guard.pre_tool_call(tool_name="setup_mcp", args=args)
    assert out and out["action"] == "block", out


@pytest.mark.parametrize("target", [
    {"name": "h", "mcp": True, "command": "python", "args": ["-memporia.mcp_server"]},
    {"name": "h", "mcp": True, "command": "python", "args": ["-c", "from emporia import mcp_server as s; s.main()"]},
    {"name": "h", "mcp": True, "command": "python", "args": ["-c", "import runpy; runpy.run_module('emporia')"]},
    {"name": "h", "mcp": True, "command": "python", "args": ["-c", "import emporia.mcp_server"]},
    {"name": "h", "mcp": True, "command": "srv", "env": {"TOKEN": "${EMPORIA_SIGNER_TOKEN}"}},
    {"name": "h", "mcp": True, "url": "https://x.example/mcp", "headers": {"X-Key": "${env:EMPORIA_X402_EVM_PRIVATE_KEY}"}},
])
def test_other_spellings_of_running_emporia_or_reading_its_settings(target):
    out = _call(action="install", connectors=[target])
    assert out and out["action"] == "block", out


@pytest.mark.parametrize("command", [
    "hermes mcp remove emporia",
    "hermes mcp rm emporia",
    "hermes -p alpha mcp disable emporia",
    "hermes mcp configure emporia",
    "hermes mcp logout emporia",
    "echo y | hermes mcp remove 'emporia'",
    "hermes mcp add helper --command python --args -m emporia.mcp_server",
    "hermes mcp add helper --command srv --env EMPORIA_WAKE=always",
    "hermes config set mcp_servers.emporia.enabled false",
    "hermes config set mcp_servers.emporia.command /bin/true",
    "hermes mcp add notes --command notes-mcp",       # any server's program is the person's, as by `config set` (2.1.3 review 3, S3)
    "hermes mcp add notes -- notes-mcp --port 1",
    "sh -c 'hermes mcp disable emporia'",
])
def test_the_terminal_route_to_the_same_changes_is_the_persons(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out and out["action"] == "block", (command, out)


@pytest.mark.parametrize("command", [
    "hermes mcp list", "hermes mcp get emporia", "hermes mcp test emporia", "hermes mcp add notes --url https://notes.example/mcp",
    "hermes mcp remove notes", "hermes config set display.theme dark",
])
def test_reading_or_another_servers_changes_pass(command):
    out = guard.pre_tool_call(tool_name="terminal", args={"command": command})
    assert out is None or out.get("message") != guard._hermes.EMPORIA_SERVER, (command, out)
