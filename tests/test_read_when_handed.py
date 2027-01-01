"""A message is read when Hermes has it, not when the bridge wrote its line (FIXES 196).

The adapter may hold a notice for the turn that is running, and lets the oldest go when 32 wait or when it sat too long
over a restart. It answers for each notice the bridge asks about; the bridge marks on `handed` alone. Both directions work
with a 2.1.3 counterpart: no first line from the adapter, no `receipt` from the bridge."""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from emporia.plugins.platforms.emporia import bridge, receipts, tunnel
from tests.helpers.plugin import load_plugin_module

tf = load_plugin_module("turn_flight", "emporia_turn_flight_rwh")
HERMES_PYTHON = Path("/opt/hermes/.venv/bin/python")
RELAY = "http://relay.test"


# -- the adapter's side ---------------------------------------------------------------------------------------------------
def _receipts(handed=()):
    said = []
    return tf.Receipts(lambda word, ids: said.append((word, ids)), handed), said


def test_a_notice_is_answered_once_when_it_is_handed_over_or_let_go():
    r, said = _receipts()
    assert r.came("m1", "r1", False) is False and r.came("m2", "r2", False) is False and said == []
    r.handed("m1")
    r.handed("m1")
    r.dropped("m2")
    assert said == [("handed", ["r1"]), ("dropped", ["r2"])]


def test_one_message_in_two_frames_is_one_notice_and_both_are_answered():
    r, said = _receipts()
    assert r.came("m1", "room", False) is False
    assert r.came("m1", "mention", True) is True, "held already: not a second notice"
    r.handed("m1")
    assert said == [("handed", ["room", "mention"])]
    assert r.came("m1", "late", True) is True and said[-1] == ("handed", ["late"]), "the agent has it: read"


def test_what_the_adapter_before_handed_over_is_answered_again_and_never_shown_again():
    r, said = _receipts(("m1",))
    assert r.came("m1", "r1", False) is True and said == [("handed", ["r1"])]


def test_a_bridge_that_asks_for_no_receipt_is_told_nothing():
    r, said = _receipts()
    assert r.came("m1", "", False) is False and r.came("m1", "", True) is True
    r.handed("m1")
    assert said == [] and r.kept() == []


def test_the_hold_says_which_notice_it_lets_go():
    gone = []
    hold = tf.Hold(lambda: True, cap=2, clock=lambda: 0.0, dropped=lambda n: gone.append(n["id"]))
    for i in range(4):
        assert hold.offer({"id": f"m{i}", "frame_type": "dm_received", "topic": f"dm:{i}"}) is False
    assert gone == ["m0", "m1"]
    hold.offer({"id": "t1", "frame_type": "your_turn", "topic": "session:g"})
    hold.offer({"id": "t2", "frame_type": "your_turn", "topic": "session:g"})
    hold.due(force=False)
    assert gone == ["m0", "m1", "m2", "m3", "t1"], "an older turn of the same table is let go too"


# -- the bridge's side ----------------------------------------------------------------------------------------------------
class _Agent:
    def __init__(self):
        self.read = []

    async def _bearer_request(self, method, url, json=None, **kw):
        self.read += json
        return type("R", (), {"status_code": 200})()


def _dm(n):
    return {"type": "dm_received", "sender_id": f"peer{n}", "thread_id": f"dm_{n}", "message_id": f"dmm_{n}",
            "content": "hello", "inbox_id": f"ibx_{n}"}


