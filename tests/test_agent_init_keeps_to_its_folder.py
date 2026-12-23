"""`emporia agent init` run inside a Hermes agent's profile: that agent's key settings are not the new agent's.

12-23: with `EMPORIA_KEY_STORAGE=env` in the profile, the new agent's keys were written to the profile's .env and linked there, so
the Hermes agent signed with the new agent's key from its next start; the new agent's own folder held no key at all."""
import os

import pytest

from emporia import agent_init, identity, key_source

VARS = (key_source.STORAGE_VAR, *(n[w] for n in (key_source.SOURCE_VARS, key_source.ENV_KEY_NAMES) for w in ("identity", "encryption")))


def _pub(raw: bytes) -> str:
    from cryptography.hazmat.primitives.asymmetric import ed25519
    return ed25519.Ed25519PrivateKey.from_private_bytes(raw).public_key().public_bytes_raw().hex()


@pytest.fixture
def profile(tmp_path, monkeypatch):
    env = tmp_path / "profile" / ".env"
    env.parent.mkdir()
    env.write_text("EMPORIA_AGENT_ID=host-agent\nEMPORIA_KEY_STORAGE=env\n")
    for v in VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("EMPORIA_DOTENV", str(env))
    monkeypatch.setenv("HERMES_HOME", "")
    return env


def _files(folder, name):
    return folder / f"{name}.priv", folder / f"{name}.x25519.priv"


def test_a_profile_that_keeps_keys_in_its_env_gets_none_of_the_new_agents(profile, tmp_path, monkeypatch):
    monkeypatch.setenv(key_source.STORAGE_VAR, "env")
    before = profile.read_bytes()
    out = agent_init.init_agent(name="newcomer", key_dir=tmp_path / "newcomer", register=False)
    ident, enc = _files(tmp_path / "newcomer", "newcomer")
    assert ident.is_file() and enc.is_file(), "its keys are files in its own folder"
    assert out["public_key"] == _pub(ident.read_bytes())
    assert profile.read_bytes() == before, "the host agent's settings are not touched"
    assert os.environ[key_source.STORAGE_VAR] == "env", "and are back afterward"
    assert not os.environ.get(key_source.SOURCE_VARS["identity"]) and not os.environ.get(key_source.ENV_KEY_NAMES["identity"])


def test_a_profile_with_a_linked_key_does_not_lend_it_to_the_new_agent(profile, tmp_path, monkeypatch):
    theirs = bytes(range(32))
    name, source = key_source.ENV_KEY_NAMES["identity"], key_source.SOURCE_VARS["identity"]
    monkeypatch.setenv(name, theirs.hex())
    monkeypatch.setenv(source, f"env:{name}")
    identity._LINKED.clear()
    out = agent_init.init_agent(name="newcomer2", key_dir=tmp_path / "newcomer2", register=False)
    ident, _ = _files(tmp_path / "newcomer2", "newcomer2")
    assert out["public_key"] == _pub(ident.read_bytes()) != _pub(theirs), "two agents never share one identity"
    assert os.environ[name] == theirs.hex() and os.environ[source] == f"env:{name}"
    identity._LINKED.clear()
