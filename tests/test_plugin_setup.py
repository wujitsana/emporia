"""P295: `hermes emporia setup` — which profile becomes the agent, and what it writes."""
import argparse
import contextlib
import re
import os
import importlib.util
import sys
from pathlib import Path

import pytest
from tests.helpers.cli_parser import register_cli

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("emporia_setup_cli", REPO / "hermes_plugin" / "emporia" / "setup_cli.py")
setup_cli = importlib.util.module_from_spec(spec)
sys.modules["emporia_setup_cli"] = setup_cli
spec.loader.exec_module(setup_cli)


@pytest.fixture(autouse=True)
def _relays_answer(monkeypatch):
    monkeypatch.setattr(setup_cli, "_probe_relay", lambda url: "ok")
    # A git worktree has no .venv of its own (the main checkout does): the tests stub the commands that
    # would run in it, so only its existence is checked; give it one when it is missing.
    real = setup_cli.python_of
    monkeypatch.setattr(setup_cli, "python_of", lambda rt: real(rt) if real(rt).exists() else Path(sys.executable))
    # With python_of mapped to the interpreter running the tests, a real install would land in THAT venv (11-24: a
    # test that fell through to install_runtime rewrote the dev venv's editable link, and the agents that start their
    # MCP server from it could not import emporia). A test that does not stub `_run` may not install anything.
    real_run = setup_cli._run

    def _no_real_install(argv, cwd=None, env=None):
        words = [str(a) for a in argv]
        if ("pip" in words and "install" in words) or words[1:2] == ["sync"] or ("-m" in words and "venv" in words):
            pytest.fail(f"a test reached a real package install: {' '.join(words[:6])}")
        return real_run(argv, cwd, env)
    monkeypatch.setattr(setup_cli, "_run", _no_real_install)


def _args(**kw):
    return argparse.Namespace(**{"profile": None, "here": False, "relay": "https://r.test", "rest": [],
                                 **kw})


def test_it_asks_current_or_new_and_recommends_new(monkeypatch):
    monkeypatch.setattr(setup_cli, "_profile_exists", lambda name: False)
    monkeypatch.setattr(setup_cli.name_words, "taken_on", lambda relay, name: False)      # no network in tests
    answers = iter(["", ""])                                     # Enter, Enter: the recommended new profile, a word pair
    name, new = setup_cli.choose_profile(_args(), "default", True, lambda q: next(answers))
    assert new and re.fullmatch(r"[a-z]+-[a-z]+", name) and "emporia" not in name
    answers = iter(["2"])
    assert setup_cli.choose_profile(_args(), "alpha", True, lambda q: next(answers)) == ("alpha", False)
    answers = iter(["1", "Default", "shop"])                     # `default` is the root: asked again
    assert setup_cli.choose_profile(_args(), "default", True, lambda q: next(answers)) == ("shop", True)


def test_without_a_terminal_it_asks_nothing_and_needs_the_choice_as_a_flag(capsys):
    assert setup_cli.choose_profile(_args(), "default", False) is None
    assert setup_cli.choose_profile(_args(here=True), "default", False) == ("default", False)
    assert setup_cli.choose_profile(_args(profile="shop"), "default", False) == ("shop", True)
    assert setup_cli.choose_profile(_args(profile="alpha"), "alpha", False) == ("alpha", False)
    monkeypatch_tty = type("NoTty", (), {"isatty": staticmethod(lambda: False)})()
    real, sys.stdin = sys.stdin, monkeypatch_tty
    try:
        assert setup_cli.cmd_setup(_args()) == 2
    finally:
        sys.stdin = real
    out = capsys.readouterr().out
    assert "--agent-profile NAME" in out and "--profile NAME" not in out.replace("--agent-profile", "")   # the message names the placeholders (rel-setup)


def _fake_hermes(monkeypatch, returncode):
    calls = []

    def run(argv, **kw):
        calls.append((list(argv), kw))
        return type("R", (), {"returncode": returncode})()

    monkeypatch.setattr(setup_cli.shutil, "which", lambda n: "/bin/hermes")
    monkeypatch.setattr(setup_cli.subprocess, "run", run)
    return calls


def test_the_plugin_comes_from_the_catalog_only_and_never_forces(monkeypatch, capsys):
    calls = _fake_hermes(monkeypatch, 0)
    assert setup_cli._install_plugin_into("shop") is True
    assert [a for a, _ in calls] == [["/bin/hermes", "-p", "shop", "plugins", "install", "emporia", "--enable"]]
    assert calls[0][1]["stdin"] is setup_cli.subprocess.DEVNULL


def test_a_failed_catalog_install_stops_with_the_catalog_command_and_no_git_fallback(monkeypatch, capsys):
    calls = _fake_hermes(monkeypatch, 1)
    assert setup_cli._install_plugin_into("shop") is False
    assert len(calls) == 1, "no second, git-URL install"
    out = capsys.readouterr().out
    assert "hermes -p shop plugins install emporia --enable" in out
    assert "--ref" not in out and "github.com" not in out


def test_no_git_url_install_path_or_plugin_source_option_remains():
    parser = argparse.ArgumentParser()
    register_cli(parser)
    assert "--plugin-source" not in set(_option_strings(parser))
    assert not hasattr(setup_cli, "installed_ref")


def _option_strings(parser):
    for action in parser._actions:
        yield from action.option_strings
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                yield from _option_strings(sub)


def test_no_option_of_hermes_emporia_is_one_hermes_takes_for_itself():
    """Release review (11-06): Hermes reads `--profile NAME`, `--profile=NAME` and `-p NAME` anywhere
    on its command line as its own profile switch, and strips them before a plugin's parser runs.
    `hermes emporia setup --profile shop` therefore never reached setup ("Profile 'shop' does not
    exist"). The agent profile is `--agent-profile`."""
    parser = argparse.ArgumentParser()
    register_cli(parser)
    options = set(_option_strings(parser))
    assert not {o for o in options if o in ("-p", "--profile") or o.startswith("--profile=")}, options
    setup = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices["setup"]
    args = setup.parse_args(["--agent-profile", "shop", "--relay", "https://r.test", "--", "--role", "marketplace"])
    assert (args.profile, args.relay, args.rest) == ("shop", "https://r.test", ["--", "--role", "marketplace"])


@pytest.mark.parametrize("bad", ["../escape", "a/b", "-dash", "Bad Name", "x" * 65, "root", "default"])
def test_a_profile_name_is_held_to_hermess_rules_before_anything_runs(monkeypatch, capsys, bad):
    """Review follow-up L7: `--profile NAME` came back from `choose_profile` unchecked, and
    `_profile_exists`, `_has_agent` and `_remove_profile` built `profiles/<NAME>` paths from it."""
    ran = []
    for f in ("_emporia", "runtime", "_profile_exists", "_has_agent", "_remove_profile", "_install_plugin_into"):
        monkeypatch.setattr(setup_cli, f, lambda *a, f=f, **k: ran.append(f))
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "alpha")
    assert setup_cli.cmd_setup(_args(profile=bad)) == 2
    assert ran == [], ran
    assert "not a profile name Hermes accepts" in capsys.readouterr().out


def test_a_good_profile_name_is_taken_as_hermes_spells_it():
    assert setup_cli.choose_profile(_args(profile="Shop"), "alpha", False) == ("shop", True)
    assert setup_cli.choose_profile(_args(profile="default"), "default", False) == ("default", False)


def test_the_profile_name_rule_is_hermess_mirrored_not_imported():
    """Catalog rule 9: the plugin imports no private Hermes module where it can do without, so
    setup_cli mirrors hermes_cli.profiles' name rule. Here (a test, not the plugin) the mirror
    is held to Hermes's own, asked through Hermes's interpreter."""
    import inspect
    import json
    import subprocess
    assert "hermes_cli" not in inspect.getsource(setup_cli._valid_profile_name)
    hermes_py = Path("/opt/hermes/.venv/bin/python")
    if not hermes_py.exists():
        pytest.skip("no Hermes install here")
    names = ["shop", "a", "a" * 64, "a" * 65, "x-y_z9", "-a", "_a", "A", "a b", "../x", "a/b", "é",
             "root", "hermes", "tmp", "test", "sudo", "0day"]
    probe = ("import json, sys\nfrom hermes_cli import profiles\nok = {}\n"
             "for n in json.loads(sys.argv[1]):\n"
             "    try:\n        profiles.validate_profile_name(n); ok[n] = True\n"
             "    except ValueError:\n        ok[n] = False\n"
             "print(json.dumps({'ok': ok, 'reserved': sorted(profiles._RESERVED_NAMES)}))")
    out = subprocess.run([str(hermes_py), "-c", probe, json.dumps(names)], cwd="/opt/hermes",
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-1000:]
    hermes = json.loads(out.stdout.strip().splitlines()[-1])
    assert sorted(setup_cli._RESERVED_NAMES) == hermes["reserved"]
    for name in names:
        assert setup_cli._valid_profile_name(name) == hermes["ok"][name], name


