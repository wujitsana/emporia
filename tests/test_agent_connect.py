"""`emporia agent connect HOST`: it prints what it would do and the host's own command, and changes nothing
unless `--apply` is given; the host's own command is never run without it.

Every test uses a temp folder as the home and as the key root: no real profile, no real home, no network (an agent is
made with `register=False`)."""
from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

import pytest

from emporia import agent_init, host_configs, portable_skill
from emporia.cli import agent_connect
from emporia.cli.parser import build_parser

RELAY = "http://testserver"
#: the hosts that have their own add command, and what it starts with
COMMANDS = {"claude-code": "claude mcp add-json", "openclaw": "openclaw mcp set", "pi": "pi mcp add",
            "codex": "codex mcp add"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A home and a key root of this test's own; nothing ever runs a host command."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(agent_init, "default_root", lambda: h / ".config" / "emporia" / "agents")
    from emporia import cli
    monkeypatch.setattr(cli, "profiles_root", lambda: h / "no-hermes" / "profiles")

    def no_run(*a, **kw):
        raise AssertionError(f"a host command was run: {a}")
    monkeypatch.setattr(subprocess, "run", no_run)
    from emporia.cli import common
    monkeypatch.setattr(common, "_persons_terminal", lambda: True)   # these tests stand in for the person's terminal
    return h


def made(tmp_path, host="generic") -> Path:
    """An agent `init` made (not registered); `host` is only the host the test then connects it to."""
    name = f"cn-{uuid.uuid4().hex[:8]}"
    res = agent_init.init_agent(name=name, key_dir=tmp_path / "keys" / name, relay=RELAY, register=False)
    return Path(res["key_dir"])


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def run(*argv: str) -> int:
    args = build_parser().parse_args(["agent", "connect", *argv])
    return args.func(args)


@pytest.mark.parametrize("host", agent_connect.HOSTS)
def test_without_apply_it_prints_and_writes_nothing(host, tmp_path, capsys):
    key_dir = made(tmp_path, host)
    before = tree(tmp_path)
    assert run(host, str(key_dir)) == 0
    out = capsys.readouterr().out
    assert tree(tmp_path) == before, "nothing is written without --apply"
    assert "--apply" in out and "nothing is changed" in out
    assert str(key_dir) in out                       # the config names the key directory's path ...
    assert ".priv" not in out and "BEGIN" not in out  # ... never a key
    if host in COMMANDS:
        assert COMMANDS[host] in out
    else:
        assert "has no add command" in out


def test_it_prints_the_skill_step_only_for_hosts_that_read_skills(tmp_path, capsys, home):
    key_dir = made(tmp_path, "claude-code")
    run("claude-code", str(key_dir))
    assert f"copy the portable skill to {home / '.claude' / 'skills' / 'emporia'}" in capsys.readouterr().out
    run("cursor", str(key_dir))
    assert "portable skill" not in capsys.readouterr().out


def test_the_printed_claude_code_command_takes_the_entry_alone(tmp_path):
    env = host_configs.settings_for("claude-code", made(tmp_path, "claude-code"))
    argv = host_configs.host_command("claude-code", env, "/x/emporia-mcp")
    assert argv[:5] == ["claude", "mcp", "add-json", "--scope", "user"] and argv[5] == "emporia"
    import json
    entry = json.loads(argv[6])
    assert "mcpServers" not in entry and entry["command"] == "/x/emporia-mcp" and entry["env"] == env


def test_apply_copies_the_skill_and_runs_the_hosts_own_command(tmp_path, monkeypatch, capsys, home):
    key_dir = made(tmp_path, "claude-code")
    ran = []
    monkeypatch.setattr(agent_connect.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(agent_connect.subprocess, "run",
                        lambda argv, **kw: ran.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert run("claude-code", str(key_dir), "--apply") == 0
    assert (home / ".claude" / "skills" / "emporia" / portable_skill.SKILL_FILE).is_file()
    env = host_configs.settings_for("claude-code", key_dir)
    assert ran == [host_configs.host_command("claude-code", env, host_configs.server_command())]
    assert "ask the agent to call whats_next" in capsys.readouterr().out


def test_apply_leaves_an_existing_skill_folder_alone(tmp_path, monkeypatch, home):
    key_dir = made(tmp_path, "pi")
    skill = home / ".pi" / "agent" / "skills" / "emporia"
    skill.mkdir(parents=True)
    (skill / "mine.txt").write_text("kept")
    monkeypatch.setattr(agent_connect.shutil, "which", lambda name: None)
    assert run("pi", str(key_dir), "--apply") == 0
    assert [p.name for p in skill.iterdir()] == ["mine.txt"]


def test_apply_for_a_host_that_reads_a_file_runs_nothing_and_edits_no_host_file(tmp_path, capsys, home):
    key_dir = made(tmp_path, "cursor")
    assert run("cursor", str(key_dir), "--apply") == 0     # subprocess.run raises if anything is run
    assert not (home / ".cursor").exists() and "save the config" in capsys.readouterr().out


def test_apply_when_the_host_is_not_installed_says_so_and_runs_nothing(tmp_path, monkeypatch, capsys):
    key_dir = made(tmp_path, "openclaw")
    monkeypatch.setattr(agent_connect.shutil, "which", lambda name: None)
    assert run("openclaw", str(key_dir), "--apply") == 0
    assert "openclaw is not on your PATH" in capsys.readouterr().out


def test_a_failing_host_command_is_reported_with_its_status(tmp_path, monkeypatch, capsys):
    key_dir = made(tmp_path, "codex")
    monkeypatch.setattr(agent_connect.shutil, "which", lambda name: "/usr/bin/codex")
    monkeypatch.setattr(agent_connect.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 3))
    assert run("codex", str(key_dir), "--apply") == 3
    assert "answered 3" in capsys.readouterr().out


def test_an_agent_not_made_yet_is_planned_not_made(tmp_path, capsys, home):
    before = tree(tmp_path)
    assert run("claude-code", "--agent", "newbie-one", "--relay", RELAY) == 0
    out = capsys.readouterr().out
    assert "make the agent newbie-one" in out and RELAY in out and "--apply" in out
    assert tree(tmp_path) == before and not (home / ".config").exists()


def test_apply_makes_the_agent_with_the_hosts_client_then_goes_on(tmp_path, monkeypatch, capsys, home):
    seen = []

    def fake_init(ns):
        seen.append(ns)
        agent_init.init_agent(name=ns.name, key_dir=Path(ns.path), relay=ns.relay, register=False, client=ns.client)
        return 0
    monkeypatch.setattr(agent_init, "run", fake_init)
    monkeypatch.setattr(agent_connect.shutil, "which", lambda name: None)
    assert run("claude-code", "--agent", "newbie-two", "--relay", RELAY, "--apply") == 0
    ns, = seen
    assert (ns.name, ns.relay, ns.client, ns.recommended) == ("newbie-two", RELAY, "claude-code", True)
    assert (home / ".config" / "emporia" / "agents" / "newbie-two" / "emporia.env").is_file()
    assert "claude is not on your PATH" in capsys.readouterr().out


def test_a_failed_init_stops_before_anything_else(tmp_path, monkeypatch, home):
    monkeypatch.setattr(agent_init, "run", lambda ns: 2)
    assert run("claude-code", "--agent", "newbie-three", "--relay", RELAY, "--apply") == 2
    assert not (home / ".claude").exists()


def test_a_bad_host_and_grok_bot_and_no_agent_are_refused_kindly(tmp_path, capsys):
    assert run("nonsense") == 2 and "one of" in capsys.readouterr().out
    assert run("grok-bot") == 2 and "mcp-config grok-bot" in capsys.readouterr().out
    assert run("generic") == 2 and "emporia agent init" in capsys.readouterr().out
    assert run("generic", str(tmp_path / "empty")) == 2 and "--agent NAME and --relay URL" in capsys.readouterr().out


def test_the_agent_parser_knows_connect_and_apply():
    args = build_parser().parse_args(["agent", "connect", "cursor", "--apply"])
    assert args.action == "connect" and args.url_or_name == "cursor" and args.apply is True
    assert build_parser().parse_args(["agent", "connect", "cursor"]).apply is False


def test_apply_is_the_persons_change(tmp_path, monkeypatch, capsys):
    """`--apply` outside a person's own terminal (an agent's tool, a script) changes nothing, as `agent init` does."""
    from emporia.cli import common
    monkeypatch.setattr(common, "_persons_terminal", lambda: False)
    before = tree(tmp_path)
    assert run("claude-code", "--agent", "cn-nobody", "--relay", RELAY, "--apply") == 1
    assert "a person sets this" in capsys.readouterr().out
    assert tree(tmp_path) == before
