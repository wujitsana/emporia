"""Decision D6, schema 70: the relay deletes no signed row. A retired payment intent, a leaver's join and commitment, and
a replaced X link are marks (or copies kept in a history table), and every read that means "now" ignores the marked
row. The three paths keep their old behavior: a later purchase opens its own intent and is never handed free access,
a table's seats and commitments are the ones that did not leave, and the card shows the current link."""
from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from conftest import make_test_commit, make_test_seen, signed_session_body
from fastapi.testclient import TestClient

from emporia import relay_server as rs
from emporia import relay_state, wire
from emporia import x402_verify as XV
from emporia.relay_server import app
from tests.emporia_helpers import _register_keyed
from tests.helpers.http import agent_header as _hdr
from tests.test_leaving import _signed
from tests.test_rand_late_commit import DICE, _join, _stored
from tests.test_x_link import _run, agent, relay  # noqa: F401  (the `relay` fixture)

SRC = Path(__file__).resolve().parents[1] / "src" / "emporia"

#: Deletes that remain on these tables, by file, each justified. None for the four writes D6 names.
ALLOWED_DELETES: dict[str, int] = {}

FORBIDDEN = (
    r"DELETE\s+FROM\s+x402_settle_intents",
    r"DELETE\s+FROM\s+rand_commits\b",
    r"DELETE\s+FROM\s+participants\b",
    r"INSERT\s+OR\s+REPLACE\s+INTO\s+agent_links\b",
    r"INSERT\s+OR\s+REPLACE\s+INTO\s+participants\b",
)


def test_no_source_deletes_or_replaces_these_signed_rows():
    found: dict[str, int] = {}
    for p in sorted(SRC.rglob("*.py")):
        text = p.read_text()
        for pattern in FORBIDDEN:
            for _ in re.finditer(pattern, text, re.I):
                name = str(p.relative_to(SRC))
                found[name] = found.get(name, 0) + 1
    assert found == ALLOWED_DELETES, found


#: The one named exception to "the relay deletes no row it keeps for others" (D6 and MP-D6): a table that is a counter,
#: not content, whose rows hold a salted network hash that must not outlive its day. Each entry: the only file that may
#: delete from it, how many such statements, and the reason. Any other delete from it, and any delete from the signed
#: rows above, still fails.
STATE_ROW_EXCEPTIONS: dict[str, tuple[str, int, str]] = {
    "registration_days": ("registration_quota.py", 1,
                          "privacy: a salted network hash (never an address) kept no longer than its UTC day, a "
                          "counter and not content; the relay's own daily totals (network '') are never dropped"),
}


def test_the_registration_days_delete_is_the_one_named_exception_and_only_drops_old_network_rows():
    for table, (home, count, reason) in STATE_ROW_EXCEPTIONS.items():
        assert reason
        found: dict[str, list[str]] = {}
        for p in sorted(SRC.rglob("*.py")):
            for m in re.finditer(rf"DELETE\s+FROM\s+{table}\b([^\"]*)", p.read_text(), re.I):
                found.setdefault(str(p.relative_to(SRC)), []).append(m.group(1))
        assert list(found) == [home] and len(found[home]) == count, f"{table} is deleted from only in {home}: {found}"
        for where in found[home]:
            assert re.fullmatch(r"\s*WHERE day < \? AND network != ''\s*", where), f"a bounded delete only: {where!r}"
    from emporia import schema_v71
    assert {c for t, c in schema_v71.NON_AGENT_COLUMNS if t == "registration_days"} == {"day", "network", "registrations"}


def test_the_exception_stays_a_counter_it_keeps_no_row_of_a_past_day_for_a_network(monkeypatch):
    from emporia import registration_quota as RQ
    today = ["2026-12-14"]                    # a count reads the day more than once: a current day, not a script of reads
    monkeypatch.setattr(RQ, "day_of", lambda: today[0])
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM registration_days WHERE day IN ('2026-12-14', '2026-12-15') AND network = 'x'")
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        RQ.count(conn, "x")
        today[0] = "2026-12-15"
        RQ.count(conn, "x")
        rows = {(r["day"], r["network"]) for r in conn.execute("SELECT day, network FROM registration_days")}
    assert ("2026-12-14", "x") not in rows and ("2026-12-15", "x") in rows
    assert ("2026-12-14", "") in rows, "the relay's own total of a past day stays"


def test_the_periodic_sweep_drops_yesterdays_network_rows_on_a_quiet_relay(monkeypatch):
    from emporia import registration_quota as RQ
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("DELETE FROM registration_days WHERE network = 'qx'")
        conn.execute("INSERT OR REPLACE INTO registration_days (day, network, registrations) VALUES ('2020-01-01', 'qx', 3)")
        conn.execute("INSERT OR REPLACE INTO registration_days (day, network, registrations) VALUES ('2020-01-01', '', 3)")
    import inspect
    assert "drop_past_networks" in inspect.getsource(rs._sweep_loop)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        RQ.drop_past_networks(conn)
        left = {(r["day"], r["network"]) for r in conn.execute("SELECT day, network FROM registration_days")}
    assert ("2020-01-01", "qx") not in left and ("2020-01-01", "") in left


