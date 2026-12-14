"""The Hermes command tree the key guard reads (`hermes_tree`) and the policy table over it (`hermes_policy`).

* the recorded tree (`hermes_tree.json`) is held against the table: every command of it has a row, every row names a
  command of it (the check that makes each Emporia release see the commands a new Hermes adds);
* a command line is read as Hermes's parser reads it (aliases, unique option prefixes, `--opt=value`, `-p NAME`);
* the live tree is built lazily, once, in a process where Hermes's own `hermes_cli.main` is loaded, and any failure of
  it (a raise, an exit, a hang, an implausible tree) is the recorded tree, never a raise.
"""
from __future__ import annotations

import copy
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from tests.helpers.plugin import load_plugin_module

HERMES = Path("/opt/hermes")


@pytest.fixture()
def tree():
    return load_plugin_module("hermes_tree", "emporia_tree_{name}")


@pytest.fixture()
def policy(tree, monkeypatch):
    monkeypatch.setitem(sys.modules, "emporia_hermes_tree", tree)
    return load_plugin_module("hermes_policy", "emporia_policy_mod_{name}")


def test_the_recorded_tree_is_a_hermes_tree_and_every_command_of_it_has_a_row(tree, policy):
    """The release check: a command a newer Hermes adds shows here (record the tree again, then classify it)."""
    root = tree.recorded()
    assert tree.plausible(root)
    assert policy.unclassified(root) == []


def test_every_row_names_a_command_of_the_recorded_tree(tree, policy):
    assert policy.stale(tree.recorded()) == []


def test_the_table_has_the_four_classes_and_a_reason_for_every_row(policy):
    assert {cls for cls, _ in policy.ROWS.values()} == {policy.FREE, policy.LIMIT, policy.ASK, policy.PERSON}
    assert all(why.strip() for _, why in policy.ROWS.values())


def test_aliases_prefixes_values_and_the_profile_flag_are_read_as_hermes_reads_them(tree):
    root = tree.recorded()

    def read(text):
        return tree.read(text.split(), root)
    assert read("secrets bw status").path == ("secrets", "bitwarden", "status")
    assert read("cron add x").path == ("cron", "create")
    assert read("gui").path == ("desktop",)
    assert read("learning list").path == ("journey", "list")
    assert read("-p alpha secrets op sync --apply").path == ("secrets", "onepassword", "sync")
    assert read("--profile=a skills install foo").operands == ("foo",)
    assert "--show-keys" in read("dump --show-k").exact
    assert read("serve --ho=0.0.0.0").exact == {"--host"}
    assert read("update --ch").options >= {"--check", "--channel"} and not read("update --ch").exact
    assert read("frob x").known is False and read("frob x").unknown == "frob"
    assert read("sessions frob").path == ("sessions",) and read("sessions frob").unknown == "frob"
    assert read("secrets bw sync -h").helps


def test_an_option_that_takes_a_value_does_not_hide_the_command_after_it(tree):
    root = tree.recorded()
    assert tree.read(["--model", "x", "secrets", "bw", "sync"], root).path == ("secrets", "bitwarden", "sync")
    assert tree.read(["-c", "secrets", "bw", "sync"], root).path == ("secrets", "bitwarden", "sync")
    assert tree.read(["-palpha", "dump"], root).path == ("dump",)


def test_classify_options_operands_and_unknown_words(tree, policy):
    root = tree.recorded()

    def cls(text):
        return policy.classify(tree.read(text.split(), root)).cls
    assert cls("dump") == policy.FREE and cls("dump --show-k") == policy.PERSON
    assert cls("update") == policy.ASK and cls("update --check") == policy.FREE
    assert cls("update --check --yes") == policy.ASK and cls("update --ch") == policy.ASK
    assert cls("debug share --local") == policy.FREE and cls("debug share --local --no-redact") == policy.PERSON
    assert cls("skills install foo") == policy.FREE and cls("skills install emporia-setup") == policy.PERSON
    assert cls("skills update") == policy.FREE
    assert cls("secrets frobnicate") == policy.PERSON          # a verb a newer Hermes adds under a person's group
    assert cls("sessions frobnicate") == policy.ASK
    assert cls("cron frobnicate") == policy.ASK                 # under a free group: asks (the group's rows are closed)
    assert cls("brand-new-command") == policy.ASK
    assert policy.classify(tree.read(["brand-new-command"], root)).listed is False
    assert cls("emporia wallet status") == policy.LIMIT
    assert cls("--version") == policy.FREE and cls("") == policy.ASK and cls("-z hi") == policy.ASK


