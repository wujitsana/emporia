"""`emporia wake`, `emporia rounds` and `emporia features`: why the three commands carry no person check of their own.

A person check (`cli._persons_terminal`: a terminal, and no mark of an agent's tool) fits a command only a terminal
runs. These three are also what the person's chat runs: `/emporia wake`, `/emporia rounds`, `/emporia features`,
`/emporia pause` and `/emporia resume` (the plugin's `slash_command._cli`) start the runtime's own command with no
terminal, and inside a gateway the plugin hands the agent mark on (Hermes keeps `HERMES_SESSION_ID` in the gateway's
own environment). To the runtime that is the same as an agent's `hermes emporia wake open`, so a check in the command
would refuse the person, `/emporia pause` included. The key guard holds the commands from an agent's tools.

These tests pin both halves: what the chat runs and how, and that the changing forms answer there. Whoever adds a
person check to the three commands must first give the chat another way in, and change this file with it."""
import argparse
import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from emporia import cli, person, rounds

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
_NAME = "emporia_plugin_person_three"
_spec = importlib.util.spec_from_file_location(_NAME, PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules[_NAME] = _pkg
_spec.loader.exec_module(_pkg)
sc = importlib.import_module(_NAME + ".slash_command")
setup_cli = sc.setup_cli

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
    """Stands in for subprocess.run: the runtime is never started."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv[3:], kw))           # after: python -m emporia.cli
        return subprocess.CompletedProcess(argv, 0, "  Wake mode   direct — x\n", "")


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A gateway that has run a turn: Hermes's session id is in its own environment."""
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "runtime")
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: tmp_path / "profiles" / "alice")
    monkeypatch.setattr(setup_cli, "_setting", lambda name: {"EMPORIA_AGENT_ID": "alice"}.get(name, ""))
    monkeypatch.setenv("HERMES_SESSION_ID", "s1")
    rec = Recorder()
    monkeypatch.setattr(sc.subprocess, "run", rec)
    return rec


def _is_a_persons_terminal(kw) -> bool:
    """What `cli._persons_terminal` would answer inside the process the chat started."""
    return kw["stdin"] is not subprocess.DEVNULL and not person.agent_started(kw["env"])


@pytest.mark.parametrize(("typed", "argv"), CHAT)
def test_the_persons_chat_runs_the_changing_command_with_no_terminal_and_the_agent_mark(chat, typed, argv):
    sc.handle(typed)
    assert [c[0] for c in chat.calls] == [argv]
    kw = chat.calls[0][1]
    assert kw["stdin"] is subprocess.DEVNULL
    assert kw["env"].get(person.AGENT_MARK) == "1"
    assert not _is_a_persons_terminal(kw), "a person check in the command would refuse the person's own chat"


def test_pause_and_resume_in_chat_are_the_same_commands(chat):
    assert sc.handle("pause").startswith("Paused")
    assert sc.handle("resume").startswith("Resumed")
    ran = [c[0] for c in chat.calls]
    for changing in (["wake", "closed"], ["rounds", "pause"], ["wake", "direct"], ["rounds", "resume"]):
        assert changing in ran, ran
    assert not any(_is_a_persons_terminal(kw) for _, kw in chat.calls)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """One agent profile, and the process the chat starts: no terminal, the agent mark set."""
    folder = tmp_path / "profiles" / "shop"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text("{}")
    written = {}
    monkeypatch.setattr(cli, "profile_dir", lambda name: folder)
    monkeypatch.setattr(cli.installer(), "harvest_env", lambda p: dict(written))
    monkeypatch.setattr(cli, "merge_env_file", lambda path, updates: written.update(updates))
    monkeypatch.setattr(cli, "_TTY", False)
    monkeypatch.setenv(person.AGENT_MARK, "1")
    assert cli._persons_terminal() is False
    return written


def test_wake_changes_and_shows_the_setting_where_the_chat_runs_it(shop, capsys):
    assert cli.cmd_wake(argparse.Namespace(mode="closed", agent="shop")) == 0
    assert shop == {"EMPORIA_WAKE": "closed"}
    assert cli.cmd_wake(argparse.Namespace(mode=None, agent="shop")) == 0          # the read-only form
    assert "Wake mode   closed" in capsys.readouterr().out


def test_rounds_pause_and_resume_answer_where_the_chat_runs_them(shop, monkeypatch, capsys):
    done = []
    monkeypatch.setattr(rounds, "pause", lambda name: done.append(("pause", name)) or "rounds paused")
    monkeypatch.setattr(rounds, "resume", lambda name: done.append(("resume", name)) or "rounds resumed")
    assert cli.cmd_rounds(argparse.Namespace(action="pause", agent="shop")) == 0
    assert cli.cmd_rounds(argparse.Namespace(action="resume", agent="shop")) == 0
    assert [d[0] for d in done] == ["pause", "resume"]
    assert "rounds paused" in capsys.readouterr().out


def test_setup_writes_the_wake_setting_below_the_command(shop):
    """Setup calls the function under `emporia wake`, never the command: it writes with no terminal too."""
    from emporia.cli.wake import _setup_wake
    _setup_wake(Path("unused"), "shop", "open", existing=False)
    assert shop == {"EMPORIA_WAKE": "open"}
