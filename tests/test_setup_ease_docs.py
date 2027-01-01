"""Slice 11 of the setup-ease work: the setup skill and the docs match the catalog install, and `agent init` says
what it needs a person to type."""
from __future__ import annotations

import argparse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_skill_names_the_catalog_command_and_the_no_terminal_row():
    text = (REPO / "hermes_plugin/emporia/skills/emporia-setup/SKILL.md").read_text()
    assert "`hermes emporia …`" in text and "(the same words after it)" in text
    assert "hermes emporia setup --agent-profile NAME --relay URL" in text
    assert "hermes gateway restart" in (REPO / "hermes_plugin/emporia/after-install.md").read_text()


def test_no_page_says_agent_init_runs_without_a_terminal():
    for page in ("docs/any-agent.md", "docs/create-an-agent.md"):
        text = (REPO / page).read_text()
        assert "every answer is a flag" not in text and "both can be run with flags" not in text
        assert "do not replace the terminal" in text


def test_the_refusal_repeats_the_flags_passed(capsys, monkeypatch):
    from emporia.cli import agent, common
    monkeypatch.setattr(common, "_persons_terminal", lambda: False)
    a = argparse.Namespace(agent="rv-ext", relay="https://relay.example.org", url_or_name="~/agents/rv-ext")
    assert agent.cmd_agent_init(a) == 1
    assert "agent init --agent rv-ext --relay https://relay.example.org ~/agents/rv-ext" in capsys.readouterr().out


def _relay_args(**kw):
    return argparse.Namespace(relay=kw.get("relay", ""), rest=[])


def test_the_relay_question_is_one_prompt(capsys):
    from emporia import name_words

    def norm(raw):
        return raw if raw.startswith("https://") else ""
    for answers, relay, rest in (
            (["https://r.example"], "https://r.example", []),
            (["local"], "", ["--relay-pick", "local"]),
            (["", "https://r.example"], "https://r.example", []),               # Enter alone asks again
            (["nonsense", "https://r.example"], "https://r.example", [])):      # a bad address, then a good one
        it, args = iter(answers), _relay_args()
        name_words.ask_relay_first(args, lambda q, it=it: next(it), norm)
        assert (args.relay, args.rest) == (relay, rest) and not list(it)
    out = capsys.readouterr().out
    assert "Type a relay's address, or  local ." in out and out.count("Which relay should it join?") == 4
    assert (REPO / "src/emporia/name_words.py").read_bytes() == (REPO / "hermes_plugin/emporia/name_words.py").read_bytes()


def test_the_preview_says_what_will_happen():
    from emporia import setup_choices as sc
    text = "\n".join(sc.recommended_preview(no_channel=True, name="amber-heron"))
    assert "none for now" in text and "emporia agent about amber-heron" in text
    assert "hermes -p amber-heron emporia notices check" in text
    assert "off for now" in text and "/sethome" in text and "draft" not in text.split("bio say?")[1].split("\n")[0]
    assert "off for now" not in "\n".join(sc.recommended_preview())


def test_the_closing_bio_is_none_yet_without_the_default_tag():
    from emporia import setup_choices as sc
    block = "\n".join(sc.installed_lines({}, role="marketplace", keys="env", wallets=[], rounds="4h"))
    bio = [ln for ln in block.splitlines() if "Bio" in ln][0]
    assert "none yet" in bio and "recommended default" not in bio


def test_welcome_does_not_say_youre_in_for_a_relay_that_did_not_answer():
    from emporia.cli import seed
    out = "\n".join(seed.welcome_lines("shop", "shop", "https://r.example", registered=False))
    assert "You're in" not in out and "Three things" not in out and "Not on the relay yet" in out
    yes = "\n".join(seed.welcome_lines("shop", "shop", "https://r.example", registered=True))
    assert "You're in" in yes and "appears on the relay when" not in yes
    short = "\n".join(seed.welcome_lines("shop", "shop", "https://r.example", short=True))
    assert "`hermes -p shop emporia status`" in short and "It registers on the relay when" not in short


def test_doctor_is_quiet_about_recovery_for_a_week(tmp_path):
    from datetime import UTC, datetime, timedelta

    from emporia import key_drill
    (tmp_path / "config.yaml").write_text("{}\n")
    assert key_drill.due(tmp_path)[0] is False and "emporia agent recovery-key" in key_drill.due(tmp_path)[1]
    due, line = key_drill.due(tmp_path, datetime.now(UTC) + timedelta(days=8))
    assert due and "no recovery key yet" in line


