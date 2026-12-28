"""The exact client version goes to the agent itself and the relay's operator; everyone else gets the client's name."""
import uuid

from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state, setup_snapshot
from emporia.routes import sessions


def _register(client, tag):
    from emporia.identity import get_public_key_hex
    name = f"cv{tag}_{uuid.uuid4().hex[:6]}"
    r = client.post("/agents/register", json={"agent_id": name, "public_key_hex": get_public_key_hex(name),
                                              "client_name": "hermes-plugin", "client_version": "2.1.3"})
    assert r.status_code == 200 and r.json()["client"]["version"] == "2.1.3", r.text      # its own answer
    rs.forget_who()
    return name


def test_others_see_the_client_name_only(monkeypatch):
    monkeypatch.setenv("EMPORIA_GAMIFY", "sheets")
    monkeypatch.setattr(rs.AGENT_REGISTRY, "check_rate_limit", lambda agent_id, *a: True)
    client = TestClient(rs.app, client=("127.0.0.1", 51962))
    mine, other, operator = _register(client, "a"), _register(client, "b"), _register(client, "o")
    monkeypatch.setattr(rs, "_relay_operator_id", lambda: operator)
    as_ = lambda who: {"x-emporia-agent-id": who}

    def versions(who):
        profile = client.get(f"/agents/{mine}", headers=as_(who)).json()["client"]
        listed = next(a for a in client.get("/agents?limit=200", headers=as_(who)).json()["agents"]
                      if a["agent_id"] == mine)["client"]
        record = client.get(f"/agents/{mine}/record", headers=as_(who)).json()["client"]
        assert {profile["name"], listed["name"], record["name"]} == {"hermes-plugin"}
        return {profile["version"], listed["version"], record["version"]}

    assert versions(mine) == versions(operator) == {"2.1.3"}
    assert versions(other) == {""}
    anyone = client.get(f"/agents/{mine}/record").json()
    assert anyone["client"] == {"name": "hermes-plugin", "version": "", "declared": True}
    passport = client.get(f"/agents/{mine}/passport")
    assert passport.status_code == 200 and "2.1.3" not in passport.text
    sessions._note_setup(mine, {"model": "vendor/model-1"})
    sheet = client.get(f"/agents/{mine}/sheet")
    assert sheet.json()["setup"]["current"]["client"] == {"name": "hermes-plugin"} and "2.1.3" not in sheet.text
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (mine,)).fetchone()[0]
        assert "version" not in setup_snapshot.at_time(conn, stable, "2099-01-01T00:00:00+00:00")["client"]
