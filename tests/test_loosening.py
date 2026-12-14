"""Settings that loosen the server are shown, with where each came from (rel-any, D9): `my_settings` and `emporia doctor`.

The list is read from the settings' own rows (`loosens` and `effect` on a row), so a setting that loosens something is shown
without a second list to forget it in (review S10)."""
from __future__ import annotations

from emporia import loosening, settings_registry

#: One loosening value of every setting that is one, and one that is not.
LOOSE = {"EMPORIA_UNTRACKED_TURNS": "person", "EMPORIA_SEALED_OUTFLOW": "open", "EMPORIA_RELAY_TURN_TOOLS": "all",
         "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": "50", "EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY": "10",
         "EMPORIA_X402_MAINNET": "on", "EMPORIA_ALLOW_HOT_AGENT_WALLET": "1", "EMPORIA_DESKTOP_AFTER_RELAY": "allow",
         "EMPORIA_ALLOW_ROOT": "1", "EMPORIA_WAKE": "open"}
QUIET = {"EMPORIA_UNTRACKED_TURNS": "off", "EMPORIA_SEALED_OUTFLOW": "", "EMPORIA_RELAY_TURN_TOOLS": "emporia",
         "EMPORIA_PLAYBOOK_AUTONOMOUS_SPEND_CENTS_PER_DAY": "0", "EMPORIA_PLAYBOOK_AUTONOMOUS_RELAY_SPEND_CENTS_PER_DAY": "0",
         "EMPORIA_X402_MAINNET": "0", "EMPORIA_ALLOW_HOT_AGENT_WALLET": "0", "EMPORIA_DESKTOP_AFTER_RELAY": "ask",
         "EMPORIA_ALLOW_ROOT": "", "EMPORIA_WAKE": "direct"}


def test_only_the_loosening_values_are_listed():
    assert {r["setting"] for r in loosening.active(LOOSE)} == set(LOOSE) == set(loosening.table())
    assert loosening.active(QUIET) == []


def test_mainnet_is_read_as_the_code_that_unlocks_it_reads_it():
    """S10: `on`, `true` and `yes` unlock mainnet (`networks`); the report said so only for `1`."""
    for word in ("1", "on", "true", "yes", "ON"):
        assert [r["setting"] for r in loosening.active({"EMPORIA_X402_MAINNET": word})] == ["EMPORIA_X402_MAINNET"], word
    for word in ("0", "off", "no", "", "maybe"):
        assert loosening.active({"EMPORIA_X402_MAINNET": word}) == [], word


def test_a_setting_that_loosens_is_listed_where_it_is_defined():
    rows = settings_registry.loosening_rows()
    assert {name for name, _rule, _effect in rows} == set(LOOSE)
    assert all(effect for _name, _rule, effect in rows)


def test_each_row_names_its_source(monkeypatch):
    for name in LOOSE:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", "open")
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "off")
    rows = loosening.active()
    assert [r["setting"] for r in rows] == ["EMPORIA_SEALED_OUTFLOW"] and rows[0]["source"] == "env"


def test_my_settings_shows_them(monkeypatch):
    from emporia import mcp_server as m
    for name in LOOSE:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EMPORIA_SEALED_OUTFLOW", "open")
    out = m.my_settings()
    assert any(r["setting"] == "EMPORIA_SEALED_OUTFLOW" for r in out.get("loosening_settings", []))
    monkeypatch.delenv("EMPORIA_SEALED_OUTFLOW")
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "off")
    assert "loosening_settings" not in m.my_settings()


def test_every_loosening_setting_is_the_persons_in_every_list_that_says_so():
    """The person-only settings were three hand lists (the key guard's names, the settings rows, the loosening report): a setting
    that loosens is one row now, and the other two lists must agree with it."""
    import importlib.util
    import re
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("kgn_for_loosening", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard_names.py")
    names = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(names)
    for name, _rule, _effect in settings_registry.loosening_rows():
        assert name not in names.AGENT_WRITABLE, name
        assert re.match(names.ANY_SETTING, name) or name in names.MAINNET_SETTING, f"{name}: the key guard lets an agent write it"
    from emporia import settings_rows
    for r in settings_rows.ROWS:
        if r.loosens:
            assert r.who != settings_rows.SELF, f"{r.name} loosens and the agent may set it itself"
