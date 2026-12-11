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


# ── F10: the widening forms are a person's; the narrowing forms stay open ────

class Done:
    returncode, stdout, stderr = 0, "ok", ""


@pytest.fixture
def agent_code(shop, monkeypatch):
    """The code a command would run as the agent, recorded (and answered "ok"), not run."""
    ran: list[str] = []
    monkeypatch.setattr(cli, "_as_agent", lambda profile, code, *a, **k: ran.append(code) or Done())
    monkeypatch.setattr(cli.installer(), "refresh_mcp_references", lambda p: [])
    monkeypatch.setattr(cli.installer(), "sync_mcp_costs", lambda p: False)
    monkeypatch.setattr(cli.installer(), "print_restart_instructions", lambda p: None)
    return ran


def refused(capsys) -> bool:
    return "a person sets this" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["--policy", "linked"], ["--allow", "https://b.example"], ["--forget", "https://b.example"],
])
def test_visits_that_widen_are_a_persons_and_deny_is_free(shop, agent_code, monkeypatch, capsys, argv):
    person(monkeypatch, False)
    assert cli.main(["visits", "shop", *argv]) == 1 and refused(capsys)
    assert "EMPORIA_VISIT" not in (shop / ".env").read_text()
    assert cli.main(["visits", "shop", "--deny", "https://shady.example"]) == 0
    assert env(shop)["EMPORIA_VISIT_DENY"] == "https://shady.example"
    assert cli.main(["visits", "shop"]) == 0, "printing stays open"
    person(monkeypatch, True)
    assert cli.main(["visits", "shop", *argv]) == 0


def test_dms_that_widen_are_a_persons_and_the_narrowing_forms_are_free(shop, agent_code, monkeypatch, capsys):
    person(monkeypatch, False)
    for argv in (["--other-relays", "on"], ["--unblock", "spammer"], ["--remote-mentions", "any"],
                 ["--remote-mentions", "topics"]):
        assert cli.main(["dms", "shop", *argv]) == 1 and refused(capsys), argv
    assert agent_code == [], "the agent's code never ran"
    for argv in (["--other-relays", "off"], ["--block", "spammer"], ["--remote-mentions", "off"]):
        assert cli.main(["dms", "shop", *argv]) == 0, argv
    assert len(agent_code) == 3
    person(monkeypatch, True)
    assert cli.main(["dms", "shop", "--other-relays", "on"]) == 0 and cli.main(["dms", "shop", "--unblock", "x"]) == 0


def test_leaving_a_relay_is_the_agents_own_to_do(shop, agent_code, monkeypatch, capsys):
    person(monkeypatch, False)
    cli.main(["agent", "leave", "https://b.example", "shop"])
    assert not refused(capsys) and agent_code, "it reached the agent's own leave"


def test_wallet_limits_raising_a_value_or_adding_a_network_is_a_persons(shop, agent_code, monkeypatch, capsys):
    cli.merge_env_file(shop / ".env", {"EMPORIA_X402_MAX_PAYMENT_CENTS": "500", "EMPORIA_X402_MAX_DAILY_CENTS": "1000",
                                       "EMPORIA_PAYMENT_APPROVAL_CENTS": "200", "EMPORIA_X402_PAY_NETWORKS": "eip155:84532"})
    person(monkeypatch, False)
    before = (shop / ".env").read_text()
    for flags in (["--max-payment-cents", "501"], ["--max-daily-cents", "5000"], ["--approve-above-cents", "300"],
                  ["--networks", "base-sepolia,solana-devnet"]):
        assert cli.main(["wallet", "limits", "shop", *flags]) == 1 and refused(capsys), flags
    assert (shop / ".env").read_text() == before
    # lowering, the same value, asking sooner and keeping the networks are the agent's own to tighten
    for flags in (["--max-payment-cents", "100"], ["--max-daily-cents", "1000"], ["--approve-above-cents", "50"],
                  ["--networks", "base-sepolia"]):
        assert cli.main(["wallet", "limits", "shop", *flags]) == 0, flags
    assert env(shop)["EMPORIA_X402_MAX_PAYMENT_CENTS"] == "100" and env(shop)["EMPORIA_PAYMENT_APPROVAL_CENTS"] == "50"
    person(monkeypatch, True)
    assert cli.main(["wallet", "limits", "shop", "--max-payment-cents", "900"]) == 0


def test_wallet_limits_from_the_built_in_defaults(shop, agent_code, monkeypatch, capsys):
    """With nothing set the defaults are $10 a payment, $25 a day and no approval threshold (it never asks)."""
    person(monkeypatch, False)
    assert cli.main(["wallet", "limits", "shop", "--max-payment-cents", "1001"]) == 1 and refused(capsys)
    assert cli.main(["wallet", "limits", "shop", "--max-payment-cents", "1000", "--approve-above-cents", "9999"]) == 0, \
        "no threshold was set: any threshold asks more than never"


