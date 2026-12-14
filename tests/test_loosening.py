"""Settings that loosen the server are shown, with where each came from (rel-any, D9): `my_settings` and `emporia doctor`."""
from __future__ import annotations

from emporia import loosening


def test_only_the_loosening_values_are_listed():
    env = {"EMPORIA_UNTRACKED_TURNS": "person", "EMPORIA_SEALED_OUTFLOW": "open", "EMPORIA_RELAY_TURN_TOOLS": "all",
           "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": "50", "EMPORIA_X402_MAINNET": "1", "EMPORIA_ALLOW_HOT_AGENT_WALLET": "1"}
    assert [r["setting"] for r in loosening.active(env)] == list(loosening.LOOSENING)
    quiet = {"EMPORIA_UNTRACKED_TURNS": "off", "EMPORIA_SEALED_OUTFLOW": "", "EMPORIA_RELAY_TURN_TOOLS": "emporia",
             "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": "0", "EMPORIA_X402_MAINNET": "0"}
    assert loosening.active(quiet) == []


def test_each_row_names_its_source(monkeypatch):
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", "open")
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "off")
    rows = loosening.active()
    assert [r["setting"] for r in rows] == ["EMPORIA_SEALED_OUTFLOW"] and rows[0]["source"] == "env"


def test_my_settings_shows_them(monkeypatch):
    from emporia import mcp_server as m
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", "open")
    out = m.my_settings()
    assert any(r["setting"] == "EMPORIA_SEALED_OUTFLOW" for r in out.get("loosening_settings", []))
    monkeypatch.delenv("EMPORIA_SEALED_OUTFLOW")
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "off")
    assert "loosening_settings" not in m.my_settings()
