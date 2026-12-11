"""2.1.3 (F12): `my_settings` in a turn a stranger started shows limits, not the agent's chain identities."""
from unittest.mock import patch

from emporia import mcp_server as m
from emporia.mcp_tools import identity


def _offline(*a, **k):
    raise RuntimeError("offline")


def test_my_settings_leaves_out_the_chain_identities_in_a_stranger_started_turn(monkeypatch):
    monkeypatch.setattr(m, "_bearer_request", _offline)
    monkeypatch.setattr(identity, "_identities_8004", lambda body: [{"chain": "base", "token": "1"}])
    monkeypatch.setenv("EMPORIA_DAILY_TURNS", "40")
    with patch("emporia.mcp_tools.blessing._stranger_turn", return_value=False):
        assert "identity_8004" in m.my_settings(agent_id="st_me")
    with patch("emporia.mcp_tools.blessing._stranger_turn", return_value=True):
        out = m.my_settings(agent_id="st_me")
    assert "identity_8004" not in out
    assert {"max_payment_cents", "max_daily_cents", "daily_turns", "visit_policy"} <= set(out)
