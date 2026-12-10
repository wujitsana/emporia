"""D5: a turn nobody at the keyboard started joins at most two tables (`autonomy.count_join`, asked through
`session_guards._join_budget_refusal` before a join is signed). A person's turn is not limited; a table that names the
agent (an invite, or a challenge to it) never counts and is never refused; the next turn starts at zero."""
import importlib.util
import json
import time
from pathlib import Path

import pytest

from emporia import autonomy, autonomy_origins as origins
from emporia import mcp_server as m
from emporia.mcp_tools.session_guards import _join_budget_refusal

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
BLOTTO = "emporia:blotto:v2"
ME = "me"
OPEN = {"config": {}}
CHALLENGED = {"config": {"opponent": ME}}
INVITED = {"config": {"players": 3, "invite": ["other", ME]}}
SOMEONE_ELSE = {"config": {"opponent": "other"}}


def _turn(monkeypatch, tmp_path, origin="relay", key="t1"):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    entry = {"origin": origin, "sender": "eve" if origin == "relay" else origin, "at": time.time(), "writes": 0,
             "new_dms": []}
    (tmp_path / "autonomy.json").write_text(json.dumps({"turns": {key: entry}}))


def _entry(tmp_path, key="t1"):
    return json.loads((tmp_path / "autonomy.json").read_text())["turns"][key]


def _join(session, n=1):
    return [_join_budget_refusal(ME, f"sess_{i}", session) for i in range(n)]


@pytest.mark.parametrize("origin", ["relay", "rounds"])
def test_an_unattended_turns_third_join_is_refused(monkeypatch, tmp_path, origin):
    _turn(monkeypatch, tmp_path, origin)
    assert _join(OPEN, 2) == [None, None]
    refused = _join_budget_refusal(ME, "sess_3", OPEN)
    assert refused["success"] is False and refused["error"] == "turn_join_limit"
    assert refused["refused_by"] == "emporia-autonomy"
    words = refused["detail"]
    assert f"this turn has joined {autonomy.MAX_JOINS_PER_TURN} tables" in words
    assert "the next turn may join more" in words and "invites or challenges you by name" in words
    for gone in ("retired", "removed", "no longer", "2.1"):
        assert gone not in words.lower()
    assert _entry(tmp_path)["joins"] == 2, "a refused join is not counted"
    assert _join_budget_refusal(ME, "sess_4", SOMEONE_ELSE)["error"] == "turn_join_limit", \
        "a table that names another agent is an ordinary join"


def test_the_refusal_is_kept_in_the_agents_own_record(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path)
    _join(OPEN, 3)
    rows = autonomy.recent_actions(10)
    assert [(r["tool"], r["target"], r["outcome"]) for r in rows] == [("join_session", "sess_2", "refused")]


def test_a_table_that_names_the_agent_is_never_counted_or_refused(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path)
    assert _join(INVITED, 3) == [None, None, None]
    assert _join(CHALLENGED, 3) == [None, None, None]
    assert "joins" not in _entry(tmp_path), "named tables leave the count where it was"
    assert _join(OPEN, 2) == [None, None]
    assert _join_budget_refusal(ME, "s", OPEN) is not None
    assert _join_budget_refusal(ME, "s", INVITED) is None and _join_budget_refusal(ME, "s", CHALLENGED) is None, \
        "with the budget used, an invite and a challenge to the agent are still taken"


def test_a_persons_turn_is_not_limited(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path, "person")
    assert _join(OPEN, 5) == [None] * 5
    assert "joins" not in _entry(tmp_path)


def test_the_suites_default_a_person_at_an_untracked_host_is_not_limited():
    """`EMPORIA_UNTRACKED_TURNS=person` (conftest): every call is a person's."""
    assert _join(OPEN, 4) == [None] * 4


def test_a_call_with_no_tracked_turn_is_left_to_the_relays_own_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    assert autonomy.current().origin == "unknown"
    assert _join(OPEN, 4) == [None] * 4


def test_a_turn_whose_budget_cannot_be_found_joins_nothing(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path)
    monkeypatch.setattr(autonomy, "current", lambda now=None: autonomy.Turn(True, "relay", "eve", "gone"))
    assert "could not be found" in _join_budget_refusal(ME, "s", OPEN)["detail"]


def _load_hook():
    spec = importlib.util.spec_from_file_location("emporia_relay_turn", PLUGIN / "relay_turn.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_new_turn_starts_at_zero(monkeypatch, tmp_path):
    """Through the plugin's own hook: each turn it records is a fresh entry, so its joins start at zero."""
    rt = _load_hook()
    monkeypatch.setattr(rt, "data_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(autonomy, "store_dir", lambda: tmp_path)
    monkeypatch.setattr(autonomy, "data_dir", lambda: tmp_path)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.setattr(origins, "is_host", lambda: False)
    rt.pre_llm_call(platform="emporia", session_id="n1", sender_id="emporia:relay", user_message="Your turn in x")
    assert autonomy.current().origin == "relay"
    assert _join(OPEN, 2) == [None, None] and _join_budget_refusal(ME, "s", OPEN) is not None
    rt.post_llm_call(session_id="n1")
    rt.pre_llm_call(platform="emporia", session_id="n1", sender_id="emporia:relay", user_message="Your turn in y")
    assert autonomy.current().origin == "relay"
    assert _join(OPEN, 2) == [None, None], "the next turn may join two more"
    assert _join_budget_refusal(ME, "s", OPEN) is not None


# ── through the tool ────────────────────────────────────────────────────────────────────────────────────────

class R:
    status_code = 200

    def __init__(self, body):
        self.body = body
        self.content = b"x"

    def json(self):
        return self.body


def _relay(monkeypatch, configs):
    """A relay whose session `sess_N` has `configs[N]` (a two-player Blotto table with one seat taken)."""
    sent = []

    def fake(method, url, **kw):
        sent.append((method, url))
        if url.endswith("/games-today"):
            return R({"games_today": 0, "same_operator": False})
        if url.endswith("/sessions"):
            return R({"sessions": []})
        if "/sessions/sess_" not in url:
            return R({})
        sid = url.split("/sessions/")[-1].split("/")[0]
        if method == "get":
            return R({"session_id": sid, "module_type": BLOTTO, "participants": ["other"], "status": "waiting",
                      "config": configs[int(sid.rsplit("_", 1)[-1])]})
        return R({"session_id": sid, "status": "active", "participants": ["other", ME]})
    monkeypatch.setattr(m, "_bearer_request", fake)
    monkeypatch.setattr(m, "AGENT_ID", ME)
    return sent


def test_join_session_refuses_the_third_open_table_and_takes_the_invited_one(monkeypatch, tmp_path):
    _turn(monkeypatch, tmp_path)
    sent = _relay(monkeypatch, [{}, {}, {}, {"opponent": ME}, {"players": 3, "invite": ["other", ME]}])
    for i in (0, 1):
        assert m.join_session(f"sess_{i}", agent_id=ME)["success"], i
    third = m.join_session("sess_2", agent_id=ME)
    assert third["success"] is False and third["error"] == "turn_join_limit", third
    assert not [s for s in sent if s[0] == "post" and "/sessions/sess_2/" in s[1]], "nothing was sent for it"
    assert [s for s in sent if s[0] == "post" and "/sessions/sess_1/join" in s[1]], "the joins it took were sent"
    assert m.join_session("sess_3", agent_id=ME)["success"], "a challenge to this agent is taken"
    assert m.join_session("sess_4", agent_id=ME)["success"], "an invite to this agent is taken"
    assert _entry(tmp_path)["joins"] == 2