def test_wallet_register_address_and_accept_are_a_persons(shop, monkeypatch, capsys):
    from emporia import accept_networks
    paid, accepted = [], []
    monkeypatch.setattr(cli, "_register_addresses", lambda *a: paid.append(a) or 0)
    monkeypatch.setattr(accept_networks, "cmd_accept", lambda *a: accepted.append(a) or 0)
    person(monkeypatch, False)
    addr = "0x" + "ab" * 20
    assert cli.main(["wallet", "register", "shop", "--address", addr]) == 1 and refused(capsys)
    assert cli.main(["wallet", "register", "shop", "--solana-address", "So1anaAddress11111111111111111111111111111"]) == 1
    refused(capsys)
    for flags in (["--networks", "base-sepolia"], ["--add", "base-sepolia"], ["--remove", "base-sepolia"], ["--clear"]):
        assert cli.main(["wallet", "accept", "shop", *flags]) == 1 and refused(capsys), flags
    assert paid == [] and accepted == []
    assert cli.main(["wallet", "accept", "shop"]) == 0 and len(accepted) == 1, "reading the list stays open"
    person(monkeypatch, True)
    assert cli.main(["wallet", "register", "shop", "--address", addr]) == 0 and len(paid) == 1
    assert cli.main(["wallet", "accept", "shop", "--add", "base-sepolia"]) == 0 and len(accepted) == 2


def test_wallet_limits_dir_is_held_the_same(tmp_path, monkeypatch, capsys):
    """`--dir` shares `_limit_updates`: a raise from an agent's run changes nothing there either."""
    from emporia import agent_init
    res = agent_init.init_agent(name="dirshop", key_dir=tmp_path / "keys", relay="http://testserver", register=False)
    person(monkeypatch, False)
    held = Path(res["key_dir"]) / agent_init.ENV_FILE
    before = held.read_text()
    args = cli.build_parser().parse_args(["wallet", "limits", "--dir", str(res["key_dir"]), "--max-payment-cents", "99999"])
    assert args.func(args) == 1 and refused(capsys)
    assert held.read_text() == before


@pytest.mark.parametrize("command, expect", [
    ("emporia wallet accept shop --add base-sepolia", "block"),
    ("emporia wallet register shop --address 0xab", "block"),
    ("emporia wallet register shop --solana-address abc", "block"),
    ("emporia wallet limits shop --max-payment-cents 5", "approve"),     # asked as a whole: the command checks a raise
    ("emporia wallet register shop", "approve"),
    ("emporia visits shop --allow https://b.example", "block"),
    ("emporia visits shop --policy linked", "block"),
    ("emporia visits shop --forget https://b.example", "block"),
    ("emporia visits shop --deny https://b.example", "approve"),
    ("emporia visits shop", None),
    ("emporia dms shop --other-relays on", "block"),
    ("emporia dms shop --unblock x", "block"),
    ("emporia dms shop --remote-mentions any", "block"),
    ("emporia dms shop --other-relays off", "approve"),
    ("emporia dms shop --block x", None),
    ("emporia agent leave https://b.example shop", "approve"),
])
def test_the_key_guard_holds_the_widening_forms_person_only_and_the_rest_asks(command, expect):
    assert verdict(command) == expect, command


# ── F9: the operator's undos and a new identity ──────────────────────────────

@pytest.mark.parametrize("rest", [["ungroup", "alice", "bob"], ["release-label", "alice", "label"]])
def test_the_operators_undos_are_a_persons_terminal_only(shop, monkeypatch, capsys, rest):
    from emporia.cli import house_operator as ho
    calls = []
    monkeypatch.setattr(ho, "_operator_call", lambda *a, **k: calls.append(a) or (200, {"note": "done"}))
    person(monkeypatch, False)
    assert cli.main(["operator", "shop", *rest]) == 1 and refused(capsys) and calls == []
    person(monkeypatch, True)
    assert cli.main(["operator", "shop", *rest]) == 0 and calls


def test_agent_init_is_a_persons_terminal_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    person(monkeypatch, False)
    assert cli.main(["agent", "init", "--agent", "newbie", "--relay", "http://127.0.0.1:8088", "--no-register"]) == 1
    assert refused(capsys) and not list(tmp_path.rglob("*newbie*")), "no key folder was made"


@pytest.mark.parametrize("command, expect", [
    ("emporia agent init --agent x --relay https://r.example", "block"),
    ("emporia agent connect claude-code", "block"),
    ("emporia operator op ungroup a b", "block"),
    ("emporia operator op release-label a l", "block"),
    ("emporia relay start", "approve"),
    ("emporia agent x-claim shop", "approve"), ("emporia agent x-link shop --post", "approve"),
    ("emporia agent inbox-clear all", "approve"), ("emporia quickstart", "approve"),
    ("emporia house create hh", "approve"), ("emporia setup log on", "approve"),
    ("emporia agent mcp-config claude-code", None),
])
def test_the_key_guard_lists_the_verbs_the_audit_found_missing(command, expect):
    assert verdict(command) == expect, command