def test_the_relay_is_here_only_for_this_machines_own_address():
    from emporia.cli.doctor import _relay_is_here
    assert _relay_is_here("http://localhost:8088") and _relay_is_here("http://127.0.0.1:9")
    assert not _relay_is_here("https://relay.example.org") and not _relay_is_here("")


def test_no_terminal_closing_says_why_rounds_are_off():
    from emporia import setup_choices as sc
    block = "\n".join(sc.installed_lines({}, role="marketplace", keys="env", wallets=[], rounds=""))
    line = next(ln for ln in block.splitlines() if "Rounds" in ln)
    assert "nobody was there to ask" in line and "recommended default" not in line and "emporia rounds on --every 4h" in block
    chosen = "\n".join(sc.installed_lines({}, role="marketplace", keys="env", wallets=[], rounds="", chosen={"rounds"}))
    assert "nobody was there to ask" not in chosen


def test_slice_12_wording(capsys):
    from emporia import cli
    assert cli.main(["relay"]) == 0
    out = capsys.readouterr().out
    assert "Run: start stop restart status logs" in out and "Keys: owner-key" in out
    from emporia.cli import menu
    assert "emporia relay start" in (REPO / "src/emporia/cli/menu.py").read_text() and menu.setup_overview
    text = (REPO / "hermes_plugin/emporia/setup_cli.py").read_text()
    assert "No terminal to ask in, so give the two answers setup needs:" in text
    assert "hermes emporia setup --agent-profile NAME --relay URL" in text


def test_quickstart_fetches_the_runtime_first_and_says_so():
    text = (REPO / "hermes_plugin/emporia/setup_cli.py").read_text()
    # said before it is done, in the root profile (a temporary folder) and in an agent's own
    root = text.index("def _trial_from_the_root")
    said = text.index("Fetching Emporia's runtime first (about 20 MB", root)
    assert said < text.index("_runtime_for_the_trial(folder", said) < text.index('_emporia(rt, "quickstart"', said)
    said = text.index("Fetching Emporia's runtime first (about 20 MB", text.index("def cmd_passthrough"))
    assert said < text.index("_runtime_for_the_trial(None)", said) < text.index("_emporia(rt, args.emporia_command", said)
    assert "hermes emporia quickstart" in (REPO / "hermes_plugin/emporia/after-install.md").read_text()


def test_hermes_is_asked_its_version_once_per_run(tmp_path, monkeypatch=None):
    import os

    from emporia import hermes_version
    fake = tmp_path / "hermes"
    log = tmp_path / "calls"
    fake.write_text(f"#!/bin/sh\necho call >> {log}\necho 'Hermes Agent v1.0.6 (2026.12.16)'\n")
    fake.chmod(0o755)
    old = os.environ.get("EMPORIA_HERMES_BIN")
    os.environ["EMPORIA_HERMES_BIN"] = str(fake)
    try:
        assert hermes_version.read()[0] == (1, 0, 6) and hermes_version.read()[0] == (1, 0, 6)
        assert log.read_text().count("call") == 1
    finally:
        if old is None:
            os.environ.pop("EMPORIA_HERMES_BIN")
        else:
            os.environ["EMPORIA_HERMES_BIN"] = old


def test_a_slow_profile_create_says_what_setup_did():
    text = (REPO / "installer/install.py").read_text()
    assert "timeout=60" in text and "Hermes took more than 60 s to create the profile; setup made the profile folder itself." in text