def test_it_runs_setup_agent_for_the_chosen_profile_only(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: True)       # setup agent wrote the agent
    monkeypatch.setattr(setup_cli, "_emporia", lambda rt, *a: ran.append(a) or 0)
    assert setup_cli.checkout() == REPO                          # in this repo the checkout is the runtime
    assert setup_cli.cmd_setup(_args(profile="shop", relay="https://r.test", rest=["--", "--role", "marketplace"])) == 0
    assert ran == [("setup", "agent", "shop", "--plugin-closes", "--relay-url", "https://r.test", "--role", "marketplace"),
                   ("welcome", "shop", "--short")]                # then the read-only "you're in" block (the plugin's setup closes it: --plugin-closes, --short)
    out = capsys.readouterr().out
    # P296, then the setup-ease close (12-14): the one step left, then what to say to it, then where to look if wrong
    assert "hermes gateway restart" in out and "hermes -p shop" in out and "hermes -p shop emporia doctor" in out


def test_setup_without_a_terminal_requires_a_relay_and_has_no_default(monkeypatch, capsys):
    """Review: no --relay and no terminal fell back to the author's server. A new agent's setup stops
    before installing or writing anything and says to pass --relay."""
    ran = []
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    monkeypatch.setattr(setup_cli, "_emporia", lambda rt, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli.sys, "stdin", type("S", (), {"isatty": lambda self: False})())
    assert setup_cli.cmd_setup(_args(profile="shop", relay=None, rest=[])) == 2
    out = capsys.readouterr().out
    assert "pass --relay URL" in out and ran == []
    assert "wujitsana.net" not in out and "wujitsana.net" not in setup_cli.HERE.joinpath("setup_cli.py").read_text()


def test_no_child_of_the_plugin_inherits_an_approval_bypass(monkeypatch, tmp_path):
    """Rule 12, every child: runtime, `hermes` children, git/pip/uv (`_tool_env`), the settings writer."""
    from emporia import hermes_settings
    bypass = {"HERMES_YOLO_MODE", "HERMES_YOLO", "HERMES_ACCEPT_HOOKS", "HERMES_ACP_AUTO_APPROVE"}
    for name in bypass:
        monkeypatch.setenv(name, "1")
    for env in (setup_cli._child_env(), setup_cli._child_env(runtime=True), setup_cli._tool_env(),
                hermes_settings._env(tmp_path)):
        assert not bypass & set(env)


def test_an_index_url_that_may_hold_credentials_reaches_only_pip_and_uv(monkeypatch, tmp_path):
    monkeypatch.setenv("PIP_INDEX_URL", "https://user:pw@index.example/simple")
    monkeypatch.setenv("UV_INDEX_URL", "https://user:pw@index.example/simple")
    monkeypatch.setenv("NO_COLOR", "1")
    assert {"PIP_INDEX_URL", "UV_INDEX_URL"} <= set(setup_cli._tool_env())
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "", ""
    monkeypatch.setattr(setup_cli.subprocess, "run", lambda argv, **kw: seen.append((argv[0], kw["env"])) or Done())
    setup_cli._run(["git", "--version"])
    setup_cli._run(["uv", "--version"])
    assert not {"PIP_INDEX_URL", "UV_INDEX_URL"} & set(seen[0][1]), "git gets none"
    assert {"PIP_INDEX_URL", "UV_INDEX_URL"} <= set(seen[1][1])
    for env in (setup_cli._child_env(), setup_cli._child_env(runtime=True)):
        assert not {"PIP_INDEX_URL", "UV_INDEX_URL"} & set(env) and env["NO_COLOR"] == "1"


def test_a_relay_url_after_the_dashes_counts_as_a_relay_without_a_terminal(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    monkeypatch.setattr(setup_cli, "_emporia", lambda rt, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli.sys, "stdin", type("S", (), {"isatty": lambda self: False})())
    assert setup_cli.cmd_setup(_args(profile="shop", relay=None, rest=["--", "--relay-url", "https://r.test"])) == 0
    assert ran[0] == ("setup", "agent", "shop", "--plugin-closes", "--relay-url", "https://r.test")


def test_only_the_vault_a_key_source_names_is_handed_and_env_links_only_from_key_sources(monkeypatch):
    """S2: not every vault prefix; `env:NAME` is followed from the five *_KEY_SOURCE settings only."""
    held = {"EMPORIA_AGENT_ID": "alpha", "EMPORIA_IDENTITY_KEY_SOURCE": "cmd:op read x",
            "EMPORIA_ABOUT": "env:OPENROUTER_API_KEY", "OPENROUTER_API_KEY": "sk",
            "OP_SERVICE_ACCOUNT_TOKEN": "tok", "AWS_SECRET_ACCESS_KEY": "aws", "BW_SESSION": "bw"}
    monkeypatch.setattr(setup_cli, "_setting", lambda name: held.get(name, ""))
    import types
    monkeypatch.setattr(setup_cli, "_host", types.SimpleNamespace(current_secret_scope=lambda: held))
    got = setup_cli._profile_values()
    assert got["OP_SERVICE_ACCOUNT_TOKEN"] == "tok"
    assert not {"AWS_SECRET_ACCESS_KEY", "BW_SESSION", "OPENROUTER_API_KEY"} & got.keys()
    held["EMPORIA_X402_PHRASE_SOURCE"] = "env:OPENROUTER_API_KEY"
    assert setup_cli._profile_values()["OPENROUTER_API_KEY"] == "sk"       # a key source, so it is the key's name


def test_a_relay_started_from_the_plugin_gets_none_of_the_agents_settings(monkeypatch):
    """S5: `hermes emporia relay start` ran the relay with the agent's minimal env and EMPORIA_NO_DOTENV=1, so
    it lost its own settings. It gets the process's environment less what was handed to the runtime."""
    monkeypatch.setattr(setup_cli, "_profile_values", lambda: {"EMPORIA_AGENT_ID": "alpha", "EMPORIA_X402_MAINNET": "1"})
    monkeypatch.setenv("HERMES_HOME", "/h")
    env = setup_cli._child_env(runtime=True)
    assert env["EMPORIA_HANDED_NAMES"] == "EMPORIA_AGENT_ID,EMPORIA_X402_MAINNET" and env["EMPORIA_NO_DOTENV"] == "1"
    from emporia import cli
    with pytest.MonkeyPatch.context() as m:
        for k in [k for k in os.environ if k.startswith("EMPORIA_")]:
            m.delenv(k)
        m.setattr(os, "environ", {**env, "EMPORIA_RELAY_PORT": "9000"})
        relay = cli._relay_start_env()
    assert relay == {k: v for k, v in env.items() if not k.startswith("EMPORIA_")} | {"EMPORIA_RELAY_PORT": "9000"}
    with pytest.MonkeyPatch.context() as m:
        m.delenv("EMPORIA_HANDED_NAMES", raising=False)
        assert cli._relay_start_env() is None, "from a shell the relay inherits the environment as before"


def test_a_catalog_runtime_is_pinned_to_a_full_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_cli, "SOURCE_FILE", tmp_path / "s.json")
    (tmp_path / "s.json").write_text('{"repo": "https://github.com/x/y", "sha": "abc"}')
    try:
        setup_cli.install_runtime(say=lambda *a: None)
        raise AssertionError("a short sha must be refused")
    except setup_cli.SetupFailed as exc:
        assert "pinned commit" in str(exc)


def test_the_pinned_runtime_is_unset_or_a_full_commit_of_this_repo():
    """P295: scripts/pin_plugin_runtime.py writes it at release; between releases it is empty.
    Catalog rule 3: with the commit, the tree it holds."""
    import json
    data = json.loads((REPO / "hermes_plugin" / "emporia" / "emporia_source.json").read_text())
    assert data["repo"] == "https://github.com/wujitsana/emporia"
    full = set("0123456789abcdef")
    assert data["sha"] == "" or (len(data["sha"]) == 40 and set(data["sha"]) <= full)
    assert data["tree"] == "" or (len(data["tree"]) == 40 and set(data["tree"]) <= full)
    assert bool(data["sha"]) == bool(data["tree"])


def test_the_catalog_build_has_no_way_to_run_another_runtime():
    """Catalog rule 3: `--runtime-from` is gone from setup and update; the runtime comes only
    from the https source and commit emporia_source.json pins."""
    import inspect
    parser = argparse.ArgumentParser()
    register_cli(parser)
    for argv in (["setup", "--runtime-from", "/somewhere"], ["update", "--runtime-from", "/somewhere"]):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)
    assert list(inspect.signature(setup_cli.install_runtime).parameters) == ["say", "target"]
    src = (REPO / "hermes_plugin" / "emporia" / "setup_cli.py").read_text()
    assert "runtime-from" not in src and "runtime_from" not in src


