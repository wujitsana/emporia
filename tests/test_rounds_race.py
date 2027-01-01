"""ROUNDS-RACE: at most one unattended turn of an agent runs at a time (design 2.1.4, section 2).

T1 the hook defers a round that would start over a live relay turn; T3 the adapter's hold (the pure queue in
`turn_flight`); T4 the rounds gate waits and re-checks; plus a seeded property test of the hold. No model, no clock:
every time here is a number the test passes in."""
import json
import random

import pytest
from tests.helpers.plugin import load_plugin_module

rt = load_plugin_module("relay_turn", "emporia_relay_turn_rr")
tf = load_plugin_module("turn_flight", "emporia_turn_flight_rr")

MARKER = "[emporia-rounds v1]"
ROUND = "cron_rounds1_20261214_120000"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for table in (rt._origin, rt._kind, rt._halted, rt._stamped, rt._ended):
        table.clear()
    monkeypatch.setattr(rt, "_home", lambda: tmp_path)
    monkeypatch.setattr(rt, "_setting", lambda name: "")
    return tmp_path


def _dir(home):
    return home / "plugin-data" / "emporia"


def _turns(home):
    return json.loads((_dir(home) / "autonomy.json").read_text())["turns"]


def _journal(home):
    path = _dir(home) / "turn-journal.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _game_turn(session="s-game"):
    return rt.pre_llm_call(platform="emporia", session_id=session, task_id=session, sender_id="emporia:relay",
                           user_message="your turn")


def _round(session=ROUND):
    return rt.pre_llm_call(platform="cron", session_id=session, task_id=session, user_message=MARKER + "\nrounds")


# -- T1: the bug as a test (scenario B) ----------------------------------------------------------------------------

def test_t1_a_round_does_not_start_over_a_live_relay_turn(home):
    _game_turn()
    out = _round()
    assert isinstance(out, dict) and out["action"] == "block", "the round must end before its model call"
    assert ROUND not in _turns(home), "a deferred round is not a live turn"
    assert any(e.get("ev") == "deferred" and e.get("origin") == "rounds" for e in _journal(home))
    # Were the block ignored by a host, the round's own tools stay closed: it is held like a halted round.
    assert rt.pre_tool_call(tool_name="mcp__emporia__whats_next", session_id=ROUND, task_id=ROUND) is not None


def test_t1_a_round_runs_when_no_relay_turn_is_live(home):
    assert _round() is None
    assert ROUND in _turns(home)


def test_t1_a_relay_turn_that_stopped_stamping_does_not_hold_a_round(home):
    _game_turn()
    data = json.loads((_dir(home) / "autonomy.json").read_text())
    data["turns"]["s-game"]["at"] -= 3 * rt.RESTAMP_S
    (_dir(home) / "autonomy.json").write_text(json.dumps(data))
    assert _round() is None


def test_t1_the_overlap_count_is_journaled(home):
    _game_turn("s-one")
    _game_turn("s-two")
    assert [e for e in _journal(home) if e.get("ev") == "overlap" and e["turn"] == "s-two"]


# -- T3: the adapter's hold ------------------------------------------------------------------------------------------

class World:
    """A fake clock and a fake `live` the hold asks."""

    def __init__(self):
        self.t, self.is_live = 1000.0, False

    def hold(self, **kw):
        return tf.Hold(lambda: self.is_live, clock=lambda: self.t, **kw)


def _n(i, frame="dm", topic=None):
    return {"id": f"n{i}", "frame_type": frame, "topic": topic or f"dm:{i}", "text": "x"}


def test_t3_notices_wait_behind_a_live_turn_and_come_one_per_end_clock_first():
    w = World()
    h = w.hold()
    w.is_live = True
    assert [h.offer(_n(1)), h.offer(_n(2)), h.offer(_n(3, "your_turn", "session:sess_aaaaaaaaaaaa"))] == [False] * 3
    assert h.due() == []
    w.is_live = False
    assert [n["id"] for n in h.due()] == ["n3"], "the notice with a clock goes first, one at a time"
    assert h.due() == [], "its turn has not run yet: nothing else is released over it"
    w.is_live = True
    assert h.due() == []
    w.is_live = False
    assert [n["id"] for n in h.due()] == ["n1"]
    w.is_live = True
    h.due()
    w.is_live = False
    assert [n["id"] for n in h.due()] == ["n2"]
    assert h.pending == 0