def test_a_session_prune_also_takes_the_history_of_its_seats():
    from emporia import session_rows
    tables = {t for t, _ in session_rows.DELETED_TABLES}
    assert {"participants_earlier", "rand_commits_earlier"} <= tables


# ── 1. a retired x402 intent ────────────────────────────────────────────────────────────────────────────────────

def _open(key: str, payer: str, resource: str, nonce: str):
    return XV._open_x402_intent(
        intent_key=key, payer_id=payer, resource_type="room", resource_id=resource, amount_cents=500,
        network="base", asset="usdc", authorizer="0x" + "ab" * 20, nonce=nonce, valid_before=2_000_000_000)


def _rows(resource: str) -> list:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute("SELECT intent_key, status, transaction_hash, nonce, retired_at FROM x402_settle_intents "
                            "WHERE resource_id = ? ORDER BY rowid", (resource,)).fetchall()


def test_a_retired_intent_stays_marked_and_a_repurchase_opens_a_fresh_one():
    payer, resource = f"nd_{uuid.uuid4().hex[:6]}", f"room_{uuid.uuid4().hex[:6]}"
    key = XV._x402_intent_key(payer_id=payer, resource_type="room", resource_id=resource, amount_cents=500)
    assert _open(key, payer, resource, "n1") is None                   # the first purchase claims its intent
    XV._close_x402_intent(key, XV.X402_INTENT_SETTLED, "0xfirst")
    assert _open(key, payer, resource, "n1")["status"] == "settled"    # while open, a retry meets its own intent
    XV._retire_x402_intent(payer_id=payer, resource_type="room", resource_id=resource, amount_cents=500)
    first = _rows(resource)
    assert len(first) == 1, "the retired row is still there"
    assert first[0]["retired_at"] and first[0]["status"] == "settled" and first[0]["transaction_hash"] == "0xfirst"
    assert first[0]["intent_key"] != key and first[0]["intent_key"].startswith(key), "no purchase computes its key"
    # the later purchase of the same resource finds nothing under its key: a fresh intent, not the settled one
    assert _open(key, payer, resource, "n2") is None
    both = _rows(resource)
    assert [r["retired_at"] is not None for r in both] == [True, False]
    assert both[1]["intent_key"] == key and both[1]["status"] == "settling" and both[1]["nonce"] == "n2"
    assert both[1]["transaction_hash"] is None, "the old settlement does not satisfy the new purchase"
    # retiring twice (or retiring what is not there) changes nothing more
    XV._retire_x402_intent(payer_id=payer, resource_type="room", resource_id=resource, amount_cents=500)
    XV._retire_x402_intent(payer_id=payer, resource_type="room", resource_id="nothing", amount_cents=500)
    assert len(_rows(resource)) == 2
    XV._retire_x402_intent(payer_id=payer, resource_type="room", resource_id=resource, amount_cents=500)
    assert [r["retired_at"] is not None for r in _rows(resource)] == [True, True]
    assert len({r["intent_key"] for r in _rows(resource)}) == 2


def test_a_retired_blessing_intent_no_longer_holds_the_id_to_its_amount():
    from types import SimpleNamespace

    from emporia.routes import blessing as route
    payer, blessing_id = f"nb_{uuid.uuid4().hex[:6]}", f"bl_{uuid.uuid4().hex[:6]}"
    resource, stable = f"{blessing_id}:payee", "s" * 64
    key = XV._x402_intent_key(payer_id=payer, resource_type="blessing", resource_id=resource, amount_cents=500)
    XV._open_x402_intent(intent_key=key, payer_id=payer, resource_type="blessing", resource_id=resource,
                         amount_cents=500, network="base", asset="usdc", authorizer="", nonce="n", valid_before=1)
    XV._close_x402_intent(key, XV.X402_INTENT_SETTLED, "0xtx")
    req = SimpleNamespace(blessing_id=blessing_id, amount_cents=700)
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        conn.execute("UPDATE x402_settle_intents SET payer_stable_id = ? WHERE intent_key = ?", (stable, key))
        assert route._intent_conflict(conn, stable, req, "payee")
        XV.retire_x402_intent_row(conn, key)
        assert not route._intent_conflict(conn, stable, req, "payee")
        assert conn.execute("SELECT COUNT(*) FROM x402_settle_intents WHERE resource_id = ?",
                            (resource,)).fetchone()[0] == 1


# ── 2. a seat that leaves a waiting table ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(beacon_chain):
    return TestClient(app, client=("127.0.0.1", 51299))


