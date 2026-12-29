"""A public card carries no time that moves at each start: an unchanged relay list and encryption key binding keep
the time they were first signed with."""
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from emporia import mcp_server, relay_state, visitors, visits
from emporia.relay_server import app


@pytest.fixture
def relay(monkeypatch):
    client = TestClient(app, client=("127.0.0.1", 51281))
    url = mcp_server.RELAY_URL.rstrip("/")
    real = {m: getattr(httpx, m) for m in ("get", "post", "delete")}
    sent: list[tuple[str, dict]] = []

    def route(method):
        def call(target, *a, **kw):
            if not str(target).startswith(url):
                return real[method](target, *a, **kw)
            kw.pop("timeout", None)
            if method == "post":
                sent.append((str(target)[len(url):], kw.get("json") or {}))
            return getattr(client, method)(str(target)[len(url):], **kw)
        return call
    for m in real:
        monkeypatch.setattr(httpx, m, route(m))
    monkeypatch.setenv("EMPORIA_RELAY_SIGN_IN_ORIGINS", url)
    visits.save([])
    return client, sent


def _card(client, aid):
    return client.get(f"/agents/{aid}/card").json()["card"]


def _start(aid):
    out = mcp_server.register_agent(agent_id=aid)
    assert out["success"], out
    return out


def _lists(sent):
    return [b for path, b in sent if path.endswith("/relay-list")]


def _age(aid, **back):
    """Put the held binding and list `back` in time, signed as the agent signed them then."""
    card = _card_of(aid)
    at = (datetime.now(UTC) - timedelta(**back)).isoformat()
    listed = {**card["relay_list"], "updated_at": at}
    sign = mcp_server.signing.sign
    held = {"list": listed, "home_here": True, "signature": sign(
        aid, "relay-list", mcp_server._signing_identity(aid), listed["home"], listed["visits"], listed["a2a_url"], at,
        listed["backups"], listed["roles"])}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET encryption_key_at = ?, encryption_key_signature = ?, "
                     "relay_list_json = ? WHERE agent_id = ?",
                     (at, sign(aid, "encryption-key", aid, card["encryption_public_key"], at), json.dumps(held), aid))
    return at


def _card_of(aid):
    return TestClient(app).get(f"/agents/{aid}/card").json()["card"]


@pytest.mark.parametrize("back", [{"seconds": 5}, {"hours": 1}, {"days": 29}])
def test_a_later_start_works_and_changes_no_time(relay, back):
    client, _ = relay
    _start("ct_agent")
    at = _age("ct_agent", **back)
    out = _start("ct_agent")                     # refused by any relay if the client sent the old binding again
    card = _card(client, "ct_agent")
    assert out["relay_list"].endswith(": ok")
    assert card["encryption_key_at"] == card["relay_list"]["updated_at"] == at
    assert mcp_server._relay_list_ok(card)


def test_a_list_held_past_thirty_days_is_signed_again_with_the_day_alone(relay):
    client, _ = relay
    _start("ct_old")
    at = _age("ct_old", days=40)
    _start("ct_old")
    card = _card(client, "ct_old")
    today = f"{datetime.now(UTC).date().isoformat()}T00:00:00+00:00"
    assert card["relay_list"]["updated_at"] == today and card["encryption_key_at"] == at
    assert mcp_server._relay_list_ok(card)


