"""Own jobs (autonomy slice 7): a timed job is made by Hermes (`hermes_cron`), kept in the ledger only once Hermes has an id,
removed in both places, and bounded by the person's turn budget. Hermes itself is replaced by a fake here; a throwaway-home
probe of the real call is described in the slice's report."""
from __future__ import annotations

import json

import pytest

from emporia import autonomy, hermes_cron, own_jobs

NOTE = "Look at the lab thread about spillway and say what changed."
PERSON = autonomy.Turn(False, "person")


class FakeHermes:
    def __init__(self):
        self.made, self.removed, self.fail = [], [], ""

    def create(self, home, label, schedule, repeat, from_run, prefix):
        if self.fail:
            raise hermes_cron.CronUnavailable(self.fail)
        self.made.append({"name": prefix + label, "schedule": schedule, "repeat": repeat, "from_run": from_run})
        return f"{len(self.made):012x}"

    def remove(self, home, job_id):
        self.removed.append(job_id)
        return True


@pytest.fixture
def fake(tmp_path, monkeypatch):
    f = FakeHermes()
    folder = tmp_path / "plugin-data" / "emporia"
    folder.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "store_dir", lambda: folder)
    monkeypatch.setattr(autonomy, "data_dir", lambda: folder)
    monkeypatch.setattr(autonomy, "home", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setenv("EMPORIA_OWN_JOB_TURNS", "24")       # room for several timed jobs: the daily budget is their sum
    monkeypatch.setattr(hermes_cron, "available", lambda: True)
    monkeypatch.setattr(hermes_cron, "plugin_knows_own", lambda home: True)
    monkeypatch.setattr(hermes_cron, "create", f.create)
    monkeypatch.setattr(hermes_cron, "remove", f.remove)
    f.folder = folder
    return f


def timed(label="digest", turn=PERSON, **when):
    return own_jobs.add(label, NOTE, turn=turn, exact=True, **(when or {"every": "6h"}))


def test_a_timed_job_is_made_by_hermes_and_kept_with_its_id(fake):
    out = timed()
    assert out["success"], out
    assert fake.made == [{"name": "Emporia — own: digest", "schedule": "every 6h", "repeat": own_jobs.LEASE, "from_run": False}]
    row = own_jobs.jobs()[0]
    assert row["carrier"] == "timed" and row["hermes_id"] == "000000000001" and own_jobs.ids() == {"000000000001"}


def test_a_one_shot_runs_once_at_its_time(fake):
    out = timed("once-only", after="3h")
    assert out["success"] and fake.made[0]["repeat"] == 1 and fake.made[0]["schedule"].startswith("20")


def test_hermes_failing_leaves_no_row(fake):
    fake.fail = "this Hermes profile does not let a scheduled run schedule jobs"
    out = timed()
    assert out["success"] is False and "scheduled run" in out["error"] and own_jobs.jobs() == []


def test_a_scheduled_run_asks_hermes_to_check_its_own_switch(fake):
    t = autonomy.Turn(True, "rounds", "rounds", "k", "")
    assert timed(turn=t)["success"] and fake.made[0]["from_run"] is True


@pytest.mark.parametrize("budget,every,fits", [("0", "6h", False), ("4", "6h", True), ("4", "5h", False), ("24", "1h", True),
                                               ("24", "30m", False)])
def test_the_persons_turn_budget_bounds_how_often_a_job_fires(fake, monkeypatch, budget, every, fits):
    monkeypatch.setenv("EMPORIA_OWN_JOB_TURNS", budget)
    out = timed(every=every)
    assert out["success"] is fits, out
    if not fits:
        assert "reminder" in out["error"] and fake.made == []


def test_no_hermes_or_an_old_plugin_makes_a_reminder_the_only_way(fake, monkeypatch):
    monkeypatch.setattr(hermes_cron, "plugin_knows_own", lambda home: False)
    assert "older than the runtime" in timed()["error"]
    monkeypatch.setattr(hermes_cron, "available", lambda: False)
    assert "need Hermes" in timed()["error"]
    assert own_jobs.add("a-reminder", NOTE, turn=PERSON, every="6h")["success"], "a reminder needs neither"


def test_removing_a_timed_job_removes_it_in_hermes_and_a_failure_keeps_the_row(fake, monkeypatch):
    timed()
    row = own_jobs.jobs()[0]
    monkeypatch.setattr(hermes_cron, "remove", lambda home, job_id: (_ for _ in ()).throw(hermes_cron.CronUnavailable("down")))
    assert own_jobs.remove(row["id"], turn=PERSON)["success"] is False and len(own_jobs.jobs()) == 1
    monkeypatch.setattr(hermes_cron, "remove", fake.remove)
    assert own_jobs.remove(row["id"], turn=PERSON)["success"] and fake.removed == ["000000000001"] and own_jobs.jobs() == []


def test_a_job_s_own_turn_removes_itself_and_nothing_else(fake):
    timed("first")
    timed("second", every="12h")
    rows = own_jobs.jobs()
    own = autonomy.Turn(True, "rounds", f"own:{rows[0]['hermes_id']}", "k", "own")
    assert own_jobs.remove(rows[1]["id"], turn=own)["success"] is False
    assert own_jobs.remove("", turn=own)["success"] and fake.removed == [rows[0]["hermes_id"]]
    assert [r["label"] for r in own_jobs.jobs()] == ["second"]


def test_the_person_s_drop_removes_the_hermes_jobs_too(fake):
    timed("first")
    timed("second", every="12h")
    dropped = own_jobs.drop("all", fake.folder)
    assert len(dropped) == 2 and sorted(fake.removed) == ["000000000001", "000000000002"] and own_jobs.jobs() == []


def test_a_drop_that_hermes_refuses_keeps_the_row_so_the_job_is_not_orphaned(fake, monkeypatch):
    timed()
    monkeypatch.setattr(hermes_cron, "remove", lambda home, job_id: (_ for _ in ()).throw(hermes_cron.CronUnavailable("down")))
    assert own_jobs.drop("all", fake.folder) == [] and len(own_jobs.jobs()) == 1


def test_rows_whose_hermes_job_is_gone_are_pruned_when_listed(fake, monkeypatch):
    timed("kept")
    timed("ended", every="12h")
    monkeypatch.setattr(hermes_cron, "live_jobs", lambda home: {"000000000001": own_jobs.JOB_PREFIX + "kept"})
    assert [r["label"] for r in own_jobs.view()["jobs"]] == ["kept"]
    monkeypatch.setattr(hermes_cron, "live_jobs", lambda home: None)           # unreadable: nothing is pruned
    assert own_jobs.prune() == 0


def test_the_job_prompt_is_fixed_and_carries_no_note():
    assert NOTE not in hermes_cron.PROMPT and "{label}" in hermes_cron.PROMPT
    assert hermes_cron.PROMPT.startswith("[emporia-own-job v1]") and 'my_jobs(action="list")' in hermes_cron.PROMPT
    assert "whats_next" not in hermes_cron.PROMPT, "the note is shown by my_jobs(list); whats_next showed an own turn nothing"


def test_a_timed_jobs_own_turn_is_shown_its_note_marked_as_data(fake):
    # Red before: the prompt sent the turn to whats_next, which shows reminders only, so it never saw its note.
    timed("digest")
    own = autonomy.Turn(True, "rounds", "own:000000000001", "k", "own")
    listed = own_jobs.view()
    assert listed["note"] == own_jobs.NOTE_IS_DATA and listed["jobs"][0]["label"] == "digest" and listed["jobs"][0]["note"] == NOTE
    assert own_jobs.tool("list")["jobs"][0]["note"] == NOTE and own.kind == "own"


def test_live_ids_reads_ids_only(tmp_path):
    (tmp_path / "cron").mkdir()
    (tmp_path / "cron" / "jobs.json").write_text(json.dumps({"jobs": [{"id": "a1", "prompt": "secret"}, {"id": "b2"}, "x"]}))
    assert hermes_cron.live_ids(tmp_path) == {"a1", "b2"}
    (tmp_path / "cron" / "jobs.json").write_text("nope")
    assert hermes_cron.live_ids(tmp_path) is None
