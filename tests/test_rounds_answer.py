"""Final 2.1.1 review S5: "off" at the always-asked rounds question turns an existing agent's rounds off, and Enter
keeps the agent's own cadence (never starts spending that was off)."""
import argparse

from emporia import rounds as R
from emporia.cli import template as T


def test_off_turns_an_existing_agents_rounds_off(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("EMPORIA_FEATURES=core\n")
    off = []
    monkeypatch.setattr(T, "_TTY", False)
    monkeypatch.setattr(T, "this_profile_name", lambda p: "shop")
    monkeypatch.setattr(R, "jobs_or_none", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 4h")])
    monkeypatch.setattr(R, "turn_off", lambda name, profile_dir=None: off.append(name) or "rounds off: the job is removed")
    args = argparse.Namespace(rounds="off", x_link="", template_key="")
    assert T._setup_optional(tmp_path, "shop", args, True) == ""
    assert off == ["shop"]


def test_no_answer_leaves_an_existing_agents_rounds_alone(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("EMPORIA_FEATURES=core\n")
    monkeypatch.setattr(T, "_TTY", False)
    monkeypatch.setattr(T, "this_profile_name", lambda p: "shop")
    monkeypatch.setattr(R, "jobs_or_none", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 4h")])
    monkeypatch.setattr(R, "turn_off", lambda *a, **k: (_ for _ in ()).throw(AssertionError("turned off unasked")))
    T._setup_optional(tmp_path, "shop", argparse.Namespace(rounds="", x_link="", template_key=""), True)


def test_the_current_cadence_is_what_enter_takes(monkeypatch, tmp_path):
    monkeypatch.setattr(T, "this_profile_name", lambda p: "shop")
    monkeypatch.setattr(R, "jobs", lambda name: [])
    assert T._current_rounds(tmp_path) == "off"
    monkeypatch.setattr(R, "jobs", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 480m")])
    assert T._current_rounds(tmp_path) == "8h"                       # as Hermes lists it (delta review S4)
    monkeypatch.setattr(R, "jobs", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 720m")])
    assert T._current_rounds(tmp_path) == "12h"
    monkeypatch.setattr(R, "jobs", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 90m")])
    assert T._current_rounds(tmp_path) is None                       # not a whole number of hours: the recommended one
    monkeypatch.setattr(R, "jobs", lambda name: [R.Job(id="j1", state="paused", name=R.JOB_NAME, schedule="every 240m")])
    assert T._current_rounds(tmp_path) == "off"                      # paused: Enter never resumes it (N5)
    monkeypatch.setattr(R, "jobs", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 8h")])
    assert T._current_rounds(tmp_path) == "8h"
    seen = {}
    monkeypatch.setattr(T, "choose", lambda q, options, default=0: seen.update(pick=options[default][0]) or options[default][0])
    monkeypatch.setattr(T, "heading", lambda *a, **k: None)
    assert T._ask_rounds("off") == "off" and seen["pick"] == "off"
    assert T._ask_rounds("8h") == "8h"
    assert T._ask_rounds(None) == "4h"                              # a new agent: the recommended cadence


def test_unticking_rounds_in_the_list_turns_an_existing_agents_rounds_off(tmp_path, monkeypatch):
    """11-29: rounds left unticked in the optional-features list removed nothing; it goes through `rounds off`."""
    (tmp_path / ".env").write_text("EMPORIA_FEATURES=core\n")
    off = []
    monkeypatch.setattr(T, "_TTY", True)
    monkeypatch.setattr(T, "heading", lambda *a, **k: None)
    monkeypatch.setattr(T, "choose_many", lambda q, items, default: {"models"})        # rounds not among the ticked
    monkeypatch.setattr(T, "this_profile_name", lambda p: "shop")
    monkeypatch.setattr(R, "jobs_or_none", lambda name: [R.Job(id="j1", state="active", name=R.JOB_NAME, schedule="every 4h")])
    monkeypatch.setattr(R, "turn_off", lambda name, profile_dir=None: off.append(name) or "rounds off: the job is removed")
    args = argparse.Namespace(rounds="", x_link="", template_key="")
    assert T._setup_optional(tmp_path, "shop", args, True) == ""
    assert off == ["shop"]
