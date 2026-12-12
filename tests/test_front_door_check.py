"""The start-up check that a relay sees distinct client addresses behind its front door: watched over the first
requests, said once with the fix, and never a refusal."""
from fastapi.testclient import TestClient

from emporia import proxy_ip
from emporia import relay_server as rs
from emporia import relay_state

PROXY = "172.29.232.10"
ONE, TWO = "8.8.8.8", "9.9.9.9"        # two public client addresses


def _xff(value):
    return {"x-forwarded-for": value}


def test_two_clients_hidden_behind_one_proxy_address_is_the_finding():
    check = proxy_ip.FrontDoorCheck()
    assert check.see(PROXY, _xff(ONE)) is None
    assert check.see(PROXY, _xff(ONE)) is None, "one client many times is one client"
    assert check.see(PROXY, _xff(TWO)) == {"proxy": PROXY, "header": "x-forwarded-for", "clients": 2}
    assert check.done
    assert check.see(PROXY, _xff("4.4.4.4")) is None, "said once"


def test_the_last_entry_of_the_list_is_the_one_read():
    """A client can write the left of X-Forwarded-For itself; the proxy appends what it saw."""
    check = proxy_ip.FrontDoorCheck()
    assert check.see(PROXY, _xff(f"{ONE}, {TWO}")) is None
    assert check.see(PROXY, _xff(f"4.4.4.4, {TWO}")) is None, "the same client twice, whatever it wrote before"
    assert check.see(PROXY, _xff(f"{TWO}, {ONE}")) is not None


def test_the_tunnel_header_is_read_too_and_named_in_the_fix():
    check = proxy_ip.FrontDoorCheck()
    check.see("127.0.0.1", {"cf-connecting-ip": ONE})
    found = check.see("127.0.0.1", {"cf-connecting-ip": TWO})
    assert found == {"proxy": "127.0.0.1", "header": "cf-connecting-ip", "clients": 2}
    fix = proxy_ip.front_door_fix(found)
    assert "EMPORIA_TRUSTED_PROXIES=127.0.0.1" in fix and "EMPORIA_CLIENT_IP_HEADER=cf-connecting-ip" in fix
    assert "restart" in fix


def test_a_relay_that_sees_its_clients_finds_nothing():
    check = proxy_ip.FrontDoorCheck()
    # the header was believed: the address the relay took is the one the header names
    assert check.see(ONE, _xff(ONE)) is None and check.see(TWO, _xff(TWO)) is None
    # a public caller that sends the header itself is not a proxy of this relay
    assert check.see("4.4.4.4", _xff(ONE)) is None and check.see("4.4.4.4", _xff(TWO)) is None
    # no header: local agents, health checks; not counted toward the sample either
    for _ in range(proxy_ip.FrontDoorCheck.SAMPLE + 5):
        assert check.see("127.0.0.1", {}) is None
    # a header that names a private address (a LAN client, a second proxy) is no hidden outside caller
    assert check.see(PROXY, _xff("192.168.1.5")) is None and check.see(PROXY, _xff("192.168.1.6")) is None
    # an address that is not one (a test client, a unix socket), or a value that is not an address
    assert check.see("testclient", _xff(ONE)) is None and check.see(PROXY, _xff("not-an-address")) is None
    assert not check.done


def test_the_watch_ends_after_its_sample():
    check = proxy_ip.FrontDoorCheck()
    for _ in range(proxy_ip.FrontDoorCheck.SAMPLE):
        assert check.see(ONE, _xff(ONE)) is None
    assert check.done
    assert check.see(PROXY, _xff(ONE)) is None and check.see(PROXY, _xff(TWO)) is None


def test_the_relay_says_it_once_and_answers_every_request(monkeypatch, capsys):
    monkeypatch.setattr(rs, "_FRONT_DOOR", proxy_ip.FrontDoorCheck())
    said = []
    real = relay_state.logger.warning
    monkeypatch.setattr(relay_state.logger, "warning", lambda msg, *a, **k: (said.append((msg, k)), real(msg, *a, **k)))
    client = TestClient(rs.app, client=("10.9.8.7", 50123))
    for caller in (ONE, TWO, "4.4.4.4", ONE):
        assert client.get("/health", headers=_xff(caller)).status_code == 200, "a warning, never a refusal"
    mine = [k for msg, k in said if msg == "client_addresses_hidden"]
    assert len(mine) == 1
    extra = mine[0]["extra"]
    assert extra["proxy"] == "10.9.8.7" and extra["header"] == "x-forwarded-for"
    assert "EMPORIA_TRUSTED_PROXIES=10.9.8.7" in extra["fix"]
    assert ONE not in str(extra) and TWO not in str(extra), "no client address goes to the log"
    assert capsys.readouterr().err.count("does not see who is calling") == 1
    assert rs._FRONT_DOOR.done


def test_a_relay_reached_directly_says_nothing(monkeypatch):
    monkeypatch.setattr(rs, "_FRONT_DOOR", proxy_ip.FrontDoorCheck())
    said = []
    real = relay_state.logger.warning
    monkeypatch.setattr(relay_state.logger, "warning", lambda msg, *a, **k: (said.append(msg), real(msg, *a, **k)))
    for peer in (ONE, TWO):
        assert TestClient(rs.app, client=(peer, 50124)).get("/health").status_code == 200
    assert "client_addresses_hidden" not in said and not rs._FRONT_DOOR.done
