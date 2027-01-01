"""The per-process matrix of the active-profile audit (12-14): each row in throwaway homes, a root `R` that is not an
agent and agents `R/profiles/a`, `R/profiles/b`. Rows are added with the fix each one belongs to."""

from __future__ import annotations

import pytest

from emporia import profile_paths as pp


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "R"
    for p in (root, root / "profiles" / "a", root / "profiles" / "b"):
        p.mkdir(parents=True, exist_ok=True)
        (p / "config.yaml").write_text("model: x\n")
    for n in "ab":
        d = root / "profiles" / n / "plugin-data" / "emporia"
        d.mkdir(parents=True)
        (d / "made-by-setup").write_text("x")
    for var in ("EMPORIA_DOTENV", "EMPORIA_KEYS_DIR", "EMPORIA_ALLOW_ROOT", "EMPORIA_SIGNER_DIR", "EMPORIA_CLIENT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    # The suite's session fixture assigns identity.KEY_DIR (a held folder wins over the environment, by design); these rows
    # are about what the module does without one.
    from emporia import identity
    monkeypatch.delattr(identity, "KEY_DIR", raising=False)
    return root


def _snapshot(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


# ── R1: identity ──

def test_identity_with_no_keys_setting_and_no_profile_makes_no_key_under_home(world, monkeypatch, tmp_path):
    from emporia import identity
    monkeypatch.delenv("HERMES_HOME", raising=False)
    with pytest.raises(pp.NoKeysDir):
        identity._key_path("x")
    with pytest.raises(pp.NoKeysDir):
        identity.generate_or_load_keypair("x")
    assert not (tmp_path / "home" / ".hermes").exists()
    assert getattr(identity, "KEY_DIR", None) is None            # an AttributeError inside, not a made-up default


def test_identity_refuses_the_root_profile_and_follows_the_environment(world, monkeypatch):
    from emporia import identity
    monkeypatch.setenv("HERMES_HOME", str(world))
    with pytest.raises(pp.NoKeysDir):
        identity._key_path("x")
    monkeypatch.setenv("HERMES_HOME", str(world / "profiles" / "a"))
    assert identity._key_path("x") == world / "profiles" / "a" / "home" / ".hermes" / "keys" / "x.priv"
    monkeypatch.setenv("HERMES_HOME", str(world / "profiles" / "b"))                 # changed after import
    assert identity._key_path("x") == world / "profiles" / "b" / "home" / ".hermes" / "keys" / "x.priv"
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(world / "elsewhere"))
    assert identity._key_path("x") == world / "elsewhere" / "x.priv"
    assert world / "elsewhere" == identity.KEY_DIR


def test_keys_in_block_scopes_the_folder(world, monkeypatch, tmp_path):
    from emporia import identity
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(tmp_path / "one"))
    with identity.keys_in(tmp_path / "two"):
        assert identity._key_path("x").parent == tmp_path / "two"
    assert identity._key_path("x").parent == tmp_path / "one"


# ── R2: no .env by code location ──

def test_the_dotenv_walk_by_code_location_is_off_unless_a_developer_asks(world, monkeypatch):
    from emporia import config
    seen = []
    monkeypatch.setattr(config, "_merge_dotenv", lambda p: seen.append(p))
    monkeypatch.setenv("EMPORIA_NO_DOTENV", "")
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    monkeypatch.delenv("EMPORIA_DEV_DOTENV_WALK", raising=False)
    monkeypatch.setattr(config, "_dotenv_loaded", False)
    config.load_profile_dotenv()
    assert all(p.parent.joinpath("config.yaml").exists() is False or p.parent.joinpath("pyproject.toml").exists()
               for p in seen), seen                       # at most the checkout's own repo .env, never a profile's
    seen.clear()
    monkeypatch.setattr(config, "_dotenv_loaded", False)
    monkeypatch.setenv("EMPORIA_DEV_DOTENV_WALK", "1")
    config.load_profile_dotenv()
    assert isinstance(seen, list)


# ── R3 / R4: the CLI's one rule ──

def test_cli_names_the_active_profile_not_the_one_holding_the_code(world, monkeypatch):
    import argparse

    from emporia import cli
    from emporia.cli import common, wake
    monkeypatch.setattr(cli, "this_profile", lambda: world / "profiles" / "a")      # the code sits in a
    monkeypatch.setenv("HERMES_HOME", str(world / "profiles" / "b"))
    assert common.command_name("") == "b"
    assert wake._own_profile(argparse.Namespace(agent="")) == (world / "profiles" / "b", "b")
    assert common.hermes_root() == world                                              # b's root, not the code's


def test_cli_name_given_beats_the_environment_and_changes_nothing_else(world, monkeypatch):
    from emporia.cli import common
    monkeypatch.setenv("HERMES_HOME", str(world / "profiles" / "a"))
    before = _snapshot(world)
    assert common.command_name("b") == "b"
    assert _snapshot(world) == before


