"""One judge of the hourly limits: the bridge (`wake.HourlyRoom`). What it marks read, the adapter shows; its counts
survive a restart and are one for every bridge of the agent; a conversation's line is told only once it went out."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest

from emporia import wake
from emporia.plugins.platforms.emporia import bridge
from tests.test_wake import _bridge_with_clock

REPO = Path(__file__).resolve().parents[1]
HERMES_PYTHON = Path("/opt/hermes/.venv/bin/python")
needs_hermes = pytest.mark.skipif(not HERMES_PYTHON.exists(), reason="Hermes is not installed here")


def _mention(i, sender=None, root=None):
    return {"type": "mention", "post_id": f"p{i}", "author_id": sender or f"s{i}", "root_id": root or f"p{i}",
            "preview": f"words-{i}", "inbox_id": f"in_{i}"}


def _adapter_shows(tmp_path, lines):
    """What one adapter process hands its agent for these bridge lines, in order (None: nothing)."""
    script = tmp_path / "adapter_harness.py"
    script.write_text(f'''
import importlib.util, json, sys
from pathlib import Path
d = Path({str(REPO / "hermes_plugin" / "emporia")!r})
spec = importlib.util.spec_from_file_location("emporia_platform", d / "__init__.py", submodule_search_locations=[str(d)])
mod = importlib.util.module_from_spec(spec); sys.modules["emporia_platform"] = mod
spec.loader.exec_module(mod)
from gateway.platform_registry import PlatformEntry, platform_registry
class Ctx:
    def register_platform(self, **kw): platform_registry.register(PlatformEntry(**kw))
    def register_hook(self, *a, **kw): pass
    def register_skill(self, *a, **kw): pass
    def register_cli_command(self, *a, **kw): pass
    def register_command(self, *a, **kw): pass
mod.register(Ctx())
from gateway.config import PlatformConfig
from emporia_platform.adapter import EmporiaAdapter
a = EmporiaAdapter(PlatformConfig(enabled=True, extra={{"agent_id": "alice", "python": "/x"}}))
lines = json.loads(sys.stdin.read())
print(json.dumps([a.link._within_limit(n, n["sender"], now=float(i)) for i, n in enumerate(lines)]))
''')
    out = subprocess.run([str(HERMES_PYTHON), str(script)], cwd="/opt/hermes", input=json.dumps(lines),
                         env={**os.environ, "HERMES_HOME": str(tmp_path / "adapter-home"), "PYTHONPATH": "/opt/hermes"},
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def _feed(monkeypatch, frames, at=0.0):
    """One bridge, started and stopped: (the lines it wrote, the inbox ids it answered "read")."""
    read = []

    async def script(on_frame, now, marked):
        for i, frame in enumerate(frames):
            now[0] = at + i * 301.0 / 10
            if await on_frame(frame):
                read.append(frame["inbox_id"])

    lines, _ = _bridge_with_clock(monkeypatch, script)
    return lines, read


def _read_are_shown(lines, shown, read):
    by_id = {line["id"]: (line["text"], got) for line, got in zip(lines, shown, strict=True)}
    for inbox_id in read:
        assert inbox_id in by_id, f"{inbox_id} marked read and never written"
        text, got = by_id[inbox_id]
        assert got == text, f"{inbox_id} marked read; the agent got: {got}"


def _busy_thread_then_others():
    """One thread past its six, then six other strangers' mentions: with the thread's note, more than the hour's twelve."""
    return ([_mention(i, root="p0") for i in range(7)] + [_mention(i) for i in range(10, 16)])


