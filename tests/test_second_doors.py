"""2.1.3: the CLI's second doors to a person's settings. A verb that writes a setting a person owns (wake, rounds,
caps, where the agent lives, where it may go) refuses an agent's run in the command itself, through the one helper
`cli.common._person_sets`, with the key guard in front of it. The narrowing forms stay open. Every test here runs the
command twice: as an agent's terminal (`_persons_terminal` false) and as the person's own."""
from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path

import pytest

from emporia import cli

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_doors", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def verdict(command: str):
    """What the key guard says to a terminal command: "block" (person only), "approve" (asks the person) or None."""
    return (guard.pre_tool_call("terminal", {"command": command}) or {}).get("action")


def person(monkeypatch, yes: bool) -> None:
    monkeypatch.setattr(cli, "_persons_terminal", lambda: yes)
    monkeypatch.setattr(cli, "_TTY", False)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """A profile `shop` that the command finders see; Emporia's own profile is never touched."""
    profile = tmp_path / "profiles" / "shop"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text("mcp_servers:\n  emporia:\n    command: x\n")
    (profile / ".env").write_text("EMPORIA_AGENT_ID=shop\n")
    monkeypatch.setattr(cli, "profiles_root", lambda: tmp_path / "profiles")
    monkeypatch.setattr(cli, "profile_dir", lambda name: tmp_path / "profiles" / name)
    monkeypatch.setattr(cli, "_agent", lambda name: (profile, "shop", {"EMPORIA_AGENT_ID": "shop"}))
    monkeypatch.setattr(cli, "_say_if_hermes_is_old", lambda: None)
    ran: list[str] = []
    monkeypatch.setattr(cli, "_as_agent", lambda *a, **k: ran.append(a[1]) or pytest.fail("the agent's code ran"))
    return profile


def env(profile) -> dict[str, str]:
    return cli.installer().harvest_env(profile)


# ── F3: home ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("argv", [["home", "shop", "here"], ["home", "shop", "nomad"],
                                  ["home", "shop", "visit", "https://other.example"]])
def test_home_changes_are_a_persons_terminal_only(shop, monkeypatch, capsys, argv):
    person(monkeypatch, False)
    before = (shop / ".env").read_text()
    assert cli.main(argv) == 1
    assert "a person sets this" in capsys.readouterr().out and (shop / ".env").read_text() == before


def test_home_with_no_action_only_says_where_it_lives(shop, monkeypatch, capsys):
    person(monkeypatch, False)
    assert cli.main(["home", "shop"]) == 0 and "shop lives on" in capsys.readouterr().out


# ── F3: the playbook's unattended spend ──────────────────────────────────────

def playbook(**kw) -> argparse.Namespace:
    base = dict(preset="", games=None, answers=None, sells=None, buys=None, runs=None, pledges=None,
                games_per_operator=None, unattended_spend_cents=None, labs=None, dir="")
    return argparse.Namespace(**{**base, **kw})


def test_the_unattended_spend_flag_is_a_persons_terminal_only(shop, monkeypatch, capsys):
    person(monkeypatch, False)
    assert cli.cmd_agent_playbook("shop", playbook(unattended_spend_cents=500)) == 1
    assert "a person sets this" in capsys.readouterr().out
    assert "UNATTENDED" not in (shop / ".env").read_text().upper()
    assert cli.cmd_agent_playbook("shop", playbook(games_per_operator=2)) == 0, "the other playbook flags stay approvable"
    person(monkeypatch, True)
    assert cli.cmd_agent_playbook("shop", playbook(unattended_spend_cents=500)) == 0
    assert env(shop)["EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY"] == "500"


# ── F3: setup agent on an existing profile ───────────────────────────────────

@pytest.mark.parametrize("flags", [["--rounds", "4h"], ["--template", "player"], ["--playbook", "merchant"],
                                   ["--wake", "open"], ["--max-payment-cents", "5000"], ["--max-daily-cents", "9000"],
                                   ["--approve-above-cents", "9000"], ["--pay-networks", "base-sepolia"],
                                   ["--accept-networks", "base-sepolia"], ["--x-link", "on"],
                                   ["--blessings", "own"], ["--home", "nomad"]])
def test_setup_of_an_existing_agent_with_a_persons_flag_needs_the_persons_terminal(shop, monkeypatch, capsys, flags):
    person(monkeypatch, False)
    before = (shop / ".env").read_text()
    assert cli.main(["setup", "agent", "shop", *flags]) == 1
    out = capsys.readouterr().out
    assert "a person sets this" in out and "Nothing was written" in out and flags[0] in out
    assert (shop / ".env").read_text() == before


def test_the_flags_setup_checks_are_the_ones_it_has(shop):
    from emporia.cli import setup as S
    parsed = cli.build_parser().parse_args(["setup", "agent", "shop"])
    assert all(hasattr(parsed, f) for f in S._PERSON_FLAGS), "a flag renamed in the parser must be renamed here"
    assert S._person_flags_given(parsed) == []
    parsed = cli.build_parser().parse_args(["setup", "agent", "shop", "--rounds", "4h", "--max-payment-cents", "1"])
    assert S._person_flags_given(parsed) == ["--rounds", "--max-payment-cents"]


@pytest.mark.parametrize("command", [
    "emporia agent playbook shop --unattended-spend-cents 500",
    "emporia setup agent shop --rounds 4h", "emporia setup agent shop --template player",
    "emporia setup agent shop --playbook merchant", "emporia setup agent shop --wake open",
])
def test_the_key_guard_holds_the_same_doors_as_person_only(command):
    assert verdict(command) == "block", command


def test_the_key_guard_still_lets_a_first_setup_and_the_other_playbook_flags_ask():
    assert verdict("emporia setup agent shop --relay-url https://r.example") == "approve"
    assert verdict("emporia agent playbook shop --games-per-operator 2") == "approve"
