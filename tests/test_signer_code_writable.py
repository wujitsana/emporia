"""Finding 2, step one: a signer whose code the agents' user can write is not apart, and the tool says so."""

import os
from unittest.mock import patch

from emporia import signer, signer_client, signer_host


def test_code_the_agents_can_write_is_found_and_read_only_code_is_not(tmp_path):
    code = tmp_path / "pkg"
    code.mkdir()
    mod = code / "signer.py"
    mod.write_text("x = 1\n")
    me = os.getuid()
    other_uid, other_gids = me + 1000, {os.getgid() + 1000}
    os.chmod(mod, 0o644)
    os.chmod(code, 0o755)
    assert signer_host.code_writable_by(other_uid, other_gids, tops=[str(code)]) == []        # not theirs, not world-writable
    assert signer_host.code_writable_by(me, {os.getgid()}, tops=[str(code)])                   # theirs: owner may write
    os.chmod(mod, 0o664)
    assert signer_host.code_writable_by(other_uid, {os.stat(mod).st_gid}, tops=[str(code)]) == [str(mod)]   # their group
    os.chmod(mod, 0o666)
    assert str(mod) in signer_host.code_writable_by(other_uid, other_gids, tops=[str(code)])  # anyone


def test_status_says_plainly_it_is_not_apart_when_the_code_is_writable(monkeypatch, capsys):
    from emporia import cli
    monkeypatch.setattr(signer_client.Client, "health", lambda self: {"uid": os.getuid() + 1})
    monkeypatch.setattr("emporia.cli.signer._code_the_agents_can_edit", lambda profile=None: ["/venv/emporia/signer.py"])
    monkeypatch.setattr(cli, "_escalations", lambda: [])
    assert cli.main(["signer", "status", "--url", "unix:///x.sock"]) == 0
    out = capsys.readouterr().out
    assert "NOT apart" in out and "/venv/emporia/signer.py" in out and "apart from this user" not in out.replace("NOT apart", "")


def test_the_mainnet_unlock_refuses_while_the_code_is_writable(profiles, tmp_path, monkeypatch, capsys):
    from emporia import cli
    root, _ = profiles
    with patch.dict(os.environ):
        assert cli.main(["setup", "agent", "richer2", "--relay-url", "http://127.0.0.1:9", "--keys", "files", "--wallet"]) == 0
    monkeypatch.setattr(cli, "profiles_root", lambda: root)
    monkeypatch.setattr(cli, "_persons_terminal", lambda: True)
    monkeypatch.setenv("EMPORIA_SIGNER_DIR", str(tmp_path / "same-user"))
    assert cli.main(["signer", "add", "richer2", "--url", "unix:///run/s.sock"]) == 0
    monkeypatch.delenv("EMPORIA_ALLOW_HOT_AGENT_WALLET", raising=False)
    monkeypatch.setattr("emporia.cli.signer._code_the_agents_can_edit", lambda profile=None: ["/venv/emporia/signer.py"])
    monkeypatch.setattr("emporia.cli.signer_add._reachable_anyway", lambda in_container: [])
    monkeypatch.setattr("emporia.relay_host.in_container", lambda: False)
    assert cli.main(["signer", "policy", "richer2", "mainnet"]) == 1
    assert "not apart" in capsys.readouterr().out
    assert signer.policy("richer2")["env"].get("EMPORIA_X402_MAINNET") != "1"