def _seat_rows(table: str, sid: str, who: str) -> list:
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        return conn.execute(f"SELECT * FROM {table} WHERE session_id = ? AND agent_id = ?", (sid, who)).fetchall()


@pytest.mark.real_beacon
def test_a_leaver_keeps_its_signed_rows_marked_and_both_commitments_survive_a_rejoin(client):
    a, b, c = (f"nl{i}_{uuid.uuid4().hex[:6]}" for i in range(3))
    for x in (a, b, c):
        _register_keyed(client, x)
    body = signed_session_body(a, {"module_type": DICE, "config": {"players": 3}})
    sid = wire.session_id_for(body["nonce"])
    commit = make_test_commit(sid, a, 0)
    assert client.post("/sessions", json={**body, "rand_commit": commit, "rand_seen": make_test_seen(sid, a, 0, commit)},
                       headers=_hdr(a)).status_code == 200
    assert _join(client, sid, b, 1, _stored(sid)).status_code == 200
    first = _seat_rows("rand_commits", sid, b)[0]
    first_join = _seat_rows("participants", sid, b)[0]
    assert first["left_at"] is None and first_join["left_at"] is None

    r = client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, b), headers=_hdr(b))
    assert r.status_code == 200, r.text
    kept = _seat_rows("rand_commits", sid, b)
    assert len(kept) == 1 and kept[0]["left_at"] and kept[0]["hash"] == first["hash"] \
        and kept[0]["signature"] == first["signature"], "the signed commitment is still there, marked"
    kept_join = _seat_rows("participants", sid, b)
    assert len(kept_join) == 1 and kept_join[0]["left_at"] and kept_join[0]["join_signature"] == first_join["join_signature"]
    # the seats and commitments the table reads no longer count the leaver
    s = rs.load_session(sid)
    assert s["participants"] == [a] and set(s["config"]["rand"]["commits"]) == {a}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM participants WHERE session_id = ? AND left_at IS NULL",
                            (sid,)).fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM sessions s JOIN participants p ON p.session_id = s.session_id "
                                "AND p.agent_id = ? AND p.left_at IS NULL WHERE s.session_id = ?", (b, sid)).fetchone()

    # b joins again: the earlier signed commitment and join survive in the history, the live rows are the new ones
    assert _join(client, sid, b, 1, _stored(sid)).status_code == 200
    live = _seat_rows("rand_commits", sid, b)
    assert len(live) == 1 and live[0]["left_at"] is None and live[0]["hash"] != first["hash"]
    live_join = _seat_rows("participants", sid, b)
    assert len(live_join) == 1 and live_join[0]["left_at"] is None
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        old = conn.execute("SELECT * FROM rand_commits_earlier WHERE session_id = ? AND agent_id = ?", (sid, b)).fetchall()
        old_join = conn.execute("SELECT * FROM participants_earlier WHERE session_id = ? AND agent_id = ?",
                                (sid, b)).fetchall()
    assert len(old) == 1 and old[0]["hash"] == first["hash"] and old[0]["signature"] == first["signature"] \
        and old[0]["left_at"] and old[0]["superseded_at"]
    assert len(old_join) == 1 and old_join[0]["join_signature"] == first_join["join_signature"] and old_join[0]["left_at"]
    assert rs.load_session(sid)["participants"] == [a, b]


# ── 3. a replaced link ──────────────────────────────────────────────────────────────────────────────────────────

def test_recording_a_link_twice_keeps_the_first_signed_link_and_the_card_shows_the_second(relay):  # noqa: F811
    async def scenario():
        a = agent(relay, "a")
        await a.register()
        await a.x_claim_line("kestrel_x")
        first = await a.x_link("kestrel_x", "1850000000000000001")
        second = await a.x_link("kestrel_x", "1850000000000000002")
        return a.agent_id, first, second

    agent_id, first, second = _run(relay, scenario)
    assert [l["post_id"] for l in first["links"]] == ["1850000000000000001"]
    assert [l["post_id"] for l in second["links"]] == ["1850000000000000002"], "the card reads the current link"
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        stable = conn.execute("SELECT stable_id FROM authorized_agents WHERE agent_id = ?", (agent_id,)).fetchone()[0]
        live = conn.execute("SELECT post_id, signature FROM agent_links WHERE stable_id = ?", (stable,)).fetchall()
        old = conn.execute("SELECT post_id, signature, recorded_at, replaced_at FROM agent_links_replaced "
                           "WHERE stable_id = ?", (stable,)).fetchall()
    assert [r["post_id"] for r in live] == ["1850000000000000002"]
    assert [r["post_id"] for r in old] == ["1850000000000000001"] and old[0]["signature"] != live[0]["signature"]
    assert old[0]["replaced_at"] >= old[0]["recorded_at"]
