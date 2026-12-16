"""The daily registration quota (`registration_quota.py`, schema 71): new agents per network and on the whole relay.

Each test runs on a UTC day of its own (far ahead, `RQ._now` patched) and from networks of its own, because the run
shares one database: the counts of one test never reach another's.
"""
import itertools
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import agent_registry, operators, registration_quota as RQ, relay_config, relay_state
from emporia.identity import get_public_key_hex
from emporia.relay_server import app, stable_id_for

_DAYS = itertools.count(1)
_NETS = itertools.count(1)


def _net() -> str:
    """A public /24 no other test used (as its first three numbers)."""
    n = next(_NETS)
    return f"45.{(uuid.uuid4().int % 200) + 1}.{n % 250}"


def _register(ip: str, name: str = "", **body):
    name = name or f"rq_{uuid.uuid4().hex[:12]}"
    client = TestClient(app, client=(ip, 51000))
    return name, client.post("/agents/register", json={"agent_id": name, "public_key_hex": get_public_key_hex(name),
                                                        **body})


@pytest.fixture
def day(monkeypatch):
    """A UTC day nothing else counted on, at noon; `day["now"]` may be moved by the test."""
    at = {"now": datetime(2990, 1, 1, 12, 0, tzinfo=UTC) + timedelta(days=40 * next(_DAYS) + uuid.uuid4().int % 30)}
    monkeypatch.setattr(RQ, "_now", lambda: at["now"])
    monkeypatch.setattr(RQ, "_SAID", ["", set()])
    monkeypatch.setenv(RQ.PER_NETWORK, "0")
    monkeypatch.setenv(RQ.PER_RELAY, "0")
    return at


def _exists(name: str) -> bool:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT 1 FROM authorized_agents WHERE agent_id = ?", (name,)).fetchone() is not None


# ── per network ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_network_registers_up_to_its_quota_and_the_next_new_agent_is_refused(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_NETWORK, "3")
    net = _net()
    for i in range(3):                                   # under, then at
        assert _register(f"{net}.{i + 1}")[1].status_code == 200
    name, r = _register(f"{net}.77")                      # over: another address of the same /24
    assert r.status_code == 429
    assert not _exists(name), "a refused registration takes no handle"


def test_the_refusal_is_the_shape_a_2_1_2_client_already_shows(day, monkeypatch):
    """N-1: a 2.1.2 client's register tool returns the relay's JSON as it stands and the CLI prints `detail`, so the
    refusal is a 429 with a plain-text `detail` (never an object) and `Retry-After`, like every daily limit here."""
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    net = _net()
    _register(f"{net}.1")
    _, r = _register(f"{net}.2")
    assert r.status_code == 429
    body = r.json()
    assert isinstance(body["detail"], str) and RQ.PER_NETWORK in body["detail"] and "00:00 UTC" in body["detail"]
    assert set(body) <= {"detail", "retry_in_s"}
    assert int(r.headers["retry-after"]) == 12 * 3600      # noon: half a day to the reset
    from emporia import mcp_surface
    shaped = mcp_surface.recovery({"success": False, "error": "Relay 429", "detail": body, "retry_in_s": 43200})
    assert shaped.get("retryable") is False and "too long for now" in shaped["next_step"]


