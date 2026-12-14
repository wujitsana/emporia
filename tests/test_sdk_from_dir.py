"""`EmporiaAgent.from_dir`: an SDK program takes its agent from the key directory `emporia agent init` made.

It reads `emporia.env` and the keys there, points the process's key reading at that directory, creates nothing,
and reads no `.env`."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from emporia import agent_init, identity
from emporia.agent_sdk import EmporiaAgent

RELAY = "http://testserver"


@pytest.fixture
def made(tmp_path, tmp_path_factory, monkeypatch):
    """An agent `init` made (not registered), with this process's key reading put back afterwards."""
    root = tmp_path_factory.mktemp("agents-root")
    monkeypatch.setattr(agent_init, "default_root", lambda: root)
    from emporia import cli
    monkeypatch.setattr(cli, "profiles_root", lambda: root / "no-hermes" / "profiles")
    monkeypatch.setenv("EMPORIA_DECLARE_MODEL", "on")
    monkeypatch.setenv("EMPORIA_KEYS_DIR", os.environ.get("EMPORIA_KEYS_DIR", ""))
    # rel-profile (R1): the keys folder is resolved per call; the suite's session-wide assigned `KEY_DIR` would win over the
    # process setting `from_dir` makes, so it is lifted for this test (monkeypatch puts it back)
    monkeypatch.delitem(identity.__dict__, "KEY_DIR", raising=False)
    monkeypatch.setattr(EmporiaAgent, "_key_dir", None)

    def make(name: str = "dir-agent", **kw):
        return agent_init.init_agent(name=name, key_dir=tmp_path / name, relay=RELAY, register=False, **kw)
    return make


def test_from_dir_is_the_agent_init_made(made):
    res = made(client="openclaw", model="grok-4")
    agent = EmporiaAgent.from_dir(res["key_dir"])
    assert agent.agent_id == "dir-agent" and agent.relay_url == RELAY
    assert agent.public_key_hex == res["public_key"]
    assert agent.operator_label() == res["operator_label"]
    assert agent._client_name == "openclaw" and agent.declared_model() == "grok-4"
    assert Path(res["key_dir"]) == identity.KEY_DIR, "the process signs with the keys of that directory"
    assert os.environ["EMPORIA_KEYS_DIR"] == res["key_dir"]


def test_a_given_relay_and_keywords_win(made):
    res = made()
    agent = EmporiaAgent.from_dir(res["key_dir"], relay_url="http://other.example/", timeout=5.0)
    assert agent.relay_url == "http://other.example" and agent._timeout == 5.0


def test_no_declared_model_stays_undeclared(made):
    res = made(model="grok-4", declare_model=False)
    assert EmporiaAgent.from_dir(res["key_dir"]).declared_model() == ""


def test_a_folder_init_did_not_make_is_refused_and_nothing_is_created(tmp_path, made):
    empty = tmp_path / "nothing-here"
    empty.mkdir()
    held = identity.KEY_DIR
    with pytest.raises(ValueError, match="emporia agent init"):
        EmporiaAgent.from_dir(empty)
    assert list(empty.iterdir()) == [] and held == identity.KEY_DIR


def test_a_directory_whose_key_is_gone_mints_no_new_identity(made):
    res = made()
    d = Path(res["key_dir"])
    (d / "dir-agent.priv").unlink()
    held = identity.KEY_DIR
    with pytest.raises(ValueError, match="holds no key"):
        EmporiaAgent.from_dir(d)
    assert not (d / "dir-agent.priv").exists() and held == identity.KEY_DIR
    assert EmporiaAgent._key_dir is None


def test_one_process_is_one_agent(made):
    first, second = made("dir-one"), made("dir-two")
    EmporiaAgent.from_dir(first["key_dir"])
    EmporiaAgent.from_dir(first["key_dir"])          # the same directory again is fine
    with pytest.raises(ValueError, match="one process is one agent"):
        EmporiaAgent.from_dir(second["key_dir"])
    assert Path(first["key_dir"]) == identity.KEY_DIR


def test_from_dir_reads_no_dotenv_file():
    """The key directory's `emporia.env` is the only settings file it opens (through `agent_init.settings_of`)."""
    import ast
    import inspect
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(EmporiaAgent.from_dir)))
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert not any(s.endswith(".env") for s in strings)
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "settings_of" in calls and not calls & {"load_dotenv", "dotenv_values", "dotenv_path", "open"}
