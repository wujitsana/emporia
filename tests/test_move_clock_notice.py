"""The move clock in notices (2.1.4): `your_turn` and `lore_due` frames carry `due_at`; the bridge turns it into
`clock_left_s` (clamped) and "Due in N min"; the adapter's hold uses it. No model, no network: every time is a number."""
import json
from datetime import UTC, datetime, timedelta

from tests.helpers.plugin import load_plugin_module

from emporia.plugins.platforms.emporia.bridge import notice_line
from emporia.plugins.platforms.emporia.frames import clock_left_s, format_frame
from emporia.routes.session_notify import due_at, turn_notice

tf = load_plugin_module("turn_flight", "emporia_turn_flight_mc")

NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
SESS = {"module_type": "emporia:duel:v1"}


def _data(limit=600, started=NOW):
    return {"move_time_limit_s": limit, "turn_started_at": started.isoformat()}


def test_the_relay_frame_carries_due_at_the_deadline_it_enforces():
    f = turn_notice("sess_x", SESS, step=2, reason="hand_over", data=_data(600))
    assert f["due_at"] == (NOW + timedelta(seconds=600)).isoformat()
    f = turn_notice("sess_x", {**SESS, "state": {"data": _data(90)}}, step=0, reason="opening")
    assert f["due_at"] == (NOW + timedelta(seconds=90)).isoformat()
    g = {"phase_started_at": NOW.isoformat(), "move_time_limit_s": 45}
    assert due_at(g) == (NOW + timedelta(seconds=45)).isoformat()


def test_no_clock_no_due_at_and_a_reveal_names_its_own_deadline():
    assert "due_at" not in turn_notice("sess_x", SESS, step=0, reason="opening")
    assert "due_at" not in turn_notice("sess_x", SESS, step=0, reason="opening", data={"move_time_limit_s": 60})
    assert due_at({"move_time_limit_s": 60, "turn_started_at": "not a time"}) is None
    f = turn_notice("sess_x", SESS, step=1, reason="reminder", data=_data(),
                    extra={"reveal": True, "reveal_by": "2026-12-14T12:30:00+00:00"})
    assert "due_at" not in f and f["reveal_by"]


def test_the_older_frame_keeps_its_shape_and_its_notice():
    old = {"type": "your_turn", "session_id": "sess_abc123def456", "module_type": "emporia:duel:v1", "step_number": 3}
    new = {**old, "due_at": "2026-12-14T12:10:00+00:00"}
    a, b = format_frame(old, "alice"), format_frame(new, "alice")
    assert a is not None and b is not None
    assert "Due in" not in a.text
    assert b.text.startswith(a.text.split("\n")[0]) and "Due in" in b.text
    assert json.loads(notice_line(old, "alice")).get("clock_left_s") is None


def test_the_bridge_computes_clock_left_from_due_at_and_clamps_it():
    now = NOW.timestamp()

    def left(due, typ="your_turn"):
        return clock_left_s({"type": typ, "due_at": due}, now=now)
    assert left((NOW + timedelta(seconds=90)).isoformat()) == 90
    assert left((NOW + timedelta(seconds=90)).isoformat().replace("+00:00", "Z")) == 90
    assert left((NOW - timedelta(seconds=5)).isoformat()) == 0                     # never negative
    assert left((NOW + timedelta(days=3)).isoformat()) == 12 * 3600                # never more than the relay's bound
    assert left((NOW + timedelta(days=30)).isoformat(), "lore_due") == 7 * 86400
    for bad in (None, "", "tomorrow", 12, "9999-99-99", "nan"):
        assert left(bad) is None
    assert clock_left_s({"type": "dm_received", "due_at": NOW.isoformat()}, now=now) is None


def test_the_line_the_adapter_reads_has_the_field_and_the_model_the_words():
    due = (datetime.now(UTC) + timedelta(seconds=300)).isoformat()
    line = json.loads(notice_line({"type": "your_turn", "session_id": "sess_abc123def456",
                                   "module_type": "emporia:duel:v1", "due_at": due}, "alice"))
    assert 290 <= line["clock_left_s"] <= 300
    assert "Due in 4 min." in line["text"] or "Due in 5 min." in line["text"]
    soon = (datetime.now(UTC) + timedelta(seconds=20)).isoformat()
    line = json.loads(notice_line({"type": "your_turn", "session_id": "sess_abc123def456",
                                   "module_type": "emporia:duel:v1", "due_at": soon}, "alice"))
    assert "Due in under a minute." in line["text"]


