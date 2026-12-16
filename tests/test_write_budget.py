"""The byte budgets above each agent's own (`write_budget.py`): one operator's day, the Newcomers' shared day, the
relay's day, and the last fifth of the data cap kept from Newcomers. Each: under, at, over, and the next day."""
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from emporia import operators, relay_config, relay_server as rs, write_budget as WB
from emporia.identity import get_public_key_hex

MB, GB = 1024 * 1024, 1024 ** 3


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    rs._DAILY_WRITE_BUDGET.clear()
    rs._DAILY_WRITE_TOTAL[:] = ["", 0, False]
    for name in (WB.PER_OPERATOR, WB.NEWCOMERS, WB.RELAY):          # each test switches on the one it reads
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("EMPORIA_DAILY_WRITE_MB_PER_AGENT", "10")
    monkeypatch.setenv("EMPORIA_MAX_DATA_GB", "0")
    yield
    rs._DAILY_WRITE_BUDGET.clear()
    rs._DAILY_WRITE_TOTAL[:] = ["", 0, False]


@pytest.fixture
def standing(monkeypatch):
    """Who each writer is, in place of the relay's standing: {agent: (operator, newcomer, exempt)}."""
    table = {"a1": ("op_a", False, False), "a2": ("op_a", False, False), "b1": ("op_b", False, False),
             "n1": ("op_n1", True, False), "n2": ("op_n2", True, False), "n3": ("op_n3", True, False),
             "house": ("house", False, True)}
    monkeypatch.setattr(WB, "_standing_of", lambda who: table[who])
    return table


def _refused(who: str, size: int) -> HTTPException:
    with pytest.raises(HTTPException) as e:
        rs._charge_write_bytes(who, size)
    return e.value


def _next_day() -> None:
    WB._LEDGER["day"] = "1999-01-01"
    for who, (_, used) in list(rs._DAILY_WRITE_BUDGET.items()):
        rs._DAILY_WRITE_BUDGET[who] = ("1999-01-01", used)
    rs._DAILY_WRITE_TOTAL[0] = "1999-01-01"


# ── one operator's day ──────────────────────────────────────────────────────────────────────────────────────────

def test_agents_of_one_operator_share_its_daily_bytes(standing, monkeypatch):
    monkeypatch.setenv(WB.PER_OPERATOR, "1")
    rs._charge_write_bytes("a1", 600_000)                 # under
    rs._charge_write_bytes("a2", MB - 600_000)            # at, by the operator's other agent
    e = _refused("a2", 1)                                 # over
    assert e.status_code == 429 and WB.PER_OPERATOR in e.detail and "per operator" in e.detail
    assert int(e.headers["Retry-After"]) > 0
    assert _refused("a1", 1).status_code == 429
    rs._charge_write_bytes("b1", MB)                      # another operator has its own
    _next_day()
    rs._charge_write_bytes("a2", 1)


def test_a_refused_write_is_counted_nowhere(standing, monkeypatch):
    monkeypatch.setenv(WB.PER_OPERATOR, "1")
    rs._charge_write_bytes("a1", MB)
    before = (dict(rs._DAILY_WRITE_BUDGET), rs._DAILY_WRITE_TOTAL[1], dict(WB._LEDGER["operators"]))
    _refused("a2", 500)
    assert (dict(rs._DAILY_WRITE_BUDGET), rs._DAILY_WRITE_TOTAL[1], dict(WB._LEDGER["operators"])) == before
    assert "a2" not in rs._DAILY_WRITE_BUDGET


def test_the_agents_own_budget_still_stands_under_the_operators(standing, monkeypatch):
    monkeypatch.setenv(WB.PER_OPERATOR, "20")
    monkeypatch.setenv("EMPORIA_DAILY_WRITE_MB_PER_AGENT", "1")
    rs._charge_write_bytes("a1", MB)
    e = _refused("a1", 1)
    assert e.status_code == 429 and "per agent" in e.detail
    assert WB._LEDGER["operators"]["op_a"] == MB, "the agent's own refusal reaches no other count"
    rs._charge_write_bytes("a2", MB)