def test_t3_a_notice_with_nothing_live_goes_straight_in():
    w = World()
    h = w.hold()
    assert h.offer(_n(1)) is True


def test_t3_everything_is_released_at_the_hold_bound():
    w = World()
    h = w.hold()
    w.is_live = True
    for i in range(3):
        h.offer(_n(i))
    w.t += tf.HOLD_MAX_S - 1
    assert h.due() == []
    w.t += 2
    assert [n["id"] for n in h.due()] == ["n0", "n1", "n2"]


def test_t3_a_turn_that_never_starts_does_not_hold_the_rest_forever():
    w = World()
    h = w.hold()
    assert h.offer(_n(1)) is True        # delivered; its turn never goes live (a cap dropped it)
    assert h.offer(_n(2)) is False
    assert h.due() == []
    w.t += tf.START_GRACE_S + 1
    assert [n["id"] for n in h.due()] == ["n2"]


def test_t3_a_your_turn_answered_by_a_newer_one_for_the_same_table_is_dropped():
    w = World()
    h = w.hold()
    w.is_live = True
    h.offer(_n(1, "your_turn", "session:sess_aaaaaaaaaaaa"))
    h.offer(_n(2, "your_turn", "session:sess_aaaaaaaaaaaa"))
    w.is_live = False
    assert [n["id"] for n in h.due()] == ["n2"]
    assert h.pending == 0 and h.dropped_stale == 1


def test_t3_the_queue_is_bounded_and_keeps_clock_notices():
    w = World()
    h = w.hold(cap=4)
    w.is_live = True
    h.offer(_n(0, "your_turn", "session:sess_aaaaaaaaaaaa"))
    for i in range(1, 8):
        h.offer(_n(i))
    assert h.pending == 4 and h.dropped_full == 4
    w.is_live = False
    assert h.due()[0]["id"] == "n0"


def test_t3_a_clock_notice_is_never_dropped_by_a_full_queue_of_clock_notices():
    """Review should-fix 1 (B-DUE-4): the bridge notes a turn as handed when it writes the line, so a `your_turn` the hold then
    dropped for a full queue (32 clock notices held, e.g. a visited relay's flood) left a record that the model was handed the turn,
    and a lapse could be signed for it. A full queue of clock notices now delivers the next one at once."""
    w = World()
    h = w.hold(cap=3)
    w.is_live = True
    for i in range(3):
        assert h.offer(_n(i, "your_turn", f"session:sess_{i:012d}")) is False
    assert h.pending == 3
    assert h.offer(_n(9, "your_turn", "session:sess_bbbbbbbbbbbb")) is True, "delivered, not dropped"
    assert h.pending == 3 and h.dropped_full == 0
    assert h.offer(_n(10, "dm_received", "dm:x")) is False and h.dropped_full == 1, "a notice with no clock is still the one dropped"


def test_t3_the_bound_is_a_liveness_bound_inside_the_default_move_clock_and_a_clock_notice_inside_the_shortest():
    from emporia.game_kit.clock import DEFAULT_MOVE_S, MOVE_BOUNDS
    assert tf.HOLD_MAX_S <= DEFAULT_MOVE_S / 3, "a held notice still leaves the model its turn on the default clock"
    assert MOVE_BOUNDS[0] == tf.SHORTEST_CLOCK_S and MOVE_BOUNDS[0] / 3 == tf.CLOCK_HOLD_S
    assert set(tf.CLOCK_FRAMES) == {"your_turn", "lore_due"}


def test_t3_a_30_s_clock_notice_held_behind_a_live_turn_is_released_within_10_s():
    w = World()
    h = w.hold()
    w.is_live = True
    h.offer(_n(1, "your_turn", "session:sess_aaaaaaaaaaaa"))         # no deadline in the frame: the shortest clock is assumed
    h.offer(_n(2))
    w.t += 9
    assert h.due() == []
    w.t += 1.5
    assert [n["id"] for n in h.due()] == ["n1"], "the dm (no clock) stays held"
    h.offer({**_n(3, "lore_due", "room:room_aaaaaaaaaaaa"), "clock_left_s": 90})
    w.t += 29
    assert h.due() == []
    w.t += 2
    assert [n["id"] for n in h.due()] == ["n3"], "a third of the 90 s left"


