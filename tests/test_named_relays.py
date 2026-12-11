"""A relay named by a tool argument (2.1.3, F1): plain https://host only, nothing private in it, and in a turn a
stranger started, only a relay this agent's own settings name."""
import pytest

from emporia import autonomy, mcp_server
from emporia.mcp_tools import federation

PERSON = autonomy.Turn(False, "person")
STRANGER = [autonomy.Turn(True, o, "eve", "t", k) for o, k in (("relay", ""), ("relay", "notice"), ("guest", ""),
                                                              ("unknown", ""))]
ROUNDS = autonomy.Turn(True, "rounds", "rounds", "t")


@pytest.fixture(autouse=True)
def _home(monkeypatch):
    monkeypatch.setattr(mcp_server, "RELAY_URL", "https://home.example")
    monkeypatch.setattr(mcp_server, "_visits", lambda: ["https://visited.example"])
    monkeypatch.setattr(mcp_server, "_backups", lambda: [])
    from emporia import visits
    monkeypatch.setattr(visits, "allowed", lambda: ["https://allowed.example"])


def _as(monkeypatch, turn):
    monkeypatch.setattr(autonomy, "current", lambda now=None: turn)


@pytest.mark.parametrize("name", ["https://x.example/path", "https://x.example?d=1", "https://u@x.example",
                                  "https://x.example#f", "ftp://x.example", "x.example/a"])
@pytest.mark.parametrize("turn", [PERSON, ROUNDS, *STRANGER])
def test_a_named_relay_with_a_path_query_or_user_is_refused_in_every_turn(monkeypatch, name, turn):
    _as(monkeypatch, turn)
    assert federation.named_relays_refusal([name])[1]


def test_a_person_or_rounds_turn_names_any_plain_public_relay(monkeypatch):
    for turn in (PERSON, ROUNDS):
        _as(monkeypatch, turn)
        assert federation.named_relays_refusal(["https://new.example", "other.example:8443"]) == (
            ["https://new.example", "https://other.example:8443"], "")


@pytest.mark.parametrize("turn", STRANGER)
def test_a_stranger_started_turn_names_only_relays_its_person_chose(monkeypatch, turn):
    _as(monkeypatch, turn)
    ok = federation.named_relays_refusal(["https://home.example", "visited.example", "https://allowed.example"])
    assert ok[1] == "" and len(ok[0]) == 3
    why = federation.named_relays_refusal(["https://home.example", "https://evil.example"])[1]
    assert "evil.example" in why and "decline" in why


def test_an_own_secret_in_a_relay_name_is_refused(monkeypatch):
    _as(monkeypatch, PERSON)
    monkeypatch.setattr(autonomy, "private_leak", lambda aid, args: "label")
    assert "private" in federation.named_relays_refusal(["https://new.example"])[1]


def test_scan_relays_refuses_before_reading_anything(monkeypatch):
    _as(monkeypatch, STRANGER[0])
    monkeypatch.setattr(mcp_server, "_relay_get", lambda *a, **k: pytest.fail("fetched"))
    out = mcp_server.scan_relays(relays=["https://evil.example"])
    assert out["success"] is False and "evil.example" in out["error"]
    assert mcp_server.scan_relays(relays=["https://evil.example/x?d=1"])["success"] is False


def test_agent_card_records_and_relay_log_check_the_host_they_are_given(monkeypatch):
    _as(monkeypatch, STRANGER[0])
    monkeypatch.setattr(mcp_server, "_relay_get", lambda *a, **k: pytest.fail("fetched"))
    assert mcp_server.agent_card("bob@evil.example")["success"] is False
    assert mcp_server.records(kind="counterparty", agent_id="bob@evil.example")["success"] is False
    assert mcp_server.verify(kind="relay_log", compare_with="https://evil.example,https://home.example")["success"] is False


def test_scan_relays_is_logged_in_an_unattended_turn():
    assert "scan_relays" in autonomy.LOGGED_TOOLS and "scan_relays" not in autonomy.WRITE_TOOLS
