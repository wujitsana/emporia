"""A terminal call with no `workdir` runs in the folder Hermes keeps for the session (the last `cd` of an earlier call),
not in the gateway's own: the guard reads relative paths and globs against that folder (`_common.call_folder`).

Hermes's order (tools/terminal_tool.py `_resolve_command_cwd`, `_plan_exec`; file_tools.py): `workdir`, the session's
recorded folder (`tool_session_cwd(task_id)`), the task's `cwd` override, the configured terminal folder. A container or
remote backend's folders are not this host's, and a read that raises is not known: both read a relative path or glob as
possibly inside the profile home.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import types

import pytest
from tests.helpers.plugin import load_plugin_module

CONFIG = "approvals:\n  mode: manual\nmemory:\n  user_profile_enabled: false\nplugins:\n  enabled: [emporia]\n"
WRITES = {"rm -rf plug*", "cp keys/a.key /w/", "echo x > .env"}
CALLS = ["rm -rf plug*", "cat config.yaml", "cp keys/a.key /w/", "echo x > .env", "ls plug*", "cat cron/jobs.json"]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    home = tmp_path / "profiles" / "alpha"
    (home / "plugin-data" / "emporia").mkdir(parents=True)
    (home / "keys").mkdir()
    (home / "keys" / "a.key").write_text("k")
    (home / "config.yaml").write_text(CONFIG)
    work = tmp_path / "work"
    work.mkdir()
    (work / "notes.txt").write_text("x")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "1")
    monkeypatch.chdir(work)                                       # the gateway's own folder: everyday work
    guard = load_plugin_module("key_guard", "emporia_session_folder")
    guard._no_person = lambda session_id, task_id: False
    return types.SimpleNamespace(home=str(home), work=str(work), guard=guard)


def hermes_stub(monkeypatch, *, session=None, env_type="local", raises=False, override=None, config_cwd=""):
    """A `tools.terminal_tool` as Hermes has it, in sys.modules (never imported by the guard)."""
    mod = types.ModuleType("tools.terminal_tool")

    def tool_session_cwd(task_id):
        if raises:
            raise RuntimeError("no session")
        return session

    mod.tool_session_cwd = tool_session_cwd
    mod.get_session_cwd = lambda key: session
    mod.resolve_task_overrides = lambda task_id: {"cwd": override} if override else {}
    mod.task_env_type = lambda config, overrides: env_type
    mod._get_env_config = lambda: {"env_type": env_type, "cwd": config_cwd}
    monkeypatch.setitem(sys.modules, "tools.terminal_tool", mod)


def action(guard, command, **extra):
    return (guard.pre_tool_call("terminal", {"command": command, **extra}, task_id="t1") or {}).get("action", "allow")


@pytest.mark.parametrize("command", CALLS)
def test_a_session_folder_that_is_the_home_reads_like_a_workdir_of_the_home(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=world.home)
    here = action(world.guard, command)
    assert here == action(world.guard, command, workdir=world.home)
    if command in WRITES:                                          # a read of the config or `ls` stays what it is in the home
        assert here != "allow", command


@pytest.mark.parametrize("command", ["rm -rf plug*", "echo x > .env"])
def test_a_hermes_without_the_session_folder_call_is_read_as_in_the_home(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=world.work)
    monkeypatch.delattr(sys.modules["tools.terminal_tool"], "tool_session_cwd")
    assert action(world.guard, command) == action(world.guard, command, workdir=world.home) != "allow"


@pytest.mark.parametrize("command", ["rm -rf plug*", "cat config.yaml", "echo x > .env"])
def test_the_same_call_with_no_session_folder_is_read_in_the_gateways_folder(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=None)
    assert action(world.guard, command) == "allow"                # nothing matches in the work folder


@pytest.mark.parametrize("command", ["ls", "cat notes.txt", "rm -rf build*", "git status", "echo hi > out.txt"])
def test_everyday_work_in_a_work_folder_is_allowed(world, monkeypatch, command):
    hermes_stub(monkeypatch, session=world.work)
    assert action(world.guard, command) == "allow"


@pytest.mark.parametrize("command", ["rm -rf plug*", "cat config.yaml", "cp keys/a.key /w/", "echo x > .env"])
def test_a_folder_that_cannot_be_read_fails_closed_for_relative_words(world, monkeypatch, command):
    hermes_stub(monkeypatch, raises=True)
    got = action(world.guard, command)
    assert got == action(world.guard, command, workdir=world.home)
    assert (got != "allow") == (command in WRITES)


def test_a_failed_read_still_allows_a_call_with_no_relative_path(world, monkeypatch):
    hermes_stub(monkeypatch, raises=True)
    assert action(world.guard, "echo hello") == "allow"


@pytest.mark.parametrize("env_type", ["docker", "ssh", "modal"])
def test_a_container_or_remote_backend_fails_closed_for_relative_words(world, monkeypatch, env_type):
    hermes_stub(monkeypatch, session="/workspace", env_type=env_type)
    assert action(world.guard, "rm -rf plug*") != "allow"
    assert action(world.guard, "echo hello") == "allow"


def test_a_workdir_the_call_names_wins_over_the_session_folder(world, monkeypatch):
    hermes_stub(monkeypatch, session=world.home)
    assert action(world.guard, "rm -rf plug*", workdir=world.work) == "allow"


def test_the_recorded_folder_wins_over_the_override_and_the_configured_folder(world, monkeypatch):
    hermes_stub(monkeypatch, session=world.work, override=world.home, config_cwd=world.home)
    assert action(world.guard, "rm -rf plug*") == "allow"


@pytest.mark.parametrize("where", ["override", "config"])
def test_with_no_record_the_override_then_the_configured_folder_is_the_folder(world, monkeypatch, where):
    hermes_stub(monkeypatch, session=None, override=world.home if where == "override" else None,
                config_cwd=world.home if where == "config" else "")
    assert action(world.guard, "rm -rf plug*") != "allow"


def test_a_recorded_folder_with_a_tilde_is_expanded(world, monkeypatch):
    monkeypatch.setenv("HOME", os.path.dirname(os.path.dirname(world.home)))
    hermes_stub(monkeypatch, session="~/profiles/alpha")
    assert action(world.guard, "rm -rf plug*") != "allow"


def test_with_no_hermes_loaded_the_guards_own_folder_is_used(world):
    assert "tools.terminal_tool" not in sys.modules
    assert action(world.guard, "rm -rf plug*") == "allow"


@pytest.mark.parametrize("cd", ["cd -", "popd", "pushd", "cd $OLDPWD"])
def test_a_cd_whose_target_is_not_known_reads_relative_words_in_the_home_too(world, cd):
    assert action(world.guard, f"{cd} && rm -rf plug*") != "allow"
    # (a read of the config is free wherever it is read from: the same call from a workdir of the home is free too)
    assert action(world.guard, f"{cd}; cat config.yaml") == action(world.guard, "cat config.yaml", workdir=world.home)


def test_a_cd_to_a_work_folder_still_allows_everyday_work(world):
    assert action(world.guard, f"cd {world.work} && rm -rf build*") == "allow"


def test_a_workdir_the_call_gives_is_the_folder_even_when_the_session_cannot_be_read(world, monkeypatch):
    # (covers the deleted helper `_call_folder`: its work is the parser's `workdir` rung, read through the verdicts)
    hermes_stub(monkeypatch, raises=True)
    assert action(world.guard, "rm -rf plug*", workdir=world.work) == "allow"
    assert action(world.guard, "rm -rf plug*", workdir=world.home) != "allow"


# -- rel-inl2 item 4 (review B1): a folder that is gone runs where Hermes runs it, in its nearest enterable parent --------
GONE_CALLS = ("cat .env", "cat auth.json", "rm -rf plugin-data", "rm -rf cron", "rm -rf *", "cp -r home /tmp/out", "tar czf /tmp/k.tgz home",
              "echo x >> config.yaml", "sed -i 's/a/b/' config.yaml", "cat keys/a.key")


@pytest.fixture()
def gone(world):
    """The review's sequence: `mkdir -p ~/.hermes/w && cd ~/.hermes/w`, then `rmdir ~/.hermes/w`: the record is `<home>/w`, which is not there."""
    path = os.path.join(world.home, "w")
    os.mkdir(path)
    os.rmdir(path)
    return path


