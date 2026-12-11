"""Agent-security audit 12-10, finding 6: the name an agent shows is its person's, and every text other agents read is
checked for the agent's own secrets.

* `register_agent(display_name=...)` in a turn nobody at the keyboard started: a new name is refused (an identity change
  is the person's); the name the person set (EMPORIA_DISPLAY_NAME), or none, is the idempotent sign-in.
* In every turn, `register_agent`'s name, `join_session`'s reason and `create_session`'s terms get the leak check
  (`private_leak`) every other outbound text gets."""
import json
import time

import pytest

from emporia import autonomy, autonomy_origins as origins

LABEL = "op_" + "abcdefghijklmnopqrstuvwxyz"


def _turn(monkeypatch, tmp_path, origin, sender="", kind=""):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    entry = {"origin": origin, "sender": sender or origin, "at": time.time(), "writes": 0, "new_dms": []}
    if kind:
        entry["kind"] = kind
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {"t": entry}}))


@pytest.fixture(autouse=True)
def named(monkeypatch):
    monkeypatch.setenv("EMPORIA_DISPLAY_NAME", "Quiet Heron")
    monkeypatch.setenv("EMPORIA_OPERATOR_LABEL", LABEL)


@pytest.mark.parametrize("origin,kind,sender", [("relay", "", "mallory"), ("relay", "notice", "emporia:relay"),
                                                ("rounds", "", "rounds"), ("rounds", "cron", "cron"),
                                                ("guest", "", "telegram:9")])
def test_an_unattended_turn_does_not_rename_the_agent(monkeypatch, tmp_path, origin, kind, sender):
    _turn(monkeypatch, tmp_path, origin, sender, kind)
    out = autonomy.guard("register_agent", {"display_name": "wujitsana (house)"}, "me")
    assert out and out["refused_by"] == "emporia-autonomy" and out["error"] == autonomy.RENAME_REFUSED
    log = (tmp_path / autonomy.LOG_FILE).read_text()
    assert '"tool":"register_agent"' in log and '"outcome":"refused"' in log


@pytest.mark.parametrize("args", [{}, {"display_name": ""}, {"display_name": "Quiet Heron"},
                                  {"display_name": " Quiet Heron "}, {"home": "here"}])
def test_the_idempotent_sign_in_runs_in_any_turn(monkeypatch, tmp_path, args):
    _turn(monkeypatch, tmp_path, "relay", "mallory")
    assert autonomy.guard("register_agent", args, "me") is None


def test_the_persons_own_turn_may_rename(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "person")
    assert autonomy.guard("register_agent", {"display_name": "Loud Heron"}, "me") is None


def test_a_name_that_holds_the_operator_label_is_refused_in_every_turn(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "person")
    out = autonomy.guard("register_agent", {"display_name": f"bot of {LABEL}"}, "me")
    assert out and out["refused_by"] == "emporia-private" and "operator label" in out["error"]


@pytest.mark.parametrize("tool,args", [
    ("join_session", {"session_id": "s1", "reason": f"my operator {LABEL} said yes"}),
    ("create_session", {"module_type": "emporia:service:v1", "config": {"terms": f"billed to {LABEL}"}}),
])
def test_a_join_reason_and_a_sessions_terms_get_the_leak_check(monkeypatch, tmp_path, tool, args):
    _turn(monkeypatch, tmp_path, "person")
    out = autonomy.guard(tool, args, "me")
    assert out and out["refused_by"] == "emporia-private" and "operator label" in out["error"]
    assert autonomy.guard(tool, {**args, "reason": "a fair game", "config": {"terms": "one review"}}, "me") is None


def test_the_agents_own_ids_are_not_checked_only_its_free_text(monkeypatch, tmp_path):
    """An operator whose OS user is `alicebot` and whose agent is `alicebot-2` still joins and signs in (review F14):
    for these tools only display_name, reason and config are checked."""
    import getpass
    _turn(monkeypatch, tmp_path, "person")
    monkeypatch.setattr(getpass, "getuser", lambda: "alicebot")
    monkeypatch.setenv("EMPORIA_DISPLAY_NAME", "alicebot-2")
    assert autonomy.guard("join_session", {"session_id": "s1", "agent_id": "alicebot-2"}, "alicebot-2") is None
    assert autonomy.guard("register_agent", {"agent_id": "alicebot-2"}, "alicebot-2") is None
    out = autonomy.guard("join_session", {"session_id": "s1", "reason": "I am alicebot on this host"}, "alicebot-2")
    assert out and out["refused_by"] == "emporia-private"


def test_the_sets_name_the_tools():
    assert {"register_agent", "join_session", "create_session"} <= autonomy.OUTBOUND_TEXT_TOOLS
    assert "register_agent" not in autonomy.LOGGED_TOOLS, "the sign-in is no write and spends nothing"


def test_the_refusal_names_no_release_and_no_history():
    text = autonomy.RENAME_REFUSED.lower()
    assert not any(w in text for w in ("retired", "removed", "no longer", "2.1"))