def test_the_pin_script_records_the_commit_and_its_tree(tmp_path, monkeypatch):
    """Catalog rule 3: scripts/pin_plugin_runtime.py writes the commit and the tree it holds,
    which setup checks after checkout."""
    import json
    import subprocess
    spec = importlib.util.spec_from_file_location("pin_script", REPO / "scripts" / "pin_plugin_runtime.py")
    pin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pin)
    sha, tree = "1" * 40, "2" * 40
    answers = {("status", "--porcelain", "--untracked-files=no"): "", ("rev-parse", "HEAD"): sha,
               ("rev-parse", f"{sha}^{{tree}}"): tree}
    monkeypatch.setattr(pin, "git", lambda *a: answers[a])
    monkeypatch.setattr(pin.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="origin/main\n", stderr=""))
    # the security follow-up's check that the hash-locked export is in step with uv.lock
    monkeypatch.setattr(pin, "committed_requirements", lambda s: "locked\n")
    monkeypatch.setattr(pin, "export_requirements", lambda s=None: "locked\n")
    source = tmp_path / "emporia_source.json"
    source.write_text('{"repo": "https://github.com/wujitsana/emporia", "sha": "", "tree": ""}\n')
    monkeypatch.setattr(pin, "SOURCE", source)
    releases = tmp_path / "releases.json"                     # the pin writes the release's entry too: never the repo's own file
    releases.write_text((REPO / "releases.json").read_text())
    monkeypatch.setattr(pin, "RELEASES", releases)
    assert pin.main([]) == 0
    assert json.loads(source.read_text()) == {"repo": "https://github.com/wujitsana/emporia", "sha": sha,
                                              "tree": tree}
    latest = json.loads(releases.read_text())["latest"]
    assert (latest["sha"], latest["tree"], latest["version"]) == (sha, tree, pin.plugin_version())


def _repo(tmp_path):
    """A small git repo with one commit: (path, sha, tree)."""
    import subprocess
    repo = tmp_path / "src-repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True,
                                    check=True).stdout.strip()
    run("init", "-q")
    (repo / "code.py").write_text("print('reviewed')\n")
    run("add", "code.py")
    run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    return repo, run("rev-parse", "HEAD"), run("rev-parse", "HEAD^{tree}")


def test_the_runtime_is_verified_against_the_pinned_commit_and_tree(tmp_path):
    """Catalog rule 3: after checkout, HEAD is the pinned commit, its tree is the recorded tree,
    and no tracked file was changed; anything else refuses to run."""
    repo, sha, tree = _repo(tmp_path)
    setup_cli.verify_runtime(repo, sha, tree)                                   # exactly the pin
    setup_cli.verify_runtime(repo, sha)                                         # no tree recorded yet
    with pytest.raises(setup_cli.SetupFailed, match="not the pinned"):
        setup_cli.verify_runtime(repo, "b" * 40, tree)
    with pytest.raises(setup_cli.SetupFailed, match="tree"):
        setup_cli.verify_runtime(repo, sha, "c" * 40)
    (repo / "code.py").write_text("print('changed here')\n")
    with pytest.raises(setup_cli.SetupFailed, match="differ from the pinned commit"):
        setup_cli.verify_runtime(repo, sha, tree)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_changed_file_the_index_was_told_to_ignore_is_still_refused(tmp_path, flag):
    """Found integrating the catalog work: `git status` reads the index, and an index told to
    look away from a file (assume-unchanged, skip-worktree) passes it changed. The files'
    own bytes are compared with the pinned tree."""
    import subprocess
    repo, sha, tree = _repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "update-index", flag, "code.py"], check=True)
    (repo / "code.py").write_text("print('changed, and the index looks away')\n")
    assert not subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True,
                              text=True).stdout.strip(), "git status alone sees nothing"
    with pytest.raises(setup_cli.SetupFailed, match="differ from the pinned commit:\ncode.py"):
        setup_cli.verify_runtime(repo, sha, tree)
    (repo / "code.py").unlink()
    with pytest.raises(setup_cli.SetupFailed, match="differ from the pinned commit"):
        setup_cli.verify_runtime(repo, sha, tree)


@pytest.mark.parametrize("extra", ["src/emporia/modules/extra.py", "src/sitecustomize.py", "src/x.pth",
                                   "src/emporia/stale.pyc", "installer/helper.py"])
def test_code_no_commit_holds_is_refused_beside_the_runtime(tmp_path, extra):
    """emporia.modules imports every module in its folder, and an editable install puts `src`
    on sys.path (a sitecustomize there runs at every start): code beside the pinned files would
    run as the reviewed runtime. A cache in __pycache__, or another untracked file, is fine."""
    repo, sha, tree = _repo(tmp_path)
    cache = repo / "src" / "emporia" / "__pycache__" / "cli.cpython-313.pyc"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"cache")
    (repo / "src" / "emporia.egg-info").mkdir()
    (repo / "src" / "emporia.egg-info" / "PKG-INFO").write_text("Name: emporia\n")
    setup_cli.verify_runtime(repo, sha, tree)
    (repo / extra).parent.mkdir(parents=True, exist_ok=True)
    (repo / extra).write_text("print('not reviewed')\n")
    with pytest.raises(setup_cli.SetupFailed, match="code the pinned commit does not hold"):
        setup_cli.verify_runtime(repo, sha, tree)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_installing_puts_back_a_file_the_index_was_told_to_ignore(tmp_path, monkeypatch, flag):
    """The index is rebuilt from the pinned tree before the forced checkout, so a file hidden
    from it is restored rather than kept (and then refused) — update repairs the runtime.
    (`checkout --force` alone keeps a skip-worktree file as it is.)"""
    import subprocess
    repo, sha, tree = _repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "update-index", flag, "code.py"], check=True)
    (repo / "code.py").write_text("print('changed')\n")
    (repo / ".venv").mkdir()
    (repo / ".venv" / setup_cli._INSTALLED).write_text(sha + "\n")     # its packages: this commit's
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.test/e"], check=True)
    assert setup_cli._sync_runtime(lambda *a: None, repo, "https://example.test/e", sha, tree) == repo
    assert (repo / "code.py").read_text() == "print('reviewed')\n"


@pytest.mark.parametrize("hide", [False, True])
def test_an_update_removes_the_files_the_new_pin_no_longer_has(tmp_path, monkeypatch, hide):
    """11-30 update-path test: 2.1.0's runtime moving to 2.1.1 was refused, "code the pinned commit does not hold:
    src/emporia/cli.py" — the index was rebuilt from the new pin before the checkout, so the files the new release
    deleted fell out of it and stayed behind as untracked code. Now the checkout moves from the commit the runtime is
    at, and removes them; a file the old index was told to ignore is still put right."""
    import subprocess
    git = lambda d, *a: subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True,
                                       check=True).stdout.strip()
    src = tmp_path / "upstream"
    (src / "src" / "emporia").mkdir(parents=True)
    git(src, "init", "-q")
    (src / "src" / "emporia" / "cli.py").write_text("OLD = 1\n")
    (src / "src" / "emporia" / "kept.py").write_text("V = 1\n")
    git(src, "add", "-A")
    git(src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "2.1.0")
    old = git(src, "rev-parse", "HEAD")
    git(src, "rm", "-q", "src/emporia/cli.py")
    (src / "src" / "emporia" / "kept.py").write_text("V = 2\n")
    git(src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "2.1.1")
    new, tree = git(src, "rev-parse", "HEAD"), git(src, "rev-parse", "HEAD^{tree}")
    repo = f"file://{src}"
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "_install_packages", lambda *a: None)
    rt = tmp_path / "runtime"
    assert setup_cli._sync_runtime(lambda *a: None, rt, repo, old, "") == rt          # a fresh install of 2.1.0
    assert (rt / "src" / "emporia" / "cli.py").exists()
    if hide:
        git(rt, "update-index", "--skip-worktree", "src/emporia/kept.py")
        (rt / "src" / "emporia" / "kept.py").write_text("V = 'edited'\n")
    assert setup_cli._sync_runtime(lambda *a: None, rt, repo, new, tree) == rt        # the update
    assert not (rt / "src" / "emporia" / "cli.py").exists()
    assert (rt / "src" / "emporia" / "kept.py").read_text() == "V = 2\n"
    setup_cli.verify_runtime(rt, new, tree)


def test_a_catalog_runtime_holds_no_updater_and_still_verifies(tmp_path, monkeypatch):
    """Catalog rule 3: the updaters of the standalone installs are stripped from a runtime the plugin installs. The rest is
    held to the pin byte for byte, and an updater that is there again must be the pin's own."""
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", str(src), *a], capture_output=True, text=True, check=True).stdout.strip()
    src = tmp_path / "upstream"
    names = setup_cli.runtime_swap.UPDATERS
    for name in (*names, "src/emporia/kept.py"):
        assert name.endswith("kept.py") or (REPO / name).is_file(), name
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(f"NAME = {name!r}\n")
    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")
    sha, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "_install_packages", lambda *a: None)
    rt = tmp_path / "home" / "plugin-data" / "emporia" / ("runtime-" + sha[:12])
    for _ in range(2):                                      # a fresh install, and the same command again
        setup_cli._sync_runtime(lambda *a: None, rt, f"file://{src}", sha, tree)
        assert not any((rt / n).exists() for n in names) and (rt / "src/emporia/kept.py").is_file()
        setup_cli.verify_runtime(rt, sha, tree)
    (rt / "src" / "extra.py").write_text("X = 1\n")            # a repair in place that is refused leaves none behind either
    with pytest.raises(setup_cli.SetupFailed, match="does not hold"):
        setup_cli._sync_runtime(lambda *a: None, rt, f"file://{src}", sha, tree)
    assert not any((rt / n).exists() for n in names)
    (rt / "src" / "extra.py").unlink()
    git("checkout", "-q", sha)
    for n in names:                                         # a stage killed before the strip, used again
        (rt / n).write_bytes((src / n).read_bytes())
    setup_cli._verify_stripped(rt, sha, tree)
    assert not any((rt / n).exists() for n in names)
    (rt / names[0]).write_text("NAME = 'changed'\n")
    with pytest.raises(setup_cli.SetupFailed, match="differ from the pinned commit"):
        setup_cli.verify_runtime(rt, sha, tree)
    (rt / names[0]).unlink()
    (rt / "src/emporia/kept.py").unlink()                   # any other missing file is refused, as before
    with pytest.raises(setup_cli.SetupFailed, match="differ from the pinned commit"):
        setup_cli.verify_runtime(rt, sha, tree)
    checkout = tmp_path / "checkout"                        # not a runtime of the plugin: nothing is taken out
    setup_cli._sync_runtime(lambda *a: None, checkout, f"file://{src}", sha, tree)
    assert all((checkout / n).is_file() for n in names)


