"""Review 12-20, A4: a job Hermes still holds under the own name with no row in the ledger counts toward the most an
agent holds, and its label is not handed out again (Hermes would return the old job as stored: its schedule, not the new one's)."""
from __future__ import annotations

from emporia import own_jobs
from tests.test_own_jobs_reconcile import NOTE, PERSON, PREFIX, fake, timed  # noqa: F401  (the fixture)


def test_a4_a_label_an_untracked_job_holds_is_not_reused(fake):  # noqa: F811
    fake.jobs["aaaaaaaaaaaa"] = PREFIX + "digest"          # its row was lost; Hermes still runs it
    fake.write()
    out = timed("digest", every="2d")
    assert out["success"] is False and "already hold one called digest" in out["error"]
    assert list(fake.jobs) == ["aaaaaaaaaaaa"], "no second job, and the old one is untouched"
    reminder = own_jobs.add("digest", NOTE, turn=PERSON, every="2d")
    assert reminder["success"] is False
    assert timed("other", every="2d")["success"] is True
    assert own_jobs.drop("aaaaaaaaaaaa", fake.folder)       # dropped, the label is free again
    assert timed("digest", every="2d")["success"] is True


def test_a4_untracked_jobs_count_toward_the_most_there_is(fake):  # noqa: F811
    for i in range(own_jobs.MAX_OWN_JOBS):
        fake.jobs[f"{i:012x}"] = f"{PREFIX}ghost-{i}"
    fake.write()
    out = own_jobs.add("one-more", NOTE, turn=PERSON, every="2d")
    assert out["success"] is False and "the most there is" in out["error"] and "ghost-0" in out["error"]