def test_a_group_with_free_rows_does_not_free_what_it_does_not_list(tree, policy):
    fake = copy.deepcopy(tree.recorded())
    fake["s"]["cron"]["s"]["brand-new"] = {"o": {}}
    assert policy.unclassified(fake) == [("cron", "brand-new")]
    fake["s"]["secrets"]["s"]["brand-new"] = {"o": {}}
    assert ("secrets", "brand-new") not in policy.unclassified(fake)           # a person's group covers it, and as a person's


def test_the_doctor_lists_the_commands_the_table_does_not_classify(tree, policy, monkeypatch):
    setup = load_plugin_module("setup_cli", "emporia_setup_policy_{name}")
    fake = copy.deepcopy(tree.recorded())
    fake["s"]["plugin-made"] = {"o": {}}
    modules = {"hermes_policy": types.SimpleNamespace(unclassified=lambda: policy.unclassified(fake)),
               "hermes_tree": types.SimpleNamespace(installed=lambda: (fake, "recorded"))}
    monkeypatch.setattr(setup, "_sibling", lambda name: modules[name])
    notice = setup._unclassified_notice()
    assert "hermes plugin-made" in notice and "recorded" in notice and "ask" in notice
    modules["hermes_policy"] = types.SimpleNamespace(unclassified=lambda: [])
    assert setup._unclassified_notice() == ""


# -- the live tree: lazy, once, and never a raise ---------------------------------------------------------------------------
def _fake_hermes(monkeypatch, build, version="9.9.9"):
    """A process in which Hermes's own `hermes_cli.main` is loaded, with `build` as its parser builder."""
    main = types.ModuleType("hermes_cli.main")
    main._build_cli_parser = build
    monkeypatch.setitem(sys.modules, "hermes_cli.main", main)
    pkg = types.ModuleType("hermes_cli")
    pkg.__version__ = version
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)


def _parser_with(commands):
    import argparse
    parser = argparse.ArgumentParser(prog="hermes")
    subs = parser.add_subparsers(dest="command")
    for name in commands:
        subs.add_parser(name)
    return parser, subs


NAMES = ("config", "cron", "skills", "gateway", "plugins", *[f"cmd{i}" for i in range(30)])


def test_without_hermes_main_loaded_the_recorded_tree_is_used_and_nothing_is_built(tree, monkeypatch):
    monkeypatch.delitem(sys.modules, "hermes_cli.main", raising=False)
    root, source = tree.installed()
    assert source == "recorded" and root == tree.recorded()


def test_the_live_tree_is_built_once_per_version_and_read_from_the_cache(tree, monkeypatch, tmp_path):
    built = []

    def build():
        built.append(1)
        return _parser_with(NAMES)
    _fake_hermes(monkeypatch, build)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert tree.installed()[1] == "live" and tree.installed()[1] == "live" and len(built) == 1
    assert "cmd7" in tree.installed()[0]["s"]
    _fake_hermes(monkeypatch, build, version="9.9.10")                 # another Hermes: built again
    assert tree.installed()[1] == "live" and len(built) == 2