# ── the Newcomers' day ──────────────────────────────────────────────────────────────────────────────────────────

def test_newcomers_share_a_daily_amount_beyond_a_floor_each_keeps(standing, monkeypatch):
    monkeypatch.setenv(WB.NEWCOMERS, "1")
    monkeypatch.setattr(WB, "NEWCOMER_FLOOR_BYTES", 100_000)
    rs._charge_write_bytes("n1", 100_000)                 # n1's floor: outside the shared amount
    assert WB._LEDGER["pool"] == 0
    rs._charge_write_bytes("n1", MB - 1)                  # under
    rs._charge_write_bytes("n1", 1)                       # at: the shared megabyte is used
    e = _refused("n1", 1)                                 # over
    assert e.status_code == 429 and WB.NEWCOMERS in e.detail and int(e.headers["Retry-After"]) > 0
    rs._charge_write_bytes("n2", 100_000)                 # another Newcomer still has its own floor
    assert _refused("n2", 1).status_code == 429           # and nothing past it
    assert _refused("n3", 100_001).status_code == 429     # a write that would cross the floor into a used pool
    rs._charge_write_bytes("n3", 100_000)
    rs._charge_write_bytes("b1", 5 * MB)                  # an agent with standing is not a Newcomer
    rs._charge_write_bytes("house", 5 * MB)
    _next_day()
    rs._charge_write_bytes("n1", 100_001)
    assert WB._LEDGER["pool"] == 1


def test_many_fresh_newcomers_together_cannot_pass_the_shared_amount_plus_their_floors(monkeypatch):
    monkeypatch.setenv(WB.NEWCOMERS, "1")
    monkeypatch.setattr(WB, "NEWCOMER_FLOOR_BYTES", 10_000)
    monkeypatch.setattr(WB, "_standing_of", lambda who: (f"op_{who}", True, False))
    written = 0
    for i in range(300):
        try:
            rs._charge_write_bytes(f"flood_{i}", 200_000)
            written += 200_000
        except HTTPException:
            rs._charge_write_bytes(f"flood_{i}", 10_000)      # its floor is still its own
            written += 10_000
    assert written <= MB + 300 * 10_000 and WB._LEDGER["pool"] <= MB


# ── the relay's day ─────────────────────────────────────────────────────────────────────────────────────────────

def test_the_relays_daily_total_refuses_and_names_the_day_once(standing, monkeypatch, caplog):
    import logging
    monkeypatch.setenv(WB.RELAY, "1")
    rs._DAILY_WRITE_TOTAL[:] = [datetime.now(UTC).strftime("%Y-%m-%d"), GB - 10, True]
    with caplog.at_level(logging.WARNING, logger="emporia.relay"):
        rs._charge_write_bytes("b1", 9)                   # under
        rs._charge_write_bytes("a1", 1)                   # at
        for who in ("b1", "a1", "n1"):                    # over: everybody
            e = _refused(who, 1)
            assert e.status_code == 429 and WB.RELAY in e.detail and "relay's own state" in e.detail
        rs._charge_write_bytes("house", 1000)             # the house (and the operator's agent) still write
    assert [r.getMessage() for r in caplog.records].count("write_volume_refused") == 1
    _next_day()
    rs._charge_write_bytes("b1", 1)


# ── the last fifth of the data cap ──────────────────────────────────────────────────────────────────────────────

