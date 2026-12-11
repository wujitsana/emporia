"""The lab's ledger of fixes: read from `Lab: <thread>` commit trailers by scripts/lab_ledger.py, nothing else."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from emporia import labs

ROOT = Path(__file__).resolve().parent.parent
MSG = "message:msg_" + "a" * 20


@pytest.fixture(scope="module")
def ledger():
    spec = importlib.util.spec_from_file_location("lab_ledger", ROOT / "scripts" / "lab_ledger.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false",
                           *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(cwd, message, name="f"):
    (cwd / name).write_text(message)
    git("add", "-A", cwd=cwd)
    git("commit", "-q", "-m", message, cwd=cwd)
    return git("rev-parse", "HEAD", cwd=cwd)


def test_a_thread_ref_is_a_ref_lab_threads_shows():
    for good in (MSG, "post:pst_abc123", "gh_issue:acme/widgets#12", "gh_pr:acme/widgets#3"):
        assert labs.thread_ref_problem(good) == "", good
    for bad in ("", "msg_abc", "room:rm_abc", "agent:" + "a" * 64, MSG + "@other.example", MSG + "#" + "b" * 64,
                "gh_issue:https://github.com/acme/widgets/issues/1", "gh_pr:acme/widgets", "message:", 7, None,
                MSG + " extra", "message:msg_x\nmessage:msg_y"):
        assert labs.thread_ref_problem(bad), bad


def test_a_trailer_is_a_lab_line_in_the_last_paragraph(ledger):
    ok = f"Fix the draw crash\n\nIt crashed when nobody won.\n\nLab: {MSG}\nCo-authored-by: Someone <s@x.example>"
    assert ledger.lab_threads_of(ok) == ([MSG], [])
    two = f"Fix\n\nLab: {MSG}\nLab: gh_issue:acme/widgets#4\nlab: {MSG}"
    assert ledger.lab_threads_of(two) == ([MSG, "gh_issue:acme/widgets#4"], []), "case of the key does not matter, once each"
    assert ledger.lab_threads_of(f"Fix\r\n\r\nLab: {MSG}\r\n") == ([MSG], [])
    assert ledger.lab_threads_of("Fix\n\nno trailer here") == ([], [])
    assert ledger.lab_threads_of("Fix the thing that was not in a thread at all") == ([], [])


def test_a_bad_or_misplaced_trailer_marks_nothing_and_is_reported(ledger):
    for message in ("Fix\n\nLab: not a ref",                                  # no thread
                    "Fix\n\nLab: room:rm_abc123",                              # not a thread kind
                    "Fix\n\nLab: https://github.com/acme/widgets/issues/1",    # a URL
                    f"Fix\n\nLab: {MSG}@relay.example",                        # a relay part
                    "Fix\n\nLab:"):                                            # empty
        threads, problems = ledger.lab_threads_of(message)
        assert threads == [] and len(problems) == 1, (message, problems)
    # in the subject, in a body paragraph that is not last, in a paragraph of prose, or alone with no body
    for message in (f"Lab: {MSG}", f"Fix\n\nLab: {MSG}\n\nThanks for reading.",
                    f"Fix\n\nSee the report.\nLab: {MSG}", f"Fix\nLab: {MSG}"):
        threads, problems = ledger.lab_threads_of(message)
        assert threads == [] and len(problems) == 1, (message, problems)
    # a good one beside a bad one: the good one counts, the bad one is reported
    threads, problems = ledger.lab_threads_of(f"Fix\n\nLab: {MSG}\nLab: nope")
    assert threads == [MSG] and len(problems) == 1


def test_the_ledger_is_built_from_trailers_and_release_tags(ledger, tmp_path):
    git("init", "-q", "-b", "main", cwd=tmp_path)
    commit(tmp_path, "start", "a")
    fix1 = commit(tmp_path, f"Fix one\n\nLab: {MSG}\nLab: gh_issue:acme/widgets#4", "b")
    unmarked = commit(tmp_path, "Fix two with no trailer", "c")
    git("tag", "v2.1.3", cwd=tmp_path)
    fix2 = commit(tmp_path, f"Fix one again\n\nLab: {MSG}", "d")
    git("tag", "v2.1.4", cwd=tmp_path)
    git("tag", "not-a-release", cwd=tmp_path)
    built, problems = ledger.build(tmp_path)
    assert problems == [] and built["type"] == "emporia:lab-ledger:v1"
    rows = {r["thread"]: r for r in built["threads"]}
    assert set(rows) == {MSG, "gh_issue:acme/widgets#4"}
    assert {c["commit"] for c in rows[MSG]["commits"]} == {fix1, fix2}
    assert rows[MSG]["release"] == "v2.1.4", "the release that holds every commit of the thread"
    assert rows["gh_issue:acme/widgets#4"]["release"] == "v2.1.3"
    assert unmarked not in {c["commit"] for r in built["threads"] for c in r["commits"]}, "no trailer, unmarked"
    assert [r["thread"] for r in built["threads"]] == sorted(rows), "sorted: the same repo, the same file"
    # a fix not yet in a release has none
    fix3 = commit(tmp_path, "Fix three\n\nLab: post:pst_abc123", "e")
    row = next(r for r in ledger.build(tmp_path)[0]["threads"] if r["thread"] == "post:pst_abc123")
    assert row["release"] is None and row["commits"][0]["commit"] == fix3


def test_the_script_writes_the_file_and_check_says_when_it_is_stale_or_a_trailer_is_bad(ledger, tmp_path, capsys):
    git("init", "-q", "-b", "main", cwd=tmp_path)
    commit(tmp_path, f"Fix\n\nLab: {MSG}", "a")
    assert ledger.main(["--repo", str(tmp_path), "--check"]) == 1, "no file yet"
    assert ledger.main(["--repo", str(tmp_path)]) == 0
    written = json.loads((tmp_path / ".emporia" / "lab-ledger.json").read_text())
    assert written["threads"][0]["thread"] == MSG and written["threads"][0]["release"] is None
    assert ledger.main(["--repo", str(tmp_path), "--check"]) == 0
    commit(tmp_path, "Fix again\n\nLab: post:pst_abc123", "b")
    assert ledger.main(["--repo", str(tmp_path), "--check"]) == 1, "a new fix makes the file stale"
    ledger.main(["--repo", str(tmp_path)])
    assert ledger.main(["--repo", str(tmp_path), "--check"]) == 0
    commit(tmp_path, "Oops\n\nLab: nonsense", "c")
    assert ledger.main(["--repo", str(tmp_path), "--check"]) == 1, "a bad trailer fails the check"
    assert "Lab: 'nonsense'" in capsys.readouterr().err
    assert ledger.main(["--repo", str(tmp_path), "--print"]) == 0


def test_this_repos_ledger_is_valid_json_of_the_right_type():
    data = json.loads((ROOT / ".emporia" / "lab-ledger.json").read_text())
    assert data["type"] == "emporia:lab-ledger:v1" and isinstance(data["threads"], list)
    for row in data["threads"]:
        assert labs.thread_ref_problem(row["thread"]) == "" and row["commits"]
