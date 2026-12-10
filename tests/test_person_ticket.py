"""The person's one-use ticket: how `/emporia wake|rounds|features|pause|resume` in chat proves itself to the command.

The slash handler (`slash_command._cli`, run only by a message the person typed) makes a fresh random ticket for each
change, writes its record (named by the ticket's hash, 0600) in the profile's plugin data, puts the ticket in the
environment of the one child it starts, and removes the record when the child ends. The command (`emporia.person.
take_ticket`) takes the ticket out of its environment, removes the record and checks it: made for this command, in
this profile, within `TICKET_LIFE_S`. A ticket works once; a replayed, stale, forged or misdirected one is refused;
a handler running in a process an agent's tool started makes none."""
import argparse
import contextlib
import importlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from emporia import cli, person

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
_NAME = "emporia_plugin_person_ticket"
_spec = importlib.util.spec_from_file_location(_NAME, PLUGIN / "__init__.py", submodule_search_locations=[str(PLUGIN)])
_pkg = importlib.util.module_from_spec(_spec)
sys.modules[_NAME] = _pkg
_spec.loader.exec_module(_pkg)
sc = importlib.import_module(_NAME + ".slash_command")
setup_cli = sc.setup_cli

#: A value shaped like a ticket that the handler never made (built from parts).
FORGED = "Zm9yZ2Vk" + "-" * 3 + "x" * 32


def test_the_handler_and_the_command_name_the_ticket_alike():
    assert sc.TICKET == person.TICKET
    assert sc.TICKETS == person.TICKETS


def _issue(home: Path, command: str = "wake") -> tuple[str, Path]:
    env = {"HERMES_HOME": str(home)}
    record = sc._ticket(command, env)
    return env[sc.TICKET], record


def test_a_ticket_is_random_its_record_private_and_named_by_its_hash(tmp_path):
    ticket, record = _issue(tmp_path)
    assert record == person.ticket_record(tmp_path, ticket)
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    text = record.read_text()
    assert ticket not in text and ticket not in record.name, "the folder shows no ticket"
    data = json.loads(text)
    assert data["for"] == "wake" and abs(time.time() - data["at"]) < 5
    assert _issue(tmp_path)[0] != ticket


def test_a_ticket_works_once_and_leaves_the_environment(tmp_path, monkeypatch):
    ticket, record = _issue(tmp_path)
    monkeypatch.setenv(person.TICKET, ticket)
    assert person.take_ticket(tmp_path, "wake") is True
    assert not record.exists()
    assert person.TICKET not in os.environ, "nothing the command starts inherits it"
    monkeypatch.setenv(person.TICKET, ticket)
    assert person.take_ticket(tmp_path, "wake") is False, "a replayed ticket"


def test_a_stale_ticket_is_refused_and_spent(tmp_path, monkeypatch):
    ticket, record = _issue(tmp_path)
    record.write_text(json.dumps({"for": "wake", "at": time.time() - person.TICKET_LIFE_S - 1}))
    monkeypatch.setenv(person.TICKET, ticket)
    assert person.take_ticket(tmp_path, "wake") is False
    assert not record.exists()


@pytest.mark.parametrize("value", [FORGED, "", "short", "../../etc/passwd" + "x" * 30, "a b" * 20])
def test_a_ticket_the_handler_never_made_is_refused(tmp_path, monkeypatch, value):
    _issue(tmp_path)                                 # a real record for another ticket waits beside it
    monkeypatch.setenv(person.TICKET, value)
    assert person.take_ticket(tmp_path, "wake") is False


def test_a_ticket_counts_only_for_its_command_and_its_profile(tmp_path, monkeypatch):
    ticket, record = _issue(tmp_path, "rounds")
    monkeypatch.setenv(person.TICKET, ticket)
    assert person.take_ticket(tmp_path, "wake") is False
    assert not record.exists(), "a misdirected ticket is spent too"
    other = tmp_path / "other"
    ticket, record = _issue(tmp_path, "wake")
    monkeypatch.setenv(person.TICKET, ticket)
    assert person.take_ticket(other, "wake") is False
    assert record.exists(), "another profile's record is not touched"


# ── the chat, end to end: the handler starts the command (in this process) ──