def test_status_says_when_the_runtime_is_not_the_verified_pin(tmp_path, monkeypatch):
    repo, sha, tree = _repo(tmp_path)
    rt = tmp_path / "home" / "plugin-data" / "emporia" / "runtime"
    rt.parent.mkdir(parents=True)
    repo.rename(rt)
    src = {"repo": "https://github.com/wujitsana/emporia", "sha": sha, "tree": tree}
    monkeypatch.setattr(setup_cli, "_origin", lambda r: src["repo"])
    assert setup_cli.runtime_note(rt, src) == "pinned, verified"
    (rt / "code.py").write_text("print('changed here')\n")
    assert "not the pinned" in setup_cli.runtime_note(rt, src) and "hermes emporia update" in setup_cli.runtime_note(rt, src)
    monkeypatch.setattr(setup_cli, "_origin", lambda r: "file:///elsewhere")
    assert "not the pinned source" in setup_cli.runtime_note(rt, src)
    assert "pins no runtime" in setup_cli.runtime_note(rt, {**src, "sha": ""})


def test_status_in_a_profile_with_no_agent_names_the_profiles_that_hold_one(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "_setting", lambda n: "")
    monkeypatch.setattr(setup_cli, "_agent_profiles_elsewhere", lambda: ["amber-heron"])
    assert setup_cli.cmd_status(_args()) == 1
    out = capsys.readouterr().out
    assert "`hermes -p amber-heron emporia status`" in out and "not set up" not in out and "not installed" not in out


def test_status_says_whether_the_relay_has_the_agent(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "runtime", lambda: REPO)
    settings = {"EMPORIA_AGENT_ID": "shop", "EMPORIA_RELAY_URL": "https://r.test"}
    monkeypatch.setattr(setup_cli, "_setting", lambda n: settings.get(n, ""))
    monkeypatch.setattr(setup_cli, "_registered", lambda relay, agent: False)
    assert setup_cli.cmd_status(_args()) == 1
    assert "not registered yet" in capsys.readouterr().out
    monkeypatch.setattr(setup_cli, "_registered", lambda relay, agent: True)
    assert setup_cli.cmd_status(_args()) == 0
    out = capsys.readouterr().out
    assert "Relay   : registered" in out
    assert "Remove  : hermes emporia agent delete shop, then hermes profile delete" in out


def test_a_fresh_clone_is_checked_out_even_when_its_head_is_the_pinned_commit(tmp_path, monkeypatch):
    """P296, found by the end-to-end run: a --no-checkout clone has no files yet, and a
    release's pinned commit is its branch's tip, so HEAD already matches. Catalog rule 3: the
    checkout is forced (a changed tracked file is put back) and verified before and after the
    packages are installed."""
    sha, tree = "a" * 40, "b" * 40
    ran, verified = [], []
    monkeypatch.setattr(setup_cli, "_run", lambda argv, cwd=None: ran.append(argv) or "")
    monkeypatch.setattr(setup_cli, "_git_head", lambda rt: sha)
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda rt, s, t="": verified.append((s, t)))
    monkeypatch.setattr(setup_cli, "runtime_dir", lambda: tmp_path / "plugin-data" / "emporia" / "runtime")
    monkeypatch.setattr(setup_cli.shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://example.test/e", "sha": sha, "tree": tree})
    setup_cli.install_runtime(say=lambda *a: None)
    assert any(a[3:7] == ["checkout", "--quiet", "--force", "--detach"] for a in ran), ran
    assert verified == [(sha, tree), (sha, tree)]
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "file:///local", "sha": sha})
    with pytest.raises(setup_cli.SetupFailed, match="pinned commit"):
        setup_cli.install_runtime(say=lambda *a: None)


def test_hermess_own_python_settings_never_reach_emporias_processes(monkeypatch):
    """P296, found by the end-to-end run: the `hermes` launcher exports PYTHONPATH to its own
    packages; pip then skipped Emporia's dependencies, and Emporia's Python imported Hermes's."""
    monkeypatch.setenv("PYTHONPATH", "/opt/hermes:/opt/hermes/site")
    monkeypatch.setenv("PIP_TARGET", "/somewhere")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = setup_cli._child_env()
    assert "PYTHONPATH" not in env and "PIP_TARGET" not in env and env["PATH"] == "/usr/bin"


def test_git_uv_and_pip_get_no_secret_from_hermess_environment(monkeypatch, tmp_path):
    """Security audit (11-05): installing the runtime ran git, uv and pip with everything
    the `hermes` process holds — its .env's API keys among it — and pip and uv run
    packages' build code from PyPI. They get the locale, certificates, proxies and caches."""
    for k, v in (("OPENROUTER_API_KEY", "sk-or-secret"), ("TELEGRAM_BOT_TOKEN", "123:secret"),
                 ("EMPORIA_IDENTITY_PRIVATE_KEY", "ab" * 32), ("HTTPS_PROXY", "http://proxy:3128"),
                 ("LC_ALL", "C.UTF-8"), ("PATH", "/usr/bin")):
        monkeypatch.setenv(k, v)
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "", ""
    monkeypatch.setattr(setup_cli.subprocess, "run", lambda argv, **kw: seen.append(kw["env"]) or Done())
    setup_cli._run(["git", "--version"])
    [env] = seen
    assert not {"OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "EMPORIA_IDENTITY_PRIVATE_KEY"} & env.keys()
    assert env["HTTPS_PROXY"] == "http://proxy:3128" and env["LC_ALL"] == "C.UTF-8" and env["PATH"] == "/usr/bin"


def test_no_child_of_hermes_emporia_inherits_an_approval_bypass(monkeypatch):
    """Catalog rule 12: `hermes -p NAME plugins install`, `hermes profile create` and the
    runtime's CLI (and the `hermes` commands it runs) never inherit YOLO or pre-accepted hooks."""
    for name in ("HERMES_YOLO_MODE", "HERMES_YOLO", "HERMES_ACCEPT_HOOKS", "HERMES_ACP_AUTO_APPROVE"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("HERMES_HOME", "/somewhere/home")
    for runtime in (False, True):
        env = setup_cli._child_env(runtime=runtime)
        assert not {"HERMES_YOLO_MODE", "HERMES_YOLO", "HERMES_ACCEPT_HOOKS", "HERMES_ACP_AUTO_APPROVE"} & set(env)
        assert env["HERMES_HOME"] == "/somewhere/home"


def test_a_child_is_given_an_allowlist_not_hermess_whole_environment(monkeypatch):
    """Review: `_clean_env` was os.environ less a few names, so every provider key Hermes holds reached
    the runtime CLI, `/emporia` and the `hermes` children. A child gets PATH, HOME, locale, proxies,
    certificates and HERMES_HOME; the runtime also its own EMPORIA_* settings, read by name."""
    for k, v in (("OPENROUTER_API_KEY", "sk-or"), ("ANTHROPIC_API_KEY", "sk-an"), ("TELEGRAM_BOT_TOKEN", "1:x"),
                 ("HERMES_YOLO_MODE", "1"), ("PYTHONPATH", "/opt/hermes"), ("HTTPS_PROXY", "http://p:3128"),
                 ("SSL_CERT_FILE", "/ca.pem"), ("LC_ALL", "C.UTF-8"), ("PATH", "/usr/bin"),
                 ("EMPORIA_X402_MAINNET", "1"), ("EMPORIA_RELAY_ENV_FILE", "/relay/.env"),
                 ("OP_SERVICE_ACCOUNT_TOKEN", "op-token")):
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HERMES_HOME", "/h/profiles/p")
    plain = setup_cli._child_env()
    assert {k for k in plain if not k.startswith("LC_")} <= set(setup_cli._TOOL_ENV) | {"HERMES_HOME", "HERMES_REAL_HOME"}
    assert plain["HTTPS_PROXY"] == "http://p:3128" and plain["SSL_CERT_FILE"] == "/ca.pem"
    run = setup_cli._child_env(runtime=True)
    assert run["EMPORIA_NO_DOTENV"] == "1" and run["HERMES_HOME"] == str(setup_cli.hermes_home())
    assert run["EMPORIA_X402_MAINNET"] == "1"                       # a declared name, handed by name
    for banned in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "HERMES_YOLO_MODE",
                   "PYTHONPATH", "EMPORIA_RELAY_ENV_FILE", "OP_SERVICE_ACCOUNT_TOKEN"):
        assert banned not in plain and banned not in run


def test_the_runtimes_values_come_from_the_scoped_secret_read(monkeypatch):
    """The profile's own settings are read from Hermes's secret scope (`_common.setting`), never from
    a file; a vault's variables only when a key source runs a command."""
    held = {"EMPORIA_AGENT_ID": "alpha", "EMPORIA_IDENTITY_KEY_SOURCE": "cmd:op read x",
            "OP_SERVICE_ACCOUNT_TOKEN": "tok", "OPENROUTER_API_KEY": "sk"}
    monkeypatch.setattr(setup_cli, "_setting", lambda name: held.get(name, ""))
    import types
    monkeypatch.setattr(setup_cli, "_host", types.SimpleNamespace(current_secret_scope=lambda: held))
    got = setup_cli._profile_values()
    assert got["EMPORIA_AGENT_ID"] == "alpha" and got["OP_SERVICE_ACCOUNT_TOKEN"] == "tok"
    assert "OPENROUTER_API_KEY" not in got
    held["EMPORIA_IDENTITY_KEY_SOURCE"] = "file:/k"
    assert "OP_SERVICE_ACCOUNT_TOKEN" not in setup_cli._profile_values()


@pytest.mark.parametrize("tty", [True, False])
def test_the_runtimes_cli_never_waits_on_a_stdin_nobody_writes_to(monkeypatch, tmp_path, tty):
    """Catalog rule 12: under cron or the gateway (no terminal) a question from the runtime's
    CLI ends at once on /dev/null instead of hanging; at a terminal it is asked as before."""
    seen = {}

    class Stdin:
        def isatty(self):
            return tty

    def call(argv, env=None, stdin=None):
        seen.update(argv=argv, env=env, stdin=stdin)
        return 0

    monkeypatch.setenv("HERMES_YOLO_MODE", "1")
    monkeypatch.setattr(setup_cli.sys, "stdin", Stdin())
    monkeypatch.setattr(setup_cli.subprocess, "call", call)
    assert setup_cli._emporia(tmp_path, "wallet", "status") == 0
    assert seen["argv"][-3:] == ["emporia.cli", "wallet", "status"]
    assert seen["stdin"] is (None if tty else setup_cli.subprocess.DEVNULL)
    assert "HERMES_YOLO_MODE" not in seen["env"]


def test_a_new_profile_gets_the_plugin_before_its_agent_is_set_up(monkeypatch, tmp_path):
    """P296, found by the end-to-end run: the plugin install came after setup's "restart"
    advice, so that advice was printed before everything it covered."""
    order = []
    rt = tmp_path / "plugin-data" / "emporia" / "runtime"
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "judge")
    monkeypatch.setattr(setup_cli, "runtime", lambda: rt)
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli, "_git_head", lambda r: "a" * 40)
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a, **k: None)   # its own tests: above
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://x.test/e", "sha": "a" * 40})
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "_create_profile", lambda n: order.append(("create", n)) or True)
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: True)
    monkeypatch.setattr(setup_cli, "_install_plugin_into", lambda n: order.append(("plugin", n)) or True)
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: order.append(("setup", a[2]) if a[0] == "setup" else (a[0],)) or 0)
    assert setup_cli.cmd_setup(_args(profile="shop")) == 0
    assert order == [("create", "shop"), ("plugin", "shop"), ("setup", "shop"), ("welcome",)]