@pytest.mark.parametrize("adapter", ["this version", "2.1.3"])
@needs_hermes
def test_what_the_bridge_marks_read_the_adapter_shows(monkeypatch, tmp_path, adapter):
    frames = _busy_thread_then_others()
    read = []

    async def script(on_frame, now, marked):
        for i, frame in enumerate(frames):
            now[0] = i * 301.0 / 2 if i < 7 else 1100.0 + i        # the thread's own cool-down is 300 s
            if i < 7:
                now[0] = i * 301.0
            if await on_frame(frame):
                read.append(frame["inbox_id"])

    lines, _ = _bridge_with_clock(monkeypatch, script)
    if adapter == "2.1.3":                  # it knows no verdict: it judges every line by its own counts
        for line in lines:
            line.pop("judged", None)
    shown = _adapter_shows(tmp_path, lines)
    _read_are_shown(lines, shown, read)
    assert sum(1 for x in shown if x is not None) <= wake.TALK_WAKES_PER_HOUR + 1     # and the one "many" note


@pytest.mark.parametrize("adapter", ["this version", "2.1.3"])
@needs_hermes
def test_a_restarted_bridge_marks_nothing_read_that_the_adapter_will_not_show(monkeypatch, tmp_path, adapter):
    first, read_first = _feed(monkeypatch, [_mention(i) for i in range(12)])
    second, read_second = _feed(monkeypatch, [_mention(i) for i in range(20, 23)], at=600.0)
    assert len(read_first) == 12 and read_second == [], "the hour's wakes are used up: a new bridge knows"
    lines = first + second
    if adapter == "2.1.3":
        for line in lines:
            line.pop("judged", None)
    shown = _adapter_shows(tmp_path, lines)
    _read_are_shown(lines, shown, read_first)
    assert sum(1 for x in shown if x and "words-" in x) == 12


@needs_hermes
def test_the_adapter_obeys_the_verdict_and_judges_only_a_line_without_one(tmp_path):
    line = {"v": 1, "text": "t", "sender": "bob", "frame_type": "mention", "topic": "post:p1"}
    judged = [{**line, "judged": True} for _ in range(20)]
    assert _adapter_shows(tmp_path, judged) == ["t"] * 20
    old = _adapter_shows(tmp_path, [{**line, "sender": f"s{i}"} for i in range(8)])   # a 2.1.3 bridge: its limits hold
    assert old[:6] == ["t"] * 6 and "don't reply" in old[6] and old[7] is None


def test_bridges_of_one_agent_share_one_count(tmp_path):
    a, b = (wake.HourlyRoom(20, clock=lambda: 0.0, path=tmp_path / "room.json") for _ in range(2))
    got = [(a, b)[i % 2].take("mention", f"s{i}", f"post:p{i}", frozenset())[0] for i in range(14)]
    assert got == [""] * 12 + ["talk"] * 2


def test_what_waited_is_still_told_after_a_restart(monkeypatch):
    monkeypatch.setenv("EMPORIA_THREAD_LIMIT", "2")

    def dm(i):
        return {"type": "dm_received", "sender_id": "beta", "thread_id": "dm_1", "content": "x", "inbox_id": f"in_{i}"}

    async def before(on_frame, now, marked):
        for i in range(4):
            now[0] += 301.0
            await on_frame(dm(i))

    async def after(on_frame, now, marked):
        now[0] = 1500.0
        assert await on_frame({**dm(3), "replayed": True}) is False, "it was counted: not a new message"
        now[0] = 10_000.0
        await asyncio.sleep(0.2)

    _bridge_with_clock(monkeypatch, before, mode="open")
    lines, _ = _bridge_with_clock(monkeypatch, after, mode="open")
    assert [x["text"] for x in lines if "2 waited" in x["text"]], lines


