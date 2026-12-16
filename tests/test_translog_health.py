"""2.1.3: the transparency log's detection gaps. A state with a non-whole epoch or size is a bad state, not an
"unreachable" relay; errors from the log while /health answers become "stopped" after three days; a fold that keeps
failing shows in /health (`log`) and as the `log_stalled` code. Throwaway state only: no relay is started."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from emporia import identity, log_witness as lw, logcheck, relay_condition as rc, translog

KEY = identity.get_relay_public_key_hex()
TRUSTED = [KEY]


def _signed(**change):
    s = {"type": translog.STATE_TYPE, "relay_public_key": KEY, "size": 5, "root": "ab" * 32,
         "at": "2026-12-16T00:00:00+00:00", "epoch": 1} | change
    return s | {"signature": identity.sign_raw_relay(translog.state_bytes(s))}


def _get(state, code=200):
    return lambda path, params: (code, state)


# -- F3: a state whose epoch or size is not a whole number ------------------------------------------------------------
@pytest.mark.parametrize("change", [{"epoch": "1"}, {"epoch": True}, {"epoch": 1.0}, {"size": "5"}, {"size": True},
                                    {"size": 5.0}, {"root": 7}])
def test_a_signed_state_of_the_wrong_kind_is_a_bad_state(change):
    state = _signed(**change)
    assert not logcheck.state_signed(state, TRUSTED)
    held = _signed(size=3)
    out = logcheck.check(_get(state), TRUSTED, held)
    assert out["status"] == "bad_state" and "can't read" in out["detail"] and not out["ok"]
    assert out["state"] == held and "evidence" not in out        # not a rewrite: nothing is kept as proof of one


def test_a_bad_state_has_its_own_notice_told_once(tmp_path):
    bad = {"ok": False, "status": "bad_state", "detail": "the relay served a log state the check can't read: x",
           "state": {"size": 3, "epoch": 1}, "problems": ["the relay served a log state the check can't read: x"]}
    w, _ = _witness(tmp_path, [bad])
    rec = w.run()
    assert rec["kind"] == "bad_state" and rec["notice"] and not w.run()["notice"]
    text = json.loads(lw.notice_line("a", rec))["text"]
    assert "can't read" in text and "did not check out" not in text and "may have rewritten" not in text


def test_a_state_without_an_epoch_still_verifies():
    s = {"type": translog.STATE_TYPE, "relay_public_key": KEY, "size": 5, "root": "ab" * 32, "at": "x"}
    s["signature"] = identity.sign_raw_relay(translog.state_bytes(s))
    assert logcheck.state_signed(s, TRUSTED) and logcheck.state_signed(_signed(), TRUSTED)


def test_a_text_epoch_on_a_first_look_is_a_bad_state_too():
    assert logcheck.check(_get(_signed(epoch="2")), TRUSTED, None)["status"] == "bad_state"


# -- F2: the log errs for days while /health answers ----------------------------------------------------------------
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
OK = {"ok": True, "status": "ok", "detail": "d", "state": {"size": 12, "epoch": 1}, "problems": []}
ERRS = {"ok": False, "status": "unreachable", "detail": "the log state did not load (500)", "problems": [],
        "health_answered": True}
DOWN = {**ERRS} | {"health_answered": False}


def _witness(tmp_path, results):
    t = {"now": NOW, "n": 0}

    def verify(_relay):
        r = results[min(t["n"], len(results) - 1)]
        t["n"] += 1
        return r
    w = lw.Witness("https://r.example/", tmp_path / lw.RECORD, verify=verify, clock=lambda: 0.0,
                   now=lambda: t["now"], rng=lambda: 0.5)
    return w, t


def test_verify_relay_marks_an_unreachable_log_as_answered_by_health(monkeypatch):
    def get(path, params):
        return (200, {"relay_public_key": KEY}) if path == "/health" else (500, None)
    out = logcheck.verify_relay("https://r.example", get_for=lambda _u: get, compare_with=[])
    assert out["status"] == "unreachable" and out["health_answered"] is True


def test_errors_for_three_days_while_health_answers_read_as_stopped(tmp_path):
    w, t = _witness(tmp_path, [OK, ERRS])
    w.run()
    rec = w.run()
    assert rec["status"] == "unreachable" and not rec["problems"] and not rec["notice"]
    t["now"] = NOW + timedelta(seconds=lw.ERRORS_AS_STOPPED_SECONDS - 60)
    assert w.run()["status"] == "unreachable"
    t["now"] = NOW + timedelta(seconds=lw.ERRORS_AS_STOPPED_SECONDS + 60)
    rec = w.run()
    assert rec["status"] == "stopped" and rec["kind"] == "stopped" and rec["problems"] and rec["notice"]
    assert "stopped serving the log it kept" in lw.NOTICES["stopped"] and "PROBLEM" in lw.line(rec, t["now"])
    t["now"] += timedelta(days=1)
    again = w.run()
    assert again["status"] == "stopped" and not again["notice"]      # told once


def test_a_relay_that_is_down_altogether_never_counts_as_stopped(tmp_path):
    w, t = _witness(tmp_path, [OK, DOWN])
    w.run()
    for days in (1, 4, 8):
        t["now"] = NOW + timedelta(days=days)
        rec = w.run()
        assert rec["status"] == "unreachable" and not rec["problems"] and "unreachable_since" not in rec


def test_a_good_check_clears_the_clock(tmp_path):
    w, t = _witness(tmp_path, [OK, ERRS, OK, ERRS])
    w.run(), w.run()
    t["now"] = NOW + timedelta(days=2)
    assert w.run()["status"] == "ok"
    t["now"] = NOW + timedelta(days=4)
    assert w.run()["status"] == "unreachable"           # a new run of errors, not four days of them


def test_nothing_held_means_nothing_to_call_stopped(tmp_path):
    w, t = _witness(tmp_path, [ERRS])
    w.run()
    t["now"] = NOW + timedelta(days=9)
    assert w.run()["status"] == "unreachable"


# -- F4: a stalled fold ----------------------------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _clean_fold():
    translog.note_fold(True, 0.0)
    yield
    translog.note_fold(True, 0.0)


def test_a_fold_that_keeps_failing_shows_after_the_grace_and_clears_on_success():
    assert translog.health(1000.0) is None
    translog.note_fold(False, 1000.0)
    assert translog.health(1000.0 + translog.STALL_AFTER_SECONDS - 1) is None
    translog.note_fold(False, 1500.0)                    # a later failure does not move the start
    h = translog.health(1000.0 + translog.STALL_AFTER_SECONDS)
    assert h == {"stalled": True, "since": datetime.fromtimestamp(1000.0, UTC).isoformat()}
    translog.note_fold(True, 2000.0)
    assert translog.health(5000.0) is None


def test_log_stalled_is_a_code_after_the_others_and_older_clients_can_ignore_it():
    assert rc.problems() == [] and rc.problems(log_stalled=True) == ["log_stalled"]
    assert rc.CODES[-1] == "log_stalled" and "log_stalled" in rc.MEANING
    assert rc.lines(["log_stalled"])[0].startswith("log_stalled: ")


def test_sign_log_state_records_a_failed_fold(monkeypatch):
    """The fold is faked (no database is opened), so the suite's relay database is never touched."""
    import contextlib

    from emporia import relay_server as rs, relay_state
    monkeypatch.setenv("EMPORIA_TRANSPARENCY_LOG", "on")
    monkeypatch.setattr(relay_state, "get_db", lambda: contextlib.nullcontext(object()))
    monkeypatch.setattr(translog, "drain", lambda conn, limit=translog.DRAIN_BATCH: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        rs.sign_log_state()
    assert translog._FOLD_FAILED_SINCE is not None
    monkeypatch.setattr(translog, "drain", lambda conn, limit=translog.DRAIN_BATCH: 0)
    monkeypatch.setattr(translog, "sign_state", lambda *a, **k: None)
    assert rs.sign_log_state() is None
    assert translog._FOLD_FAILED_SINCE is None