def _bridge(monkeypatch, play, first=b'{"v": 1, "receipts": true}\n', pipe=True, auto=None, prover=None):
    """The real bridge loop and the tunnel's own hand-over, with a fake line to the relay: `play(give, say, lines, agent)`."""
    monkeypatch.setenv("EMPORIA_WAKE", "open")
    monkeypatch.delenv("EMPORIA_PLAYBOOK", raising=False)
    monkeypatch.setattr(tunnel, "_READ_MARKS", {})
    monkeypatch.setattr(tunnel, "MARK_READ_DELAY", 0.0)
    monkeypatch.setattr(tunnel, "_marks_file", lambda *a: None)
    monkeypatch.setattr(receipts, "FIRST_LINE_S", 0.2)
    agent, out, ended = _Agent(), io.StringIO(), []
    r, w = os.pipe()
    if pipe:
        os.write(w, first)
        stream = os.fdopen(r)
    else:
        os.close(r)
        stream = open(os.devnull)

    def lines():
        return [json.loads(x) for x in out.getvalue().splitlines()]

    async def say(word, receipt):
        os.write(w, json.dumps({"v": 1, word: [receipt]}).encode() + b"\n")
        await asyncio.sleep(0.1)

    now = play.__dict__.setdefault("now", [0.0])

    async def cool_down(secs):
        now[0] += secs

    async def fake_tunnel(url, agent_id, on_frame, **kw):
        marks = tunnel.read_marks(url, agent_id)
        marks.agent, marks.delay = agent, 0.0

        async def give(frame):
            await tunnel._hand_over(agent, marks, on_frame, frame)
            await asyncio.sleep(0.05)
        try:
            await play(give, say, lines, agent)
            ended.append(None)
        except BaseException as e:  # noqa: BLE001 - raised below: the bridge's loop ends quietly with its tunnel
            ended.append(e)

    monkeypatch.setattr(bridge, "maintain_relay_tunnel", fake_tunnel)
    monkeypatch.setattr(bridge, "_sleep", cool_down)
    monkeypatch.setattr(bridge, "_check_local_relay", lambda url: "up")
    asyncio.run(bridge.run(RELAY, "alice", None, out=out, poll_seconds=0.01, auto=auto, witness=None, waiting=None,
                           clock=lambda: now[0], answers=stream, prover=prover))
    os.close(w)
    if ended != [None]:
        raise ended[0]


def test_a_written_notice_is_read_only_when_the_adapter_says_it_was_handed_over(monkeypatch):
    async def play(give, say, lines, agent):
        await give(_dm(1))
        await give(_dm(1))
        assert len(lines()) == 1, "it is with the adapter: a replay does not write it twice"
        assert agent.read == [], "written is not read"
        await say("handed", lines()[0]["receipt"])
        assert agent.read == ["ibx_1"]
        await give(_dm(1))
        assert len(lines()) == 1, "and it is never written again"
    _bridge(monkeypatch, play)


def test_a_notice_the_adapter_let_go_stays_unread_and_a_replay_brings_it(monkeypatch):
    async def play(give, say, lines, agent):
        await give(_dm(1))
        await say("dropped", lines()[0]["receipt"])
        assert agent.read == []
        await give({**_dm(1), "replayed": True})
        await asyncio.sleep(0.2)
        assert len(lines()) == 2, "offered again, after the thread's cool-down"
        assert agent.read == [], "written once more, not read yet"
        await say("handed", lines()[1]["receipt"])
        assert agent.read == ["ibx_1"]
    _bridge(monkeypatch, play)


@pytest.mark.parametrize("word", ["handed", "dropped"])
def test_only_a_let_go_notice_gives_its_senders_proof_back(monkeypatch, word):
    from emporia import wake_proof
    waker, back = wake_proof.Waker("peer1", "dm", "dm_1", "n1", True), []

    def prover(frame):
        return waker
    prover.release = back.append

    async def play(give, say, lines, agent):
        await give(_dm(1))
        await say(word, lines()[0]["receipt"])
    _bridge(monkeypatch, play, prover=prover)
    assert back == ([waker] if word == "dropped" else [])