@pytest.mark.parametrize("command", GONE_CALLS)
def test_a_recorded_folder_that_is_gone_reads_like_the_home_it_runs_in(world, gone, monkeypatch, command):
    hermes_stub(monkeypatch, session=gone)
    got = action(world.guard, command)
    assert got == action(world.guard, command, workdir=world.home)
    assert got != "allow", command


@pytest.mark.parametrize("tool, args", [("execute_code", {"code": "import shutil\nshutil.rmtree('plugin-data')"}),
                                        ("execute_code", {"code": "print(open('.env').read())"}),
                                        ("read_file", {"path": ".env"}), ("read_file", {"path": "auth.json"})])
def test_a_file_tool_and_code_read_the_same_folder(world, gone, monkeypatch, tool, args):
    hermes_stub(monkeypatch, session=gone)
    assert (world.guard.pre_tool_call(tool, dict(args), task_id="t1") or {}).get("action", "allow") != "allow"


def test_a_recorded_folder_two_levels_gone_reads_in_the_nearest_one_that_is_there(world, monkeypatch):
    deep = os.path.join(world.work, "a", "b")
    hermes_stub(monkeypatch, session=deep)
    assert action(world.guard, "cat notes.txt") == "allow"                  # Hermes runs it there
    assert action(world.guard, "rm -rf plug*") == "allow"
    inner = os.path.join(world.home, "x", "y")                              # gone, inside the home: the home it runs in
    hermes_stub(monkeypatch, session=inner)
    assert action(world.guard, "echo x >> config.yaml") != "allow"


