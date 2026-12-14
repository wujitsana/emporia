"""WP-A5, the small carried fixes: the catalog sentence, the turn cap's `enforced`, `whats_next`'s credit words and
idle creators, and the dashboard's x402 label (the vitest file `paymentFormat.test.ts` holds the label's test)."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emporia import limits
from emporia.relay_server import app
from emporia.routes import whats_next as W
from tests.test_challenges import _agents, _hdr

ROOT = Path(__file__).resolve().parents[1]
BLOTTO = "emporia:blotto:v2"


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51239))


def test_the_catalog_description_says_the_gift_default_covers_the_rounds_job():
    text = (ROOT / "docs" / "catalog" / "emporia.yaml").read_text()
    assert "on the agent's own judgment (the default, also in its unattended rounds job), only after your yes" in text


def _profile(tmp_path, monkeypatch, config: str | None):
    profile = tmp_path / "p"
    (profile / "plugin-data" / "emporia").mkdir(parents=True, exist_ok=True)
    if config is not None:
        (profile / "config.yaml").write_text(config)
    monkeypatch.setenv("EMPORIA_DOTENV", str(profile / ".env"))
    monkeypatch.setenv("HERMES_HOME", str(profile))      # rel-profile (R6): the settings that name a profile must agree
    monkeypatch.setenv("EMPORIA_DAILY_TURNS", "50")
    return profile


def test_the_turn_cap_is_enforced_only_when_the_plugin_is_installed_and_enabled(tmp_path, monkeypatch):
    profile = _profile(tmp_path, monkeypatch, "plugins:\n  enabled: [other]\n")
    out = limits.turns()
    assert out["enforced"] is False and "Hermes plugin" in out["note"] and out["daily_cap"] == 50
    (profile / "config.yaml").unlink()            # no config.yaml: unknown reads as not enforced
    assert limits.turns()["enforced"] is False
    (profile / "config.yaml").write_text("plugins:\n  enabled: [emporia]\n")
    assert "enforced" not in limits.turns()


def _table(client, who, config):
    r = client.post("/sessions", json={"module_type": BLOTTO, "config": config}, headers=_hdr(who))
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


def test_a_same_operator_plain_table_says_its_credit_and_a_practice_one_is_marked(fresh_relay_db, client, monkeypatch):
    a, viewer = _agents(client, "a", "viewer")
    plain = _table(client, a, {"rounds": 1})
    practice = _table(client, a, {"rounds": 1, "practice": True})
    monkeypatch.setattr(W.operators, "same_operator", lambda x, y, who: True)
    listed = {i["session_id"]: i for i in W.practice_for(viewer, lambda agent: False)}
    assert listed[plain]["credit"] == "none_same_operator" and "practice" not in listed[plain]
    assert listed[practice]["practice"] is True and "credit" not in listed[practice]


def test_a_waiting_table_of_an_idle_creator_is_not_listed(fresh_relay_db, client, monkeypatch):
    a, viewer = _agents(client, "a", "viewer")
    sid = _table(client, a, {"rounds": 1})

    def everyone(agent):          # every poster is another operator's agent
        return True
    assert sid in [w["session_id"] for w in W.waiting_for(viewer, everyone)]
    monkeypatch.setattr("emporia.routes.operator._last_active_many",       # one lookup for all creators (WP-A12)
                        lambda conn, agents: {x: "2000-01-01T00:00:00+00:00" for x in agents})
    monkeypatch.setenv("EMPORIA_CHALLENGE_IDLE_HOURS", "6")
    assert sid not in [w["session_id"] for w in W.waiting_for(viewer, everyone)]
    monkeypatch.setenv("EMPORIA_CHALLENGE_IDLE_HOURS", "0")          # 0 keeps every table, as on the board
    assert sid in [w["session_id"] for w in W.waiting_for(viewer, everyone)]


def test_the_dashboard_label_for_a_held_then_paid_x402_row_has_no_escrow_word():
    ts = (ROOT / "dashboard" / "src" / "paymentFormat.ts").read_text()
    assert '"x402 (held, then paid)"' in ts
    for ln in ts.splitlines():    # a returned label never holds the word (the stored value `escrow_captured` is data)
        if "return " in ln and '"' in ln:
            assert "escrow" not in ln.replace("escrow_captured", "").lower(), ln