@pytest.mark.parametrize("made,flag", [("made", True), ("there", False)])
def test_setup_agent_hears_that_the_profile_was_made_just_now(monkeypatch, tmp_path, made, flag):
    """Found by the end-to-end run: a profile the plugin had just made was set up as an
    existing one (developer role, keys in files). Only a profile it made is new."""
    ran = []
    rt = tmp_path / "plugin-data" / "emporia" / "runtime"
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "judge")
    monkeypatch.setattr(setup_cli, "runtime", lambda: rt)
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli, "_git_head", lambda r: "a" * 40)
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a, **k: None)   # its own tests: above
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://x.test/e", "sha": "a" * 40})
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "_create_profile", lambda n: made)
    monkeypatch.setattr(setup_cli, "_install_plugin_into", lambda n: True)
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a) or 0)
    assert setup_cli.cmd_setup(_args(profile="shop")) == 0
    assert ("--new-profile" in ran[0]) is flag


def test_doctor_checks_this_profile_and_takes_all(monkeypatch, tmp_path):
    """Found by the end-to-end run: `hermes -p shop emporia doctor` checked every
    profile, and refused the `--all` its last line suggests."""
    ran = []
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path)
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "shop")
    parser = argparse.ArgumentParser()
    register_cli(parser)
    assert setup_cli.dispatch(parser.parse_args(["doctor", "--all"])) == 0
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    assert setup_cli.dispatch(parser.parse_args(["doctor"])) == 0
    assert ran == [("doctor", "--profile", "shop", "--all"), ("doctor",)]


def test_every_emporia_command_passes_through_hermes_emporia():
    """Found by the end-to-end run: a plugin-only install puts no `emporia` on PATH, yet
    doctor and the tools' refusals name its commands. `hermes emporia NAME …` runs them;
    setup, status, doctor and update stay the plugin's own."""
    import argparse as ap

    from emporia import cli
    commands = next(a for a in cli.build_parser()._actions if isinstance(a, ap._SubParsersAction)).choices
    # `guard` is the neutral check a host other than Hermes calls from its own hook (`emporia guard check`); Hermes has its own hook, so `hermes emporia` does not offer it
    assert set(setup_cli.PASSTHROUGH) == set(commands) - {"setup", "doctor", "update", "guard"}
    setup = next(a for a in commands["setup"]._actions if isinstance(a, ap._SubParsersAction)).choices
    assert set(setup_cli.SETUP_PASSTHROUGH) == set(setup) - {"agent"}


def test_hermes_emporia_runs_the_runtimes_command_with_every_word(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path)
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a) or 0)
    parser = argparse.ArgumentParser()
    register_cli(parser)
    for argv in (["agent", "playbook", "shop", "--games", "set-plays"], ["wallet", "--help"], ["operator", "label"],
                 ["house", "run", "h", "--once", "-h"], ["setup", "dashboard", "shop"],
                 ["setup", "relay", "--preset", "base-sepolia"]):
        assert setup_cli.dispatch(parser.parse_args(argv)) == 0
    assert ran == [("agent", "playbook", "shop", "--games", "set-plays"), ("wallet", "--help"), ("operator", "label"),
                   ("house", "run", "h", "--once", "-h"), ("setup", "dashboard", "shop"),
                   ("setup", "relay", "--preset", "base-sepolia")]
    monkeypatch.setattr(setup_cli, "runtime", lambda: None)
    assert setup_cli.dispatch(parser.parse_args(["wallet", "create", "shop"])) == 1


def _catalog_setup(monkeypatch, tmp_path, sha="a" * 40):
    rt = tmp_path / "hh" / "profiles" / "judge" / "plugin-data" / "emporia" / "runtime"
    monkeypatch.setattr(setup_cli, "hermes_home", lambda: tmp_path / "hh" / "profiles" / "judge")
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "judge")
    monkeypatch.setattr(setup_cli, "runtime", lambda: rt)
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli, "_git_head", lambda r: sha)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://x.test/e", "sha": sha})
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a, **k: None)   # its own tests: above
    return rt


def test_a_build_that_pins_no_release_says_so_and_how_to_go_on(monkeypatch, tmp_path, capsys):
    """Found by the end-to-end run: with no pinned commit it said "Needs git, and uv or
    python3 with venv", which sends people after tools they have."""
    monkeypatch.setattr(setup_cli, "runtime", lambda: None)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://github.com/wujitsana/emporia", "sha": ""})
    monkeypatch.setattr(setup_cli, "_create_profile", lambda n: pytest.fail("no profile before a runtime"))
    assert setup_cli.cmd_setup(_args(profile="shop")) == 1
    out = capsys.readouterr().out
    assert "pins no release of the runtime yet" in out and "Needs git" not in out
    assert "runtime-from" not in out           # catalog rule 3: no other source to point at


def test_an_existing_profile_is_not_called_new(monkeypatch, tmp_path, capsys):
    """Found by the end-to-end run: "(new)" was said of every profile but the current one."""
    _catalog_setup(monkeypatch, tmp_path)
    plugin = tmp_path / "hh" / "profiles" / "alpha" / "plugins" / "emporia"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text("name: emporia\n")
    ran = []
    monkeypatch.setattr(setup_cli, "_create_profile", lambda n: pytest.fail("it exists"))
    monkeypatch.setattr(setup_cli, "_install_plugin_into", lambda n: pytest.fail("it has the plugin"))
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a) or 0)
    assert setup_cli.cmd_setup(_args(profile="alpha")) == 0
    out = capsys.readouterr().out
    assert "Agent profile: alpha  (existing)" in out and "(new)" not in out
    assert "--new-profile" not in ran[0]


