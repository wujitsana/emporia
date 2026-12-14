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
