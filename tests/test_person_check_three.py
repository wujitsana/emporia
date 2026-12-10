"""`emporia wake`, `emporia rounds` and `emporia features`: a change is the person's, whoever runs the command.

A change (wake MODE; rounds on, off, pause, resume; features on, off) works in a person's own terminal
(`cli._persons_terminal`: a terminal, and no mark of an agent's tool) and from the person's chat: `/emporia wake`,
`/emporia rounds`, `/emporia features`, `/emporia pause` and `/emporia resume` (the plugin's `slash_command._cli`)
start the runtime's command with no terminal and, inside a gateway, with the agent mark, so they hand it a one-use
ticket (tests/test_person_ticket.py). Any other run is refused and changes nothing: an agent's terminal tool, a script
it started, a run with no mark and no terminal, and a run the key guard's prompt let through (the guard's answer
never reaches the command, so an approved run is the same run). The forms that only look (`wake`, `rounds status`,
`features`) answer anyone. Setup and `agent refresh` call the functions below the commands, so they still write."""
import argparse
import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from emporia import cli, person, rounds, templates

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
_NAME = "emporia_plugin_person_three"
_spec = importlib.util.spec_from_file_location(_NAME, PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules[_NAME] = _pkg
_spec.loader.exec_module(_pkg)
sc = importlib.import_module(_NAME + ".slash_command")
setup_cli = sc.setup_cli
_kg_spec = importlib.util.spec_from_file_location("emporia_key_guard_person_three", PLUGIN / "key_guard.py")
guard = importlib.util.module_from_spec(_kg_spec)
_kg_spec.loader.exec_module(guard)

#: What a person types in chat, and the changing command the runtime is started with.
CHAT = [
    ("wake closed", ["wake", "closed"]),
    ("wake open", ["wake", "open"]),
    ("rounds on", ["rounds", "on"]),
    ("rounds on --every 4h", ["rounds", "on", "--every", "4h"]),
    ("rounds off", ["rounds", "off"]),
    ("features on games", ["features", "on", "games"]),
    ("features off games", ["features", "off", "games"]),
]


class Recorder:
    """Stands in for subprocess.run: the runtime is never started. Notes, for each call, whether a live ticket
    record for the command was waiting when the child would have started."""

    def __init__(self, home: Path):
        self.home, self.calls = home, []

    def __call__(self, argv, **kw):
        ticket = kw["env"].get(person.TICKET, "")
        live = bool(ticket) and person.ticket_record(self.home, ticket).is_file()
        self.calls.append((argv[3:], kw, live))           # after: python -m emporia.cli
        return subprocess.CompletedProcess(argv, 0, "  Wake mode   direct — x\n", "")


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A gateway that has run a turn: Hermes's session id is in its own environment (no agent tool's mark)."""
    home = tmp_path / "profiles" / "alice"
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "runtime")
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: home)
    monkeypatch.setattr(setup_cli, "_setting", lambda name: {"EMPORIA_AGENT_ID": "alice"}.get(name, ""))
    monkeypatch.setenv("HERMES_SESSION_ID", "s1")
    rec = Recorder(home)
    monkeypatch.setattr(sc.subprocess, "run", rec)
    return rec


@pytest.mark.parametrize(("typed", "argv"), CHAT)
def test_the_persons_chat_runs_the_changing_command_with_its_ticket(chat, typed, argv):
    sc.handle(typed)
    assert [c[0] for c in chat.calls] == [argv]
    _, kw, live = chat.calls[0]
    assert kw["stdin"] is subprocess.DEVNULL
    assert kw["env"].get(person.AGENT_MARK) == "1", "inside a gateway the child carries the agent mark"
    assert live, "the child is handed a ticket whose record waits for it"
    assert not list((chat.home / person.TICKETS).iterdir()), "the record is gone once the child has ended"


def test_pause_and_resume_in_chat_carry_a_ticket_for_each_change(chat):
    assert sc.handle("pause").startswith("Paused")
    assert sc.handle("resume").startswith("Resumed")
    changes = [(c[0], c[2]) for c in chat.calls if c[0] not in (["wake"], ["rounds", "status"])]
    assert [c[0] for c in changes] == [["wake", "closed"], ["rounds", "pause"], ["wake", "direct"], ["rounds", "resume"]]
    assert all(live for _, live in changes)


@pytest.mark.parametrize("typed", ["wake", "rounds", "rounds status", "features"])
def test_the_chats_reads_carry_no_ticket(chat, typed):
    sc.handle(typed)
    assert chat.calls and not any(person.TICKET in kw["env"] for _, kw, _ in chat.calls)


# ── the runtime's commands ──────────────────────────────────────────────────

@pytest.fixture
def shop(tmp_path, monkeypatch):
    """One agent profile; every write and every rounds change recorded, nothing started."""
    folder = tmp_path / "profiles" / "shop"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text("{}")
    written, done = {}, []
    monkeypatch.setattr(cli, "profile_dir", lambda name: folder)
    monkeypatch.setattr(cli.installer(), "harvest_env", lambda p: dict(written))
    monkeypatch.setattr(cli.installer(), "refresh_mcp_references", lambda p, **kw: [])
    monkeypatch.setattr(cli.installer(), "sync_mcp_costs", lambda p: None)
    monkeypatch.setattr(cli, "merge_env_file", lambda path, updates: written.update(updates) or True)
    for name in ("turn_on", "turn_off", "pause", "resume"):
        monkeypatch.setattr(rounds, name, lambda *a, _n=name, **kw: done.append(_n) or f"rounds {_n}")
    monkeypatch.setattr(rounds, "estimate", lambda every: "estimate")
    monkeypatch.setattr(rounds, "has_gate", lambda profile: True)
    monkeypatch.setattr(rounds, "status_line", lambda name, profile=None: "off (no job)")
    monkeypatch.setattr(rounds, "prompt_text", lambda **kw: "prompt")
    monkeypatch.setattr(rounds, "prompt_version", lambda text: "1")
    monkeypatch.setattr(templates, "current", lambda profile: templates.DEFAULT)
    monkeypatch.setattr(cli, "_setup_self_review", lambda profile: None)
    monkeypatch.setattr(cli, "_TTY", False)
    return argparse.Namespace(folder=folder, written=written, done=done)


def _rounds(action):
    return cli.cmd_rounds(argparse.Namespace(action=action, agent="shop", every="4h", skip_quiet=None, model="",
                                             reasoning_effort=""))


#: Each changing form, as the command runs it.
CHANGES = {
    "wake closed": lambda: cli.cmd_wake(argparse.Namespace(mode="closed", agent="shop")),
    "wake open": lambda: cli.cmd_wake(argparse.Namespace(mode="open", agent="shop")),
    "rounds on": lambda: _rounds("on"),
    "rounds off": lambda: _rounds("off"),
    "rounds pause": lambda: _rounds("pause"),
    "rounds resume": lambda: _rounds("resume"),
    "features on archive": lambda: cli.cmd_features(argparse.Namespace(action="on", names=["archive"], agent="shop", dir="")),
    "features off archive": lambda: cli.cmd_features(argparse.Namespace(action="off", names=["archive"], agent="shop",
                                                                        dir="")),
}
#: Each form that only looks.
LOOKS = {
    "wake": lambda: cli.cmd_wake(argparse.Namespace(mode=None, agent="shop")),
    "rounds status": lambda: _rounds("status"),
    "features": lambda: cli.cmd_features(argparse.Namespace(action="list", names=[], agent="shop", dir="")),
}

#: How an agent's run looks to the command: its environment, and whether it has a terminal.
AGENT_RUNS = [
    pytest.param({person.AGENT_MARK: "1"}, False, id="hermes-terminal-tool"),
    pytest.param({"HERMES_SESSION_ID": "s1"}, False, id="hermes-session"),
    pytest.param({"CLAUDECODE": "1"}, False, id="claude-code"),
    pytest.param({person.AGENT_MARK: "1"}, True, id="terminal-tool-with-a-pty"),
    pytest.param({}, False, id="no-mark-no-terminal"),      # execute_code's own process, a script, a remote backend
]


def _as(monkeypatch, env: dict, tty: bool) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(cli, "_TTY", tty)


@pytest.mark.parametrize(("env", "tty"), AGENT_RUNS)
@pytest.mark.parametrize("form", sorted(CHANGES))
def test_an_agents_run_of_a_change_is_refused_and_changes_nothing(shop, monkeypatch, capsys, form, env, tty):
    _as(monkeypatch, env, tty)
    assert cli._persons_terminal() is False
    assert CHANGES[form]() == 1
    assert shop.written == {} and shop.done == []
    out = capsys.readouterr().out
    command = form.split()[0]
    assert f"{command}: a person sets this: type /emporia {command} " in out and "at your own terminal" in out
    for word in ("retired", "removed", "no longer", "ticket"):
        assert word not in out.lower()


@pytest.mark.parametrize(("command", "form"), [("hermes emporia wake open", "wake open"),
                                             ("emporia rounds on --every 4h", "rounds on"),
                                             ("emporia rounds pause", "rounds pause"),
                                             ("emporia features on archive", "features on archive")])
def test_a_run_the_key_guard_let_through_is_refused_by_the_command(shop, monkeypatch, command, form):
    """The guard holds the command from the agent's tools; were it approved (or spelled past it), the command
    still runs in the agent tool's environment, and refuses there."""
    assert (guard.pre_tool_call("terminal", {"command": command}) or {}).get("action") in ("block", "approve")
    _as(monkeypatch, {person.AGENT_MARK: "1"}, False)
    assert CHANGES[form]() == 1 and shop.written == {} and shop.done == []


