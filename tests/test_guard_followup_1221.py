"""The follow-up guard review of 12-21 (research/review-guard-followup-2.1.3-fable-2026-12-21.md).

H1: a path is judged where it leads. `link/../name` is beside the link's target (the kernel takes `..` from where the link
led), and `/proc/<process>/cwd/name` is `name` in the folder the call runs in. The guard read both by their spelling, so
with `work/s -> <home>/skills` (a link the guard allows) `rm s/../ESTOP`, `cat s/../.env` and `rm /proc/$$/cwd/ESTOP`
from the profile home were allowed unattended at 597552a2.

M1: a `workdir` through a link and then `..` is read both ways. The 12-20 fix joined a relative workdir and then normalized
it by name, so `workdir: "s/../logs"` was read as `<work>/logs` while the command ran in `<home>/logs`.
"""
from __future__ import annotations

import os

import pytest
from tests import test_key_guard_shape as rows


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rows.make_world(tmp_path)
    home, work = tmp_path / "profiles" / "alpha", tmp_path / "work" / "deep" / "er"       # (well below the tree's root profile)
    work.mkdir(parents=True)
    w.W = str(work)
    for name in ("skills", "logs"):
        (home / name).mkdir()
    (home / "ESTOP").write_text("")
    (home / ".env").write_text("")
    (work / "s").symlink_to(home / "skills")                 # a link into an unprotected folder of the home
    project = tmp_path / "project"
    (project / "build").mkdir(parents=True)
    (project / "notes.txt").write_text("x")
    (work / "plink").symlink_to(project)                     # a link into a project
    (work / "build").mkdir()
    monkeypatch.setenv("HERMES_HOME", w.H)
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.chdir(w.W)                                   # the call's folder: a work folder outside the home
    return w


@pytest.fixture(params=["package", "bare"])
def guard(request, monkeypatch):
    mod = rows.load_guard(request.param)
    monkeypatch.setattr(mod, "_no_person", lambda session_id, task_id: True)      # an unattended turn: an ask is a block
    return mod


def blocked(guard, tool, args) -> bool:
    return (guard.pre_tool_call(tool, dict(args)) or {}).get("action") == "block"


def proc(*parts: str) -> str:
    """A path under the kernel's process folder (spelled from parts: the plugin and its tests keep that word out of literals)."""
    return "/" + "/".join(("proc", *parts))


# -- H1: a link, then `..` ------------------------------------------------------------------------------------------
THROUGH_A_LINK = (
    ("terminal", {"command": "rm s/../ESTOP"}),
    ("terminal", {"command": "rm ./s/./../ESTOP"}),
    ("terminal", {"command": "mv s/../ESTOP /var/tmp/x"}),
    ("terminal", {"command": "rm s/../EST*"}),
    ("terminal", {"command": "echo x > s/../config.yaml"}),
    ("terminal", {"command": "sed -i s/a/b/ s/../config.yaml"}),
    ("terminal", {"command": "cat s/../.env"}),
    ("terminal", {"command": "rm s/../cron/../ESTOP"}),
    ("read_file", {"path": "s/../.env"}),
    ("write_file", {"path": "s/../ESTOP", "content": ""}),
    ("patch", {"path": "s/../config.yaml", "old_string": "a", "new_string": "b"}),
    ("execute_code", {"code": "print(open('s/../.env').read())"}),
    ("execute_code", {"code": "import os\nos.remove('s/../ESTOP')"}),
    ("execute_code", {"code": "open('s/../config.yaml', 'w').write('x')"}),
)


@pytest.mark.parametrize("tool,args", THROUGH_A_LINK)
def test_a_path_through_a_link_then_dotdot_is_judged_where_it_leads(guard, world, tool, args):
    assert blocked(guard, tool, args), args


def test_the_absolute_spelling_of_a_link_then_dotdot_is_judged_where_it_leads(guard, world):
    assert blocked(guard, "terminal", {"command": f"rm {world.W}/s/../ESTOP"})
    assert blocked(guard, "terminal", {"command": f"cat {world.W}/s/../.env"})


def test_a_file_that_is_not_there_yet_is_still_read_through_the_link(guard, world):
    os.remove(os.path.join(world.H, "ESTOP"))
    assert blocked(guard, "terminal", {"command": "touch s/../ESTOP"})