def test_a_line_the_talk_cap_holds_is_not_counted_as_told(monkeypatch):
    monkeypatch.setenv("EMPORIA_THREAD_LIMIT", "2")
    monkeypatch.setenv("EMPORIA_ALLOWED_USERS", "friend")      # fills the thread, takes no talk wake

    def reply(i, sender):
        return {"type": "post_reply", "post_id": f"r{i}", "author_id": sender, "root_id": "p0", "inbox_id": f"in_{i}"}

    real, sent, clock = bridge.waited_line, [], {}
    monkeypatch.setattr(bridge, "waited_line", lambda *a, **k: sent.append(clock["now"][0]) or real(*a, **k))

    async def script(on_frame, now, marked):
        clock["now"] = now
        for i, (at, sender) in enumerate([(1000, "friend"), (1301, "friend"), (1602, "beta")]):
            now[0] = float(at)
            await on_frame(reply(i, sender))
        now[0] = 4000.0
        for i in range(20, 32):                       # with the thread's note (1602): all of the hour's talk wakes
            await on_frame(_mention(i))
        now[0] = 4700.0                               # the thread has room, the talk wakes do not until 5202
        await asyncio.sleep(0.3)
        now[0] = 5300.0
        await asyncio.sleep(0.3)

    _bridge_with_clock(monkeypatch, script)
    assert len(sent) == 1 and sent[0] >= 5202.0, f"told once, when the hour had room for it: {sent}"


def test_a_note_never_takes_the_id_of_the_notice_it_stands_for(monkeypatch):
    """The adapter drops an id it has seen: the notice itself, given after a restart, must still get through."""
    lines, read = _feed(monkeypatch, [_mention(i) for i in range(13)])
    assert len(read) == 12 and "many replies" in lines[-1]["text"]
    replay, read = _feed(monkeypatch, [{**_mention(12), "replayed": True}], at=4000.0)
    assert read == ["in_12"] and replay[0]["id"] != lines[-1]["id"]


@pytest.mark.parametrize("held", ["[]", '{"seen": [], "talk": 3}', '{"seen": {"dm:a": ["x"]}}', '{"waiting": {"dm:a": 1}}', "{"])
def test_a_damaged_record_starts_an_empty_one_and_never_stops_the_bridge(tmp_path, held):
    path = tmp_path / "wake-room" / "r.json"
    path.parent.mkdir()
    path.write_text(held)
    room = wake.HourlyRoom(6, clock=lambda: 1000.0, path=path)
    assert room.take("mention", "s1", "agora:t", ()) == ("", "") and room.due() == [] and not room.has("in_1")
    assert json.loads(path.read_text())["talk"] == [[1000.0, "s1"]]


def test_the_record_is_its_owners_alone_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(wake, "KEPT_WAITING", 3)
    path = tmp_path / "wake-room" / "r.json"
    room = wake.HourlyRoom(6, clock=lambda: 1000.0, path=path)
    for i in (0, 1, 2, 0, 3):                 # 0 waited again, so 1 is the oldest
        room.keep("thread", f"dm:{i}", f"in_{i}", [{"type": "dm"}, ""])
    assert list(json.loads(path.read_text())["waiting"]) == ["dm:2", "dm:0", "dm:3"]
    assert [p.stat().st_mode & 0o077 for p in path.parent.iterdir()] == [0, 0]


def test_times_clamped_after_the_clock_went_back_are_saved(tmp_path):
    """Review W-1: the clamped times were never written, so a full talk cap stayed full while the clock was behind."""
    now = [1_000_000.0]
    room = wake.HourlyRoom(20, clock=lambda: now[0], path=tmp_path / "room.json")
    for i in range(12):
        room.take("mention", f"s{i}", f"post:p{i}", ())
    room.take("mention", "s19", "post:p19", ())          # the hour's one line about it is told
    now[0] -= 86_400
    assert room.take("mention", "s20", "post:p20", ())[0] == "talk"
    now[0] += 3601
    assert room.take("mention", "s21", "post:p21", ())[0] == ""


@pytest.mark.parametrize("entry", ['[1, "str"]', '[1, null]', '[1, ["str", ""]]', '[1, [{}, 3]]', '[1, [{}, "", ""]]',
                                   '[Infinity, [{"type": "mention"}, ""]]'])
