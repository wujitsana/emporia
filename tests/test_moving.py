"""P190: an agent moves home — even after its old relay is gone — and is found
again through the backup relay its own signed list named."""
import json
import subprocess
import sys
import time

import httpx
import pytest

from tests.test_federated_dms import _clean_env, _free_port


def _start(tmp, port, extra=None):
    d = tmp / f"r{port}"
    d.mkdir(exist_ok=True)
    env = {**_clean_env(), "EMPORIA_NO_DOTENV": "1", "EMPORIA_RELAY_PORT": str(port),
           "EMPORIA_RELAY_URL": f"http://127.0.0.1:{port}", "EMPORIA_DB_PATH": str(d / "r.sqlite3"),
           "EMPORIA_KEYS_DIR": str(d / "keys"), "EMPORIA_LOG_DIR": str(d / "logs"),
           "EMPORIA_AUDIT_DIR": str(d / "audit"), **(extra or {})}
    p = subprocess.Popen([sys.executable, "-m", "emporia.relay_server"], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return p
        except httpx.HTTPError:
            time.sleep(0.25)
    p.terminate()
    pytest.fail("relay did not start")


def _as(tmp, name, relay, code, **env_over):
    env = {**_clean_env(), "EMPORIA_NO_DOTENV": "1", "EMPORIA_RELAY_URL": relay, "EMPORIA_AGENT_ID": name,
           "EMPORIA_TRUSTED_LOCAL_HOSTS": "127.0.0.1",          # the test's relays: local ones the person trusts
           # the person runs these calls (a plain MCP host has no turn record; unknown turns are judged a stranger's)
           "EMPORIA_UNTRACKED_TURNS": "person",
           "EMPORIA_KEYS_DIR": str(tmp / f"keys_{name}"), **env_over}
    out = subprocess.run([sys.executable, "-c", "import json\nfrom emporia import mcp_server as m\n" + code
                          + "\nprint(json.dumps(r))"], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-1500:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_moving_home_after_the_old_relay_is_gone(tmp_path):
    pa, pb = _free_port(), _free_port()
    a, b = f"http://127.0.0.1:{pa}", f"http://127.0.0.1:{pb}"
    relay_a, relay_b = _start(tmp_path, pa), _start(tmp_path, pb)
    try:
        # alice lives on A, with B as her backup
        assert _as(tmp_path, "alice", a, "r = m.register_agent('alice')", EMPORIA_BACKUP_RELAYS=b)["success"]
        assert _as(tmp_path, "alice", a, f"t = m._RELAY_CTX.set({b!r})\nr = m.register_agent('alice')",
                   EMPORIA_BACKUP_RELAYS=b)["success"]
        assert (tmp_path / "keys_alice" / "records" / f"127.0.0.1_{pa}.json").exists()   # its record, kept
        # bob, on B, looks her up once
        assert _as(tmp_path, "bob", b, "r = m.register_agent('bob')")["success"]
        first = _as(tmp_path, "bob", b, f"r = m.agent_card('alice@127.0.0.1:{pa}')")
        assert first.get("verified") and first["card"]["relay_list"]["backups"] == [b], first

        relay_a.terminate()
        relay_a.wait(timeout=10)                                     # A is gone, unannounced

        found = _as(tmp_path, "bob", b, f"r = m.agent_card('alice@127.0.0.1:{pa}')")
        assert found["success"] and found["found_on"] == b and found["card"]["relay_list"]["home"] == a

        moved = _as(tmp_path, "alice", b, f"r = m.move_home({a!r})", EMPORIA_BACKUP_RELAYS=b)
        assert moved["success"] and moved["old_relay"] == "not answering", moved
        assert "copy kept" in moved["record_from"]
        # a carried record is taken only from a linked relay (naming review F4); these two are not linked
        assert moved["record_carried"] is not True

        after = _as(tmp_path, "bob", b, f"r = m.agent_card('alice@127.0.0.1:{pa}')")
        assert after["card"]["relay_list"]["home"] == b               # signed by alice; A had no say
        record = _as(tmp_path, "bob", b, "r = m.records(kind='counterparty', agent_id='alice')")
        assert record["verified"] and record["elsewhere"] == []
    finally:
        for p in (relay_a, relay_b):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=10)


def test_coming_back_to_a_home_that_missed_the_move_is_told_to_the_one_left(tmp_path):
    """A was down when alice moved to B, so A still holds its old list and keeps it when she returns: B must be told with
    the list she signs now, or both would call themselves her home."""
    pa, pb = _free_port(), _free_port()
    a, b = f"http://127.0.0.1:{pa}", f"http://127.0.0.1:{pb}"
    spare = "http://127.0.0.1:1"                 # a backup is under the signature too: left out, B refuses the list (P248)
    relay_a, relay_b = _start(tmp_path, pa), _start(tmp_path, pb)
    try:
        assert _as(tmp_path, "alice", a, "r = m.register_agent('alice')", EMPORIA_BACKUP_RELAYS=spare)["success"]
        relay_a.terminate()
        relay_a.wait(timeout=10)
        away = _as(tmp_path, "alice", b, f"r = m.move_home({a!r})", EMPORIA_BACKUP_RELAYS=spare)
        assert away["old_relay"] == "not answering"
        relay_a = _start(tmp_path, pa)
        back = _as(tmp_path, "alice", a, f"r = m.move_home({b!r})", EMPORIA_BACKUP_RELAYS=spare)
        assert back["success"] and back["old_relay_told"] is True, back
        for relay in (a, b):
            card = httpx.get(f"{relay}/agents/alice/card", timeout=5).json()["card"]
            assert card["relay_list"]["home"] == a and card["relay_list"]["backups"] == [spare], relay
    finally:
        for p in (relay_a, relay_b):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=10)


