"""Final 2.1.1 review (11-27): a glob that never spells `.env` or `auth.json` still reaches Hermes's secrets files,
and a project's own `profiles/NAME/.env` is not Hermes's."""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "emporia_key_guard_fr", Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia" / "key_guard.py")
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)


def action(tool, **args):
    return (guard.pre_tool_call(tool_name=tool, args=args) or {}).get("action")


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "root"
    alpha = root / "profiles" / "alpha"
    project = tmp_path / "workspace" / "app"
    for d in (alpha, root / "profiles" / "bob", tmp_path / "fakehome", project / "config" / "profiles" / "staging",
              project / "profiles" / "prod"):
        d.mkdir(parents=True, exist_ok=True)
    for f in (root / ".env", alpha / ".env", alpha / "auth.json", root / "profiles" / "bob" / ".env",
              project / "config" / "profiles" / "staging" / ".env", project / "profiles" / "prod" / ".env"):
        f.write_text("X=1\n")
    monkeypatch.setenv("HERMES_HOME", str(alpha))
    monkeypatch.setenv("HOME", str(tmp_path / "fakehome"))
    monkeypatch.chdir(project)
    return root


@pytest.mark.parametrize("tail", [".e*", ".en?", ".[e]nv", "auth.jso?", "auth.*"])
def test_a_glob_that_never_spells_the_name_still_blocks(home, tail):
    assert action("terminal", command=f"cat {home}/profiles/alpha/{tail}") == "block", tail


def test_globs_in_another_profile_after_a_cd_and_in_a_file_tool_block(home):
    assert action("terminal", command=f"cat {home}/profiles/bob/.e*") == "block"
    assert action("terminal", command=f"cd {home}/profiles/alpha && cat .e*") == "block"
    assert action("read_file", path=f"{home}/profiles/alpha/.en?") == "block"


@pytest.mark.parametrize("command", ["cat config/profiles/staging/.env", "docker compose --env-file profiles/prod/.env up",
                                     "ls *.py", "grep -r TODO src/*"])
def test_a_projects_own_profiles_env_and_ordinary_globs_pass(home, command):
    assert action("terminal", command=command) is None, command


def test_a_file_tool_write_to_a_projects_profiles_env_passes(home):
    assert action("write_file", path="profiles/prod/.env", content="X=2\n") is None