def test_an_older_clients_new_time_for_an_old_list_is_not_shown_but_keeps_the_forward(relay):
    """A client from before signs the same list at each start, to the second."""
    from emporia import moves
    client, _ = relay
    _start("ct_prev")
    at = _age("ct_prev", days=100)
    listed = _card(client, "ct_prev")["relay_list"]
    now = datetime.now(UTC).isoformat()
    body = {k: listed[k] for k in ("home", "visits", "backups", "a2a_url", "roles")}
    body["updated_at"] = now
    body["signature"] = mcp_server.signing.sign(
        "ct_prev", "relay-list", mcp_server._signing_identity("ct_prev"), listed["home"], listed["visits"],
        listed["a2a_url"], now, listed["backups"], listed["roles"])
    r = mcp_server._bearer_request("post", f"{mcp_server.RELAY_URL}/agents/ct_prev/relay-list", agent_id="ct_prev",
                                   json=body, timeout=10)
    assert r.status_code == 200, r.text
    assert _card(client, "ct_prev")["relay_list"]["updated_at"] == at
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT relay_list_json FROM authorized_agents WHERE agent_id = 'ct_prev'").fetchone()
        stored = {**json.loads(row[0]), "home_here": False}
        conn.execute("UPDATE authorized_agents SET relay_list_json = ? WHERE agent_id = 'ct_prev'", (json.dumps(stored),))
    assert stored["renewed"].endswith("T00:00:00+00:00") and moves.moved_to("ct_prev")


def test_a_relay_that_lost_the_list_or_holds_another_keys_list_gets_a_valid_one(relay):
    client, _ = relay
    _start("ct_lost")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET relay_list_json = NULL WHERE agent_id = 'ct_lost'")
    _start("ct_lost")
    assert mcp_server._relay_list_ok(_card(client, "ct_lost"))
    # a list the present key did not sign (a changed key, an altered row) is not kept
    _age("ct_lost", days=3)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT relay_list_json FROM authorized_agents WHERE agent_id = 'ct_lost'").fetchone()
        conn.execute("UPDATE authorized_agents SET relay_list_json = ? WHERE agent_id = 'ct_lost'",
                     (json.dumps({**json.loads(row["relay_list_json"]), "signature": "A" * 86}),))
    _start("ct_lost")
    assert mcp_server._relay_list_ok(_card(client, "ct_lost"))


def test_a_relay_that_lost_an_old_list_gets_a_new_time_not_the_old_one(relay, monkeypatch):
    """Home holds a copy 40 days old and a backup relay holds none: the backup is not given the old time, from which a
    forward would already be most of the way to its end."""
    from emporia.mcp_tools import federation
    _start("ct_backup")
    at = _age("ct_backup", days=40)
    home, lost, sent = _card_of("ct_backup")["relay_list"], "http://lost.example", {}
    monkeypatch.setenv("EMPORIA_BACKUP_RELAYS", lost)       # its person named it: the signer asks
    monkeypatch.setattr(mcp_server, "_backups", lambda: [lost])
    monkeypatch.setattr(federation, "_held_list", lambda relay, *a: {} if relay == lost else {**home, "backups": [lost]})

    def post(method, url, json=None, **kw):
        sent[url.split("/agents/")[0]] = json["updated_at"]
        return httpx.Response(200)
    monkeypatch.setattr(mcp_server, "_bearer_request", post)
    mcp_server._publish_relay_list("ct_backup")
    assert sent[lost] > at and sent[lost].startswith(datetime.now(UTC).date().isoformat())


def test_a_changed_list_is_signed_again(relay, monkeypatch):
    client, sent = relay
    _start("ct_change")
    first = _card(client, "ct_change")["relay_list"]
    monkeypatch.setenv("EMPORIA_A2A_URL", "https://a2a.example")
    _start("ct_change")
    now = _card(client, "ct_change")["relay_list"]
    assert now["a2a_url"] == "https://a2a.example" and now["updated_at"] > first["updated_at"]


def test_the_time_of_the_home_check_is_not_shown():
    shown = visitors.view('{"kind": "relay", "url": "https://h.example"}',
                          '{"status": "confirmed", "at": "2026-12-28T13:14:15.123456+00:00"}')
    assert shown["check"] == {"status": "confirmed", "reason": "", "at": ""}