def test_a_build_that_raises_exits_or_is_no_tree_falls_back_to_the_recorded_one(tree, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    def boom():
        raise RuntimeError("x")

    def leave():
        raise SystemExit(2)

    def small():
        return _parser_with(("config",))
    for number, build in enumerate((boom, leave, small, lambda: None)):
        _fake_hermes(monkeypatch, build, version=f"v{number}")
        assert tree.installed() == (tree.recorded(), "recorded")


def test_a_build_that_hangs_is_given_up_after_the_time_limit_once_per_process(tree, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(tree, "BUILD_SECONDS", 0.2)
    calls = []

    def slow():
        calls.append(1)
        time.sleep(1.5)
        return _parser_with(NAMES)
    _fake_hermes(monkeypatch, slow, version="slow")
    started = time.time()
    assert tree.installed() == (tree.recorded(), "recorded")
    assert tree.installed()[1] == "recorded"
    assert time.time() - started < 1.2 and len(calls) == 1


@pytest.mark.skipif(not (HERMES / "hermes_cli" / "main.py").exists() or not (HERMES / ".venv" / "bin" / "python").exists(),
                    reason="no Hermes checkout here")
def test_the_recorded_tree_is_the_installed_hermes_s_tree(tmp_path):
    """`scripts/record_hermes_tree.py --check` with the Hermes python, in a throwaway home (building writes folders)."""
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run([str(HERMES / ".venv" / "bin" / "python"), str(root / "scripts" / "record_hermes_tree.py"),
                          str(HERMES), "--check"], capture_output=True, text=True, timeout=120,
                         env={"HOME": str(tmp_path), "HERMES_HOME": str(tmp_path / ".hermes"), "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stdout + out.stderr


def test_reading_a_command_is_dictionary_lookups(tree, policy):
    root = tree.recorded()
    started = time.time()
    for _ in range(3000):
        policy.classify(tree.read(["-p", "alpha", "secrets", "bw", "sync", "--apply"], root))
    assert time.time() - started < 2.0


# -- the active profile's tree ------------------------------------------------------------------------------------------------
def _profile(root: Path, name: str, plugins=(), enabled=()) -> Path:
    home = root / name
    (home / "plugins").mkdir(parents=True)
    for plugin in plugins:
        (home / "plugins" / plugin).mkdir()
    (home / "config.yaml").write_text("plugins:\n  enabled: [" + ", ".join(enabled) + "]\n", encoding="utf-8")
    return home


def _building(tree, monkeypatch, seen):
    """A Hermes whose parser builder adds one command per plugin folder of the home in effect (as a plugin's CLI command is)."""
    def build():
        home = Path(tree._common.home())
        seen.append(str(home))
        return _parser_with(NAMES + tuple(sorted(p.name for p in (home / "plugins").iterdir())))
    _fake_hermes(monkeypatch, build)


def test_the_tree_is_the_active_profiles_and_a_plugin_command_of_it_asks(tree, policy, monkeypatch, tmp_path):
    seen: list[str] = []
    _building(tree, monkeypatch, seen)
    one, two = _profile(tmp_path, "one", plugins=("stubcmd",), enabled=("stubcmd",)), _profile(tmp_path, "two", plugins=("othercmd",))
    monkeypatch.setenv("HERMES_HOME", str(one))
    root, source = tree.installed()
    assert source == "live" and "stubcmd" in root["s"] and "othercmd" not in root["s"]
    assert ("stubcmd",) in policy.unclassified(root)            # (the stub's cmd0..29 are no row's either) known to the tree, not to the table: it asks
    assert policy.classify(tree.read(["stubcmd", "go"], root)).cls == policy.ASK
    monkeypatch.setenv("HERMES_HOME", str(two))
    other, _ = tree.installed()
    assert "othercmd" in other["s"] and "stubcmd" not in other["s"]
    monkeypatch.setenv("HERMES_HOME", str(one))
    assert tree.installed()[0] is root                                               # keyed apart, and remembered
    assert seen == [str(one), str(two)]


def test_a_plugin_turned_on_or_off_builds_the_tree_again(tree, monkeypatch, tmp_path):
    seen: list[str] = []
    _building(tree, monkeypatch, seen)
    home = _profile(tmp_path, "one", plugins=("stubcmd",), enabled=())
    monkeypatch.setenv("HERMES_HOME", str(home))
    tree.installed()
    (home / "config.yaml").write_text("plugins:\n  enabled: [stubcmd, and-more]\n", encoding="utf-8")
    tree.installed()
    assert len(seen) == 2


def test_another_profile_named_in_the_command_is_never_built(tree, policy, monkeypatch, tmp_path):
    seen: list[str] = []
    _building(tree, monkeypatch, seen)
    one = _profile(tmp_path, "one")
    _profile(tmp_path, "other", plugins=("theirs",))
    monkeypatch.setenv("HERMES_HOME", str(one))
    root, _ = tree.installed()
    call = tree.read(["-p", "other", "theirs", "run"], root)
    assert call.unknown == "theirs" and policy.classify(call).cls == policy.ASK
    assert seen == [str(one)]


def test_a_home_that_cannot_be_resolved_is_the_recorded_tree(tree, monkeypatch, tmp_path):
    _fake_hermes(monkeypatch, lambda: _parser_with(NAMES))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "gone"))
    assert tree.installed() == (tree.recorded(), "recorded")


def test_a_build_in_another_home_than_the_keys_is_dropped(tree, monkeypatch, tmp_path):
    """Hermes binds a home to the context of a request; a build that sees another home than the key names is not kept."""
    home = _profile(tmp_path, "one")
    monkeypatch.setenv("HERMES_HOME", str(home))
    _fake_hermes(monkeypatch, lambda: _parser_with(NAMES))
    real = tree._common.home
    calls = []

    def moving():
        calls.append(1)
        return real() if len(calls) == 1 else tmp_path / "elsewhere"
    monkeypatch.setattr(tree._common, "home", moving)
    assert tree.installed() == (tree.recorded(), "recorded")


def test_the_tree_is_built_in_the_callers_own_context_not_the_threads_empty_one(tree, monkeypatch, tmp_path):
    """rel-inl2 should-fix: Hermes binds the active profile's home to a context variable of the caller; the build thread
    starts with an empty context, so it must run in a copy of the caller's, taken in `installed`."""
    import contextvars
    bound = contextvars.ContextVar("emporia_test_bound", default="empty")
    seen = []

    def build():
        seen.append(bound.get())
        return _parser_with(NAMES)
    _fake_hermes(monkeypatch, build)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    bound.set("callers")
    assert tree.installed()[1] == "live"
    assert seen == ["callers"]