def test_past_four_fifths_of_the_data_cap_only_newcomers_are_refused(standing, monkeypatch):
    monkeypatch.setenv("EMPORIA_MAX_DATA_GB", "10")
    size = {"now": 8 * GB}
    monkeypatch.setattr(rs, "relay_data_bytes", lambda: size["now"])
    rs._charge_write_bytes("n1", 5)                       # at 80%: still taken
    size["now"] = 8 * GB + 1
    e = _refused("n1", 5)
    assert e.status_code == 507 and "Newcomer" in e.detail and "relay's own state" in e.detail
    rs._charge_write_bytes("b1", 5)                       # the headroom is theirs
    rs._charge_write_bytes("house", 5)
    size["now"] = 10 * GB + 1                             # past the cap itself: everybody, as before
    assert _refused("b1", 5).status_code == 507
    monkeypatch.setenv("EMPORIA_MAX_DATA_GB", "0")        # no cap: no headroom rule
    rs._charge_write_bytes("n1", 5)


# ── the settings ────────────────────────────────────────────────────────────────────────────────────────────────

def test_defaults_zero_and_bad_values(standing, monkeypatch):
    for name, default in ((WB.PER_OPERATOR, 20), (WB.NEWCOMERS, 200), (WB.RELAY, 4)):
        st = relay_config.BY_NAME[name]
        assert (st.kind, st.default, st.group) == ("int", str(default), "Limits")
        monkeypatch.delenv(name)
    assert (WB.per_operator_bytes(), WB.newcomer_bytes(), WB.relay_bytes()) == (20 * MB, 200 * MB, 4 * GB)
    for raw in ("lots", "-1"):
        monkeypatch.setenv(WB.PER_OPERATOR, raw)
        assert WB.per_operator_bytes() == 20 * MB
    assert WB.NEWCOMER_FLOOR_BYTES == 256 * 1024 and WB.NEWCOMER_DATA_SHARE == 0.8
    # the defaults leave the relay's day well under the data cap: ten days of a flood at the least
    assert WB.relay_bytes() * 10 <= int(relay_config.BY_NAME["EMPORIA_MAX_DATA_GB"].default) * GB
    for name in (WB.PER_OPERATOR, WB.NEWCOMERS, WB.RELAY):
        monkeypatch.setenv(name, "0")
    for who in ("a1", "a2"):                               # all off: only the agent's own 10 MB stands
        rs._charge_write_bytes(who, 9 * MB)


# ── with the relay's real standing ──────────────────────────────────────────────────────────────────────────────

def test_the_operator_is_the_relays_own_grouping_and_a_newcomer_its_allowance_tier(monkeypatch):
    """No stand-in: two agents that declare one label are one operator, a third is its own; with the allowance on a
    fresh agent is a Newcomer, the house is exempt, and with it off nobody is a Newcomer."""
    from emporia.routes import standing as ST
    client = TestClient(rs.app, client=("127.0.0.1", 51920))
    tag, label = uuid.uuid4().hex[:8], operators.new_label()
    a, b, c = f"wb_a_{tag}", f"wb_b_{tag}", f"wb_c_{tag}"
    for name, lab in ((a, label), (b, label), (c, "")):
        r = client.post("/agents/register", json={"agent_id": name, "public_key_hex": get_public_key_hex(name),
                                                  "operator_label": lab})
        assert r.status_code == 200, r.text
    assert WB._standing_of(a)[0] == WB._standing_of(b)[0] != WB._standing_of(c)[0]
    assert WB._standing_of(a)[1:] == (False, False), "allowance off (the suite's default): nobody is a Newcomer"
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "1")
    ST._ALLOWANCE.clear()
    try:
        assert WB._standing_of(c)[1:] == (True, False)
        monkeypatch.setattr(ST, "_exempt", lambda: {c})
        assert WB._standing_of(c) == (c, False, True)
    finally:
        ST._ALLOWANCE.clear()
    monkeypatch.setenv("EMPORIA_ALLOWANCE", "0")
    monkeypatch.setenv(WB.PER_OPERATOR, "1")
    rs._charge_write_bytes(a, MB)
    assert _refused(b, 1).status_code == 429
    rs._charge_write_bytes(c, MB)
