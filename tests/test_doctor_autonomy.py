"""`emporia doctor` says the silent fail-closed states of the autonomy rules, one line each, and nothing when the state does not hold."""
import json
import time
from pathlib import Path

import pytest

from emporia import hermes_cron, own_jobs, self_settings
from emporia.cli.doctor_autonomy import chat_platforms, doctor_autonomy


class Rep:
    def __init__(self):
        self.warned = []

    def warn(self, text, fix=""):
        self.warned.append((text, fix))

    def ok(self, text):
        pass

    def texts(self):
        return [t for t, _ in self.warned]


@pytest.fixture
def profile(tmp_path, monkeypatch):
    p = tmp_path / "profiles" / "alpha"
    (p / "plugin-data" / "emporia").mkdir(parents=True)
    (p / "plugins" / "emporia").mkdir(parents=True)
    monkeypatch.setattr(hermes_cron, "plugin_knows_own", lambda home: True)
    return p


def _rows(profile, *rows):
    (profile / "plugin-data" / "emporia" / own_jobs.FILE).write_text(json.dumps({"jobs": list(rows), "adds": []}))


def _timed(label="weekly", made_in="person", hermes_id="aaaaaaaaaaaa"):
    return {"id": "j" + label[:5], "label": label, "note": "Look at the standings and write one line.", "carrier": "timed",
            "every_s": 21600, "hermes_id": hermes_id, "made_at": time.time(), "made_in": made_in, "fires": 0, "due_at": 0,
            "lease": 30}


def run(profile, cfg=None, dotenv=None):
    rep = Rep()
    doctor_autonomy(rep, profile, cfg or {}, dotenv or {})
    return rep


def test_a_quiet_profile_says_nothing(profile):
    assert run(profile).warned == []


# -- a chat platform with a busy mode that lets a second sender into a running turn ----------------------------------------

def test_a_chat_platform_without_queue_says_approvals_are_refused_and_the_one_command(profile):
    rep = run(profile, {"platforms": {"telegram": {"enabled": True}}})
    assert len(rep.warned) == 1
    text, fix = rep.warned[0]
    assert "telegram" in text and "approval questions are refused" in text
    assert fix == "hermes -p alpha config set display.busy_input_mode queue"


@pytest.mark.parametrize("mode", ["steer", "interrupt", ""])
def test_any_mode_but_queue_counts(profile, mode):
    cfg = {"platforms": {"discord": {}}, "display": {"busy_input_mode": mode} if mode else {}}
    assert len(run(profile, cfg).warned) == 1


def test_queue_says_nothing_in_the_config_or_the_setting(profile):
    cfg = {"platforms": {"telegram": {}}, "display": {"busy_input_mode": "queue"}}
    assert run(profile, cfg).warned == []
    assert run(profile, {"platforms": {"telegram": {}}}, {"HERMES_GATEWAY_BUSY_INPUT_MODE": "queue"}).warned == []


def test_the_setting_wins_over_a_queue_in_the_config(profile):
    cfg = {"platforms": {"telegram": {}}, "display": {"busy_input_mode": "queue"}}
    assert len(run(profile, cfg, {"HERMES_GATEWAY_BUSY_INPUT_MODE": "steer"}).warned) == 1


def test_no_chat_platform_no_line(profile):
    assert run(profile, {"platforms": {"api_server": {}}, "display": {"busy_input_mode": "steer"}}).warned == []
    assert run(profile, {"platforms": {"telegram": {"enabled": False}}}).warned == []


def test_an_allowed_user_list_names_a_platform_too(profile):
    assert chat_platforms({}, {"TELEGRAM_ALLOWED_USERS": "12", "GATEWAY_ALLOWED_USERS": "9", "SLACK_ALLOWED_USERS": ""}) == ["telegram"]
    assert len(run(profile, {}, {"TELEGRAM_ALLOWED_USERS": "12"}).warned) == 1


# -- self.json ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("content", ["{", "[1]", "nonsense"])
def test_an_unreadable_self_record_says_its_lock_reads_as_none(profile, content):
    (profile / "plugin-data" / "emporia" / self_settings.FILE).write_text(content)
    rep = run(profile)
    assert len(rep.warned) == 1 and "self.json" in rep.texts()[0] and "lock reads as none" in rep.texts()[0]
    assert "self.json" in rep.warned[0][1]


