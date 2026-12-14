"""Catalog rule 12: a timed own job made from ANY scheduled run, a person-marked job's turn included, needs Hermes's own
`cron.allow_agent_scheduling` (review B-4)."""
from __future__ import annotations

import json

import pytest

from emporia import autonomy, hermes_cron, own_jobs
from tests.helpers.plugin import load_plugin_module

NOTE = "Look at the lab thread about spillway and say what changed."


@pytest.fixture
def made(tmp_path, monkeypatch):
    seen = []
    folder = tmp_path / "plugin-data" / "emporia"
    folder.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "store_dir", lambda: folder)
    monkeypatch.setattr(autonomy, "data_dir", lambda: folder)
    monkeypatch.setattr(autonomy, "home", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setenv("EMPORIA_OWN_JOB_TURNS", "24")
    monkeypatch.setattr(hermes_cron, "available", lambda: True)
    monkeypatch.setattr(hermes_cron, "plugin_knows_own", lambda home: True)
    monkeypatch.setattr(hermes_cron, "create", lambda home, label, sched, rep, from_run, prefix: seen.append(from_run) or "a" * 12)
    return seen, folder


def _run_hook(monkeypatch, folder, platform, session, marked=False):
    rt = load_plugin_module("relay_turn")
    monkeypatch.setattr(rt, "data_dir", lambda home=None: folder)
    if marked:
        (folder / "person-jobs.json").write_text(json.dumps(["jobx"]))
    rt.pre_llm_call(platform=platform, session_id=session, user_message="chores")
    return json.loads((folder / "autonomy.json").read_text())["turns"][session]


def test_a_person_marked_job_s_turn_is_the_persons_and_still_a_scheduled_run(made, monkeypatch):
    # Red before: the entry carried no `scheduled` fact, the turn was not autonomous, and `add` skipped the switch.
    seen, folder = made
    entry = _run_hook(monkeypatch, folder, "cron", "cron_jobx_20261214_090000", marked=True)
    assert entry["origin"] == "person" and entry["scheduled"] is True
    turn = autonomy.current()
    assert turn.autonomous is False and turn.scheduled is True
    assert own_jobs.add("digest", NOTE, every="6h", exact=True, turn=turn)["success"]
    assert seen == [True], "Hermes's switch is asked for this scheduled run"


def test_a_person_in_the_cli_is_not_a_scheduled_run(made, monkeypatch):
    seen, folder = made
    entry = _run_hook(monkeypatch, folder, "cli", "s1")
    assert "scheduled" not in entry
    turn = autonomy.current()
    assert turn.scheduled is False
    assert own_jobs.add("digest", NOTE, every="6h", exact=True, turn=turn)["success"] and seen == [False]