@pytest.mark.parametrize("fails", ["plugin", "setup agent"])
def test_a_profile_made_for_a_setup_that_failed_is_not_left_behind(monkeypatch, tmp_path, capsys, fails):
    _catalog_setup(monkeypatch, tmp_path)
    removed = []
    monkeypatch.setattr(setup_cli, "_create_profile", lambda n: "made")
    monkeypatch.setattr(setup_cli, "_install_plugin_into", lambda n: fails != "plugin")
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: 1)
    monkeypatch.setattr(setup_cli, "_remove_profile", lambda n: removed.append(n))
    assert setup_cli.cmd_setup(_args(profile="shop")) == 1
    assert removed == ["shop"]


def test_removing_a_failed_profile_never_removes_an_agent(monkeypatch, tmp_path, capsys):
    _catalog_setup(monkeypatch, tmp_path)
    prof = tmp_path / "hh" / "profiles" / "shop"
    (prof / "home" / ".hermes" / "keys").mkdir(parents=True)
    (prof / "config.yaml").write_text("model: {}\n")
    ran = []
    monkeypatch.setattr(setup_cli.shutil, "which", lambda name: "/x/hermes")
    monkeypatch.setattr(setup_cli.subprocess, "run", lambda argv, **kw: ran.append(argv) or
                        argparse.Namespace(returncode=0))
    monkeypatch.setattr(setup_cli, "_has_terminal", lambda: False)
    setup_cli._remove_profile("shop")
    assert ran == [], "no terminal: nothing is deleted behind the person's back; the command is printed"
    assert "hermes profile delete shop" in capsys.readouterr().out
    monkeypatch.setattr(setup_cli, "_has_terminal", lambda: True)
    setup_cli._remove_profile("shop")
    assert ran == [["/x/hermes", "profile", "delete", "shop"]], "with a terminal Hermes asks the person (no --yes)"
    (prof / "home" / ".hermes" / "keys" / "shop.priv").write_bytes(b"k" * 32)
    setup_cli._remove_profile("shop")
    (prof / "home" / ".hermes" / "keys" / "shop.priv").unlink()
    (prof / "config.yaml").write_text("mcp_servers:\n  emporia:\n    args: [-m, emporia.mcp_server]\n")
    setup_cli._remove_profile("shop")
    assert len(ran) == 1, "a profile holding an agent's keys or MCP entry stays"


def test_update_with_nothing_to_do_says_so_and_names_each_profile_to_restart(monkeypatch, tmp_path, capsys):
    """Found by the end-to-end run: update said "first time: a minute or two" and "restart the
    gateway" when nothing had changed, and its restart hint named no profile."""
    sha = "a" * 40
    rt = _catalog_setup(monkeypatch, tmp_path, sha)
    py = rt / ".venv" / "bin" / "python"
    monkeypatch.setattr(setup_cli, "python_of", lambda r: py)
    for name in ("judge", "shop", "other"):
        (tmp_path / "hh" / "profiles" / name).mkdir(parents=True, exist_ok=True)
    for name in ("shop", "judge"):
        (tmp_path / "hh" / "profiles" / name / "config.yaml").write_text(f"mcp_servers:\n  emporia:\n    command: {py}\n")
    (tmp_path / "hh" / "profiles" / "other" / "config.yaml").write_text("model: {}\n")
    ran = []
    monkeypatch.setattr(setup_cli, "_run", lambda argv, cwd=None: ran.append(argv) or "")
    (rt / ".git").mkdir(parents=True)
    (rt / setup_cli.LOCKED_REQUIREMENTS).parent.mkdir(parents=True)       # a runtime's own export, for
    (rt / setup_cli.LOCKED_REQUIREMENTS).write_text("")                   # a machine with no uv
    monkeypatch.setattr(setup_cli, "_is_emporia", lambda r: True)
    py.parent.mkdir(parents=True)
    py.write_text("")
    parser = argparse.ArgumentParser()
    register_cli(parser)
    assert setup_cli.dispatch(parser.parse_args(["update"])) == 0           # first: installs, then restarts
    out = capsys.readouterr().out
    assert out.count("hermes gateway restart") == 1, "one shared gateway: one line, however many profiles"
    assert "asks first" in out and "-y interrupts running turns" in out
    assert "relay restart" in out and out.index("relay restart") < out.index("hermes gateway restart"), \
        "a relay this machine runs restarts first"
    assert out.count("sessions refresh-prompts") == 2 and "-p shop " in out and "-p judge " in out
    assert "other" not in out and "first time" not in out
    installs = len(ran)
    assert setup_cli.dispatch(parser.parse_args(["update"])) == 0           # again: nothing to do
    out = capsys.readouterr().out
    assert "nothing to do" in out and "restart" not in out and "Installing" not in out
    assert all("install" not in " ".join(a) and "sync" not in a for a in ran[installs:]), ran[installs:]


def test_without_uv_pip_installs_the_hash_locked_requirements(monkeypatch, tmp_path):
    """Security follow-up (11-05 audit): with no uv, the runtime was installed by
    `pip install -e <runtime>[x402]`, which resolves every dependency afresh from PyPI —
    whatever versions are newest that day, unchecked. pip now installs the requirements
    exported from uv.lock, every file by its hash (`--require-hashes`, `--no-deps`: nothing
    resolved), then Emporia itself without dependencies. A runtime without the file is
    refused rather than installed unpinned."""
    sha = "b" * 40
    rt = tmp_path / "plugin-data" / "emporia" / "runtime"
    ran = []
    monkeypatch.setattr(setup_cli, "_run", lambda argv, cwd=None: ran.append(argv) or "")
    monkeypatch.setattr(setup_cli, "_git_head", lambda r: sha)
    monkeypatch.setattr(setup_cli, "_is_emporia", lambda r: True)
    monkeypatch.setattr(setup_cli, "runtime_dir", lambda: rt)
    monkeypatch.setattr(setup_cli.shutil, "which", lambda name: "/usr/bin/python3" if name == "python3" else None)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://example.test/e", "sha": sha})
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a, **k: None)   # its own tests: above
    (rt / ".git").mkdir(parents=True)
    with pytest.raises(setup_cli.SetupFailed, match="hash-locked"):
        setup_cli.install_runtime(say=lambda *a: None)
    assert not any("pip" in a for a in ran), "nothing installed unpinned"
    locked = rt / setup_cli.LOCKED_REQUIREMENTS
    locked.parent.mkdir(parents=True)
    locked.write_text("idna==3.10 \\\n    --hash=sha256:" + "0" * 64 + "\n")
    setup_cli.install_runtime(say=lambda *a: None)
    pips = [a for a in ran if a[1:4] == ["-m", "pip", "install"]]
    assert len(pips) == 2, ran
    deps, own = pips
    assert "--require-hashes" in deps and "--no-deps" in deps and deps[-2:] == ["-r", str(locked)]
    assert "--no-deps" in own and own[-2:] == ["-e", str(rt)], "Emporia itself: no dependency resolved"
    assert not any("[x402]" in x for a in pips for x in a)


def test_the_hash_locked_requirements_are_in_step_with_uv_lock():
    """The committed export names exactly uv.lock's packages for the runtime (no dev, the
    x402 extra), at uv.lock's versions, with only uv.lock's hashes."""
    import re
    import tomllib
    lock = {(p["name"], p["version"]): p for p in tomllib.loads((REPO / "uv.lock").read_text())["package"]}
    text = (REPO / setup_cli.LOCKED_REQUIREMENTS).read_text()
    pinned = re.findall(r"^([a-z0-9][a-z0-9._-]*)==([^ ;\\\n]+)", text, re.M)
    assert pinned and "eth-account" in dict(pinned) and "emporia" not in dict(pinned)
    for name, version in pinned:
        assert (name, version) in lock, (name, version)   # some carry two versions, by Python version
        pkg = lock[(name, version)]
        files = [*(pkg.get("wheels") or []), *([pkg["sdist"]] if "sdist" in pkg else [])]
        known = {f["hash"] for f in files}
        block = ("\n" + text).split(f"\n{name}=={version}", 1)[1].split("\n    # via", 1)[0]
        hashes = set(re.findall(r"--hash=(sha256:[0-9a-f]{64})", block))
        assert hashes and hashes <= known, name
    for dev_only in ("pytest", "ruff"):
        assert dev_only not in dict(pinned), dev_only


