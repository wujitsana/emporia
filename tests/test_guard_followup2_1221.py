"""The second follow-up guard review of 12-21 (research/review-guard-followup2-2.1.3-fable-2026-12-21.md).

H1, the class: a path the guard cannot place is not judged by a guess. A piece nobody can resolve from the text (a glob, an
unknown variable, an open descriptor under the device folder or a process's `fd`) followed by `..` starts where that piece
leads, so the word is unread: asked in the person's turn, blocked with nobody to ask. `cat <dev>/fd/3/../.env 3<$HERMES_HOME/skills`
and `rm */../ESTOP` (after an allowed `ln -s`) were allowed unattended at 6a5a9008. What follows an open descriptor with no
`..` is read from the call's folder and from the Hermes home; a glob in a process path is read as the link it can match.
"""
from __future__ import annotations

import pytest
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


def dev(*parts: str) -> str:
    return "/" + "/".join(("dev", *parts))


def attended(guard, monkeypatch, tool, args) -> dict:
    monkeypatch.setattr(guard, "_no_person", lambda session_id, task_id: False)
    return guard.pre_tool_call(tool, dict(args)) or {}


UP = ".."

# -- a piece nobody can resolve, then `..`: unread --------------------------------------------------------------------
UNREAD = tuple(("terminal", {"command": command}) for command in (
    f"cat {dev('fd', '3', UP, '.env')} 3<$HERMES_HOME/skills",
    f"cat {proc('self', 'fd', '3', UP, '.env')} 3<$HERMES_HOME/skills",
    f"cat {proc('self', 'task', '5', 'fd', '3', UP, '.env')} 3<$HERMES_HOME/skills",
    f"cat {dev('stdin', UP, '.env')} < $HERMES_HOME/skills",
    f"rm {dev('fd', '3', UP, 'ESTOP')} 3<$HERMES_HOME/logs",
    f"echo x > {dev('fd', '3', UP, 'config.yaml')} 3<$HERMES_HOME/logs",
    f"rm {dev('f?', '3', UP, 'ESTOP')}",
    f"rm /d*/fd/3/{UP}/ESTOP",
    f"rm {proc('self', 'f*', '3', UP, 'ESTOP')}",
    f"rm */{UP}/ESTOP",
    f"rm s*/{UP}/ESTOP",
    f"rm [s]*/{UP}/ESTOP",
    f"echo x > */{UP}/config.yaml",
    f"sed -i s/a/b/ s?/{UP}/config.yaml",
    f"rm $LINK/{UP}/ESTOP",
    f"cat $(dirname $0)/{UP}/notes.txt",
)) + (
    ("read_file", {"path": dev("fd", "3", UP, ".env")}),
    ("write_file", {"path": dev("fd", "3", UP, "ESTOP"), "content": ""}),
    ("execute_code", {"code": f"print(open('{dev('fd', '3', UP, '.env')}').read())"}),
    ("execute_code", {"code": f"import os\nos.remove('{proc('self', 'fd', '7', UP, 'ESTOP')}')"}),
    ("execute_code", {"code": f"import glob, os\nfor p in glob.glob('*/{UP}/ESTOP'):\n    os.remove(p)"}),
)


@pytest.mark.parametrize("tool,args", UNREAD)
def test_a_piece_nobody_can_resolve_then_dotdot_is_unread(guard, world, monkeypatch, tool, args):
    assert blocked(guard, tool, args), args                                       # nobody to ask: a block
    answer = attended(guard, monkeypatch, tool, args)
    assert answer.get("action") in ("approve", "block"), args                     # asked, or blocked by a rule that names the place


def test_the_ask_says_what_the_guard_could_not_follow(guard, world, monkeypatch):
    answer = attended(guard, monkeypatch, "terminal", {"command": f"cat */{UP}/notes.txt"})
    assert answer.get("action") == "approve" and "cannot follow" in answer.get("message", ""), answer


def test_a_cd_through_an_open_descriptor_is_a_folder_nobody_knows(guard, world):
    assert blocked(guard, "terminal", {"command": f"cd {dev('fd', '3')} 3<$HERMES_HOME/skills && cat {UP}/.env"})


# -- what follows an open descriptor, with no `..`: the call's folder and the Hermes home ---------------------------------
def test_what_follows_an_open_descriptor_is_read_from_the_hermes_home_too(guard, world):
    """The descriptor may be one an earlier call opened on the home: nothing in this call says where it leads."""
    assert blocked(guard, "terminal", {"command": f"cat {dev('fd', '3', '.env')}"})
    assert blocked(guard, "terminal", {"command": f"rm {dev('fd', '3', 'ESTOP')}"})
    assert blocked(guard, "terminal", {"command": f"rm {proc('self', 'fd', '3', 'cron', 'jobs.json')}"})
    assert blocked(guard, "execute_code", {"code": f"import os\nos.remove('{dev('fd', '3', 'ESTOP')}')"})


