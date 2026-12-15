"""profile_paths: the one answer to "which Hermes profile is this" (audit 12-14, R1-R9)."""

from __future__ import annotations

import importlib.util
import itertools
import random
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PLUGIN_COPY = REPO / "hermes_plugin" / "emporia" / "profile_paths.py"
RUNTIME_COPY = REPO / "src" / "emporia" / "profile_paths.py"


def _bare(folder: Path | None = None):
    """The file loaded alone, from a folder with nothing else in it."""
    spec = importlib.util.spec_from_file_location("pp_bare", PLUGIN_COPY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pp = _bare()


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """A throwaway Hermes root R (not an agent) and agents R/profiles/a and R/profiles/b."""
    root = tmp_path / "R"
    for p in (root, root / "profiles" / "a", root / "profiles" / "b"):
        p.mkdir(parents=True, exist_ok=True)
        (p / "config.yaml").write_text("model: x\n")
    for n in "ab":
        (root / "profiles" / n / "plugin-data" / "emporia").mkdir(parents=True)
        (root / "profiles" / n / "plugin-data" / "emporia" / "made-by-setup").write_text("x")
    for var in ("EMPORIA_DOTENV", "EMPORIA_KEYS_DIR", "EMPORIA_ALLOW_ROOT", "EMPORIA_SIGNER_DIR", "EMPORIA_CLIENT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return root


def test_the_two_copies_are_the_same_bytes():
    assert PLUGIN_COPY.read_bytes() == RUNTIME_COPY.read_bytes()


def test_imports_only_the_standard_library_at_module_level():
    import ast
    top = [n for n in ast.parse(PLUGIN_COPY.read_text()).body if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {(n.module or "").split(".")[0] if isinstance(n, ast.ImportFrom) else a.name.split(".")[0]
             for n in top for a in (n.names if isinstance(n, ast.Import) else [n])}
    assert names <= {"__future__", "os", "re", "collections", "contextlib", "contextvars", "dataclasses", "pathlib", "sys"}
    assert all((n.level == 0) for n in top if isinstance(n, ast.ImportFrom))


def test_loads_as_a_bare_file_from_a_folder_with_nothing_else(tmp_path):
    lone = tmp_path / "lone" / "profile_paths.py"
    lone.parent.mkdir()
    lone.write_bytes(PLUGIN_COPY.read_bytes())
    spec = importlib.util.spec_from_file_location("pp_lone", lone)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.of("/x/profiles/a").name == "a"


def test_names_and_roots():
    a, root = pp.of("/r/profiles/a"), pp.of("/r")
    assert (a.name, a.root, a.is_root) == ("a", Path("/r"), False)
    assert (root.name, root.root, root.is_root) == ("default", Path("/r"), True)
    assert a.default_keys == Path("/r/profiles/a/home/.hermes/keys")
    assert a.file("x.json") == Path("/r/profiles/a/plugin-data/emporia/x.json")
    for bad in ("", "..", "/etc/x", "a/../../b"):
        with pytest.raises(ValueError):
            a.file(bad)


def test_active_follows_hermes_home_and_refuses_a_different_dotenv(homes, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "a"))
    assert pp.active().name == "a"
    monkeypatch.setenv("EMPORIA_DOTENV", str(homes / "profiles" / "b" / ".env"))
    with pytest.raises(pp.WrongProfile, match="EMPORIA_DOTENV"):
        pp.active()
    monkeypatch.setenv("EMPORIA_DOTENV", str(homes / "profiles" / "a" / ".env"))
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(homes / "profiles" / "b" / "home" / ".hermes" / "keys"))
    with pytest.raises(pp.WrongProfile, match="EMPORIA_KEYS_DIR"):
        pp.check_agreement()


def test_an_explicit_keys_folder_of_another_shape_wins(homes, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "a"))
    monkeypatch.setenv("EMPORIA_KEYS_DIR", str(homes / "elsewhere"))
    assert pp.key_dir() == homes / "elsewhere"


def test_key_dir_is_never_under_home(homes, monkeypatch, tmp_path):
    monkeypatch.delenv("HERMES_HOME", raising=False)
    with pytest.raises(pp.NoKeysDir):
        pp.key_dir()
    assert not (tmp_path / "home" / ".hermes").exists()
    assert getattr(pp, "no_such", None) is None
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "b"))
    assert pp.key_dir() == homes / "profiles" / "b" / "home" / ".hermes" / "keys"
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "a"))
    assert pp.key_dir() == homes / "profiles" / "a" / "home" / ".hermes" / "keys"      # follows the env at call time


def test_keys_in_replaces_the_global_swap(homes, tmp_path):
    with pp.keys_in(tmp_path / "k1"):
        assert pp.key_dir() == tmp_path / "k1"
        with pp.keys_in(tmp_path / "k2"):
            assert pp.key_dir() == tmp_path / "k2"
        assert pp.key_dir() == tmp_path / "k1"