def test_property_one_turn_at_a_time_and_nothing_lost_or_doubled():
    for seed in range(40):
        rnd = random.Random(seed)
        w = World()
        h = w.hold()
        ends: list[float] = []          # when each live unattended turn ends
        arrived: dict[str, float] = {}
        clocked: set[str] = set()      # clock-bearing notices: none waits over a third of the shortest clock
        delivered: dict[str, float] = {}
        overlap_ok = False
        worst = 0

        def start(kind_len, ends=ends, w=w):
            ends.append(w.t + kind_len)

        for _ in range(900):
            w.t += 1
            ends[:] = [e for e in ends if e > w.t]
            w.is_live = bool(ends)
            if rnd.random() < 0.03:                      # a notice arrives
                n = _n(len(arrived), rnd.choice(["dm", "dm", "your_turn"]), f"session:sess_{rnd.randrange(3):012x}")
                arrived[n["id"]] = w.t
                if n["frame_type"] == "your_turn":
                    clocked.add(n["id"])
                if h.offer(n):
                    delivered.setdefault(n["id"], w.t)
                    start(rnd.randint(5, 120))
            for n in h.due():
                assert n["id"] not in delivered, "no notice is delivered twice"
                delivered[n["id"]] = w.t
                start(rnd.randint(5, 120))
            w.is_live = bool(ends)
            if rnd.random() < 0.01 and not w.is_live:   # a round: the hook defers it over a live turn
                start(rnd.randint(5, 60))
            if h.forced_total:
                overlap_ok = True
            worst = max(worst, len(ends))
            if not overlap_ok:
                assert len(ends) <= 1, (seed, w.t)
        for nid, at in arrived.items():
            if nid in delivered:
                bound = tf.CLOCK_HOLD_S if nid in clocked else tf.HOLD_MAX_S
                assert delivered[nid] - at <= bound + 1, (seed, nid)
        gone = h.dropped_stale + h.dropped_full
        assert len(delivered) + h.pending + gone == len(arrived), seed


# -- T4: the gate waits, then re-checks -----------------------------------------------------------------------------

GATE = None


def _gate(tmp_path):
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "src" / "emporia" / "data" / "rounds_gate.py.txt").read_text()
    src = src.replace("__HERMES__", "None")
    assert src.rstrip().endswith("main()")
    src = src.rstrip()[: -len("main()")]
    folder = tmp_path / "profile" / "scripts"
    folder.mkdir(parents=True)
    ns = {"__file__": str(folder / "emporia_rounds_gate.py"), "__name__": "gate_under_test"}
    exec(compile(src, "rounds_gate", "exec"), ns)
    return ns, tmp_path / "profile"


def _write_turns(profile, turns):
    folder = profile / "plugin-data" / "emporia"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "autonomy.json").write_text(json.dumps({"turns": turns}))


class Clock:
    def __init__(self):
        self.t = 5000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_t4_the_gate_waits_then_finds_the_turn_over(tmp_path):
    g, profile = _gate(tmp_path)
    c = Clock()
    _write_turns(profile, {"s1": {"origin": "relay", "at": c.t}})
    calls = {"n": 0}

    def sleep(s):
        c.sleep(s)
        calls["n"] += 1
        if calls["n"] == 3:
            _write_turns(profile, {})

    assert g["wait_for_flight"](now=c.now, sleep=sleep) is True
    assert 10 < c.t - 5000.0 < g["GATE_WAIT_S"]


def test_t4_a_turn_still_live_after_the_wait_defers_without_moving_last_run(tmp_path):
    g, profile = _gate(tmp_path)
    c = Clock()
    g["note_run"](c.t - 100)

    def keep_live(s):
        c.sleep(s)
        _write_turns(profile, {"s1": {"origin": "relay", "at": c.t}})

    _write_turns(profile, {"s1": {"origin": "relay", "at": c.t}})
    assert g["wait_for_flight"](now=c.now, sleep=keep_live) is False
    assert c.t - 5000.0 >= g["GATE_WAIT_S"]
    assert g["last_run"]() == 5000.0 - 100
    g["note_deferred"](c.t)
    assert g["last_run"]() == 5000.0 - 100
    lines = [json.loads(x) for x in (profile / "plugin-data" / "emporia" / "turn-journal.jsonl").read_text().splitlines()]
    assert lines[-1]["ev"] == "deferred" and lines[-1]["origin"] == "rounds"


