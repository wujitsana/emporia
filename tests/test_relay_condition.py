"""What `/health` says is wrong with a relay (`condition`, `problems`), and the free-disk floor that scales to the disk.
Throwaway state only: no relay is started, the disk is a fake."""

from __future__ import annotations

import shutil
import time
from collections import namedtuple
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from emporia import disk_floor, relay_condition as rc, relay_server as rs, relay_watch

Usage = namedtuple("Usage", "total used free")
GB = 1 << 30


@pytest.fixture
def disk(monkeypatch):
    """A fake disk: `disk(total_gb, free_gb)` sets what `shutil.disk_usage` answers."""
    def set_to(total_gb: float, free_gb: float) -> None:
        monkeypatch.setattr(shutil, "disk_usage",
                            lambda _p: Usage(int(total_gb * GB), int((total_gb - free_gb) * GB), int(free_gb * GB)))
        rs._DISK_CACHE[0] = 0.0
    yield set_to
    rs._DISK_CACHE[:] = [0.0, float("inf"), float("inf")]


@pytest.fixture
def quiet(monkeypatch):
    """A relay with nothing wrong that the test did not put there."""
    from emporia import beacon_clock, restart_grace
    monkeypatch.setattr(rs, "_INTEGRITY_REPORT", None)
    monkeypatch.setattr(restart_grace, "STARTED_AT", None)
    monkeypatch.setattr(beacon_clock, "too_far_behind", lambda _s: False)
    monkeypatch.setattr(rs, "max_data_bytes", lambda: 0)


# -- the floor ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("total_gb,floor_mb", [(20, 4096), (25, 5120), (50, 10240), (75, 15360), (500, 15360)])
def test_unset_the_floor_is_the_smaller_of_15_gb_and_a_fifth_of_the_disk(total_gb, floor_mb):
    assert disk_floor.floor_mb(total_gb * 1024, raw="") == floor_mb


def test_a_floor_the_operator_set_is_used_as_it_stands_and_zero_is_no_floor():
    assert disk_floor.floor_mb(20 * 1024, raw="15360") == 15360        # not cut down: the operator said so
    assert disk_floor.floor_mb(500 * 1024, raw="0") == 0
    assert disk_floor.floor_mb(20 * 1024, raw="many") == 4096          # not a number: the default rule
    assert disk_floor.floor_mb(raw="") == disk_floor.DEFAULT_MB        # a disk whose size cannot be read


def test_a_small_disk_takes_content_by_default_where_15_gb_would_refuse_everything(monkeypatch, disk):
    monkeypatch.delenv("EMPORIA_MIN_FREE_DISK_MB", raising=False)
    disk(20, 12)                                   # 12 GB free of 20: under the old 15 GB, over a fifth
    rs._require_disk_free()
    disk(20, 3)
    with pytest.raises(HTTPException) as e:
        rs._require_disk_free()
    assert e.value.status_code == 507 and "relay's own state" in e.value.detail


def test_the_line_for_the_operator_names_the_numbers_and_what_to_do(disk):
    disk(25, 4)
    st = disk_floor.state("/nowhere/data", raw="")
    assert st["below"] and st["scaled"] and st["floor_mb"] == 5120
    said = disk_floor.line(st, "/nowhere/data")
    assert "4.0 GB free" in said and "5.0 GB" in said and "EMPORIA_MIN_FREE_DISK_MB" in said and "507" in said
    disk(500, 100)
    fine = disk_floor.state("/nowhere/data", raw="")
    assert not fine["below"] and not fine["scaled"] and "below the floor" not in disk_floor.line(fine)


def test_a_relay_that_starts_below_its_floor_says_so(monkeypatch, disk, capsys, caplog):
    import logging
    monkeypatch.delenv("EMPORIA_MIN_FREE_DISK_MB", raising=False)
    disk(25, 4)
    with caplog.at_level(logging.ERROR, logger="emporia.relay"):
        rs._disk_at_start()
    assert "disk_low_at_start" in [r.getMessage() for r in caplog.records]
    assert "below the floor of 5.0 GB" in capsys.readouterr().err
    caplog.clear()
    disk(25, 20)
    rs._disk_at_start()
    assert capsys.readouterr().err == "" and not caplog.records


# -- the codes ----------------------------------------------------------------------------------------------------------
def test_nothing_given_is_nothing_wrong():
    assert rc.problems() == [] and rc.block([]) == {"condition": "ok", "problems": []}


def test_each_signal_raises_its_own_code_in_the_listed_order():
    got = rc.problems(free_mb=10, floor_mb=20, data_bytes=5, data_cap=4, db_read=False, db_writable=False,
                      schema_found=69, schema_expected=70, integrity_status="degraded", ws_open=231, ws_cap=256,
                      beacon_on=True, started_at=0.0, now=5000.0, clock_too_far_behind=True, log_stalled=True)
    assert got == list(rc.CODES) and rc.block(got)["condition"] == "degraded"
    assert set(rc.MEANING) == set(rc.CODES) and all(len(c) <= 20 for c in rc.CODES)


