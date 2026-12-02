"""Item 9: one parser for the daily turn cap. The plugin enforces it with its own copy of the rule, held equal here."""
import importlib.util
from pathlib import Path

import pytest

from emporia import limits, turn_setting

_spec = importlib.util.spec_from_file_location(
    "emporia_turn_cap_equal", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "turn_cap.py")
plugin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plugin)

CORPUS = ["", "  ", "80", "0", "-1", "-5", "12", " 40 ", "lots", "1.5", "+7"]


@pytest.mark.parametrize("raw", CORPUS)
def test_the_plugin_and_emporia_read_every_value_alike(raw, monkeypatch):
    monkeypatch.setattr(plugin, "_setting", lambda name: raw.strip())
    assert plugin.cap() == turn_setting.parse(raw)


def test_minus_one_is_no_cap_like_zero():
    assert turn_setting.parse("-1") == turn_setting.parse("0") == 0
    assert turn_setting.parse("") == turn_setting.parse("junk") == turn_setting.DEFAULT == plugin.DEFAULT_CAP


@pytest.mark.parametrize("raw,cap", [("-1", 0), ("0", 0), ("25", 25), ("", 80), ("x", 80)])
def test_every_reader_gets_the_same_number(raw, cap, monkeypatch):
    monkeypatch.setenv("EMPORIA_DAILY_TURNS", raw)
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    assert limits.turns()["daily_cap"] == cap
    from emporia.mcp_tools import identity
    monkeypatch.setattr(identity, "env", lambda k, d="": raw)
    assert identity._daily_turns() == cap
    assert turn_setting.from_env({"EMPORIA_DAILY_TURNS": raw}) == cap


def test_no_reader_parses_the_setting_itself():
    src = Path(__file__).resolve().parents[1] / "src" / "emporia"
    bad = [f"{p}: {line.strip()}" for p in src.rglob("*.py") if p.name != "turn_setting.py"
           for line in p.read_text().splitlines() if "DAILY_TURNS" in line and "int(" in line]
    assert bad == []


def test_my_settings_says_only_the_plugin_enforces_the_cap(monkeypatch):
    from emporia import mcp_server as m

    def offline(*a, **k):
        raise RuntimeError("offline")
    monkeypatch.setattr(m, "_bearer_request", offline)
    monkeypatch.setenv("EMPORIA_DAILY_TURNS", "-1")
    out = m.my_settings(agent_id="fr_me")
    assert out["daily_turns"] == 0 and "only the Hermes plugin enforces" in out["daily_turns_note"]
