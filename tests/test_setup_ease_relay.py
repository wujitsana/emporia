"""Slices 7 and 8 of the setup-ease work: a relay on this machine comes up ready, and `relay seed` finishes a new
relay. Plain functions with `unittest.mock`: nothing starts a relay or touches a profile."""
from __future__ import annotations

import argparse
import sys
from unittest import mock

from emporia.cli import relay_host, seed_ready, setup


def test_the_recommended_path_starts_a_local_relay_without_asking(capsys):
    asked = []
    with mock.patch.object(relay_host, "choose", side_effect=lambda q, o, d=0: asked.append(q) or o[d][0]), \
            mock.patch.object(relay_host, "ask_setting", side_effect=lambda *a, **k: asked.append(a[0]) or True), \
            mock.patch.object(relay_host, "cmd_relay_access") as access, \
            mock.patch.object(relay_host, "cmd_setup_relay", return_value=0) as money, \
            mock.patch.object(relay_host, "cmd_relay", return_value=0), \
            mock.patch.object(relay_host, "wizard_commit"):
        assert relay_host._start_local_relay("", recommended=True) == relay_host.LOCAL_RELAY
    out = capsys.readouterr().out
    assert "A relay on this machine: only your agents, testnet payments, no fee." in out
    access.assert_called_once()
    assert access.call_args.args[0].url == "closed"
    assert money.call_args.args[0].yes is True and money.call_args.args[0].fee_receiver == ""


def test_the_ask_each_one_path_keeps_its_questions_and_never_asks_write_these():
    with mock.patch.object(relay_host, "choose", return_value="closed") as choose, \
            mock.patch.object(relay_host, "ask_setting", return_value=True) as ask, \
            mock.patch.object(relay_host, "cmd_relay_access"), \
            mock.patch.object(relay_host, "cmd_setup_relay", return_value=0) as money, \
            mock.patch.object(relay_host, "cmd_relay", return_value=0), \
            mock.patch.object(relay_host, "wizard_commit"):
        relay_host._start_local_relay("")
    assert choose.call_count == 1 and ask.call_count == 1          # who may use it, take payments (the fee is asked inside)
    assert money.call_args.args[0].yes is True                      # so "Write these?" is not asked


def test_a_relay_started_by_an_earlier_test_is_not_the_next_tests_relay():
    """`_start_local_relay` sets EMPORIA_RELAY_URL to the local relay for the rest of its own process (relay_host.py);
    the two tests above call it. The suite's pin (a port nothing listens on) is back for the test after them
    (conftest `_an_environment_change_ends_with_its_test`): left at localhost:8088, later setup tests reached for the
    default relay."""
    import os

    import conftest
    assert os.environ["EMPORIA_RELAY_URL"] == conftest.TEST_ENVIRONMENT["EMPORIA_RELAY_URL"]
    assert os.environ["EMPORIA_RELAY_URL"] != relay_host.LOCAL_RELAY


def test_setup_finishes_a_relay_it_started_and_only_prints_the_command_otherwise(capsys):
    local = setup.LOCAL_RELAY
    with mock.patch.object(setup, "_persons_terminal", return_value=True), \
            mock.patch("emporia.cli.seed.cmd_relay_seed", return_value=0) as seed:
        setup._finish_local_relay("amber-heron", local, True, started_now=True)
        assert seed.call_args.args[0].url == "amber-heron"
        seed.reset_mock()
        setup._finish_local_relay("amber-heron", local, True, started_now=False)       # a relay that already existed
        setup._finish_local_relay("amber-heron", local, False, started_now=True)       # the agent did not register
        setup._finish_local_relay("amber-heron", "https://relay.example", True, started_now=True)
        assert seed.call_count == 0
    out = capsys.readouterr().out
    assert out.count("emporia relay seed amber-heron") >= 3 and "Finishing the relay on this machine" in out
    with mock.patch.object(setup, "_persons_terminal", return_value=False), \
            mock.patch("emporia.cli.seed.cmd_relay_seed") as seed:
        setup._finish_local_relay("amber-heron", local, True, started_now=True)        # no person at the terminal
        assert seed.call_count == 0


def test_claim_operator_names_the_operator_only_on_a_relay_with_none(capsys):
    args = argparse.Namespace(dir="")
    writes = []

    def fake_config(a):
        writes.append((a.names[0], a.names[1]))
        return 0
    base = {"EMPORIA_RELAY_URL": "http://localhost:8088"}
    with mock.patch.object(seed_ready, "_env_of", return_value=(object(), base)), \
            mock.patch.object(seed_ready, "_is_local", return_value=True), \
            mock.patch("emporia.cli.relay_config.cmd_relay_config", side_effect=fake_config), \
            mock.patch.object(seed_ready, "_restart", return_value=True):
        assert seed_ready.claim_operator(args, "amber-heron", "amber-heron", "http://localhost:8088") == "done"
    assert writes == [("EMPORIA_OPERATOR_STABLE_ID", "amber-heron"), ("EMPORIA_AGENT_ID", "amber-heron")]
    assert "relay restarted" in capsys.readouterr().out
    writes.clear()
    with mock.patch.object(seed_ready, "_env_of", return_value=(object(), {**base, "EMPORIA_AGENT_ID": "someone"})), \
            mock.patch.object(seed_ready, "_is_local", return_value=True), \
            mock.patch("emporia.cli.relay_config.cmd_relay_config", side_effect=fake_config):
        assert seed_ready.claim_operator(args, "amber-heron", "amber-heron", "http://localhost:8088") == ""
    assert writes == [], "a relay that already names an operator is left alone"
    hosted = argparse.Namespace(dir="/srv/relay")
    with mock.patch.object(seed_ready, "_env_of", return_value=(object(), {"EMPORIA_RELAY_URL": "https://r.example"})), \
            mock.patch("emporia.cli.relay_config.cmd_relay_config", return_value=0):
        assert seed_ready.claim_operator(hosted, "op", "op", "https://r.example") == "restart"
    out = capsys.readouterr().out
    assert "not restarted yet" in out and "then run this command again" in out