def test_cli_without_an_agent_stops_and_says_which(world, monkeypatch, capsys):
    import argparse

    from emporia.cli import common, wake
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(world))
    before = _snapshot(world)
    with pytest.raises(SystemExit, match="Say which agent"):
        common.command_name("")
    assert wake._own_profile(argparse.Namespace(agent="")) is None
    assert "Say which agent" in capsys.readouterr().err
    assert _snapshot(world) == before                                                # the root: not written


def test_every_optional_name_command_goes_through_command_name():
    """A new command cannot skip the rule: nothing outside cli/common defaults a NAME from the code's location."""
    import re
    from pathlib import Path
    offenders = []
    for path in Path(common_dir()).glob("*.py"):
        text = path.read_text()
        if re.search(r"or \(this_profile\(\)\.name|this_profile\(\)\.name if this_profile\(\)|name_of\(this_profile\(\)\)", text):
            offenders.append(path.name)
    assert not offenders, offenders


def common_dir():
    from emporia.cli import common
    return common.__file__.rsplit("/", 1)[0]


# ── R5: the plugin's hooks never write the root, never ~/.hermes ──

def _common():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "_common.py"
    spec = importlib.util.spec_from_file_location("emporia_common_matrix", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_hook_in_its_own_gateway_writes_only_its_profile(world, monkeypatch):
    c = _common()
    a = world / "profiles" / "a"
    monkeypatch.setenv("HERMES_HOME", str(a))
    before_b, before_root = _snapshot(world / "profiles" / "b"), [p for p in _snapshot(world) if not p.startswith("profiles")]
    c.make_folder(c.data_of() / "logs")
    assert (a / "plugin-data" / "emporia" / "logs").is_dir()
    assert _snapshot(world / "profiles" / "b") == before_b
    assert [p for p in _snapshot(world) if not p.startswith("profiles")] == before_root


def test_hook_on_the_root_is_refused_and_creates_nothing(world, monkeypatch):
    c = _common()
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(world))
    with pytest.raises(c.profile_paths.WrongProfile):             # the plugin's own bare-loaded copy raises its own class
        c.make_folder(c.data_of() / "logs")
    assert not (world / "plugin-data").exists()


def test_hook_with_no_hermes_home_writes_nothing_under_dot_hermes(world, monkeypatch, tmp_path):
    c = _common()
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    try:
        c.make_folder(c.data_of() / "logs")
    except c.profile_paths.WrongProfile:
        pass
    assert not (tmp_path / "home" / ".hermes").exists()


def test_a_setup_made_in_the_root_may_still_make_the_folders_of_a_new_profile(world, monkeypatch):
    c = _common()
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(world))
    assert c.make_folder(world / "profiles" / "c" / "plugin-data" / "emporia").is_dir()
    assert not (world / "plugin-data").exists()


# ── R6: one process, one profile ──

def test_the_mcp_server_refuses_to_start_as_another_profile(world, monkeypatch):
    """`hermes profile create b --clone-from a` copies a's absolute paths into b's entry."""
    from emporia.mcp_tools import server
    a, b = world / "profiles" / "a", world / "profiles" / "b"
    monkeypatch.setenv("HERMES_HOME", str(b))
    monkeypatch.setenv("EMPORIA_DOTENV", str(a / ".env"))
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(a / "home" / ".hermes" / "keys"))
    with pytest.raises(SystemExit) as stop:
        server.main()
    text = str(stop.value)
    assert "did not start" in text and str(a) in text and str(b) in text
    assert not (a / "home" / ".hermes" / "keys").exists()                       # no key read or made from a


def test_every_reader_names_the_one_active_profile(world, monkeypatch):
    import conftest
    from emporia import autonomy, chain_link, desktop_control, identity_card
    monkeypatch.setattr(desktop_control, "profile_home", conftest.REAL_PROFILE_HOME)    # the suite stubs it for every test
    a = world / "profiles" / "a"
    monkeypatch.setenv("HERMES_HOME", str(a))
    monkeypatch.setenv("EMPORIA_DOTENV", str(a / ".env"))
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(a / "home" / ".hermes" / "keys"))
    assert identity_card.profile_home() == a
    assert autonomy.home() == a and autonomy.data_dir() == a / "plugin-data" / "emporia"
    assert chain_link.agent_profile() == a and desktop_control.profile_home() == a
    # a disagreement leaves the readers with no profile rather than the wrong one
    monkeypatch.setenv("EMPORIA_DOTENV", str(world / "profiles" / "b" / ".env"))
    assert identity_card.profile_home() is None and desktop_control.profile_home() is None


def test_nothing_is_found_by_where_the_code_sits(world, monkeypatch):
    import conftest
    from emporia import desktop_control
    monkeypatch.setattr(desktop_control, "profile_home", conftest.REAL_PROFILE_HOME)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    assert desktop_control.profile_home() is None


# ── R8: no bridge for the root ──

def test_the_adapters_last_resort_is_not_the_root(world):
    """Source-level (the adapter needs Hermes's gateway to import; tests/test_platform_bridge.py runs it there)."""
    from pathlib import Path
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    src = (plugin / "adapter.py").read_text()
    assert "or current or process" not in src
    assert "writable_root_ok(last)" in src and '"profile_unknown"' in (plugin / "relay_link.py").read_text()


