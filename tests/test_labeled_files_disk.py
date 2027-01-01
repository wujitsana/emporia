"""A file made after sealed text was opened is remembered however it was made: what the disk shows after the call, not only what its text says."""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest
from tests.helpers.plugin import load_plugin_module

dg = load_plugin_module("desktop_guard")
lf, rt = dg.labeled_files, dg.relay_turn
HELD = {"places": ["dm:beta"]}


@pytest.fixture
def work(tmp_path, monkeypatch):
    folder = tmp_path / "work"
    (folder / "sub").mkdir(parents=True)
    (folder / "note.txt").write_text("private")
    (folder / "old.txt").write_text("mine")
    monkeypatch.setattr(dg, "call_folders", lambda workdir="", task_id="", tool="": [str(folder)])
    time.sleep(0.05)                                 # the files above are older than the call
    return folder


def _call(folder, command, session="s", tool="terminal", **more):
    call = {"tool_name": tool, "args": {"command": command, **more}, "session_id": session, "task_id": session,
            "tool_call_id": f"c-{session}-{time.monotonic_ns()}"}
    dg.pre_tool_call(**call)
    subprocess.run(["bash", "-c", command], cwd=folder, check=True)
    dg.transform_tool_result(**call, result="x")


def _noted(path):
    return lf.label_of(rt.data_dir(), [os.path.realpath(path)])


PY = f"{sys.executable} -c \"open('out.txt','w').write('x')\""


@pytest.mark.parametrize(("command", "made"), [
    ("cp note.txt out.txt", "out.txt"), ("cp -p note.txt out.txt", "out.txt"), ("mv note.txt out.txt", "out.txt"),
    ("dd if=note.txt of=sub/out.txt 2>/dev/null", "sub/out.txt"), ("cat note.txt | tee --append out.txt >/dev/null", "out.txt"),
    ("F=out.txt; cat note.txt > $F", "out.txt"), ("cat note.txt >| out.txt", "out.txt"), (PY, "out.txt"),
])
def test_a_file_made_by_any_means_after_sealed_text_was_opened_is_remembered(work, command, made):
    dg._hold(HELD, "s")
    _call(work, command)
    assert _noted(work / made) and not _noted(work / "old.txt")


@pytest.mark.parametrize(("command", "made"), [("cp note.txt {far}/out.txt", "out.txt"), ("cp note.txt {far}/", "note.txt"),
                                               ("cp -r . {far}/deep", "deep/note.txt")])
def test_a_copy_to_a_folder_the_call_is_not_in_is_remembered(work, tmp_path, command, made):
    far = tmp_path / ".far"
    far.mkdir()
    (far / "there.txt").write_text("mine")
    time.sleep(0.05)
    dg._hold(HELD, "s")
    _call(work, command.format(far=far))
    assert _noted(far / made) and not _noted(far / "there.txt")


def test_a_copy_into_a_dot_folder_is_remembered(work):
    (work / ".cache").mkdir()
    dg._hold(HELD, "s")
    _call(work, "cp note.txt .cache/out.txt")
    assert _noted(work / ".cache" / "out.txt")


def test_a_fresh_sessions_copy_of_a_remembered_file_is_remembered(work):
    lf.note(rt.data_dir(), [os.path.realpath(work / "note.txt")], HELD)
    _call(work, "cat note.txt > copy.txt", "fresh")
    assert dg.held_of("fresh") and _noted(work / "copy.txt")


def test_a_session_that_holds_nothing_notes_nothing(work):
    _call(work, "cp old.txt other.txt", "plain")
    assert not _noted(work / "other.txt") and not dg.held_of("plain")


def test_the_look_at_the_disk_is_bounded_and_leaves_out_what_hermes_writes(tmp_path):
    for name in ("agent.log", "state.db", "mine.txt", "logs/a.txt", "node_modules/b.txt", ".git/c", "far/d.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x")
    here = os.path.realpath(tmp_path)
    assert {os.path.relpath(p, here) for p in lf.changed_since([here], 0, here)} == {"mine.txt", "far/d.txt"}
    for i in range(lf.MAX_CHANGED + 9):
        (tmp_path / f"n{i}").write_text("x")
    assert len(lf.changed_since([here], 0)) == lf.MAX_CHANGED
    assert lf.changed_since([here], time.time() + 9) == [] and lf.changed_since([here + "/gone"], 0) == []


@pytest.mark.parametrize("command", ["cd x;" * 40_000, "cd .;" * 40_000, "cd ..;" * 40_000])
def test_a_command_of_nothing_but_cds_costs_little(tmp_path, command):
    began = time.monotonic()
    found = lf.folders_of({"command": command, "data": command}, str(tmp_path))
    assert len(found) <= lf.MAX_FOLDERS and sum(map(len, found)) < 10_000 and time.monotonic() - began < 2


@pytest.mark.parametrize("command", ["cd -P work && cat note.txt", "cd .;" * 9 + "cd work; cat note.txt"])
def test_other_ways_to_go_to_a_folder(tmp_path, command):
    assert os.path.realpath(tmp_path / "work/note.txt") in lf.named_by("terminal", {"command": command}, str(tmp_path))


def test_a_background_process_is_known_from_the_terminals_answer(work):
    call = {"tool_name": "terminal", "args": {"command": "bash", "background": True}, "session_id": "s", "task_id": "s", "tool_call_id": "c9"}
    dg.pre_tool_call(**call)
    dg.transform_tool_result(**call, result='{"output": "Background process started", "session_id": "proc_1", "pid": 0}')
    assert dg.process_folders("proc_1") == [str(work)] and dg.process_folders("proc_2") == []