# -- a glob in a process path is the link it can match ------------------------------------------------------------------
GLOBBED_LINKS = tuple(("terminal", {"command": command}) for command in (
    "rm " + proc("self", "c*", "ESTOP"),
    "rm " + proc("self", "[c]wd", "ESTOP"),
    "rm " + proc("self", "cw?", "ESTOP"),
    "rm /pro?/self/cwd/ESTOP",
    "rm " + proc("self", "t*", "5", "cwd", "ESTOP"),
    "rm " + proc("self", "$L", "ESTOP"),
    "echo x > " + proc("self", "c*", "config.yaml"),
    "cat " + proc("$$", "c*", ".env"),
))


@pytest.mark.parametrize("tool,args", GLOBBED_LINKS)
def test_a_glob_in_a_process_path_is_read_as_the_folder_link_it_can_match(guard, world, monkeypatch, tool, args):
    monkeypatch.chdir(world.H)
    assert blocked(guard, tool, args), args


def test_a_globbed_root_link_is_read_as_the_root(guard, world):
    assert blocked(guard, "terminal", {"command": "cat " + proc("self", "r*") + world.H + "/.env"})
    assert blocked(guard, "terminal", {"command": "rm " + proc("self", "r??t") + world.H + "/ESTOP"})


def test_the_path_reader_sorts_the_links(world):
    from hermes_plugin.emporia import guard_paths as gp
    from hermes_plugin.emporia import shell_words as sw
    assert gp.link_readings(dev("fd", "3", "a", "b")) == ([("open", "./a/b", False)], True)
    assert gp.link_readings(dev("stderr")) == ([("open", ".", False)], True)
    assert gp.link_readings(proc("self", "fd", "9", UP, "x")) == ([("open", "./" + UP + "/x", True)], True)
    assert gp.link_readings(proc("self", "cwd", "x")) == ([("folder", "./x", True)], True)
    assert gp.link_readings(proc("self", "c*", "x")) == ([("folder", "./x", True)], False)
    assert gp.link_readings(proc("self", "status")) == ([], False) and gp.link_readings(dev("null")) == ([], False)
    assert gp.link_readings("/home/me/dev/fd/3") == ([], False)
    homes = {"HERMES_HOME": world.H}
    places = lambda value: {h.place for h in gp.names(value, homes, (), world.W)}
    assert gp.UNREAD in places(sw.spelled(dev("fd", "3", UP, "x")))
    assert gp.UNREAD in places(sw.unspelled(sw.WILD + "/" + UP + "/x"))
    assert gp.UNREAD not in places(sw.unspelled(UP + "/" + sw.WILD + "/x"))            # `..` before the piece is a folder the text names
    assert places(sw.spelled(dev("fd", "3"))) == set() and places(sw.spelled(dev("stdout"))) == set()


# -- everyday work stays free ---------------------------------------------------------------------------------------
EVERYDAY = tuple(("terminal", {"command": command}) for command in (
    "ls */",
    "cat src/*/README.md",
    "rm build/*.o",
    "rm -f plink/build/*.o",
    "cat " + dev("stdin"),
    "echo hi > " + dev("stderr"),
    "make 2>" + dev("null"),
    "exec 3<plink/notes.txt; cat <&3",
    "cat " + dev("fd", "3") + " 3<plink/notes.txt",
    "diff <(ls build) <(ls plink)",
    "tee " + dev("stdout") + " < plink/notes.txt",
    "ls " + dev("fd"),
    "ls " + proc("self", "fd"),
    "cat " + proc("self", "status"),
    "ls " + proc("*", "status"),
    f"ls */{UP}",
    f"ls $X/{UP}",
    f"cd $X/{UP} && ls",
    f"rm {UP}/*.o",
    f"cat {UP}/README.md",
    f"ls {UP}/*/src",
    "rm " + proc("self", "c*", "ESTOP"),                     # in a project: the work folder's own file of that name
    "python $DIR/run.py",
)) + (
    ("execute_code", {"code": "import glob\nprint(glob.glob('src/*.py'))"}),
    ("execute_code", {"code": "import glob\nprint(glob.glob('**/*.md', recursive=True))"}),
    ("execute_code", {"code": f"import glob\nprint(glob.glob('{UP}/*/src'))"}),
    ("read_file", {"path": dev("stdin")}),
)


@pytest.mark.parametrize("tool,args", EVERYDAY)
def test_everyday_globs_and_streams_stay_free(guard, world, tool, args):
    assert guard.pre_tool_call(tool, dict(args)) is None, args