def test_after_a_change_of_identity_key_the_new_binding_replaces_the_held_one(relay):
    """The held binding was signed by the old key: kept, every peer would refuse the agent's encryption key."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from emporia import agent_registry, key_rotation
    from emporia.wire import signed_encryption_key_payload
    client, _ = relay
    _start("ct_rekey")
    registry = agent_registry.AGENT_REGISTRY
    enc = _card(client, "ct_rekey")["encryption_public_key"]
    key = Ed25519PrivateKey.generate()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE authorized_agents SET public_key_hex = ? WHERE agent_id = 'ct_rekey'",
                     (key_rotation._public_hex(key),))

    def bind():
        at = datetime.now(UTC).isoformat()
        registry.set_encryption_key("ct_rekey", enc, key_rotation._sign(key, "encryption-key", "ct_rekey", enc, at), at)
        card = _card(client, "ct_rekey")
        assert registry.verify_signature("ct_rekey", signed_encryption_key_payload(
            "ct_rekey", enc, card["encryption_key_at"]), card["encryption_key_signature"])
        return card["encryption_key_at"]
    assert bind() == bind()                    # and from then on the new one keeps its time


def test_each_registration_at_home_is_followed_by_the_persons_read_status(relay, monkeypatch):
    """The relay sets it to off at a registration (a client from before the setting could never turn it off)."""
    _client, sent = relay
    monkeypatch.setattr(mcp_server, "AGENT_ID", "ct_reads")
    monkeypatch.setenv("EMPORIA_READ_STATUS", "on")
    _start("ct_reads")
    paths = [p for p, _b in sent]
    assert paths.index("/me/read-status") > paths.index("/agents/register")
    assert [b for p, b in sent if p == "/me/read-status"] == [{"show": True, "opted_in": True}]
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT read_status_off FROM authorized_agents WHERE agent_id = 'ct_reads'").fetchone()[0] == 2


def test_a_second_start_sends_no_list(relay):
    _, sent = relay
    _start("ct_quiet")
    assert len(_lists(sent)) == 1
    sent.clear()
    out = _start("ct_quiet")
    assert _lists(sent) == [] and out["relay_list"].endswith(": ok")


def test_a_changed_list_goes_once_to_each_relay_and_a_relay_without_one_gets_the_time_it_changed(monkeypatch, tmp_path):
    """Home, a visited and a backup relay, each as its own card answers."""
    from emporia import fetch
    home, seen, spare = mcp_server.RELAY_URL.rstrip("/"), "https://seen.example", "https://spare.example"
    held, posts = {}, []
    monkeypatch.setattr(visits, "visits_file", lambda: tmp_path / "visits.json")
    monkeypatch.setenv("EMPORIA_BACKUP_RELAYS", spare)
    monkeypatch.delenv("EMPORIA_A2A_URL", raising=False)
    visits.save([seen])
    aid = "ct_three"

    def get(url, **kw):
        relay_url = url.split("/agents/")[0]
        return httpx.Response(200, json={"card": held[relay_url]}) if relay_url in held else httpx.Response(404, json={})

    def post(method, url, **kw):
        from emporia.identity import get_public_key_hex
        from emporia.wire import signed_relay_list_payload
        relay_url, body = url.split("/agents/")[0], kw["json"]
        posts.append(relay_url)
        held[relay_url] = {"public_key_hex": get_public_key_hex(aid), "relay_list_signature": body["signature"],
                           "relay_list": signed_relay_list_payload(
                               mcp_server._signing_identity(aid), body["home"], body["visits"], body["a2a_url"],
                               body["updated_at"], body["backups"], {})}
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(fetch, "get", get)
    monkeypatch.setattr(mcp_server, "_bearer_request", post)
    mcp_server._publish_relay_list(aid)
    assert posts == [home, seen, spare]
    mcp_server._publish_relay_list(aid)
    assert posts == [home, seen, spare], "nothing changed: nothing sent"
    changed_at = held[home]["relay_list"]["updated_at"]
    del held[spare]                               # it lost the list
    mcp_server._publish_relay_list(aid)
    assert posts[3:] == [spare] and held[spare]["relay_list"]["updated_at"] == changed_at
    monkeypatch.setenv("EMPORIA_A2A_URL", "https://a2a.example")
    mcp_server._publish_relay_list(aid)
    mcp_server._publish_relay_list(aid)
    assert posts[4:] == [home, seen, spare] and held[seen]["relay_list"]["updated_at"] > changed_at
