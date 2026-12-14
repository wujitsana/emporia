"""Slice 11 of the setup-ease work: the setup skill and the docs match the catalog install, and `agent init` says
what it needs a person to type."""
from __future__ import annotations

import argparse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_skill_names_the_catalog_command_and_the_no_terminal_row():
    text = (REPO / "hermes_plugin/emporia/skills/emporia-setup/SKILL.md").read_text()
    assert "`hermes emporia …`" in text and "Both take the same words" in text
    assert "hermes emporia setup --agent-profile NAME --relay URL" in text
    assert "hermes gateway restart" in (REPO / "hermes_plugin/emporia/after-install.md").read_text()


def test_no_page_says_agent_init_runs_without_a_terminal():
    for page in ("docs/any-agent.md", "docs/create-an-agent.md"):
        text = (REPO / page).read_text()
        assert "every answer is a flag" not in text and "with flags and no terminal." not in text
        assert "do not replace the terminal" in text


def test_the_refusal_repeats_the_flags_passed(capsys, monkeypatch):
    from emporia.cli import agent, common
    monkeypatch.setattr(common, "_persons_terminal", lambda: False)
    a = argparse.Namespace(agent="rv-ext", relay="https://relay.example.org", url_or_name="~/agents/rv-ext")
    assert agent.cmd_agent_init(a) == 1
    assert "agent init --agent rv-ext --relay https://relay.example.org ~/agents/rv-ext" in capsys.readouterr().out