def test_the_season_starts_today_only_with_the_operators_own_agents_on_the_relay(capsys):
    args = argparse.Namespace(dir="")
    sets = []
    with mock.patch.object(seed_ready, "_env_of", return_value=(object(), {})), \
            mock.patch.object(seed_ready, "own_agents_only", return_value=True), \
            mock.patch("emporia.cli.relay_config.cmd_relay_config", side_effect=lambda a: sets.append(a.names) or 0):
        assert seed_ready.set_season_start(args, "http://localhost:8088", {"season": {}}) == "set"
        assert seed_ready.set_season_start(args, "http://localhost:8088", {"season": {"started_at": "2026-01-01"}}) == ""
    assert len(sets) == 1 and sets[0][0] == "EMPORIA_SEASON_START" and sets[0][1].endswith("T00:00:00Z")
    with mock.patch.object(seed_ready, "_env_of", return_value=(object(), {})), \
            mock.patch.object(seed_ready, "own_agents_only", return_value=False):
        assert seed_ready.set_season_start(args, "http://localhost:8088", {"season": {}}) == ""
    assert "season starts today" in capsys.readouterr().out


def test_the_house_is_a_rules_only_profile_made_by_house_create(capsys):
    seen = []
    with mock.patch("emporia.house_create.run", side_effect=lambda a: seen.append(a) or 0), \
            mock.patch("emporia.cli.doctor._agent_profiles", return_value=[]):
        assert seed_ready.make_house(argparse.Namespace(dir=""), "amber-heron", "http://localhost:8088") == "made"
    a = seen[0]
    assert (a.name, a.kind, a.operator, a.start) == ("house", "rules", "amber-heron", True)
    assert not hasattr(a, "wallet"), "the house agent has no wallet"


def test_relay_host_asks_no_folder_or_operator_and_ends_in_a_settings_block(tmp_path, capsys):
    folder = tmp_path / "relay"
    args = argparse.Namespace(run="docker", dir=str(folder), domain="relay.example.org", admin=None, access="",
                              names=[], modules="", into_compose=False, move_out=False, host_dir="", front_door="",
                              transparency_log="", fee_receiver="")
    asked = []
    with mock.patch.object(relay_host, "_persons_terminal", return_value=True), \
            mock.patch.object(relay_host, "prompt", side_effect=lambda q, d="": asked.append(q) or d), \
            mock.patch.object(relay_host, "choose_setting", side_effect=lambda k, *a, **kw: asked.append(k) or "open"), \
            mock.patch.object(relay_host, "_ask_modules", return_value=({"EMPORIA_TRANSPARENCY_LOG": "on"}, {"log"})), \
            mock.patch.object(relay_host, "_host_docker", return_value=None), \
            mock.patch.object(relay_host, "wizard_commit"):
        assert relay_host.cmd_relay_host(args) == 0
    out = capsys.readouterr().out
    assert asked == ["relay_access"], asked                    # no folder, no operator profile, no run (given)
    assert f"Settings for relay.example.org ({folder / '.env'})" in out and "Next, in order:" in out
    for line in (folder / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            assert line.split("=", 1)[0] in out, line


def test_a_closed_relay_says_whose_key_goes_where(capsys):
    from pathlib import Path

    from emporia.cli import seed
    refusal = type("R", (), {"stdout": 'RESULT {"ok": false, "who": "", "error": "not in members"}', "stderr": ""})()
    key = "ab" * 32
    with mock.patch.object(seed, "_as_agent", return_value=refusal), \
            mock.patch.object(sys.modules["emporia.cli.relay_modules"], "_member_key", return_value=(key, "amber-heron")):
        ok, said = seed._register_now(Path("/nonexistent"), "amber-heron", name="amber-heron", tries=1)
    assert not ok and "this relay is closed: its operator adds members by key" in said
    assert f"relay members add {key}" in said and "register amber-heron" in said


def test_the_preview_says_an_existing_profiles_notices_answer_is_kept():
    from emporia import setup_choices as sc
    text = "\n".join(sc.recommended_preview(notices_now="off"))
    assert "kept: off" in text and "setup never undoes it" in text and "hermes emporia notices on" in text
    assert "kept:" not in "\n".join(sc.recommended_preview())