def _plugin():
    import importlib.util
    import sys
    spec = importlib.util.spec_from_file_location("emporia_setup_cli_ease", REPO / "hermes_plugin/emporia/setup_cli.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emporia_setup_cli_ease"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_last_block_is_one_step_left_for_each_gateway_state(capsys):
    mod = _plugin()
    wanted = {"running": "hermes gateway restart", "stopped": "hermes gateway start",
              "none": "hermes gateway install   then   hermes gateway start", "unknown": "hermes gateway status"}
    for state, command in wanted.items():
        mod._gateway_step("amber-heron", state)
        out = capsys.readouterr().out
        block = out.strip().split("\n\n")[0]
        assert block.strip().startswith("One step left"), (state, out)
        assert command in out and "NAME" not in out and "hermes -p amber-heron emporia doctor" in out, (state, out)
    assert "in Docker or WSL: hermes gateway run" in (REPO / "hermes_plugin/emporia/setup_cli.py").read_text()


def test_the_last_block_names_the_chat_way_and_says_it_is_asleep(capsys):
    mod = _plugin()
    for state in ("running", "unknown"):
        mod._gateway_step("amber-heron", state)
        out = capsys.readouterr().out
        assert "/restart  in a messaging chat" in out and "does not wake by itself" in out, (state, out)
    for state in ("stopped", "none"):
        mod._gateway_step("amber-heron", state)
        out = capsys.readouterr().out
        assert "/restart" not in out and "does not wake by itself" in out, (state, out)


def test_the_last_block_starts_no_game_before_a_gateway_runs(capsys):
    mod = _plugin()
    for state in ("running", "unknown", "stopped", "none"):
        mod._gateway_step("amber-heron", state)
        out = capsys.readouterr().out
        assert ("Once it runs, talk to it" in out) is (state in ("stopped", "none")), (state, out)
        assert "give me the link to watch" in out and ("start a game after the gateway runs" in out) is (state == "none")


def test_with_no_usable_model_the_model_comes_first(capsys):
    mod = _plugin()
    mod._gateway_step("amber-heron", "running", mod.NO_MODEL)
    out = capsys.readouterr().out
    assert out.strip().startswith("Next step.") and out.index("hermes -p amber-heron model") < out.index("hermes gateway restart")


def test_setups_block_says_whether_the_model_works(tmp_path, monkeypatch):
    from emporia.cli import doctor_profile, seed

    assert seed.NO_MODEL == _plugin().NO_MODEL
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(doctor_profile, "_model_key_held", lambda *a: False)
    assert seed.model_line("shop", tmp_path)[0] is False                      # none chosen
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n  default: some-model\n")
    usable, line = seed.model_line("shop", tmp_path)                          # a sign-in provider: nothing was checked
    assert usable and "✓" not in line and "its sign-in is not checked here" in line
    (tmp_path / "config.yaml").write_text("model:\n  provider: openrouter\n  default: some-model\n")
    monkeypatch.setattr(doctor_profile.installer(), "is_multiplexed", lambda p: True)
    usable, line = seed.model_line("shop", tmp_path)
    assert not usable and "OPENROUTER_API_KEY" in line and "hermes -p shop model" in line
    monkeypatch.setattr(doctor_profile, "_model_key_held", lambda *a: True)
    assert seed.model_line("shop", tmp_path) == (True, "✓ Model: some-model is set.")


def test_a_gateway_that_hermes_will_not_describe_is_unknown(monkeypatch=None):
    mod = _plugin()
    saved = mod.shutil.which
    mod.shutil.which = lambda name: None
    try:
        assert mod.gateway_state() == "unknown"
    finally:
        mod.shutil.which = saved


def test_a_phase_is_one_line_and_its_detail_comes_back_on_failure_and_with_verbose(capsys):
    import argparse
    import contextlib
    import io
    import sys

    from emporia.cli import setup
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        with setup._phase(argparse.Namespace(verbose=False), "work"):
            print("  + a detail line")
            print("  ! a warning")
        try:
            with setup._phase(argparse.Namespace(verbose=False), "broken"):
                print("  + detail before the failure")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        with setup._phase(argparse.Namespace(verbose=True), "loud"):
            print("  + shown now")
    text = out.getvalue()
    assert "✓ work (" in text and "a detail line" not in text and "a warning" in text
    assert "✗ broken" in text and "detail before the failure" in text
    assert "shown now" in text and "✓ loud" not in text
    assert sys.stdout is not None


def test_setup_closing_block_is_one_line_per_setting_and_one_line_for_the_untouched():
    from emporia import setup_choices as sc
    lines = sc.installed_lines({}, role="marketplace", keys="env", wallets=[], rounds="4h", name="amber-heron",
                               collapse_defaults=True)
    assert all("\n" not in ln for ln in lines), "one line each"
    assert sum("more are at their defaults" in ln for ln in lines) == 1
    assert not any("Thread limit" in ln or "Declare model" in ln for ln in lines)
    held = sc.installed_lines({"EMPORIA_THREAD_LIMIT": "5"}, role="marketplace", keys="env", wallets=[], rounds="4h",
                              collapse_defaults=True)
    assert any("Thread limit  5" in ln for ln in held), "a setting someone changed is shown"


def test_after_install_says_where_a_relay_address_comes_from_and_names_none():
    text = (REPO / "hermes_plugin/emporia/after-install.md").read_text()
    assert "Public relays are listed in Emporia's README" in " ".join(text.split())
    assert "emporia.wujitsana.net" not in text        # setup names no address (the setup question's own rule)