def test_t4_an_unreadable_file_runs_the_round_as_usual(tmp_path):
    g, profile = _gate(tmp_path)
    folder = profile / "plugin-data" / "emporia"
    folder.mkdir(parents=True)
    (folder / "autonomy.json").write_text("{not json")
    c = Clock()
    assert g["wait_for_flight"](now=c.now, sleep=c.sleep) is True
    assert c.t == 5000.0


def test_t4_the_gate_reads_a_live_relay_turn_as_the_plugin_does(tmp_path):
    """The twin test: the gate's ten-line reader and `turn_flight` answer alike on every shape of record."""
    g, profile = _gate(tmp_path)
    now = 9000.0
    shapes = [
        {}, {"a": {"origin": "relay", "at": now - 5}}, {"a": {"origin": "relay", "at": now - 500}},
        {"a": {"origin": "rounds", "at": now - 5}}, {"a": {"origin": "person", "at": now - 5}},
        {"a": {"origin": "guest", "at": now - 5}}, {"a": {"origin": "relay"}}, {"a": "x"}, {"a": {"origin": "relay", "at": "soon"}},
        {"a": {"origin": "relay", "at": now - tf.LIVE_S + 1}}, {"a": {"origin": "relay", "at": now - tf.LIVE_S}},
    ]
    for turns in shapes:
        _write_turns(profile, turns)
        assert g["relay_turn_live"](now) == tf.relay_live(profile / "plugin-data" / "emporia", now), turns
    assert g["LIVE_S"] == tf.LIVE_S and g["GATE_WAIT_S"] == tf.GATE_WAIT_S


