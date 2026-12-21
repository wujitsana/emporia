"""Another process's folder link as the call's folder (12-21 audit of 22ddc61c).

A `workdir` of a numbered process's folder link (`<proc>/<pid>/cwd`) was read since 12-21 as the call's own folder, so with
a process whose folder is the Hermes home, `cat .env` and `tar` of `.` were allowed unattended (blocked at 4d0dccd8). The
link leads to that process's folder: the guard now judges where it leads (`guard_paths.folder_link_target`) beside the
reading from the call's folder, for a `workdir`, for a path through the link, and in the config reader. The caller's own
link (`self`) is the call's folder, as before; a process that does not exist leaves the call as it was.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from hermes_plugin.emporia import guard_paths as gp
from tests import test_guard_followup_1221 as first
from tests import test_key_guard_shape as rows

world = first.world
blocked = first.blocked
proc = first.proc


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    mod = rows.load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: True)      # an unattended turn: an ask is a block
    return mod


@pytest.fixture
def resident(world):
    """A process of this user's that sits in a folder: `start(folder)` gives its folder link (stopped at the end)."""
    started: list[subprocess.Popen] = []

    def start(folder: str) -> str:
        p = subprocess.Popen(["sleep", "120"], cwd=folder)
        started.append(p)
        return proc(str(p.pid), "cwd")
    yield start
    for p in started:
        p.kill()
        p.wait()


def _in_home(link: str) -> tuple:
    return (
        ("terminal", {"command": "cat .env", "workdir": link}),
        ("terminal", {"command": "tar czf /var/tmp/x.tgz .", "workdir": link}),
        ("terminal", {"command": "rm ESTOP", "workdir": link}),
        ("terminal", {"command": "echo x > config.yaml", "workdir": link}),
        ("terminal", {"command": "cat .env", "workdir": link + "/"}),
        ("terminal", {"command": "cat ../alpha/.env", "workdir": link}),
        ("terminal", {"command": f"cd {link} && cat .env"}),
        ("terminal", {"command": f"cat {link}/.env"}),
        ("read_file", {"path": f"{link}/.env"}),
        ("write_file", {"path": f"{link}/config.yaml", "content": "x: 1\n"}),
        ("write_file", {"path": f"{link}/ESTOP", "content": ""}),
    )


@pytest.mark.parametrize("n", range(len(_in_home("x"))))
def test_another_processs_folder_link_into_the_home_is_judged_where_it_leads(guard, world, resident, n):
    tool, args = _in_home(resident(world.H))[n]
    assert blocked(guard, tool, args), (tool, args)


def test_another_processs_folder_link_into_a_project_stays_free(guard, world, resident):
    project = Path(world.W).parents[2] / "project"
    link = resident(str(project))
    for tool, args in (("terminal", {"command": "cat notes.txt", "workdir": link}),
                       ("terminal", {"command": "ls", "workdir": link}),
                       ("read_file", {"path": f"{link}/notes.txt"})):
        assert not blocked(guard, tool, args), (tool, args)


def test_listing_the_home_through_the_link_is_as_free_as_listing_it_by_name(guard, world, resident):
    link = resident(world.H)
    assert blocked(guard, "terminal", {"command": "ls", "workdir": link}) == \
        blocked(guard, "terminal", {"command": "ls", "workdir": world.H})


def test_a_process_that_does_not_exist_leaves_the_call_as_it_was(guard, world):
    link = proc("999999999", "cwd")
    assert not blocked(guard, "terminal", {"command": "cat notes.txt", "workdir": link})


def test_the_target_is_read_only_for_another_processs_link(world, resident):
    link = resident(world.H)
    assert gp.folder_link_target(link) == str(Path(world.H).resolve())
    assert gp.folder_link_target(link + "/skills") == str((Path(world.H) / "skills").resolve())
    assert gp.folder_link_target(proc("self", "cwd")) == ""                       # the caller's own link: the call's folder
    assert gp.folder_link_target(proc("999999999", "cwd")) == ""
    assert gp.folder_link_target(world.H) == ""                                   # no link at all