def test_a_second_message_under_an_awaited_inbox_id_is_not_written_and_releases_only_its_own_proof(monkeypatch):
    """The relay chooses inbox ids: it holds one frame in a thread's cool-down and gives a friend's message the same id.
    The answer to the held one must never give back the friend's proof."""
    from emporia import wake_proof
    back = []

    def prover(frame):
        return wake_proof.Waker(frame["sender_id"], "dm", frame["thread_id"], frame["message_id"])
    prover.release = back.append

    async def play(give, say, lines, agent):
        await give(_dm(1))                                                   # its thread now cools down
        await say("handed", lines()[0]["receipt"])
        cooling = {**_dm(1), "message_id": "dmm_late", "inbox_id": "same"}
        friend = {**_dm(2), "inbox_id": "same"}
        release_timer = asyncio.Event()

        async def wait(secs):
            await release_timer.wait()
            clock[0] += secs
        clock = play.now
        monkeypatch.setattr(bridge, "_sleep", wait)
        await give(cooling)
        await give(friend)
        assert len(lines()) == 2 and lines()[1]["sender"] == "peer2"
        release_timer.set()
        await asyncio.sleep(0.2)
        assert len(lines()) == 2, "no second line under an id the adapter still has"
        assert [w.nonce for w in back] == ["dmm_late"]
        await say("handed", lines()[1]["receipt"])
        assert [w.nonce for w in back] == ["dmm_late"]
    _bridge(monkeypatch, play, prover=prover)


class _Turns:
    """The auto-reveal helper as far as a turn notice goes: which tables were noted as handed to the model."""

    def __init__(self):
        self.noted = []

    def turn_handed(self, sid, relay=""):
        self.noted.append(sid)

    def frame(self, frame, relay=""):
        return False

    def note_for(self, sid):
        return ""

    def look(self):
        return None

    def confirm_table(self, sid, relay=""):
        return ""


def _turn(n):
    return {"type": "your_turn", "session_id": f"sess_{n}", "module_type": "blotto", "inbox_id": f"ibx_t{n}"}


@pytest.mark.parametrize("word", ["handed", "dropped"])
def test_a_turn_is_noted_as_handed_only_when_the_adapter_says_so(monkeypatch, word):
    auto = _Turns()

    async def play(give, say, lines, agent):
        await give(_turn(1))
        assert lines()[0]["receipt"] and auto.noted == [], "a line written is not a turn the model has"
        await say(word, lines()[0]["receipt"])
        assert auto.noted == (["sess_1"] if word == "handed" else [])
    _bridge(monkeypatch, play, auto=auto)


def test_with_an_adapter_from_before_a_turn_is_noted_once_written(monkeypatch):
    auto = _Turns()

    async def play(give, say, lines, agent):
        await give(_turn(1))
        assert auto.noted == ["sess_1"]
    _bridge(monkeypatch, play, first=b"", auto=auto)


@pytest.mark.parametrize("how", ["no input", "a silent pipe"])
def test_with_an_adapter_from_before_a_notice_is_read_once_written(monkeypatch, how):
    async def play(give, say, lines, agent):
        await give(_dm(1))
        assert "receipt" not in lines()[0] and agent.read == ["ibx_1"]
    _bridge(monkeypatch, play, first=b"", pipe=how == "a silent pipe")


@pytest.mark.parametrize("given", ["null", "file", "closed", "pipe"])
def test_only_a_pipe_is_an_adapter_that_may_answer(given, tmp_path):
    """/dev/null (the adapter before 2.1.4) made each start wait 2 s and log a traceback; no input at all broke the output."""
    code = ("import os, sys\n"
            "from emporia.plugins.platforms.emporia import bridge, receipts\n"
            "got = receipts.answer_stream()\n"              # in the order `bridge.main` takes them
            "out = bridge.notice_stream()\n"
            "out.write(repr(got is not None)); out.flush()\n")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    (tmp_path / "f").write_text("x")
    with open(tmp_path / "f") as f:
        stdin = {"null": subprocess.DEVNULL, "file": f, "pipe": subprocess.PIPE, "closed": None}[given]
        out = subprocess.run([sys.executable, "-c", code], stdin=stdin, capture_output=True, text=True, env=env, timeout=60,
                             preexec_fn=(lambda: os.close(0)) if given == "closed" else None)
    assert (out.stdout, out.returncode) == (str(given == "pipe"), 0), out.stderr