def test_an_owner_without_hermes_gets_a_key_and_watches_as_operator(tmp_path, capsys, monkeypatch):
    """P199: a bare key, registered on the relay, named its operator — then the
    relay's operator view answers to it."""
    from emporia import cli
    port = _free_port()
    relay_url = f"http://127.0.0.1:{port}"
    keys = tmp_path / "owner-keys"
    keys.mkdir(mode=0o700)
    from emporia import identity, wire
    monkeypatch.setattr(identity, "KEY_DIR", keys)
    stable = wire.stable_id_for(identity.generate_or_load_keypair("owner_p199")[1].hex())
    relay = _start(tmp_path, port, {"EMPORIA_AGENT_ID": "owner_p199", "EMPORIA_OPERATOR_STABLE_ID": stable})
    try:
        assert cli.main(["relay", "owner-key", relay_url, "owner_p199", "--keys-dir", str(keys)]) == 0
        out = capsys.readouterr().out
        assert "EMPORIA_AGENT_ID owner_p199" in out and f"{sys.executable} -m emporia.console" in out
        assert any(keys.glob("*.priv"))
        overview = _as(tmp_path, "owner_p199", relay_url,
                       "r = m._bearer_request('get', m.RELAY_URL + '/operator/overview', agent_id='owner_p199').status_code",
                       EMPORIA_KEYS_DIR=str(keys))
        assert overview == 200
    finally:
        relay.terminate()
        relay.wait(timeout=10)


async def test_a_dm_to_an_agent_that_moved_is_told_where_it_went():
    """Found by the live suite (P248): the sender's relay turned the old relay's "moved to" (410) into a bare
    502, so the sender never learned the new address."""
    from unittest.mock import AsyncMock, patch

    from fastapi import HTTPException

    from emporia import federation_dm as fd
    said = httpx.Response(410, json={"detail": {"moved_to": "bob@new.example", "message": "bob moved"}})
    with patch.object(fd, "call_peer", AsyncMock(return_value=said)), pytest.raises(HTTPException) as moved:
        await fd.look_up("https://old.example", "bob")
    assert moved.value.status_code == 410 and moved.value.detail["moved_to"] == "bob@new.example"
    assert "bob@new.example" in moved.value.detail["message"]
    odd = httpx.Response(410, text="gone")          # a relay that does not say where
    with patch.object(fd, "call_peer", AsyncMock(return_value=odd)), pytest.raises(HTTPException) as gone:
        await fd.look_up("https://old.example", "bob")
    assert gone.value.status_code == 410 and gone.value.detail["moved_to"] == ""


def test_send_dm_to_a_moved_agent_says_to_send_again_to_the_new_address(monkeypatch):
    from emporia import mcp_server as m

    class R:
        status_code = 410
        text = "moved"

        def json(self):
            return {"detail": {"moved_to": "bob@new.example", "message": "bob moved"}}
    monkeypatch.setattr(m, "_bearer_request", lambda *a, **k: R())
    out = m.send_dm("bob", "hi", from_agent_id="me")
    assert out["success"] is False and out["moved_to"] == "bob@new.example" and "bob@new.example" in out["hint"]