@pytest.mark.parametrize("form", sorted(CHANGES))
def test_a_persons_own_terminal_changes_the_setting(shop, monkeypatch, form):
    _as(monkeypatch, {}, True)
    if form == "features off archive":
        shop.written["EMPORIA_FEATURES"] = "archive"
    assert CHANGES[form]() == 0
    command, word = form.split()[:2]
    if command == "wake":
        assert shop.written == {"EMPORIA_WAKE": word}
    elif command == "rounds":
        assert shop.done == [{"on": "turn_on", "off": "turn_off"}.get(word, word)]
    else:
        assert ("archive" in shop.written["EMPORIA_FEATURES"]) is (word == "on")


@pytest.mark.parametrize(("env", "tty"), AGENT_RUNS)
@pytest.mark.parametrize("form", sorted(LOOKS))
def test_the_forms_that_only_look_answer_an_agent(shop, monkeypatch, capsys, form, env, tty):
    _as(monkeypatch, env, tty)
    assert LOOKS[form]() == 0
    assert shop.written == {} and shop.done == []
    out = capsys.readouterr().out
    assert "a person sets this" not in out
    assert {"wake": "Wake mode", "rounds status": "Rounds", "features": "Features"}[form] in out


# ── setup and refresh write below the commands ──────────────────────────────

def test_setup_writes_the_wake_setting_in_an_agents_run(shop, monkeypatch):
    from emporia.cli.wake import _setup_wake
    _as(monkeypatch, {person.AGENT_MARK: "1"}, False)
    _setup_wake(shop.folder, "shop", "open", existing=False)
    assert shop.written == {"EMPORIA_WAKE": "open"}


def test_setup_writes_the_features_and_the_rounds_job_in_an_agents_run(shop, monkeypatch):
    _as(monkeypatch, {person.AGENT_MARK: "1"}, False)
    every = cli._setup_optional(shop.folder, "shop", argparse.Namespace(rounds="4h", x_link="", template_key=""), False)
    assert every == "4h" and shop.done == ["turn_on"]
    assert "EMPORIA_FEATURES" in shop.written


def test_refresh_regroups_the_features_in_an_agents_run(tmp_path, monkeypatch):
    from emporia.cli.agent import regroup_features
    _as(monkeypatch, {person.AGENT_MARK: "1"}, False)
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("EMPORIA_FEATURES=money,rooms_host\n", encoding="utf-8")
    assert regroup_features(profile) == "hosting,money"
    assert "EMPORIA_FEATURES=hosting,money" in (profile / ".env").read_text()
