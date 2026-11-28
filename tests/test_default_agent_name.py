"""The default-answer install test (11-28): every Enter, a new profile named `emporia-agent`, and the relay refused that
name ('emporia' is a reserved word on every relay), so the agent was set up but never registered. A name that only
came from the profile's name is now asked again when the relay calls it reserved, and every re-ask offers a name the
relay says is free, so Enter keeps working. A name the person typed still goes to registration, which decides."""
import argparse
import re

from emporia import cli

PAIR = re.compile(r"^[a-z]+-[a-z]+$")

RESERVED = "'emporia-agent' contains 'emporia', a reserved or protected name here; choose a name that does not wear someone else's"


def _relay(monkeypatch, taken=(), reserved=("emporia-agent",)):
    def check(relay, aid):
        if aid in reserved:
            return None, RESERVED
        return (False, "taken") if aid in taken else (True, "")
    monkeypatch.setattr(cli, "_name_on_relay", check)
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})


def test_enter_takes_a_free_name_when_the_profiles_name_is_reserved(tmp_path, monkeypatch, capsys):
    _relay(monkeypatch)
    monkeypatch.setattr(cli, "_TTY", True)
    offered = []
    monkeypatch.setattr(cli, "prompt", lambda q, default="": offered.append(default) or default)   # Enter
    got = cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r")
    assert PAIR.match(got) and offered == [got]          # a word pair the relay said is free
    assert "cannot be its name" in capsys.readouterr().out


def test_the_offer_skips_a_taken_name(tmp_path, monkeypatch):
    seen = []

    def check(relay, aid):
        seen.append(aid)
        if aid == "emporia-agent":
            return None, RESERVED
        return (False, "taken") if len(seen) == 2 else (True, "")     # the first offer is taken, the next is free
    monkeypatch.setattr(cli, "_name_on_relay", check)
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "prompt", lambda q, default="": default)
    got = cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r")
    assert PAIR.match(got) and got == seen[2] and got != seen[1]


def test_a_taken_name_offers_a_free_one_too(tmp_path, monkeypatch):
    _relay(monkeypatch, taken=("alpha",), reserved=())
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "prompt", lambda q, default="": default)
    assert PAIR.match(cli._choose_agent_id(argparse.Namespace(agent_id=""), "alpha", tmp_path, False, "http://r"))


def test_a_typed_reserved_name_is_left_to_registration(tmp_path, monkeypatch):
    _relay(monkeypatch)
    monkeypatch.setattr(cli, "_TTY", True)
    got = cli._choose_agent_id(argparse.Namespace(agent_id="emporia-agent"), "x", tmp_path, False, "http://r")
    assert got == "emporia-agent"


def test_without_a_terminal_a_reserved_default_stops_before_writing(tmp_path, monkeypatch, capsys):
    _relay(monkeypatch)
    monkeypatch.setattr(cli, "_TTY", False)
    assert cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r") == ""
    assert "--agent-id" in capsys.readouterr().out


def test_a_relay_that_cannot_answer_still_does_not_stop_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_name_on_relay", lambda relay, aid: (None, "the relay is not answering"))
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})
    monkeypatch.setattr(cli, "_TTY", False)
    assert cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r") == "emporia-agent"