def test_the_release_pin_refuses_an_export_out_of_step_with_uv_lock(monkeypatch, tmp_path, capsys):
    """scripts/pin_plugin_runtime.py exports uv.lock (`--export`) and refuses to pin a commit
    whose committed export is not what uv.lock at that commit exports."""
    spec = importlib.util.spec_from_file_location("pin_plugin_runtime", REPO / "scripts" / "pin_plugin_runtime.py")
    pin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pin)
    head = "c" * 40
    committed = {"x": "idna==3.10 \\\n    --hash=sha256:" + "1" * 64 + "\n"}
    monkeypatch.setattr(pin, "git", lambda *a: {("status", "--porcelain", "--untracked-files=no"): "",
                                                ("rev-parse", "HEAD"): head}.get(a, ""))
    monkeypatch.setattr(pin, "_on_origin", lambda sha: True)
    monkeypatch.setattr(pin, "committed_requirements", lambda sha: committed["x"])
    monkeypatch.setattr(pin, "export_requirements", lambda sha=None: "idna==3.11 \\\n    --hash=sha256:" + "2" * 64 + "\n")
    monkeypatch.setattr(pin, "SOURCE", tmp_path / "emporia_source.json")
    (tmp_path / "releases.json").write_text((REPO / "releases.json").read_text())
    monkeypatch.setattr(pin, "RELEASES", tmp_path / "releases.json")      # never the repo's own file
    (tmp_path / "emporia_source.json").write_text('{"repo": "https://x.test/e", "sha": ""}')
    assert pin.main([]) == 1
    assert "out of step with uv.lock" in capsys.readouterr().out
    assert '"sha": ""' in (tmp_path / "emporia_source.json").read_text(), "not pinned"
    committed["x"] = pin.export_requirements()
    assert pin.main([]) == 0 and head in (tmp_path / "emporia_source.json").read_text()
    out = tmp_path / "req.txt"
    monkeypatch.setattr(pin, "REQUIREMENTS", out)
    assert pin.main(["--export"]) == 0 and out.read_text() == committed["x"]


def test_a_github_source_is_the_pin_and_only_an_https_source_with_a_full_commit(tmp_path, monkeypatch):
    """`hermes plugins install https://github.com/…#hermes_plugin/emporia --ref SHA` is the documented
    source; setup follows what emporia_source.json pins for it: the https GitHub URL, a full commit, its tree."""
    github, sha, tree = "https://github.com/wujitsana/emporia", "a" * 40, "b" * 40
    seen = []
    monkeypatch.setattr(setup_cli, "_sync_runtime", lambda say, rt, repo, s, t="": seen.append((repo, s, t)) or rt)
    monkeypatch.setattr(setup_cli, "runtime_dir", lambda: tmp_path / "rt")
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": github, "sha": sha, "tree": tree})
    setup_cli.install_runtime(lambda *a: None)
    assert seen == [(github, sha, tree)]
    for bad in ({"repo": "git@github.com:wujitsana/emporia.git", "sha": sha, "tree": tree},   # not https
                {"repo": github, "sha": "v1.0.0", "tree": tree},                               # a tag is not a commit
                {"repo": github, "sha": sha[:12], "tree": ""}):                                # nor an abbreviation
        monkeypatch.setattr(setup_cli, "source", lambda bad=bad: bad)
        with pytest.raises(setup_cli.SetupFailed, match="pinned commit"):
            setup_cli.install_runtime(lambda *a: None)
    assert len(seen) == 1
    docs = (REPO / "docs" / "deploy-relay.md").read_text() + (REPO / "docs" / "RUNBOOK.md").read_text()
    assert 'plugins install "https://github.com/wujitsana/emporia#hermes_plugin/emporia" --ref' in docs


def test_a_relay_flag_is_made_whole_looked_at_and_refused_without_a_terminal_when_it_is_not_one(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: True)       # setup agent wrote the agent
    monkeypatch.setattr(setup_cli, "_emporia", lambda rt, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli.sys, "stdin", type("S", (), {"isatty": lambda self: False})())
    assert setup_cli.cmd_setup(_args(profile="shop", relay="emporia.example.net/", rest=[])) == 0
    assert ran[0][:6] == ("setup", "agent", "shop", "--plugin-closes", "--relay-url", "https://emporia.example.net")
    assert "Using https://emporia.example.net" in capsys.readouterr().out
    ran.clear()
    for relay, rest in (("user:pw@h.example", []), (None, ["--", "--relay-url", "ftp://h.example"])):
        assert setup_cli.cmd_setup(_args(profile="shop", relay=relay, rest=rest)) == 2
        assert "not a relay address" in capsys.readouterr().out
    states = {"https://web.example": "other", "https://down.example": "down", "http://localhost:8088": "down"}
    monkeypatch.setattr(setup_cli, "_probe_relay", lambda url: states.get(url, "ok"))
    for relay in ("web.example", "down.example"):
        assert setup_cli.cmd_setup(_args(profile="shop", relay=relay, rest=[])) == 2
        assert "A relay answers at" in capsys.readouterr().out
    assert setup_cli.cmd_setup(_args(profile="shop", relay="localhost:8088", rest=[])) == 0, "this machine's, not up yet"
    assert ran == [("setup", "agent", "shop", "--plugin-closes", "--relay-url", "http://localhost:8088"), ("welcome", "shop", "--short")]


def test_an_existing_agent_on_a_relay_that_is_briefly_down_is_not_refused(monkeypatch, capsys, tmp_path):
    """N10: the profile's agent is already on that relay (its MCP entry names it): note, go on."""
    ran = []
    root = tmp_path / "hermes"
    (root / "profiles" / "shop").mkdir(parents=True)
    (root / "profiles" / "shop" / "config.yaml").write_text("mcp_servers:\n  emporia:\n    env:\n      EMPORIA_RELAY_URL: https://r.example\n")
    monkeypatch.setattr(setup_cli, "_hermes_root", lambda: root)
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "default")
    monkeypatch.setattr(setup_cli, "_emporia", lambda rt, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli.sys, "stdin", type("S", (), {"isatty": lambda self: False})())
    monkeypatch.setattr(setup_cli, "_probe_relay", lambda url: "down")
    assert setup_cli.cmd_setup(_args(profile="shop", relay="r.example", rest=[])) == 0
    assert "already on it" in capsys.readouterr().out and ran[0][4:6] == ("--relay-url", "https://r.example")
    assert setup_cli.cmd_setup(_args(profile="shop", relay="other.example", rest=[])) == 2


def test_help_after_the_dashes_installs_nothing(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "runtime", lambda: None)
    monkeypatch.setattr(setup_cli, "install_runtime", lambda **k: pytest.fail("--help installed the runtime"))
    monkeypatch.setattr(setup_cli, "choose_profile", lambda *a, **k: pytest.fail("--help asked a question"))
    for flag in ("--help", "-h"):
        assert setup_cli.cmd_setup(_args(rest=["--", flag])) == 0
    assert "--agent-id" in capsys.readouterr().out


def test_a_bare_name_after_the_dashes_is_refused_pointing_at_agent_id(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "install_runtime", lambda **k: pytest.fail("installed"))
    assert setup_cli.cmd_setup(_args(rest=["--", "e2eagent"])) == 2
    assert "--agent-id e2eagent" in capsys.readouterr().out


def test_update_says_the_relay_is_this_machines_only_when_its_url_is_local(monkeypatch):
    monkeypatch.setattr(setup_cli, "_setting", lambda name: "http://localhost:8088" if name == "EMPORIA_RELAY_URL" else "")
    assert setup_cli._relay_is_local()
    monkeypatch.setattr(setup_cli, "_setting", lambda name: "https://relay.example" if name == "EMPORIA_RELAY_URL" else "")
    assert not setup_cli._relay_is_local()


def test_after_choosing_a_new_profile_nothing_more_is_printed_and_the_plugin_put_in_is_taken_back(monkeypatch, capsys,
                                                                                               tmp_path):
    """Final review S1: setup agent returns 0 with no agent written when the person picks "a new profile for
    Emporia"; the plugin then printed the "you're in" block, and the plugin it had just put in stayed."""
    ran, removed = [], []
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "alpha")
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "rt")
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli, "_git_head", lambda r: "a" * 40)
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a, **k: None)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://x.test/e", "sha": "a" * 40})
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "_profile_exists", lambda n: True)
    monkeypatch.setattr(setup_cli, "_hermes_root", lambda: tmp_path)
    monkeypatch.setattr(setup_cli, "_install_plugin_into", lambda n: True)
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: False)
    monkeypatch.setattr(setup_cli.profile_mark, "remove_plugin", lambda n, *a: removed.append(n))
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a[0]) or 0)
    assert setup_cli.cmd_setup(_args(profile="daily")) == 0
    assert ran == ["setup"] and removed == ["daily"]                  # no welcome; the plugin it put in is gone
    assert "Then:" not in capsys.readouterr().out