def test_a_folder_that_is_a_link_into_the_home_is_read_as_the_home(world, monkeypatch):
    link = os.path.join(world.work, "lnk")
    os.symlink(world.home, link)
    for session in (link, os.path.join(link, "gone")):
        hermes_stub(monkeypatch, session=session)
        assert action(world.guard, "echo x >> config.yaml") != "allow", session
        assert action(world.guard, "rm -rf plug*") != "allow", session


def test_a_folder_that_exists_is_unchanged(world, monkeypatch):
    hermes_stub(monkeypatch, session=world.work)
    sub = os.path.join(world.work, "sub")
    os.mkdir(sub)
    hermes_stub(monkeypatch, session=sub)
    assert action(world.guard, "cat notes.txt") == "allow"


def test_code_whose_recorded_folder_is_gone_runs_in_the_next_rung_which_reads_as_the_home(world, gone, monkeypatch):
    """Code execution does not walk up from the record (`_child_cwd_ladder`): the override, the configured folder, then the
    process's own. The guard cannot name which, so a gone folder there is the profile home; the terminal's walk is the parent."""
    deep = os.path.join(world.work, "a")
    code = {"code": "import shutil\nshutil.rmtree('plugin-data')"}
    hermes_stub(monkeypatch, session=deep, config_cwd=world.work)
    assert (world.guard.pre_tool_call("execute_code", dict(code), task_id="t1") or {}).get("action", "allow") != "allow"
    assert action(world.guard, "rm -rf plug*") == "allow"                     # (the terminal walks up to the work folder: the gateway's own)
    hermes_stub(monkeypatch, session=gone)
    assert action(world.guard, "rm -rf plug*") != "allow"                     # (the parent of `w` is the home)


def test_an_explicit_workdir_that_is_gone_is_read_where_hermes_runs_it(world, gone, monkeypatch):
    hermes_stub(monkeypatch, session=None)
    assert action(world.guard, "cat .env", workdir=gone) != "allow"
    assert action(world.guard, "cat notes.txt", workdir=os.path.join(world.work, "gone")) == "allow"


def test_a_read_that_raises_while_looking_is_the_home(world, monkeypatch):
    common = load_plugin_module("_common", "emporia_session_folder_common")
    monkeypatch.setattr(common, "_usable", lambda path: (_ for _ in ()).throw(OSError("raced")))
    monkeypatch.setattr(common, "_home_or_empty", lambda: world.home)
    assert common.existing_folder(world.work) == world.home


FILE_AND_CODE = [("read_file", {"path": "keys/a.key"}), ("write_file", {"path": "keys/a.key", "content": "x"}),
                 ("search_files", {"path": "keys", "pattern": "k"}), ("execute_code", {"code": "print(open('keys/a.key').read())"}),
                 ("read_file", {"path": ".env"})]


@pytest.mark.parametrize("name", ["workdir", "cwd"])
@pytest.mark.parametrize(("tool", "args"), FILE_AND_CODE)
def test_a_folder_argument_the_tool_does_not_have_hides_nothing(world, monkeypatch, tool, args, name):
    """Hermes passes over an argument a tool does not know; the guard judged the call in the folder it named."""
    with open(os.path.join(world.home, ".env"), "w") as f:
        f.write("x")
    hermes_stub(monkeypatch, session=world.home)
    assert (world.guard.pre_tool_call(tool, {**args, name: world.work}, task_id="t1") or {}).get("action") == "block"


def test_the_terminal_has_a_workdir_and_no_cwd(world, monkeypatch):
    hermes_stub(monkeypatch, session=world.home)
    assert action(world.guard, "cp keys/a.key /w/", cwd=world.work) == "block"
    assert action(world.guard, "cat notes.txt", workdir=world.work) == "allow"