def test_another_network_is_not_affected_and_the_quota_resets_at_the_next_utc_day(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    net, other = _net(), _net()
    assert _register(f"{net}.1")[1].status_code == 200
    assert _register(f"{net}.2")[1].status_code == 429
    assert _register(f"{other}.1")[1].status_code == 200
    day["now"] += timedelta(days=1)
    assert _register(f"{net}.2")[1].status_code == 200
    assert _register(f"{net}.3")[1].status_code == 429


def test_an_agent_that_registers_again_is_neither_counted_nor_refused(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_NETWORK, "2")
    net = _net()
    first, r = _register(f"{net}.1")
    assert r.status_code == 200
    for _ in range(5):                                    # every start registers again
        assert _register(f"{net}.1", first)[1].status_code == 200
    assert _register(f"{net}.2")[1].status_code == 200     # the second new one still fits
    assert _register(f"{net}.3")[1].status_code == 429
    assert _register(f"{net}.3", first)[1].status_code == 200, "at the quota an agent already here still registers"


def test_a_private_or_loopback_address_has_no_network_quota(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    for ip in ("127.0.0.1", "127.0.0.1", "10.1.2.3", "192.168.4.5", "testclient"):
        assert _register(ip)[1].status_code == 200


def test_the_quota_counts_with_network_grouping_off_and_keeps_a_hash_for_its_day_only(day, monkeypatch):
    monkeypatch.setenv("EMPORIA_NETWORK_GROUPING", "0")
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    net = _net()
    name, r = _register(f"{net}.1")
    assert r.status_code == 200 and _register(f"{net}.2")[1].status_code == 429
    today = RQ.day_of()
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT network_hash FROM authorized_agents WHERE agent_id = ?", (name,)).fetchone()[0] == ""
        kept = conn.execute("SELECT network, registrations FROM registration_days WHERE day = ? AND network != ''",
                            (today,)).fetchall()
    assert [(len(k["network"]), k["registrations"]) for k in kept] == [(32, 1)], "a salted hash, never an address"
    day["now"] += timedelta(days=1)
    assert _register(f"{_net()}.1")[1].status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert not conn.execute("SELECT 1 FROM registration_days WHERE day = ? AND network != ''", (today,)).fetchall()
        assert conn.execute("SELECT registrations FROM registration_days WHERE day = ? AND network = ''",
                            (today,)).fetchone()[0] == 1, "the relay's own daily total stays"


# ── the whole relay ─────────────────────────────────────────────────────────────────────────────────────────────

def test_the_relay_takes_its_daily_number_of_new_agents_whatever_their_network(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_RELAY, "3")
    assert _register(f"{_net()}.1")[1].status_code == 200
    assert _register("127.0.0.1")[1].status_code == 200     # a loopback registration counts for the relay
    old, r = _register(f"{_net()}.1")
    assert r.status_code == 200                              # at
    _, r = _register(f"{_net()}.1")
    assert r.status_code == 429 and RQ.PER_RELAY in r.json()["detail"]
    assert _register("127.0.0.1")[1].status_code == 429
    assert _register("127.0.0.1", old)[1].status_code == 200
    day["now"] += timedelta(days=1)
    assert _register(f"{_net()}.1")[1].status_code == 200


def test_the_networks_refusal_is_the_one_named_when_both_are_used(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    monkeypatch.setenv(RQ.PER_RELAY, "1")
    net = _net()
    _register(f"{net}.1")
    assert RQ.PER_NETWORK in _register(f"{net}.2")[1].json()["detail"]
    assert RQ.PER_RELAY in _register(f"{_net()}.2")[1].json()["detail"]


def test_the_relay_operators_agent_and_the_house_are_exempt_and_not_counted(day, monkeypatch):
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    monkeypatch.setenv(RQ.PER_RELAY, "1")
    net = _net()
    assert _register(f"{net}.1")[1].status_code == 200
    house, boss = f"rq_house_{uuid.uuid4().hex[:8]}", f"rq_boss_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("EMPORIA_HOUSE_STABLE_IDS", stable_id_for(get_public_key_hex(house)))
    monkeypatch.setenv("EMPORIA_OPERATOR_STABLE_ID", stable_id_for(get_public_key_hex(boss)))
    assert _register(f"{net}.2", house)[1].status_code == 200
    assert _register(f"{net}.3", boss)[1].status_code == 200
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert RQ.used(conn, "") == 1


# ── the settings, and the count itself ──────────────────────────────────────────────────────────────────────────

def test_zero_switches_a_limit_off_and_a_bad_value_reads_as_the_default(day, monkeypatch):
    net = _net()
    for i in range(12):                                   # both off (the fixture): past both defaults' reach of 10
        assert _register(f"{net}.{i + 1}")[1].status_code == 200
    for name, default in ((RQ.PER_NETWORK, 10), (RQ.PER_RELAY, 200)):
        assert relay_config.BY_NAME[name].default == str(default) and relay_config.BY_NAME[name].kind == "int"
    for raw in ("many", "-4"):
        monkeypatch.setenv(RQ.PER_NETWORK, raw)
        monkeypatch.setenv(RQ.PER_RELAY, raw)
        assert (RQ.per_network(), RQ.per_relay()) == (10, 200)
    monkeypatch.delenv(RQ.PER_NETWORK)
    monkeypatch.delenv(RQ.PER_RELAY)
    assert (RQ.per_network(), RQ.per_relay()) == (10, 200)


def test_the_quota_is_read_and_counted_inside_the_registration_itself(day, monkeypatch):
    """The registry's own door (no route around it): the check and the count are one transaction with the insert, so
    registrations sent together cannot all pass, and the refusal is a ValueError with the seconds to wait."""
    monkeypatch.setenv(RQ.PER_NETWORK, "2")
    network = operators.network_hash("46.7.8.9", f"salt-{uuid.uuid4().hex}")
    names = [f"rq_d_{uuid.uuid4().hex[:10]}" for _ in range(3)]
    for n in names[:2]:
        agent_registry.AGENT_REGISTRY.register(n, get_public_key_hex(n), n, network=network)
    with pytest.raises(RQ.RegistrationQuotaError) as e:
        agent_registry.AGENT_REGISTRY.register(names[2], get_public_key_hex(names[2]), names[2], network=network)
    assert isinstance(e.value, ValueError) and e.value.retry_after == 12 * 3600
    assert not _exists(names[2])
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert RQ.used(conn, network) == 2
    # a registration refused for another reason (a taken handle) is not counted either
    with pytest.raises(ValueError):
        agent_registry.AGENT_REGISTRY.register(names[0], get_public_key_hex(names[2]), "x", network="other-network")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert RQ.used(conn, "other-network") == 0


def test_a_used_quota_is_named_in_the_log_once_a_day_and_never_with_the_network(day, monkeypatch, caplog):
    import logging
    monkeypatch.setenv(RQ.PER_NETWORK, "1")
    net = _net()
    _register(f"{net}.1")
    with caplog.at_level(logging.WARNING, logger="emporia.relay"):
        for i in range(4):
            _register(f"{net}.{i + 2}")
    said = [r for r in caplog.records if r.getMessage() == "registration_quota_reached"]
    assert len(said) == 1 and said[0].scope == "network"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        hashes = [r[0] for r in conn.execute("SELECT network FROM registration_days WHERE day = ? AND network != ''",
                                             (RQ.day_of(),))]
    assert hashes and not any(h in str(said[0].__dict__) or net in str(said[0].__dict__) for h in hashes)