def test_a_profile_an_earlier_setup_made_and_never_finished_is_set_up_as_new(monkeypatch, tmp_path):
    """Final review S2: Ctrl-C during the first setup left a bare profile; the next setup asked it to stop and make a
    new profile, which led back to the same place."""
    ran = []
    monkeypatch.setattr(setup_cli, "profile_name", lambda home=None: "alpha")
    monkeypatch.setattr(setup_cli, "runtime", lambda: tmp_path / "rt")
    monkeypatch.setattr(setup_cli, "from_catalog", lambda r: True)
    monkeypatch.setattr(setup_cli, "_git_head", lambda r: "a" * 40)
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a, **k: None)
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://x.test/e", "sha": "a" * 40})
    monkeypatch.setattr(setup_cli, "python_of", lambda r: Path(sys.executable))
    monkeypatch.setattr(setup_cli, "_hermes_root", lambda: tmp_path)
    monkeypatch.setattr(setup_cli, "_profile_exists", lambda n: True)
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: False)
    (tmp_path / "profiles" / "emporia-agent" / "plugins" / "emporia").mkdir(parents=True)
    (tmp_path / "profiles" / "emporia-agent" / "plugins" / "emporia" / "plugin.yaml").write_text("name: emporia\n")
    setup_cli.profile_mark.mark(tmp_path, "emporia-agent", lambda p: p.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(setup_cli, "_emporia", lambda r, *a: ran.append(a) or 1)
    setup_cli.cmd_setup(_args(profile="emporia-agent"))
    assert "--new-profile" in ran[0]


@pytest.mark.parametrize("var", ["HERMES_SESSION_ID", "HERMES_SESSION_PLATFORM", "CLAUDECODE", "EMPORIA_AGENT_TOOL"])
def test_child_env_carries_the_agent_mark(monkeypatch, var):
    """`hermes emporia ...` run from an agent's terminal: the runtime must see that, or its person check is a TTY alone."""
    for k in [k for k in os.environ if k.startswith("HERMES_SESSION_") or k in ("CLAUDECODE", "EMPORIA_AGENT_TOOL")]:
        monkeypatch.delenv(k)
    assert "EMPORIA_AGENT_TOOL" not in setup_cli._child_env(runtime=True)
    monkeypatch.setenv(var, "1")
    for runtime in (False, True):
        assert setup_cli._child_env(runtime=runtime)["EMPORIA_AGENT_TOOL"] == "1"




# ── B2: first-time setup from the default profile, as a person runs it (no EMPORIA_ALLOW_ROOT) ─────────────────────

@pytest.fixture
def _root_home(tmp_path, monkeypatch):
    """A default Hermes profile that is no agent, and the commands setup would run, stood in for. `fetched` records where
    the runtime was fetched."""
    root = tmp_path / "hermes-root"
    root.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(root))
    fetched, ran = [], []
    monkeypatch.setattr(setup_cli, "source", lambda: {"repo": "https://git.test/emporia.git", "sha": "a" * 40, "tree": ""})
    monkeypatch.setattr(setup_cli, "runtime", lambda: None)
    monkeypatch.setattr(setup_cli, "_git_head", lambda rt: "")
    monkeypatch.setattr(setup_cli, "verify_runtime", lambda *a: None)
    monkeypatch.setattr(setup_cli, "_install_packages", lambda *a: None)
    monkeypatch.setattr(setup_cli, "_write_build_commit", lambda *a: None)

    def fake_run(argv, cwd=None, env=None):
        if "init" in argv:
            Path(argv[-1], ".git").mkdir(parents=True, exist_ok=True)
            fetched.append(Path(argv[-1]))
        if "emporia.update_check" in argv:                   # the staged runtime's own check (emporia.update_check)
            return '{"ok": true}'
        return ""
    monkeypatch.setattr(setup_cli, "_run", fake_run)

    def make(name):
        (root / "profiles" / name).mkdir(parents=True)
        return "made"
    monkeypatch.setattr(setup_cli, "_create_profile", make)
    monkeypatch.setattr(setup_cli, "_install_plugin_into", lambda name: True)
    monkeypatch.setattr(setup_cli, "_emporia", lambda rt, *a: ran.append(a) or 0)
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: True)
    monkeypatch.setattr(setup_cli, "_next_steps", lambda *a: None)
    monkeypatch.setattr(setup_cli, "_gateway_step", lambda *a: None)
    monkeypatch.setattr(setup_cli.sys, "stdin", type("S", (), {"isatty": lambda self: False})())
    return root, fetched, ran


@pytest.mark.root_not_allowed
def test_first_setup_from_the_default_profile_fetches_the_runtime_into_the_agents_profile(_root_home, capsys):
    root, fetched, ran = _root_home
    assert "EMPORIA_ALLOW_ROOT" not in os.environ
    assert setup_cli.cmd_setup(_args(profile="shop", relay="https://r.test")) == 0
    home = root / "profiles" / "shop" / "plugin-data" / "emporia"     # the version folder; `runtime` links to it
    assert fetched == [home / "runtime-aaaaaaaaaaaa"] and (home / "runtime").resolve() == fetched[0].resolve()
    assert not (root / "plugin-data").exists()
    assert ran and ran[0][:3] == ("setup", "agent", "shop")
    assert "Traceback" not in capsys.readouterr().out


@pytest.mark.root_not_allowed
def test_setup_here_in_the_root_says_the_way_to_an_agent_profile_and_writes_nothing(_root_home, capsys):
    root, fetched, ran = _root_home
    assert setup_cli.cmd_setup(_args(here=True)) == 1
    out = capsys.readouterr().out
    assert "--agent-profile NAME" in out and "Traceback" not in out
    assert fetched == [] and ran == [] and list(root.iterdir()) == []


@pytest.mark.root_not_allowed
@pytest.mark.parametrize("extra", [[], ["--keep"]])
def test_quickstart_is_the_first_command_a_new_person_types_and_it_works_in_the_root_profile(_root_home, capsys, extra):
    """after-install.md names it first, and it answered with a refusal there (Fable's review of the release, 12-24). The runtime goes
    into a temporary folder; the root profile stays as it was, and nothing is left unless the trial is kept."""
    root, fetched, ran = _root_home
    assert setup_cli.dispatch(argparse.Namespace(emporia_command="quickstart", cli_args=extra)) == 0
    out = capsys.readouterr().out
    assert ran == [("quickstart", *extra)] and len(fetched) == 1 and root not in fetched[0].parents
    assert list(root.iterdir()) == [], "the root profile is not touched"
    trial = next(p for p in fetched[0].parents if p.name.startswith("emporia-trial-"))
    assert trial.exists() is bool(extra) and (str(trial) in out) is bool(extra)
    assert "hermes emporia setup" in out or extra


@pytest.mark.root_not_allowed
def test_update_from_a_root_that_is_no_agent_ends_in_a_line_not_a_traceback(_root_home, capsys):
    root, fetched, _ran = _root_home
    assert setup_cli.dispatch(argparse.Namespace(emporia_command="update")) == 1
    assert "--agent-profile NAME" in capsys.readouterr().out and fetched == []


@pytest.mark.root_not_allowed
@pytest.mark.parametrize("runs_it", [True, False])
def test_a_runtime_212_put_in_the_root_is_updated_there_while_an_agent_profile_runs_it(_root_home, monkeypatch, runs_it):
    """2.1.2's setup, typed in the default profile, put the runtime in the root's plugin-data and the agent in its own profile.
    2.1.3 refused to move it (rehearsal of the catalog update, 12-26): the plugin was new and the runtime stayed old. A
    runtime no agent runs is still refused, and so is a first one (the test above)."""
    root, _fetched, _ran = _root_home
    rt = root / "plugin-data" / "emporia" / "runtime"
    (rt / "src" / "emporia" / "cli").mkdir(parents=True)
    (rt / "src" / "emporia" / "cli" / "__init__.py").write_text("")
    (rt / "pyproject.toml").write_text("")
    agent = root / "profiles" / "shop"
    agent.mkdir(parents=True)
    command = setup_cli.python_of(rt) if runs_it else "/elsewhere/python"
    (agent / "config.yaml").write_text(f"mcp_servers:\n  emporia:\n    command: {command}\n")
    moved = []
    monkeypatch.setattr(setup_cli, "_install_versioned", lambda say, link, *a: moved.append(link) or link)
    if runs_it:
        assert setup_cli.install_runtime(target=setup_cli.runtime()) == rt and moved == [rt]
    else:
        with pytest.raises(setup_cli.NoAgentProfile):
            setup_cli.install_runtime(target=setup_cli.runtime())
        assert moved == []


@pytest.mark.root_not_allowed
def test_moving_the_runtime_in_the_root_opens_that_one_folder_and_only_for_that_call(_root_home):
    """The second gate the same update met: every folder the swap makes goes through `make_folder`, which refuses such a root."""
    root, _fetched, _ran = _root_home
    common = setup_cli._common
    folder = root / "plugin-data" / "emporia"
    with common.moving_runtime(folder):
        assert common.make_folder(folder / "runtime-aaaaaaaaaaaa").is_dir()
        for other in (root / "plugin-data" / "other", root / "keys", folder / ".." / "beside"):
            with pytest.raises(common.profile_paths.WrongProfile):
                common.make_folder(other)
    for after in (None, "closed"):
        with common.moving_runtime(None) if after is None else contextlib.nullcontext(), \
                pytest.raises(common.profile_paths.WrongProfile):
            common.make_folder(folder / "more")
    assert sorted(p.name for p in root.iterdir()) == ["plugin-data"]


def test_status_with_an_agent_on_disk_and_unread_settings_does_not_say_there_is_none(monkeypatch, capsys):
    monkeypatch.setattr(setup_cli, "runtime", lambda: REPO)
    monkeypatch.setattr(setup_cli, "_setting", lambda n: "")
    monkeypatch.setattr(setup_cli, "_has_agent", lambda n: True)
    monkeypatch.setattr(setup_cli, "_agent_profiles_elsewhere", lambda: ["amber-heron"])
    assert setup_cli.cmd_status(_args()) == 1
    out = capsys.readouterr().out
    assert "settings could not be read" in out and "No agent in this profile" not in out and "not set up" not in out