@pytest.fixture
def gateway(tmp_path, monkeypatch):
    """A gateway after a turn (Hermes's session id in its environment) and one agent profile. The child the handler
    starts is `emporia wake` itself, run in this process with the child's ticket and no terminal (rounds are off)."""
    home = tmp_path / "profiles" / "alice"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    written, children = {}, []
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "runtime")
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: home)
    monkeypatch.setattr(setup_cli, "_setting", lambda name: {"EMPORIA_AGENT_ID": "alice"}.get(name, ""))
    monkeypatch.setenv("HERMES_SESSION_ID", "s1")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(cli.installer(), "harvest_env", lambda p: dict(written))
    monkeypatch.setattr(cli, "merge_env_file", lambda path, updates: written.update(updates) or True)
    monkeypatch.setattr(cli, "_TTY", False)

    def child(argv, **kw):
        words = argv[3:]                         # after: python -m emporia.cli
        if words[0] == "rounds":
            return subprocess.CompletedProcess(argv, 0, "  Rounds      off\n", "")
        children.append(kw["env"].get(person.TICKET, ""))
        if children[-1]:
            os.environ[person.TICKET] = children[-1]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_wake(argparse.Namespace(mode=words[1] if len(words) > 1 else None, agent=""))
        os.environ.pop(person.TICKET, None)
        return subprocess.CompletedProcess(argv, code, out.getvalue(), "")

    monkeypatch.setattr(sc.subprocess, "run", child)
    return argparse.Namespace(home=home, written=written, children=children)


def test_the_persons_chat_changes_the_setting_once_per_ticket(gateway, monkeypatch, capsys):
    assert "Wake mode   closed" in sc.handle("wake closed")
    assert gateway.written == {"EMPORIA_WAKE": "closed"}
    ticket = gateway.children[-1]
    assert ticket and not list((gateway.home / person.TICKETS).iterdir())
    # the same ticket, replayed into a later run of the command, is refused and changes nothing
    monkeypatch.setenv(person.TICKET, ticket)
    assert cli.cmd_wake(argparse.Namespace(mode="open", agent="")) == 1
    assert gateway.written == {"EMPORIA_WAKE": "closed"}
    assert "a person sets this" in capsys.readouterr().out
    # a second change from chat gets a ticket of its own
    assert "Wake mode   open" in sc.handle("wake open")
    assert gateway.written == {"EMPORIA_WAKE": "open"} and gateway.children[-1] != ticket


def test_pause_and_resume_from_chat_work_end_to_end(gateway):
    gateway.written["EMPORIA_WAKE"] = "open"
    assert sc.handle("pause").startswith("Paused")
    assert gateway.written["EMPORIA_WAKE"] == "closed"
    assert sc.handle("resume").startswith("Resumed")
    assert gateway.written["EMPORIA_WAKE"] == "open"


def test_the_chats_read_gets_no_ticket(gateway):
    assert "Wake mode" in sc.handle("wake")
    assert gateway.children == [""] and gateway.written == {}


@pytest.mark.parametrize("mark", ["EMPORIA_AGENT_TOOL"])
def test_a_handler_an_agents_tool_started_makes_no_ticket_and_changes_nothing(gateway, monkeypatch, mark):
    """An agent's script that loads the plugin and calls the handler runs in its tool's environment: no ticket."""
    monkeypatch.setenv(mark, "1")
    reply = sc.handle("wake open")
    assert reply.startswith("No change made") and mark in reply
    assert gateway.children == [] and gateway.written == {}
    assert not (gateway.home / person.TICKETS).exists() or not list((gateway.home / person.TICKETS).iterdir())


def test_a_gateway_restarted_from_a_coding_assistants_shell_still_serves_the_persons_chat(gateway, monkeypatch):
    """A gateway the person restarted from a coding assistant's shell carries its mark (CLAUDECODE): the person's own
    chat still makes its ticket and changes the setting."""
    monkeypatch.setenv("CLAUDECODE", "1")
    reply = sc.handle("wake open")
    assert not reply.startswith("No change made"), reply
    assert gateway.children and gateway.children[0] and gateway.written == {"EMPORIA_WAKE": "open"}


def test_a_record_that_cannot_be_written_changes_nothing(gateway, monkeypatch):
    def refuse(path):
        raise PermissionError("no")
    monkeypatch.setattr(setup_cli, "make_folder", refuse)
    assert sc.handle("wake open").startswith("Could not prepare the change (PermissionError)")
    assert gateway.children == [] and gateway.written == {}


def test_the_record_is_removed_when_the_child_fails(gateway, monkeypatch):
    def broken(argv, **kw):
        raise OSError("no runtime")
    monkeypatch.setattr(sc.subprocess, "run", broken)
    assert sc._cli("wake", "open")[0] == 1
    assert not list((gateway.home / person.TICKETS).iterdir())