def test_a_home_is_handed_to_a_worker_only_when_it_may_be_written(world, monkeypatch):
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    assert pp.writable_root_ok(world / "profiles" / "a") and not pp.writable_root_ok(world)
    (world / "plugin-data" / "emporia").mkdir(parents=True)
    (world / "plugin-data" / "emporia" / "made-by-setup").write_text("x")
    assert pp.writable_root_ok(world)


# ── R9: the signer's folder ──

@pytest.mark.parametrize("home_env", ["root", "a", "a_toolcall"])
def test_the_signer_folder_is_one_answer_under_the_three_env_shapes(world, monkeypatch, home_env):
    monkeypatch.delenv("EMPORIA_SIGNER_DIR", raising=False)
    (world / "profiles" / ".signer").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(world if home_env == "root" else world / "profiles" / "a"))
    monkeypatch.setenv("HOME", str(world / "profiles" / "a" / "home") if home_env == "a_toolcall" else str(world))
    from emporia import signer
    assert signer.signer_dir() == world / "profiles" / ".signer"


def test_a_new_signer_is_never_made_under_home(world, monkeypatch, tmp_path):
    monkeypatch.delenv("EMPORIA_SIGNER_DIR", raising=False)
    try:
        folder = pp.signer_dir({"HOME": str(tmp_path)})          # an env that names no Hermes profile
    except pp.WrongProfile:
        folder = None
    assert folder is None or tmp_path not in folder.parents


# ── S3: R10 state outside plugin-data, R11 pid files, R12 scripts, R14 caches ──

def test_the_house_keeps_its_state_in_the_data_folder_and_carries_the_old_file_over(world, monkeypatch):
    from emporia import profile_paths
    from emporia.cli import house_operator
    a = world / "profiles" / "a"
    (a / "emporia_house.json").write_text('{"last_pass": {}}')
    assert house_operator._house_files(a)[2] == a / "emporia_house.json"                 # read there until moved
    (a / "plugin-data" / "emporia" / "house.json").write_text("{}")
    assert house_operator._house_files(a)[2] == profile_paths.of(a).file("house.json")


def test_the_audit_folder_is_never_under_home(world, monkeypatch, tmp_path):
    from emporia import session_audit
    monkeypatch.delenv("EMPORIA_AUDIT_DIR", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    base = session_audit._default_base()
    assert (tmp_path / "home" / ".hermes") not in base.parents
    monkeypatch.setenv("HERMES_HOME", str(world / "profiles" / "a"))
    assert session_audit._default_base() == world / "profiles" / "a" / "plugin-data" / "emporia" / "audit"


def test_a_relay_started_from_a_git_worktree_does_not_borrow_the_live_profiles_pid_file(world, monkeypatch):
    import conftest

    from emporia import cli
    from emporia.cli import relay
    monkeypatch.setattr(cli, "_relay_files", conftest.REAL_RELAY_FILES)                 # the suite points it at a temp folder
    pid, _ = relay._relay_files()
    if (relay.REPO / ".git").is_file():
        assert relay.REPO in pid.parents
    monkeypatch.setenv("HERMES_HOME", str(world / "profiles" / "b"))
    assert relay._relay_files()[0] == world / "profiles" / "b" / "home" / ".hermes" / "emporia-relay.pid"


def test_cleanup_test_names_its_database_instead_of_finding_one(world):
    import subprocess
    import sys
    from pathlib import Path
    script = Path(__file__).resolve().parents[1] / "scripts" / "cleanup_test.py"
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert out.returncode != 0 and "--db" in out.stderr


def test_the_dashboard_caches_do_not_answer_for_another_profile():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "dashboard" / "plugin_api.py").read_text()
    assert src.count('["home"] == here') == 2


# ── bulk, console, scripts ──

def test_bulk_commands_loop_the_agents_never_a_root_that_is_not_one(world):
    assert [h.name for h in pp.all_agents(world)] == ["a", "b"]
    assert all(not h.is_root for h in pp.all_agents(world))


def test_the_console_finds_keys_in_a_custom_folder_of_its_profile(world, tmp_path, monkeypatch):
    from emporia.console import agents
    a = world / "profiles" / "a"
    custom = tmp_path / "custom-keys"
    custom.mkdir()
    assert pp.of(a).keys_dir({"EMPORIA_KEYS_DIR": str(custom)}) == custom
    assert pp.of(a).keys_dir({}) == a / "home" / ".hermes" / "keys"
    assert agents._profile_env(a / "home" / ".hermes" / "keys") == {}                 # no .env yet: nothing read


def test_the_runtime_has_one_home_for_each_path_shape():
    """The deleted copies: the plugin-data literal, the home/.hermes/keys literal and the root-of-a-home test."""
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "src" / "emporia"
    for rel in ("hermes_layout.py", "cli/update.py", "cli/signer_add.py", "cli/signer_manage.py", "rounds.py", "templates.py"):
        text = (src / rel).read_text()
        assert '"plugin-data"' not in text and '"home" / ".hermes" / "keys"' not in text, rel