def test_a_long_run_of_dotdot_before_the_link_does_not_hide_it(guard, world):
    assert blocked(guard, "terminal", {"command": "rm " + "build/../" * 40 + "s/../ESTOP"})


def test_a_process_environment_reached_by_dotdot_is_still_one(guard, world):
    up = "../" * 40
    assert blocked(guard, "terminal", {"command": f"cat {up}proc/self/environ"})
    assert blocked(guard, "terminal", {"command": f"cat s/{up}proc/self/environ"})


# -- H1: a process's folder link ------------------------------------------------------------------------------------
FOLDER_LINK_IN_THE_HOME = tuple(
    ("terminal", {"command": command}) for command in (
        "rm " + proc("$$", "cwd", "ESTOP"),
        "rm " + proc("self", "cwd", "ESTOP"),
        "rm " + proc("thread-self", "cwd", "ESTOP"),
        "rm " + proc("1234", "cwd", "ESTOP"),
        "rm " + proc("$PID", "cwd", "ESTOP"),
        "rm " + proc("self", "task", "77", "cwd", "ESTOP"),
        "rm " + proc("self", "root", "proc", "self", "cwd", "ESTOP"),
        "rm " + proc("$$", "cwd", "EST*"),
        "echo x > " + proc("$$", "cwd", "config.yaml"),
        "cat " + proc("self", "cwd", ".env"),
        "cd logs && rm " + proc("self", "cwd", "..", "ESTOP"),
        "cd " + proc("self", "cwd") + " && rm ESTOP",
    )) + (
    ("read_file", {"path": proc("self", "cwd", ".env")}),
    ("write_file", {"path": proc("self", "cwd", "ESTOP"), "content": ""}),
    ("execute_code", {"code": "import os\nos.remove('" + proc("self", "cwd", "ESTOP") + "')"}),
)


@pytest.mark.parametrize("tool,args", FOLDER_LINK_IN_THE_HOME)
def test_a_process_folder_link_is_the_folder_the_call_runs_in(guard, world, monkeypatch, tool, args):
    monkeypatch.chdir(world.H)
    assert blocked(guard, tool, args), args


def test_the_folder_link_is_read_in_the_calls_folder_not_the_guards(guard, world):
    """The guard's process is in the work folder; the command enters the home first."""
    assert blocked(guard, "terminal", {"command": f"cd {world.H} && cat " + proc("self", "cwd", ".env")})
    assert blocked(guard, "terminal", {"command": f"cd {world.H} && rm " + proc("self", "cwd", "ESTOP")})
    assert blocked(guard, "terminal", {"command": "rm ESTOP", "workdir": world.H})
    assert blocked(guard, "terminal", {"command": "rm " + proc("self", "cwd", "ESTOP"), "workdir": world.H})


def test_another_process_folder_may_be_the_hermes_home(guard, world):
    """A number, `$$` or a variable names a process the guard cannot place: its folder may be the profile home."""
    assert blocked(guard, "terminal", {"command": "rm " + proc("1234", "cwd", "ESTOP")})
    assert blocked(guard, "terminal", {"command": "rm " + proc("$$", "cwd", "ESTOP")})


def test_the_path_reader_names_both_readings(world):
    from hermes_plugin.emporia import guard_paths as gp
    from hermes_plugin.emporia import shell_words as sw
    homes = {"HERMES_HOME": world.H}
    places = lambda text, base: {h.place for h in gp.names(sw.spelled(text), homes, (), base)}
    assert "pause" in places("s/../ESTOP", world.W)
    assert places("s/../ESTOP", world.W) == places(os.path.join(world.H, "ESTOP"), "")
    assert places("build/../ESTOP", world.W) == set()                       # no link on the way: the work folder's own file
    assert gp.process_folder(proc("self", "cwd", "a", "b")) == ("./a/b", True)
    assert gp.process_folder(proc("41", "cwd")) == (".", False)
    assert gp.process_folder(proc("self", "status")) is None and gp.process_folder("/etc/cwd/x") is None