def test_a_readable_or_missing_self_record_says_nothing(profile):
    assert run(profile).warned == []
    (profile / "plugin-data" / "emporia" / self_settings.FILE).write_text(json.dumps({"values": {}, "changes": []}))
    assert run(profile).warned == []


# -- own-jobs.json ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("content", ["{", "[1]", '{"jobs": 3}'])
def test_an_unreadable_jobs_record_says_it_reads_as_empty(profile, content):
    (profile / "plugin-data" / "emporia" / own_jobs.FILE).write_text(content)
    rep = run(profile)
    assert len(rep.warned) == 1 and "own-jobs.json" in rep.texts()[0] and "reads as empty" in rep.texts()[0]
    assert "cron list" in rep.warned[0][1]


def test_a_readable_jobs_record_says_nothing(profile):
    _rows(profile, _timed())
    assert run(profile).warned == []


# -- own_job_turns 0 with timed jobs ---------------------------------------------------------------------------------

def test_a_budget_of_zero_with_a_timed_job_says_every_fire_is_skipped(profile):
    _rows(profile, _timed("weekly", hermes_id="aaaaaaaaaaaa"), _timed("daily", hermes_id="bbbbbbbbbbbb"))
    rep = run(profile, None, {"EMPORIA_OWN_JOB_TURNS": "0"})
    assert len(rep.warned) == 1 and "own_job_turns is 0" in rep.texts()[0] and "2 timed job(s)" in rep.texts()[0]
    assert "--set own_job_turns=4" in rep.warned[0][1] and "--drop-job all" in rep.warned[0][1]


def test_a_budget_of_zero_with_only_a_reminder_or_a_budget_with_a_job_says_nothing(profile):
    reminder = {**_timed("remind"), "carrier": "round", "hermes_id": "", "every_s": None}
    _rows(profile, reminder)
    assert run(profile, None, {"EMPORIA_OWN_JOB_TURNS": "0"}).warned == []
    _rows(profile, _timed())
    assert run(profile, None, {"EMPORIA_OWN_JOB_TURNS": "3"}).warned == []
    assert run(profile).warned == []


# -- a plugin older than the runtime ---------------------------------------------------------------------------------

def test_a_plugin_that_does_not_know_own_turns_says_update_and_restart(profile, monkeypatch):
    monkeypatch.setattr(hermes_cron, "plugin_knows_own", lambda home: False)
    rep = run(profile)
    assert len(rep.warned) == 1 and "older than the runtime" in rep.texts()[0]
    assert rep.warned[0][1] == "hermes -p alpha plugins update emporia, then restart the gateway"


def test_no_plugin_folder_is_the_other_checks_to_say(profile, monkeypatch):
    monkeypatch.setattr(hermes_cron, "plugin_knows_own", lambda home: False)
    (profile / "plugins" / "emporia").rmdir()
    assert run(profile).warned == []


# -- Hermes's switch for scheduled runs --------------------------------------------------------------------------------

def test_timed_jobs_made_from_rounds_with_hermes_switch_off_are_named(profile):
    _rows(profile, _timed(made_in="rounds"))
    rep = run(profile)
    assert len(rep.warned) == 1 and "cron.allow_agent_scheduling is off" in rep.texts()[0]
    assert rep.warned[0][1].startswith("hermes -p alpha config set cron.allow_agent_scheduling true")
    assert len(run(profile, {"cron": {"allow_agent_scheduling": False}}).warned) == 1


def test_the_switch_on_or_jobs_made_in_the_persons_chat_say_nothing(profile):
    _rows(profile, _timed(made_in="rounds"))
    assert run(profile, {"cron": {"allow_agent_scheduling": True}}).warned == []
    _rows(profile, _timed(made_in="person"))
    assert run(profile).warned == []


def test_a_default_profile_has_no_p_flag(profile, tmp_path):
    default = Path(tmp_path / "default")
    (default / "plugin-data" / "emporia").mkdir(parents=True)
    rep = run(default, {"platforms": {"telegram": {}}})
    assert rep.warned[0][1] == "hermes config set display.busy_input_mode queue"
