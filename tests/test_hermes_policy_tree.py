"""The Hermes command tree the key guard reads (`hermes_tree`) and the policy table over it (`hermes_policy`).

* the recorded tree (`hermes_tree.json`) is held against the table: every command of it has a row, every row names a
  command of it (the check that makes each Emporia release see the commands a new Hermes adds);
* a command line is read as Hermes's parser reads it (aliases, unique option prefixes, `--opt=value`, `-p NAME`);
* the tree the guard reads is always the recorded one: nothing of Hermes's is built, imported or called (catalog rule 9),
  and what a newer Hermes adds reads as unknown, which asks.
"""
from __future__ import annotations

import copy
import subprocess
import sys
import threading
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
               "hermes_tree": types.SimpleNamespace(mismatch=lambda: None)}
    monkeypatch.setattr(setup, "_sibling", lambda name: modules[name])
    notice = setup._unclassified_notice()
    assert "hermes plugin-made" in notice and "ask" in notice
    modules["hermes_policy"] = types.SimpleNamespace(unclassified=lambda: [])
    assert setup._unclassified_notice() == ""
    modules["hermes_tree"] = types.SimpleNamespace(mismatch=lambda: ("1.0.6", "1.0.9"))
    notice = setup._unclassified_notice()
    assert "1.0.9" in notice and "1.0.6" in notice and "asks" in notice


# -- the tree is the recorded one: nothing of Hermes's is built, imported or called ---------------------------------------
def _fake_hermes(monkeypatch, build, version="9.9.9"):
    """A process in which Hermes's own `hermes_cli.main` is loaded, with `build` as its parser builder."""
    main = types.ModuleType("hermes_cli.main")
    main._build_cli_parser = build
    monkeypatch.setitem(sys.modules, "hermes_cli.main", main)
    pkg = types.ModuleType("hermes_cli")
    pkg.__version__ = version
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)


def test_without_hermes_main_loaded_the_recorded_tree_is_used_and_nothing_is_built(tree, monkeypatch):
    monkeypatch.delitem(sys.modules, "hermes_cli.main", raising=False)
    root, source = tree.installed()
    assert source == "recorded" and root == tree.recorded()


def test_inside_a_running_hermes_the_tree_is_still_the_recorded_one_and_its_parser_is_never_built(tree, monkeypatch, tmp_path):
    """Catalog rule 9 (2.1.3 review): the hook path once built Hermes's parser in this process through a private call, on a
    thread joined for seconds under a lock. Now a Hermes that is loaded changes nothing: no build, no thread, no wait."""
    built = []

    def build():
        built.append(1)
        raise AssertionError("the plugin called Hermes's private parser builder")
    _fake_hermes(monkeypatch, build)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    before = threading.active_count()
    started = time.time()
    assert tree.installed() == (tree.recorded(), "recorded")
    assert tree.installed()[0] is tree.recorded()
    assert not built and threading.active_count() == before and time.time() - started < 0.5


def test_the_tree_module_names_nothing_private_of_hermes():
    source = (Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "hermes_tree.py").read_text(encoding="utf-8")
    assert "_build_cli_parser" not in source and "hermes_cli.main" not in source
    assert "import threading" not in source and "import hermes_cli" not in source and "from hermes_cli" not in source


def test_a_command_or_an_option_only_a_newer_hermes_has_asks(tree, policy):
    """The recorded tree is the installed Hermes's as of this release. A newer Hermes adds commands and options the tree
    lacks: each reads as unknown, and the policy asks (never an allow by a guess)."""
    root = tree.recorded()
    call = tree.read(["brand-new-command", "go"], root)
    assert call.unknown == "brand-new-command" and policy.classify(call).cls == policy.ASK
    call = tree.read(["status", "--brand-new-option"], root)
    assert policy.classify(call).cls in (policy.ASK, policy.PERSON)
    call = tree.read(["--brand-new-option", "status"], root)
    assert policy.classify(call).cls in (policy.ASK, policy.PERSON)


def test_mismatch_names_a_newer_running_hermes_and_nothing_else(tree, monkeypatch):
    have = tree.recorded() and tree._RECORDED["hermes"]
    monkeypatch.delitem(sys.modules, "hermes_cli", raising=False)
    assert tree.mismatch() is None                                     # no Hermes loaded here
    _fake_hermes(monkeypatch, lambda: None, version=have)
    assert tree.mismatch() is None                                     # the recorded one
    _fake_hermes(monkeypatch, lambda: None, version="0.0.1")
    assert tree.mismatch() is None                                     # an older one: the tree only has more than it
    _fake_hermes(monkeypatch, lambda: None, version="999.0.0")
    assert tree.mismatch() == (have, "999.0.0")
    _fake_hermes(monkeypatch, lambda: None, version="nightly")
    assert tree.mismatch() == (have, "nightly")                        # not comparable: said, not guessed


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


def test_a_saved_machine_s_description_is_the_person_s_to_change(tree, policy):
    """1.1.2: `machines describe` and `machines add --description` put text in the agent's prompt."""
    for text in ("machines describe box builds", "machines add box me@host --description builds"):
        call = tree.read(text.split(), tree.recorded())
        assert call.known and not call.unknown and call.path[1] in ("describe", "add")
        assert policy.classify(call).cls == policy.PERSON
    assert tree.read("machines add box me@host --description builds".split(), tree.recorded()).exact == {"--description"}
    assert ("machines", "describe") in policy.ROWS


@pytest.mark.parametrize("resolved, written", [("7.8.9", "7.8.9"), ("unknown", None)])
def test_the_recorder_names_the_version_hermes_works_out(tmp_path, resolved, written):
    """A source checkout has no install stamp, so its `__version__` is the placeholder "0.0.0": the recorder asks Hermes's
    own resolver instead, and records nothing when that cannot tell either."""
    checkout = tmp_path / "hermes"
    (checkout / "hermes_cli").mkdir(parents=True)
    (checkout / "hermes_cli" / "__init__.py").write_text('__version__ = "0.0.0"\n')
    (checkout / "hermes_cli" / "version_info.py").write_text(
        f"import types\ndef get_version_info():\n    return types.SimpleNamespace(base_version={resolved!r})\n")
    (checkout / "hermes_cli" / "main.py").write_text(
        "import argparse\ndef _build_cli_parser():\n    p = argparse.ArgumentParser()\n    s = p.add_subparsers()\n"
        "    for n in ['config', 'cron', 'skills', 'gateway', 'plugins'] + [f'c{i}' for i in range(30)]:\n"
        "        s.add_parser(n)\n    return p, s\n")
    script = Path(__file__).resolve().parents[1] / "scripts" / "record_hermes_tree.py"
    code = ("import importlib.util, sys\n"
            "spec = importlib.util.spec_from_file_location('rec', sys.argv[1])\n"
            "rec = importlib.util.module_from_spec(spec); spec.loader.exec_module(rec)\n"
            "print(rec.build(sys.argv[2])['hermes'])\n")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(script), str(checkout)], capture_output=True, text=True,
                         timeout=60, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    if written:
        assert out.returncode == 0 and out.stdout.strip() == written, out.stdout + out.stderr
    else:
        assert out.returncode != 0 and "does not say its version" in out.stderr, out.stdout + out.stderr