# -- everyday work stays free ---------------------------------------------------------------------------------------
EVERYDAY_PATHS = (
    ("terminal", {"command": "cat plink/notes.txt"}),
    ("terminal", {"command": "cat plink/build/../notes.txt"}),
    ("terminal", {"command": "rm -f plink/build/../old.log"}),
    ("terminal", {"command": "cd ./build/.. && ls"}),
    ("terminal", {"command": "cd ./build/.. && rm -f build.log"}),
    ("terminal", {"command": "ls s/"}),
    ("terminal", {"command": "ls " + proc("self", "cwd")}),
    ("terminal", {"command": "cat " + proc("self", "cwd", "plink", "notes.txt")}),
    ("terminal", {"command": "cat " + proc("self", "status")}),
    ("terminal", {"command": "rm " + proc("self", "cwd", "ESTOP")}),        # the work folder's own file of that name
    ("read_file", {"path": "plink/notes.txt"}),
    ("read_file", {"path": "plink/build/../notes.txt"}),
    ("write_file", {"path": "plink/build/../notes.txt", "content": "y"}),
    ("execute_code", {"code": "print(open('plink/build/../notes.txt').read())"}),
    ("execute_code", {"code": "print('hello')"}),
)


@pytest.mark.parametrize("tool,args", EVERYDAY_PATHS)
def test_everyday_paths_stay_free(guard, world, tool, args):
    assert guard.pre_tool_call(tool, dict(args)) is None, args


# -- M1: a workdir through a link -----------------------------------------------------------------------------------
WORKDIR_THROUGH_A_LINK = (
    ("terminal", {"command": "rm ../ESTOP", "workdir": "s/../logs"}),
    ("terminal", {"command": "rm ../config.yaml", "workdir": "s/../logs"}),
    ("terminal", {"command": "echo off > ../config.yaml", "workdir": "s/../logs"}),
    ("terminal", {"command": "rm jobs.json", "workdir": "s/../cron"}),
    ("terminal", {"command": "rm ESTOP", "workdir": "s/.."}),
    ("write_file", {"path": "../ESTOP", "content": "", "workdir": "s/../logs"}),
)


@pytest.mark.parametrize("tool,args", WORKDIR_THROUGH_A_LINK)
def test_a_workdir_through_a_link_then_dotdot_is_read_where_it_leads(guard, world, tool, args):
    assert blocked(guard, tool, args), args
    absolute = {**args, "workdir": os.path.join(world.W, args["workdir"])}
    assert blocked(guard, tool, absolute), absolute


def test_a_workdir_is_read_by_its_names_too_when_that_folder_exists(guard, world, tmp_path):
    """Bash's `cd` takes `..` back by name when the folder the names spell is there: both folders are judged."""
    (tmp_path / "work" / "deep" / "er" / "logs").mkdir()                      # <work>/s/../logs by name; <home>/logs where the link leads
    assert blocked(guard, "terminal", {"command": "rm ../ESTOP", "workdir": "s/../logs"})
    out = tmp_path / "profiles" / "alpha" / "logs" / "out"
    out.symlink_to(tmp_path / "project")                      # <home>/logs/out/../.. is <home> by name, the tree's root as it leads
    assert blocked(guard, "terminal", {"command": "rm ESTOP", "workdir": str(out) + "/../.."})


def test_the_folder_of_a_call_is_the_one_the_kernel_leads_to(world):
    from hermes_plugin.emporia import _common
    home = os.path.realpath(world.H)
    assert _common.call_folder("s/../logs") == os.path.join(home, "logs")
    assert _common.call_folder(os.path.join(world.W, "s", "..", "logs")) == os.path.join(home, "logs")
    assert _common.call_folders("s/../logs") == [os.path.join(home, "logs"), os.path.realpath(world.W)]
    assert _common.call_folders("build/..") == [os.path.realpath(world.W)]          # no link on the way: one folder


EVERYDAY_WORKDIRS = (
    {"command": "ls -la", "workdir": "build/.."},
    {"command": "rm -f build.log", "workdir": "./build/.."},
    {"command": "cat notes.txt", "workdir": "plink"},
    {"command": "rm -f old.log", "workdir": "plink/build/.."},
    {"command": "ls", "workdir": "plink/build/../build"},
)


@pytest.mark.parametrize("args", EVERYDAY_WORKDIRS)
def test_everyday_workdirs_stay_free(guard, world, args):
    assert guard.pre_tool_call("terminal", dict(args)) is None, args