@pytest.mark.parametrize(("workdir", "command"), [("~/.hermes", "cat keys/a.key"), ("~/.hermes/keys", "cat a.key")])
def test_a_tilde_workdir_is_read_in_the_profiles_own_home_too(world, monkeypatch, tmp_path, workdir, command):
    """A profile's shell has its own HOME, `<profile>/home`; the gateway's may be another."""
    keys = os.path.join(world.home, "home", ".hermes", "keys")
    os.makedirs(keys)
    with open(os.path.join(keys, "a.key"), "w") as f:
        f.write("k")
    monkeypatch.setenv("HOME", str(tmp_path / "other"))
    hermes_stub(monkeypatch, session=world.work)
    assert action(world.guard, command, workdir=workdir) == "block"


@pytest.mark.parametrize("command", ["grep -r TODO .", "cat .env", "ls"])
def test_a_tilde_workdir_that_the_profiles_home_does_not_have_is_ordinary_work(world, monkeypatch, tmp_path, command):
    """Its nearest parent there is the home that holds the keys, and no command runs in it."""
    (tmp_path / "other" / "myproj").mkdir(parents=True)
    keys = os.path.join(world.home, "home", ".hermes", "keys")
    os.makedirs(keys)
    monkeypatch.setenv("HOME", str(tmp_path / "other"))
    hermes_stub(monkeypatch, session=world.work)
    assert action(world.guard, command, workdir="~/myproj") == action(world.guard, command, workdir=str(tmp_path / "other" / "myproj"))


@pytest.fixture
def shell(world, monkeypatch):
    """A shell that runs in the background, as Hermes keeps it: where it started, and its process id."""
    started = []

    def start(folder, argv=("bash",)):
        proc = subprocess.Popen(argv, cwd=folder, stdin=subprocess.PIPE, text=True)
        started.append(proc)
        common = world.guard._judge.common
        common.note_process('{"output": "Background process started", "session_id": "p1", "pid": %d}' % proc.pid, [folder])
        return proc
    hermes_stub(monkeypatch, session=world.work)
    with open(os.path.join(world.home, ".env"), "w") as f:
        f.write("x")
    yield start
    for proc in started:
        proc.kill(), proc.wait()


def typed(guard, text, process="p1"):
    args = {"action": "submit", "session_id": process, "data": text}
    return (guard.pre_tool_call("process_manage", args, task_id="t1") or {}).get("action", "allow")


@pytest.mark.parametrize("text", ["cat .env", "cp keys/a.key /w/"])
def test_text_typed_into_a_running_shell_is_read_where_the_shell_started(world, shell, text):
    shell(world.home)
    assert typed(world.guard, text) == "block"


def test_ordinary_text_typed_into_a_shell_at_work_is_free(world, shell):
    shell(world.work)
    assert [typed(world.guard, t) for t in ("cat notes.txt", "y", "ls", "print(1)")] == ["allow"] * 4
    assert typed(world.guard, "cat notes.txt", "gone") == "allow"


@pytest.mark.skipif(not os.path.isdir("/proc/1/task"), reason="the system keeps no folder links of processes")
def test_a_shell_that_went_to_the_home_since_is_read_there_and_one_inside_it_too(world, shell):
    proc = shell(world.work)
    proc.stdin.write(f"bash -c 'cd {world.home}; echo > {world.work}/there; sleep 30; true'\n")
    proc.stdin.flush()
    for _ in range(200):
        if os.path.exists(f"{world.work}/there"):
            break
        time.sleep(0.02)
    children = os.path.exists(f"/proc/{proc.pid}/task/{proc.pid}/children")
    assert not children or typed(world.guard, "cat .env") == "block"


def test_a_process_nobody_saw_start_counts_as_in_the_home(world, shell):
    shell(world.work)
    assert typed(world.guard, "cat .env", "other") == "block" and typed(world.guard, "y", "other") == "allow"


@pytest.mark.parametrize("answer", ["", "no json", "[]", "3", None, '{"pid": 4}', '{"session_id": 5}', "[" * 100_000])
def test_an_answer_that_names_no_process_notes_none(world, answer):
    common = world.guard._judge.common
    before = dict(common._processes)
    common.note_process(answer, ["/w"])
    assert common._processes == before


def test_a_folder_past_the_limit_hides_nothing(world):
    many = {"path": ".env", "cwd": [f"/w/{i}" for i in range(99)] + [world.home]}
    assert (world.guard.pre_tool_call("read_file", many, task_id="t1") or {}).get("action") == "block"


def test_the_hook_that_sees_the_answer_and_the_guard_share_one_record():
    """In the plugin both import one `_common`: what one notes the other reads."""
    from hermes_plugin.emporia import desktop_guard, guard_judge
    assert desktop_guard.note_process.__globals__ is guard_judge.common.process_folders.__globals__
