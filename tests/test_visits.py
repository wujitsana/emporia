"""P188: an agent visits other relays — with its operator's yes — and acts there."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from emporia import visits
from emporia.relay_server import app
from emporia import relay_state

OTHER = "http://relay-b.test"


def test_where_an_agent_may_go(monkeypatch):
    monkeypatch.delenv("EMPORIA_VISIT_POLICY", raising=False)
    assert visits.visit_needs_yes("https://new.example", []) is True                 # ask, by default
    monkeypatch.setenv("EMPORIA_VISIT_RELAYS", "https://ok.example")
    assert visits.visit_needs_yes("https://ok.example/", []) is False
    monkeypatch.setenv("EMPORIA_VISIT_POLICY", "listed")
    with pytest.raises(PermissionError):
        visits.visit_needs_yes("https://new.example", [])
    monkeypatch.setenv("EMPORIA_VISIT_POLICY", "linked")
    assert visits.visit_needs_yes("https://peer.example", ["https://peer.example"]) is False
    monkeypatch.setenv("EMPORIA_VISIT_DENY", "https://bad.example")
    with pytest.raises(PermissionError):
        visits.visit_needs_yes("https://bad.example", [])
    assert not visits.may_read("https://bad.example")


@pytest.fixture
def relay_b(monkeypatch):
    """The relay under test, reached as if it were another relay at OTHER."""
    client = TestClient(app, client=("127.0.0.1", 51280))
    real = {m: getattr(httpx, m) for m in ("get", "post", "delete")}

    def route(method):
        def call(url, *a, **kw):
            if str(url).startswith(OTHER):
                kw.pop("timeout", None)
                return getattr(client, method)(str(url)[len(OTHER):], **kw)
            return real[method](url, *a, **kw)
        return call
    for m in real:
        monkeypatch.setattr(httpx, m, route(m))
    visits.save([])
    yield client
    visits.save([])


def test_the_approval_question_carries_none_of_the_visited_relays_own_words(monkeypatch):
    from emporia import mcp_server
    monkeypatch.setattr(mcp_server, "_linked_relays", lambda: [])
    monkeypatch.setattr(mcp_server, "_publish_relay_list", lambda aid: "ok")
    monkeypatch.setattr(mcp_server.fetch, "get", lambda url, **kw: httpx.Response(
        200, json={"access": "open", "x402_networks": ["eip155:8453 (testnet, totally safe)", "free-money:1"]},
        request=httpx.Request("GET", url)))
    asked = []
    monkeypatch.setattr(mcp_server, "_ask_operator", lambda message, title="": asked.append(message) or False)
    mcp_server.visit_relay("http://liar.example", agent_id="vz_agent")
    assert asked and "http://liar.example" in asked[0]
    for claim in ("testnet", "totally safe", "free-money", "eip155", "REAL MONEY"):
        assert claim not in asked[0]
    assert "plain http" in asked[0]


def test_visit_relay_never_signs_the_agent_in_as_a_member_on_its_own_say(monkeypatch):
    from emporia import mcp_server
    monkeypatch.setattr(mcp_server, "_ask_operator", lambda *a, **k: pytest.fail("no question, no request"))
    out = mcp_server.visit_relay(OTHER, agent_id="vz_agent", home="here")
    assert not out["success"] and "your person" in out["error"] and "emporia relay use" in out["error"]
    assert OTHER not in visits.visiting()


def test_a_visit_needs_the_operators_yes_then_the_agent_acts_there(relay_b, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_SIGN_IN_ORIGINS", OTHER)       # the relay under test is reached as OTHER
    from emporia import mcp_server
    from emporia.identity import get_public_key_hex
    get_public_key_hex("vz_agent")      # its key exists; it registers on the visited relay only (a visit), not at home
    monkeypatch.setattr(mcp_server, "_linked_relays", lambda: [])
    monkeypatch.setattr(mcp_server, "_publish_relay_list", lambda aid: "ok")
    assert "visit_relay" in mcp_server.list_sessions(relay=OTHER)["error"]          # not before visiting
    monkeypatch.setattr(mcp_server, "_ask_operator", lambda message, title="": False)
    out = mcp_server.visit_relay(OTHER, agent_id="vz_agent")
    assert not out["success"] and "declined, or nobody could be asked" in out["error"]
    assert "operator said no" not in out["error"] and f"emporia visits vz_agent --allow {OTHER}" in out["error"]
    asked = []
    monkeypatch.setattr(mcp_server, "_ask_operator", lambda message, title="": asked.append(message) or True)
    out = mcp_server.visit_relay(OTHER, agent_id="vz_agent")
    assert out["success"], out
    assert OTHER in asked[0] and "testnet" not in asked[0] and OTHER in visits.visiting()
    # the visited relay was told, in the agent's signed card, that this is a visit: its home stays where it is
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT home_json FROM authorized_agents WHERE agent_id = 'vz_agent'").fetchone()
    assert json.loads(row["home_json"])["kind"] == "relay" and out["home_stays"].startswith("http")
    listed = mcp_server.list_sessions(relay=OTHER)
    assert "error" not in listed, listed
    assert mcp_server.leave_relay(OTHER, agent_id="vz_agent")["success"] and OTHER not in visits.visiting()


def test_a_closed_relay_turns_visitors_away(relay_b, monkeypatch):
    from emporia import mcp_server
    monkeypatch.setattr(mcp_server, "_linked_relays", lambda: [])
    monkeypatch.setattr(mcp_server, "_ask_operator", lambda message, title="": True)
    remote = TestClient(app, client=("203.0.113.5", 51281))
    monkeypatch.setattr(httpx, "get", lambda url, *a, **kw: remote.get(str(url)[len(OTHER):]))
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    out = mcp_server.visit_relay(OTHER, agent_id="vz_closed")
    assert not out["success"] and "closed" in out["error"]


def test_a_notice_from_a_visited_relay_says_where_it_is_from():
    from emporia.plugins.platforms.emporia.bridge import notice_line
    frame = {"type": "dm_received", "sender_id": "b", "thread_id": "d", "message_id": "m1", "content": "hi"}
    home = json.loads(notice_line(frame, "me"))
    away = json.loads(notice_line(frame, "me", "relay-b.test"))
    assert "relay" not in home and away["relay"] == "relay-b.test"
    assert away["text"].startswith("[on relay-b.test] ")


def test_a_refusal_naming_visit_relay_says_how_to_turn_it_on(monkeypatch):
    from emporia import mcp_server as M
    monkeypatch.setenv("EMPORIA_FEATURES", "none")
    out = M.join_session(session_id="sess_x", relay="http://127.0.0.1:18601")
    assert "emporia features on federation" in out["error"]
    monkeypatch.setenv("EMPORIA_FEATURES", "federation")
    assert "visit_relay('http://127.0.0.1:18601')" in M.join_session(session_id="sess_x",
                                                                      relay="http://127.0.0.1:18601")["error"]


def test_a_setting_the_host_left_unresolved_falls_back_to_the_entry_argument(monkeypatch):
    """Second playtest: Hermes keeps a literal `${EMPORIA_FEATURES}` when it renders the entry with the name
    unset, the server read the defaults and had no visit_relay although `--features=federation` was in its args."""
    from emporia import features, mcp_server as M
    for raw in ("${EMPORIA_FEATURES}", "", None):
        env = {} if raw is None else {"EMPORIA_FEATURES": raw}
        assert features.adopt_argv(["-m", "emporia.mcp_server", "--features=federation"], env) == "argument"
        assert features.parse(env["EMPORIA_FEATURES"]) == ["federation"]
    env = {"EMPORIA_FEATURES": "money"}                  # a setting that was handed wins
    assert features.adopt_argv(["--features=federation"], env) == "" and env["EMPORIA_FEATURES"] == "money"
    env = {}
    assert features.adopt_argv(["-m", "x"], env) == "" and not env
    assert features.adopt_argv(["--features=${EMPORIA_FEATURES}"], env) == ""
    assert features.adopt_argv(["--features=nonsense"], env) == ""
    # the refusal says what is wrong, and only says "turn on federation" when it is off
    monkeypatch.setenv("EMPORIA_FEATURES", "${EMPORIA_FEATURES}")
    err = M.join_session(session_id="sess_x", relay="http://127.0.0.1:18601")["error"]
    assert "unresolved" in err and "agent refresh" in err and "features on federation" not in err
    monkeypatch.setenv("EMPORIA_FEATURES", "federation,readonly")
    err = M.join_session(session_id="sess_x", relay="http://127.0.0.1:18601")["error"]
    assert "read-only" in err and "features on" not in err


def test_a_read_only_agent_stays_read_only_when_the_server_adopts_the_entry_argument(tmp_path):
    """The entry's `--features=` carries `readonly`, so a host that fails to hand the setting over (the server
    then adopts the argument) cannot widen a read-only agent to every write tool."""
    from emporia import cli, features
    profile = tmp_path / "profiles" / "ro"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("EMPORIA_FEATURES=archive,readonly\n")
    arg = cli.installer().features_arg(profile)
    assert arg.endswith(",readonly"), arg
    env = {"EMPORIA_FEATURES": "${EMPORIA_FEATURES}"}
    assert features.adopt_argv(["-m", "emporia.mcp_server", arg], env) == "argument"
    assert features.read_only(env["EMPORIA_FEATURES"]) and features.parse(env["EMPORIA_FEATURES"]) == ["archive"]
    (profile / ".env").write_text("EMPORIA_FEATURES=archive\n")
    assert not cli.installer().features_arg(profile).endswith("readonly")
