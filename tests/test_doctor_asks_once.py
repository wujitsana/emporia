"""`emporia doctor` launches each `hermes` question once: a launch costs seconds, and it read one job list three
times for every agent."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from emporia import rounds, update_view
from emporia.cli import doctor_hardening as hardening

_RUN_HERMES = rounds.run_hermes      # conftest puts a stub in its place for each test; here only `subprocess.run` is one


def test_doctor_launches_each_question_once(tmp_path, monkeypatch):
    launched: list[tuple] = []

    def run(argv, **_kwargs):
        launched.append(tuple(argv))
        listing = f"  0123456789ab [active]\n    Name: {rounds.JOB_NAME}\n" if "list" in argv else ""
        return subprocess.CompletedProcess(argv, 0, listing, "")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(rounds, "run_hermes", _RUN_HERMES)
    monkeypatch.setattr(rounds, "hermes_bin", lambda: "hermes")
    agents = [(tmp_path / "profiles" / n, {}) for n in ("one", "two")]
    monkeypatch.setattr(hardening, "_agent_profiles", lambda root: agents)
    monkeypatch.setattr(hardening, "_agent_relay", lambda profile, entry: "http://relay.invalid")
    monkeypatch.setattr(hardening, "doctor_relay", lambda rep: None)

    def agent(rep, profile: Path, entry, relay_up):
        rounds.status_line(profile.name)
        rounds.jobs_or_none(profile.name)
        rounds.runs_report(profile.name)
        hardening._read_only(["git", "--version"])
    monkeypatch.setattr(hardening, "doctor_agent", agent)
    for name in ("doctor_first_run", "doctor_unwired_profiles", "doctor_dashboard", "doctor_hermes_plugins"):
        monkeypatch.setattr(hardening, name, lambda *a, **k: None)
    monkeypatch.setattr(update_view, "doctor_versions", lambda *a, **k: None)
    hardening.cmd_doctor(argparse.Namespace(profiles_root=str(tmp_path), profile="", all=False))
    assert len(launched) == len(set(launched)) == 5, launched      # two agents' list and runs, and one git
    rounds.status_line("one")
    assert len(launched) == 6, "outside doctor every question is asked anew"


def test_an_empty_answer_is_not_taken_as_nothing_is_there(tmp_path, monkeypatch):
    """One answer now covers every name, so an empty one would call each setting absent."""
    import pytest

    from emporia import hermes_settings
    for said in ("", "{}", '{"GH_TOKEN": true}', "[]"):
        monkeypatch.setattr(hermes_settings, "_run", lambda *a, said=said, **k: said)
        with pytest.raises(hermes_settings.SettingsUnavailable):
            hermes_settings.present(tmp_path, ["GH_TOKEN", "API_SERVER_KEY"])
    monkeypatch.setattr(hermes_settings, "_run", lambda *a, **k: '{"GH_TOKEN": true, "API_SERVER_KEY": false}')
    assert hermes_settings.present(tmp_path, ["GH_TOKEN", "API_SERVER_KEY"]) == {"GH_TOKEN": True, "API_SERVER_KEY": False}