def test_the_root_is_refused_for_writes_unless_it_is_an_agent(homes, monkeypatch):
    root = pp.of(homes)
    with pytest.raises(pp.WrongProfile):
        pp.writable(root)
    with pytest.raises(pp.WrongProfile):
        pp.ensure(root, root.data)
    assert not root.data.exists()
    monkeypatch.setenv("EMPORIA_ALLOW_ROOT", "1")
    assert pp.ensure(root, root.data).is_dir()


def test_a_root_set_up_by_a_person_is_an_agent(homes):
    root = pp.of(homes)
    (homes / "config.yaml").write_text("mcp_servers:\n  other:\n    command: x\n  emporia:\n    command: y\n")
    assert root.is_agent()
    (homes / "config.yaml").write_text("mcp_servers:\n  other:\n    command: x\nemporia:\n  note: 1\n")
    assert not root.is_agent()


def test_a_write_by_an_agent_is_to_the_active_profile_only(homes, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "a"))
    pp.writable(pp.of(homes / "profiles" / "a"), by="agent")
    with pytest.raises(pp.WrongProfile):
        pp.writable(pp.of(homes / "profiles" / "b"), by="agent")


def test_command_profile_is_one_rule(homes, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "b"))
    assert pp.command_profile().name == "b"
    assert pp.command_profile("a").name == "a"                      # a given name beats the environment
    assert pp.command_profile("default").is_root
    monkeypatch.setenv("HERMES_HOME", str(homes))
    monkeypatch.delenv("EMPORIA_ALLOW_ROOT", raising=False)
    with pytest.raises(pp.WrongProfile, match="Say which agent"):
        pp.command_profile()
    assert pp.command_profile("a").path == homes / "profiles" / "a"
    with pytest.raises(pp.WrongProfile):
        pp.command_profile("../etc")


def test_all_agents_never_lists_a_root_that_is_not_one(homes):
    assert [h.name for h in pp.all_agents(homes)] == ["a", "b"]
    (homes / "plugin-data" / "emporia").mkdir(parents=True)
    (homes / "plugin-data" / "emporia" / "made-by-setup").write_text("x")
    assert [h.name for h in pp.all_agents(homes)] == ["default", "a", "b"]


def test_of_path_names_the_profile_of_a_keys_folder_or_dotenv(homes):
    a = homes / "profiles" / "a"
    assert pp.of_path(a / "home" / ".hermes" / "keys").path == a
    assert pp.of_path(a / ".env").path == a


def test_signer_dir_is_one_answer(homes, monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(homes))
    one = pp.signer_dir()
    monkeypatch.setenv("HERMES_HOME", str(homes / "profiles" / "a"))
    monkeypatch.setenv("HOME", str(homes))
    assert pp.signer_dir() == one == homes / "profiles" / ".signer"
    monkeypatch.setenv("HOME", str(homes / "profiles" / "a" / "home"))
    assert pp.signer_dir() == one
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "sg"))
    assert pp.signer_dir() == tmp_path / "sg"


def test_child_env_names_the_profile(homes):
    env = pp.child_env(pp.of(homes / "profiles" / "a"), {})
    assert env["HERMES_HOME"] == str(homes / "profiles" / "a") and env["EMPORIA_NO_DOTENV"] == "1"
    assert env["EMPORIA_KEYS_DIR"].endswith("a/home/.hermes/keys")


def test_property_every_write_is_under_one_agent_and_never_the_root(homes):
    """Over env combinations: what writable() lets through is the named agent's folder, never the root."""
    r, a, b = str(homes), str(homes / "profiles" / "a"), str(homes / "profiles" / "b")
    stray = str(homes.parent / "stray")
    values = {"HERMES_HOME": [None, r, a, b, stray], "HOME": [None, r, a],
              "EMPORIA_DOTENV": [None, r + "/.env", a + "/.env", b + "/.env"],
              "EMPORIA_KEYS_DIR": [None, a + "/home/.hermes/keys", b + "/home/.hermes/keys", stray + "/k"]}
    names = [None, "a", "b"]
    rng = random.Random(1214)
    combos = list(itertools.product(*values.values(), names))
    for combo in rng.sample(combos, 300):
        env = {k: v for k, v in zip(values, combo[:-1], strict=True) if v is not None}
        env["EMPORIA_NO_DOTENV"] = "1"
        try:
            home = pp.for_profile(combo[-1], homes) if combo[-1] else pp.active(env)
            if home is None:
                continue
            pp.writable(home)
        except pp.WrongProfile:
            continue
        assert not home.is_root or home.is_agent()
        assert home.path in (homes / "profiles" / "a", homes / "profiles" / "b", Path(stray)) or home.name in "ab"
        if combo[-1]:
            assert home.name == combo[-1]