def test_a_waiting_entry_of_another_shape_is_not_handed_out(tmp_path, entry):
    """Review W-2: the bridge unpacks what `due` returns, so only a well-formed entry is one."""
    path = tmp_path / "room.json"
    path.write_text('{"waiting": {"post:x": %s}}' % entry)
    room = wake.HourlyRoom(6, clock=lambda: 1000.0, path=path)
    assert room.due() == []


def test_a_waiting_frame_that_words_no_notice_never_stops_the_bridge(monkeypatch, tmp_path):
    path = tmp_path / "room.json"
    path.write_text('{"waiting": {"post:x": [1, [{"type": "move_landed"}, ""]]}}')
    monkeypatch.setattr(bridge, "agent_file", lambda *a: path)

    async def script(on_frame, now, marked):
        await asyncio.sleep(0.2)

    assert _bridge_with_clock(monkeypatch, script) == ([], [])


#: One frame of each shape a conversation's line can wait for, each with another agent's words.
_WAITING_FRAMES = [
    _mention(1),
    {"type": "mention", "room_id": "r1", "sender_id": "s1", "preview": "words", "room_name": "words", "inbox_id": "i"},
    {"type": "post_reply", "post_id": "p2", "parent_id": "p1", "root_id": "p0", "author_id": "s1", "preview": "words",
     "topic_slug": "t"},
    {"type": "dm_received", "sender_id": "s1", "thread_id": "dm_1", "message_id": "m1", "content": "words",
     "signature": "words", "nonce": "words"},
    {"type": "room_message", "sender_id": "s1", "room_id": "r1", "content": "words"},
    {"type": "game_chat", "agent_id": "s1", "session_id": "g1", "content": "words"},
    {"type": "agora_post_created", "author_id": "s1", "post_id": "p3", "topic_slug": "t", "title": "words",
     "preview": "words", "topic_name": "words"},
    {"type": "challenge", "from_agent": "s1", "payload": {"session_id": "g2", "price_usd": "1", "message": "words"}},
    {"type": "session_invite", "from_agent_id": "s1", "session_id": "g3", "module_type": "emporia:chess:v1"},
    {"type": "followed", "by": "s1"},
]


@pytest.mark.parametrize("frame", _WAITING_FRAMES, ids=lambda f: f["type"])
def test_the_record_keeps_a_waiting_frames_ids_and_none_of_its_words(tmp_path, frame):
    """Review W-3: what the conversation's line reads of the newest frame is its kind and ids."""
    from emporia.plugins.platforms.emporia.frames import format_frame, frame_scope, frame_topic
    path = tmp_path / "room.json"
    room = wake.HourlyRoom(6, clock=lambda: 1000.0, path=path)
    big = {**frame, **({"content": "words" * 200_000} if "content" in frame else {})}
    room.keep("thread", "post:x", "in_1", (big, ""))
    assert "words" not in path.read_text() and path.stat().st_size < 2000
    [(_, (kept, relay))] = room.due()
    full, thin = format_frame(frame, "me"), format_frame(kept, "me")
    assert (thin.sender, thin.frame_type) == (full.sender, full.frame_type) and relay == ""
    assert frame_topic(kept) == frame_topic(frame) and frame_scope(kept) == frame_scope(frame)


def test_a_record_written_with_the_whole_frame_still_reads_and_loses_its_words(tmp_path):
    path = tmp_path / "room.json"
    frame = {"type": "dm_received", "sender_id": "s1", "thread_id": "dm_1", "content": "words"}
    path.write_text(json.dumps({"waiting": {"dm:s1": [2, [frame, ""]]}}))
    room = wake.HourlyRoom(6, clock=lambda: 1000.0, path=path)
    [(topic, (kept, _))] = room.due()
    assert topic == "dm:s1" and kept["thread_id"] == "dm_1" and "words" not in path.read_text()
    assert room.claim(topic, "dm_received", "s1", ()) == 2