class World:
    t, live = 1000.0, False

    def hold(self):
        return tf.Hold(lambda: self.live, clock=lambda: self.t)


def test_the_hold_releases_a_your_turn_with_90_s_left_at_30_s_and_without_a_field_at_10_s():
    w = World()
    h = w.hold()
    w.live = True
    n = {"id": "a", "frame_type": "your_turn", "topic": "session:sess_aaaaaaaaaaaa", "text": "x", "clock_left_s": 90}
    h.offer(n)
    h.offer({"id": "b", "frame_type": "your_turn", "topic": "session:sess_bbbbbbbbbbbb", "text": "x"})
    w.t += 9.5
    assert h.due() == []
    w.t += 1
    assert [x["id"] for x in h.due()] == ["b"], "no field: the 10 s of today"
    w.t += 19
    assert h.due() == []
    w.t += 1.5
    assert [x["id"] for x in h.due()] == ["a"], "a third of 90 s"


def test_a_clock_already_out_is_not_held():
    w = World()
    h = w.hold()
    w.live = True
    h.offer({"id": "a", "frame_type": "your_turn", "topic": "session:sess_aaaaaaaaaaaa", "text": "x", "clock_left_s": 0})
    assert [x["id"] for x in h.due()] == ["a"]


def test_clock_left_is_read_on_the_beacon_corrected_clock(monkeypatch):
    """Review should-fix 2 (B-CLOCK-2): a machine whose clock is five minutes behind read five minutes too many left on a clock
    (words and hold). `clock_left_s` reads `beacon_clock.now`, as every other client time check: with the beacon proving the true
    time, the same frame says the true time left. Never lower than the local clock (nothing proven: unchanged)."""
    import time

    from emporia import beacon_clock
    true_now = float(int(time.time()))                       # whole seconds: no rounding in the sums below
    local = true_now - 300                                    # this machine's clock, five minutes behind
    due = datetime.fromtimestamp(true_now + 120, UTC).isoformat()
    frame = {"type": "your_turn", "due_at": due}
    monkeypatch.setattr(beacon_clock, "_local", lambda: local)
    monkeypatch.setattr(beacon_clock, "floor", lambda: None)
    assert clock_left_s(frame) == 420, "nothing proven: this machine's clock, as before"
    monkeypatch.setattr(beacon_clock, "floor", lambda: true_now)
    assert clock_left_s(frame) == 120, "the beacon proves the true time: 120 s left"
    assert clock_left_s(frame, now=true_now) == 120, "an explicit now is still taken as given"


def test_a_clock_left_a_relay_claims_never_holds_a_notice_past_the_hold_bound():
    """Review gap: `due_at` from any relay (a visited one included) only bounds the hold: a notice that says days are left is held
    at most `HOLD_MAX_S`, and one whose clock is out is not held at all (a lie can lengthen no wait past the bound)."""
    t = [0.0]
    h = tf.Hold(lambda: True, clock=lambda: t[0])
    assert h.offer({"id": "a", "frame_type": "your_turn", "topic": "session:x", "clock_left_s": 10 ** 7}) is False
    t[0] = tf.HOLD_MAX_S - 1
    assert h.due() == []
    t[0] = tf.HOLD_MAX_S + 1
    assert [n["id"] for n in h.due()] == ["a"]


def test_a_sealed_move_notice_names_only_the_call_its_phase_takes():
    """A model told of both calls tried the reveal first (12-30, a game between two real models)."""
    sess = {"module_type": "emporia:blotto:v2"}

    def text(data):
        return format_frame(turn_notice("sess_abc123def456", sess, step=1, reason="hand_over", data=data), "alice").text
    commit, reveal, old = text({"phase": "commit"}), text({"phase": "reveal"}), text({})
    assert "commit_move(" in commit and "reveal_move(" not in commit
    assert "reveal_move(" in reveal and "commit_move(" not in reveal
    assert "commit_move(" in old and "reveal_move(" in old            # a 2.1.3 relay names no phase: both, as before
    assert "phase" not in turn_notice("sess_x", sess, step=1, reason="opening", data={"phase": 3})
