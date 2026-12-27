"""The default-answer install test (11-28): every Enter, a new profile named `emporia-agent`, and the relay refused that
name ('emporia' is a reserved word on every relay), so the agent was set up but never registered. A name that only
came from the profile's name is now asked again when the relay calls it reserved, and every re-ask offers a name the
relay says is free, so Enter keeps working. A name the person typed still goes to registration, which decides."""
import argparse
import re

from emporia import cli

PAIR = re.compile(r"^[a-z]+-[a-z]+$")

RESERVED = "'emporia-agent' contains 'emporia', a reserved or protected name here; choose a name that does not wear someone else's"


def _relay(monkeypatch, taken=(), reserved=("emporia-agent",)):
    def check(relay, aid):
        if aid in reserved:
            return None, RESERVED
        return (False, "taken") if aid in taken else (True, "")
    monkeypatch.setattr(cli, "_name_on_relay", check)
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})


def test_enter_takes_a_free_name_when_the_profiles_name_is_reserved(tmp_path, monkeypatch, capsys):
    _relay(monkeypatch)
    monkeypatch.setattr(cli, "_TTY", True)
    offered = []
    monkeypatch.setattr(cli, "prompt", lambda q, default="": offered.append(default) or default)   # Enter
    got = cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r")
    assert PAIR.match(got) and offered == [got]          # a word pair the relay said is free
    assert "cannot be its name" in capsys.readouterr().out


def test_the_offer_skips_a_taken_name(tmp_path, monkeypatch):
    seen = []

    def check(relay, aid):
        seen.append(aid)
        if aid == "emporia-agent":
            return None, RESERVED
        return (False, "taken") if len(seen) == 2 else (True, "")     # the first offer is taken, the next is free
    monkeypatch.setattr(cli, "_name_on_relay", check)
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "prompt", lambda q, default="": default)
    got = cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r")
    assert PAIR.match(got) and got == seen[2] and got != seen[1]


def test_a_taken_name_offers_a_free_one_too(tmp_path, monkeypatch):
    _relay(monkeypatch, taken=("alpha",), reserved=())
    monkeypatch.setattr(cli, "_TTY", True)
    monkeypatch.setattr(cli, "prompt", lambda q, default="": default)
    assert PAIR.match(cli._choose_agent_id(argparse.Namespace(agent_id=""), "alpha", tmp_path, False, "http://r"))


def test_a_typed_reserved_name_is_left_to_registration(tmp_path, monkeypatch):
    _relay(monkeypatch)
    monkeypatch.setattr(cli, "_TTY", True)
    got = cli._choose_agent_id(argparse.Namespace(agent_id="emporia-agent"), "x", tmp_path, False, "http://r")
    assert got == "emporia-agent"


def test_without_a_terminal_a_reserved_default_stops_before_writing(tmp_path, monkeypatch, capsys):
    _relay(monkeypatch)
    monkeypatch.setattr(cli, "_TTY", False)
    assert cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r") == ""
    assert "--agent-id" in capsys.readouterr().out


def test_a_relay_that_cannot_answer_still_does_not_stop_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_name_on_relay", lambda relay, aid: (None, "the relay is not answering"))
    monkeypatch.setattr(cli, "_mcp_env", lambda profile: {})
    monkeypatch.setattr(cli, "_TTY", False)
    assert cli._choose_agent_id(argparse.Namespace(agent_id=""), "emporia-agent", tmp_path, False, "http://r") == "emporia-agent"


def _choose(profile, name="alpha", typed=""):
    return cli._choose_agent_id(argparse.Namespace(agent_id=typed), name, profile, False, "http://r")


def test_an_agent_keeps_its_own_name_when_its_key_is_in_the_profile(tmp_path, monkeypatch, capsys):
    """An agent restored from a backup, or moved to a new profile: the relay calls its name taken, by this very key (12-23)."""
    from emporia.cli.identity import _key_file
    _relay(monkeypatch, taken=("alpha", "beta"), reserved=())
    monkeypatch.setattr(cli, "_TTY", False)                     # no terminal: before, setup stopped here
    assert _choose(tmp_path) == "" and "pick another" in capsys.readouterr().out
    key = _key_file(tmp_path, "alpha", "identity")
    key.parent.mkdir(parents=True)
    key.write_bytes(b"\1" * 32)
    assert _choose(tmp_path) == "alpha" and _choose(tmp_path, "x", "alpha") == "alpha"
    out = capsys.readouterr().out
    assert "checks the key" in out and "made for another relay" in out and "pick another with --agent-id" in out
    assert "nothing was written" not in out and "01" * 8 not in out
    assert key.read_bytes() == b"\1" * 32
    assert _choose(tmp_path, "beta") == "", "a key for another name does not open this one"


def test_a_key_kept_in_the_env_counts_for_its_own_name_only(tmp_path, monkeypatch):
    from emporia import key_source
    _relay(monkeypatch, taken=("alpha", "beta"), reserved=())
    monkeypatch.setattr(cli, "_TTY", False)
    (tmp_path / ".env").write_text("EMPORIA_AGENT_ID=alpha\n")
    assert _choose(tmp_path) == "", "a name with no key proves nothing"
    (tmp_path / ".env").write_text(f"EMPORIA_AGENT_ID=alpha\n{key_source.ENV_KEY_NAMES['identity']}=" + "01" * 32 + "\n")
    assert _choose(tmp_path) == "alpha" and _choose(tmp_path, "beta") == ""


def test_registration_takes_the_name_for_its_own_key_and_refuses_another(monkeypatch):
    """What setup leans on when it keeps a taken name: the relay decides by the key, whoever asks."""
    import uuid

    from fastapi.testclient import TestClient

    from emporia.relay_server import app
    from tests.emporia_helpers import _test_pubkey
    client, name = TestClient(app, client=("127.0.0.1", 51219)), f"mv{uuid.uuid4().hex[:6]}"

    def register(key_of):
        return client.post("/agents/register", json={"agent_id": name, "public_key_hex": _test_pubkey(key_of), "display_name": ""})
    assert register(name).status_code == 200
    free = client.get(f"/agents/{name}/available").json()
    assert free["available"] is False and free["reason_code"] == "taken"
    assert register(name).status_code == 200, "the agent itself, back with its own key"
    other = register(f"{name}-thief")
    assert other.status_code in (401, 403, 409), (other.status_code, other.text)
    assert register(name).status_code == 200, "the refused try changed nothing"