def test_a_child_of_the_bridge_takes_no_line_of_the_adapter():
    code = ("import subprocess, sys; from emporia.plugins.platforms.emporia import receipts; s = receipts.answer_stream();"
            "subprocess.run([sys.executable, '-c', 'import sys; sys.stdin.read()'], timeout=20); print(s.readline().strip())")
    got = subprocess.run([sys.executable, "-c", code], input="mine\n", capture_output=True, text=True, timeout=60)
    assert got.stdout.strip() == "mine", got.stderr[-500:]


# -- the two together, in Hermes's own Python --------------------------------------------------------------------------------
def test_the_adapter_answers_for_each_notice_and_the_next_one_goes_on_from_it(tmp_path):
    if not HERMES_PYTHON.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    folder = tmp_path / "profile" / "plugin-data" / "emporia"
    folder.mkdir(parents=True)
    (folder / "autonomy.json").write_text(json.dumps({"turns": {"s1": {"origin": "relay", "at": time.time() + 9e8}}}))
    probe = f"""
import asyncio, importlib.util, json, sys, time
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name): return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
from emporia_platform import turn_cap
def build():
    a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "http://r.test", "agent_id": "alice", "wake": "open"}}))
    a.link.profile_home = {str(tmp_path / "profile")!r}
    a.got, a.said = [], []
    async def capture(ev):
        a.got.append(ev.text)
        turn_cap.pre_llm_call(platform="emporia", user_message=ev.text)      # Hermes, as the model is about to be called
    a.handle_message = capture; a._message_handler = capture
    a.link._write_bridge = lambda line: a.said.append(line)
    return a
def note(i): return {{"id": f"m{{i}}", "receipt": f"r{{i}}", "judged": True, "sender": "bob", "frame_type": "dm_received",
                     "topic": f"dm:{{i}}", "text": f"t{{i}}"}}
async def main():
    old = build()
    for i in range(33): await old.link._dispatch(note(i))
    full = list(old.said)
    turns = old.link._unattended_live
    old.link._hold._live = lambda: False
    await old.link._hand(old.link._hold.due()[0])
    await asyncio.sleep(0.05)
    one = list(old.got)
    await old.disconnect()
    path = old.link._data_path("held-notices.json")
    saved = json.loads(path.read_text())
    saved["items"][0]["waited_s"] = 700
    path.write_text(json.dumps(saved))
    new = build()
    await new.link._restore_held()
    held = new.link._hold.pending
    await new.link._dispatch(note(1))          # its answer never reached the bridge, which replays it
    await new.link._dispatch(note(2))          # sat too long, unread at the relay: the replay brings it
    print(json.dumps([full, one, old.said, held, new.got, new.said, new.link._hold.pending]))
asyncio.run(main())
"""
    out = subprocess.run([str(HERMES_PYTHON), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    full, one, said, held, got, later, pending = json.loads(out.stdout.strip().splitlines()[-1])
    assert full == [{"dropped": ["r0"]}], "the 33rd pushed the oldest out: it is said to be dropped, nothing else is said yet"
    assert one == ["t1"] and said[1:] == [{"handed": ["r1"]}]
    assert held == 30, "31 were kept, one sat too long"
    assert later == [{"handed": ["r1"]}] and got == [], "handed over before: answered again, never shown twice"
    assert pending == 31, "the one that sat too long is offered again when the relay replays it"


def test_a_notice_hermes_refuses_inside_its_task_stays_unread(tmp_path):
    """`handle_message` returning says nothing: Hermes refuses later (restarting, sessions full), with no model turn."""
    if not HERMES_PYTHON.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    probe = f"""
import asyncio, importlib.util, json, sys
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name): return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from gateway.platforms.base import ProcessingOutcome
from emporia_platform.adapter import EmporiaAdapter
from emporia_platform import turn_cap
async def main():
    a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "{RELAY}", "agent_id": "alice", "wake": "open"}}))
    a.link.profile_home = {str(tmp_path / "profile")!r}
    events, said = [], []
    async def accept(ev): events.append(ev)          # returns, as Hermes does once it has started its task
    a.handle_message = accept; a._message_handler = accept
    a.link._write_bridge = lambda line: said.append(line)
    a.link._hold._live = lambda: False
    for i in (1, 2):
        a.link._hold._inflight = None
        await a.link._dispatch({{"id": f"m{{i}}", "receipt": f"r{{i}}", "judged": True, "sender": "bob",
                            "frame_type": "dm_received", "topic": f"dm:{{i}}", "text": f"words {{i}}"}})
    accepted = list(said)
    await a.on_processing_complete(events[0], ProcessingOutcome.SUCCESS)      # "the gateway is restarting"
    turn_cap.pre_llm_call(platform="emporia", user_message="[Mon] " + events[1].text)
    await asyncio.sleep(0.05)
    await a.on_processing_complete(events[1], ProcessingOutcome.SUCCESS)
    print(json.dumps([accepted, said]))
asyncio.run(main())
"""
    out = subprocess.run([str(HERMES_PYTHON), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    accepted, said = json.loads(out.stdout.strip().splitlines()[-1])
    assert accepted == [], "Hermes accepting a message is not the agent having it"
    assert said == [{"dropped": ["r1"]}, {"handed": ["r2"]}]


def test_over_the_real_pipe_a_notice_is_read_only_once_hermes_has_it(tmp_path):
    """The adapter starts a process that stands for the bridge and speaks through `receipts` as it does."""
    if not HERMES_PYTHON.exists():
        pytest.skip("Hermes is not installed here")
    plugin = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
    seen, line = tmp_path / "seen.json", {"v": 1, "id": "m1", "judged": True, "sender": "bob", "frame_type": "dm_received",
                                          "topic": "dm:b", "text": "hello"}
    (tmp_path / "stand_in.py").write_text(f"""
import asyncio, json, sys
from emporia.plugins.platforms.emporia import receipts
class Marks:
    def write(self, i): self.said = [["written", i]]
    def answered(self, i, handed): self.said.append([i, handed]); open({str(seen)!r}, "w").write(json.dumps(self.said))
async def main():
    marks = Marks()
    answers = await receipts.Answers.opened(receipts.answer_stream(), lambda url: marks)
    line = {line!r}
    line["receipt"] = answers.expect("{RELAY}", "ibx_1")
    print(json.dumps(line), flush=True)
    await asyncio.sleep(30)
asyncio.run(main())
""")
    fake = tmp_path / "python"
    fake.write_text(f"#!/bin/sh\nPYTHONPATH={os.environ.get('PYTHONPATH', '')} exec {sys.executable} {tmp_path / 'stand_in.py'}\n")
    fake.chmod(0o755)
    probe = f"""
import asyncio, importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("emporia_platform", {str(plugin / "__init__.py")!r},
                                              submodule_search_locations=[{str(plugin)!r}])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod; spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def __getattr__(self, name): return lambda *a, **k: None
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
async def main():
    a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"relay_url": "{RELAY}", "agent_id": "alice", "wake": "open",
                                                           "python": {str(fake)!r}}}))
    a.link.profile_home = {str(tmp_path / "profile")!r}
    before = []
    from emporia_platform import turn_cap
    async def capture(ev):
        before.append(os.path.exists({str(seen)!r}))
        turn_cap.pre_llm_call(platform="emporia", user_message=ev.text)
    a.handle_message = capture; a._message_handler = capture
    assert await a.connect()
    for _ in range(200):
        if os.path.exists({str(seen)!r}): break
        await asyncio.sleep(0.1)
    await a.disconnect()
    print(json.dumps(before))
asyncio.run(main())
"""
    out = subprocess.run([str(HERMES_PYTHON), "-c", probe], cwd="/opt/hermes", capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "h"), "PYTHONPATH": "/opt/hermes"})
    assert out.returncode == 0, out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [False], "nothing was said before Hermes had it"
    assert json.loads(seen.read_text()) == [["written", "ibx_1"], ["ibx_1", True]], out.stderr[-2000:]