def test_sockets_are_near_the_cap_at_ninety_percent_or_when_the_shared_half_is_full():
    assert rc.problems(ws_open=229, ws_cap=256) == []
    assert rc.problems(ws_open=231, ws_cap=256) == ["sockets"]
    assert rc.problems(ws_open=128, ws_cap=256, ws_shared=128, ws_shared_cap=128) == ["sockets"]


def test_the_beacon_is_listed_only_after_twenty_silent_minutes_of_a_started_relay():
    assert rc.problems(beacon_on=True, started_at=None, now=9e9) == []                 # not started: nothing to say
    assert rc.problems(beacon_on=True, started_at=1000.0, now=1000.0 + 1199) == []     # still inside the first readings
    assert rc.problems(beacon_on=True, started_at=1000.0, now=1000.0 + 1201) == ["beacon"]
    assert rc.problems(beacon_on=True, started_at=0.0, beacon_read_at=9000.0, now=9100.0) == []
    assert rc.problems(beacon_on=False, started_at=0.0, now=9e9) == []


def test_a_health_answer_without_the_fields_reads_as_no_problems_and_strange_ones_are_dropped():
    assert rc.of({"status": "ok"}) == [] and rc.of(None) == [] and rc.of({"problems": "disk_low"}) == []
    assert rc.of({"problems": ["disk_low", 3, None]}) == ["disk_low"]
    assert rc.lines(["disk_low", "something_newer"])[1] == "something_newer"


# -- /health ------------------------------------------------------------------------------------------------------------
def test_health_stays_ok_and_adds_the_two_fields(quiet):
    body = TestClient(rs.app).get("/health").json()
    assert body["status"] == "ok" and body["condition"] == "ok" and body["problems"] == []


def test_health_keeps_status_ok_while_degraded_so_a_2_1_2_client_still_reads_it_as_up(quiet, monkeypatch, disk):
    monkeypatch.delenv("EMPORIA_MIN_FREE_DISK_MB", raising=False)
    disk(25, 4)
    monkeypatch.setattr(rs, "_INTEGRITY_REPORT", {"status": "degraded", "checked_at": "t", "rooms": {"broken": []},
                                                  "dms": {"broken": []}, "log": {"status": "ok"}, "db": {"ok": True}})
    body = TestClient(rs.app).get("/health").json()
    assert body["status"] == "ok"                  # the word every client up to 2.1.2 compares with
    assert body["condition"] == "degraded" and body["problems"] == ["disk_low", "integrity"]
    assert body["version"] and body["attempt_keys"] is True          # the flags 2.1.2 reads are where they were


def test_health_lists_a_schema_that_is_not_this_codes_and_a_silent_beacon(quiet, monkeypatch):
    from emporia import beacon_clock, restart_grace
    monkeypatch.setattr(rs, "SCHEMA_VERSION", rs.SCHEMA_VERSION + 1)
    monkeypatch.setattr(restart_grace, "STARTED_AT", time.time() - 5000)
    monkeypatch.setattr(beacon_clock, "read_at", lambda: None)
    monkeypatch.setattr(beacon_clock, "ANCHOR", True)
    body = TestClient(rs.app).get("/health").json()
    assert body["problems"] == ["schema_mismatch", "beacon"] and body["status"] == "ok"


def test_a_closed_relay_still_says_only_that_it_is_up(quiet, monkeypatch):
    monkeypatch.setenv("EMPORIA_RELAY_ACCESS", "closed")
    body = TestClient(rs.app, client=("203.0.113.7", 51251)).get("/health").json()
    assert "problems" not in body and "condition" not in body and body["status"] == "ok"
    here = TestClient(rs.app, client=("127.0.0.1", 51250)).get("/health").json()
    assert here["condition"] == "ok" and here["problems"] == []          # its operator, on the relay's machine


# -- relay watch --------------------------------------------------------------------------------------------------------
def test_relay_watch_asks_for_attention_and_prints_what_each_code_means():
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    s = relay_watch.summarize([], since=timedelta(hours=1), now=now)
    assert relay_watch.verdict(s, {"ok": True, "problems": []}) == ("all normal", False)
    text, attention = relay_watch.verdict(s, {"ok": True, "problems": ["disk_low"]})
    assert attention and "the relay reports disk_low" in text
    out = relay_watch.render(s, {"ok": True, "version": "1", "schema_version": 2, "problems": ["disk_low"]}, text)
    assert "problem:   disk_low: " in out and "EMPORIA_MIN_FREE_DISK_MB" in out
    assert relay_watch.verdict(s, {"ok": True}) == ("all normal", False)       # a 2.1.2 relay: no such field