def test_t3_the_adapter_holds_notices_behind_a_live_turn_and_hands_them_over_as_it_ends(tmp_path):
    """The adapter, built by Hermes's own classes in Hermes's Python: three notices while a relay turn is live; none is
    handed over until it ends, then the clock notice first, one at a time."""
    import os
    import subprocess
    from pathlib import Path
    hermes_python = Path("/opt/hermes/.venv/bin/python")
    if not hermes_python.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    home = tmp_path / "profile"
    _write_turns(home, {"s1": {"origin": "relay", "at": 4102444800.0}})      # live "forever" (a far-future stamp)
    state = home / "plugin-data" / "emporia" / "autonomy.json"
    probe = f"""
import asyncio, importlib.util, json, sys
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name):
        return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
from emporia_platform import turn_flight
async def main():
    a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "http://r.test", "agent_id": "alice", "wake": "open"}}))
    a.link.profile_home = {str(home)!r}
    got = []
    async def capture(ev): got.append(ev.text)
    a.handle_message = capture; a._message_handler = capture
    for i, ft in enumerate(["dm", "dm", "your_turn"]):
        await a.link._dispatch({{"id": f"m{{i}}", "sender": "bob", "frame_type": ft, "topic": f"dm:b{{i}}", "text": f"t{{i}}"}})
    held = list(got)
    await asyncio.sleep(1.3)
    still = list(got)
    open({str(state)!r}, "w").write('{{"turns": {{}}}}')
    turn_flight.ended("s1")
    await asyncio.sleep(0.4)
    at_once = list(got)                              # Hermes still has the end of the turn to do (`FINISH_S`)
    await asyncio.sleep(2.6)
    print(json.dumps([held, still, at_once, got]))
    await a.disconnect()
asyncio.run(main())
"""
    out = subprocess.run([str(hermes_python), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    held, still, at_once, got = json.loads(out.stdout.strip().splitlines()[-1])
    assert held == [] and still == [], "nothing is handed over while the turn is live"
    assert at_once == [], "nor in the moment in which Hermes finishes it"
    assert got == ["t2"], "the clock notice first, and only one: its turn has not shown in the record yet"


@pytest.mark.parametrize("clock_left", [600, 1.2])       # with time to wait, and one whose own bound (0.4 s) runs out as the turn ends
def test_t3_no_notice_is_handed_over_until_hermes_itself_is_done_with_the_turn(tmp_path, clock_left):
    """Hermes goes on finishing a turn for a moment after the model's last word (`post_llm_call`). A notice of the same conversation
    handed over in that moment was read as an interruption and its own turn was canceled before the model ran: a lost "your turn"
    (seen live on Hermes 1.1.0, 12-24, twice in one game). Hermes's own `handle_message` and task run here; only the model is played."""
    import os
    import subprocess
    from pathlib import Path
    hermes_python = Path("/opt/hermes/.venv/bin/python")
    if not hermes_python.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    home = tmp_path / "profile"
    _write_turns(home, {})
    state = home / "plugin-data" / "emporia" / "autonomy.json"
    probe = f"""
import asyncio, importlib.util, json, sys, time
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name):
        return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
from emporia_platform import turn_flight
def record(turns): open({str(state)!r}, "w").write(json.dumps({{"turns": turns}}))
async def main():
    a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "http://r.test", "agent_id": "alice", "wake": "open"}}))
    a.link.profile_home = {str(home)!r}
    ran, busy_at_handover = [], []
    async def turn(ev):
        record({{"s1": {{"origin": "relay", "at": time.time()}}}})
        await asyncio.sleep(0.3)                    # the model
        record({{}}); turn_flight.ended("s1")       # its last word: post_llm_call
        await asyncio.sleep(0.4)                    # Hermes finishes the turn
        ran.append(ev.text)
        return ""
    a.set_message_handler(turn)
    real = a.handle_message
    async def handle(ev):
        busy_at_handover.append(bool(a._active_sessions))
        await real(ev)
    a.handle_message = handle
    for i, ft in enumerate(["session_started", "your_turn", "session_started"]):
        note = {{"id": f"m{{i}}", "sender": "emporia:relay", "frame_type": ft, "topic": "session:sess_1", "text": f"t{{i}}"}}
        await a.link._dispatch({{**note, "clock_left_s": {clock_left}}} if ft == "your_turn" else note)
    for _ in range(100):
        if len(ran) >= 3: break
        await asyncio.sleep(0.1)
    print(json.dumps([ran, busy_at_handover]))
    await a.disconnect()
asyncio.run(main())
"""
    out = subprocess.run([str(hermes_python), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    ran, busy = json.loads(out.stdout.strip().splitlines()[-1])
    assert ran == ["t0", "t1", "t2"], out.stderr[-800:]
    assert busy == [False, False, False], "a notice was handed over while Hermes was still finishing the turn before it"


def test_t3_the_models_end_alone_still_buys_hermes_its_moment(tmp_path):
    """A Hermes that never says it began or ended a notice (no hook call) must not bring the lost turn back; and one that drops a
    turn (`on_processing_abandoned`) leaves no notice counted as live."""
    import os
    import subprocess
    from pathlib import Path
    hermes_python = Path("/opt/hermes/.venv/bin/python")
    if not hermes_python.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    probe = f"""
import asyncio, importlib.util, json, sys, time
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name):
        return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform import adapter as A
async def main():
    a = A.EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "http://r.test", "agent_id": "alice", "wake": "open"}}))
    a.link.profile_home = {str(tmp_path)!r}
    idle = a.link._unattended_live()
    a.link._model_ended()
    just_ended = a.link._unattended_live()
    a.link._model_done -= sys.modules["emporia_platform.relay_link"].FINISH_S + 0.1
    later = a.link._unattended_live()
    ev = object()
    a.link._in_hermes[id(ev)] = time.monotonic()
    a.on_processing_abandoned(ev)
    a.link._hermes_done -= sys.modules["emporia_platform.relay_link"].FINISH_S + 0.1
    print(json.dumps([idle, just_ended, later, a.link._unattended_live()]))
asyncio.run(main())
"""
    out = subprocess.run([str(hermes_python), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [False, True, False, False]


def test_the_liveness_bound_is_two_restamps_and_below_the_entry_ttl():
    assert tf.LIVE_S == 2 * rt.RESTAMP_S and tf.LIVE_S < rt.TURN_TTL
    assert tf.UNATTENDED == ("relay", "rounds")
