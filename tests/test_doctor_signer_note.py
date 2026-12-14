"""`emporia doctor` tells an agent that runs with no one at the keyboard, and has no signer, where its keys are: one
informational line (never a warning, never a failure, no question), and nothing when a signer is set or nothing runs
unattended."""
import json
import time

import pytest

from emporia import own_jobs
from emporia.cli.common import Report
from emporia.cli.doctor_autonomy import doctor_signer_note


class Rep:
    def __init__(self):
        self.noted, self.warned, self.failed = [], [], []

    def note(self, text, fix=""):
        self.noted.append(text)

    def warn(self, text, fix=""):
        self.warned.append(text)

    def fail(self, text, fix=""):
        self.failed.append(text)

    def ok(self, text):
        pass


@pytest.fixture
def profile(tmp_path):
    p = tmp_path / "profiles" / "alpha"
    (p / "plugin-data" / "emporia").mkdir(parents=True)
    return p


def _timed(profile):
    row = {"id": "jweek", "label": "weekly", "note": "Look at the standings.", "carrier": "timed", "every_s": 21600,
           "hermes_id": "aaaaaaaaaaaa", "made_at": time.time(), "made_in": "person", "fires": 0, "due_at": 0, "lease": 30}
    (profile / "plugin-data" / "emporia" / own_jobs.FILE).write_text(json.dumps({"jobs": [row], "adds": []}))


def run(profile, wake="closed", rounds="off", dotenv=None):
    rep = Rep()
    doctor_signer_note(rep, profile, dotenv or {}, wake, rounds)
    return rep


def test_a_waking_agent_without_a_signer_gets_one_plain_note_and_nothing_more(profile):
    rep = run(profile, wake="direct")
    assert len(rep.noted) == 1 and rep.warned == [] and rep.failed == []
    text = rep.noted[0]
    assert "wake direct" in text and "keys are in this profile's folder" in text
    assert "separate signer keeps them out of reach of the agent's own code" in text
    assert "docs/agent-security-setup.md" in text and "Optional on testnet" in text


def test_rounds_and_timed_jobs_count_as_running_unattended(profile):
    assert "rounds" in run(profile, rounds="on, every 6h").noted[0]
    _timed(profile)
    assert "its own timed jobs" in run(profile).noted[0]
    assert run(profile, dotenv={"EMPORIA_OWN_JOB_TURNS": "0"}).noted == [], "reminders only: no model turn"


def test_a_closed_quiet_agent_gets_no_note(profile):
    assert run(profile, wake="closed", rounds="off").noted == []
    assert run(profile, wake="closed", rounds="paused (every 6h)").noted == []


def test_a_signer_set_says_nothing(profile):
    assert run(profile, wake="open", rounds="on", dotenv={"EMPORIA_SIGNER_URL": "http://127.0.0.1:8790"}).noted == []


def test_the_note_is_not_a_warning_or_a_failure_in_the_real_report(profile, capsys):
    rep = Report(compact=True)
    rep.section("Wake")
    doctor_signer_note(rep, profile, {}, "direct", "off")
    rep.flush()
    out = capsys.readouterr().out
    assert "no one at the keyboard" in out and "!" not in out and "✗" not in out and rep.failed is False
