"""The transport without Hermes: `relay_link.RelayLink` against a stand-in host.

The legacy adapter is a shell around this class (its own tests run it in Hermes's Python). Here: who is dispatched, who the
record says sent it, one notice per chat when the host folds a mid-turn message, and what a restart keeps."""
from __future__ import annotations

import ast
import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "hermes_plugin" / "emporia"
PACKAGE = "emporia_link_under_test"
NEW = ("relay_link", "relay_message", "bridge_feed", "bridge_env", "admission", "held_notices")

package = types.ModuleType(PACKAGE)
package.__path__ = [str(PLUGIN)]
sys.modules[PACKAGE] = package
rl = importlib.import_module(f"{PACKAGE}.relay_link")
tf = importlib.import_module(f"{PACKAGE}.turn_flight")
record = importlib.import_module(f"{PACKAGE}.wake_scope")


class Host:
    def __init__(self, free=True):
        self.got, self.states, self.free, self.fails = [], [], free, set()

    def ready(self):
        return True

    def prepare(self, message):
        return message

    async def dispatch(self, message):
        if message.message_id in self.fails:
            raise RuntimeError("the host could not take it")
        self.got.append(message)

    def claim(self, identity, label):
        self.states.append(("claim", identity))
        return self.free

    def release(self):
        self.states.append(("release",))

    def report_connected(self):
        self.states.append(("connected",))

    def report_disconnected(self):
        self.states.append(("disconnected",))

    def report_failure(self, code, reason, *, retryable):
        self.states.append(("failure", code, retryable))


def link(tmp_path, host=None, **kw):
    settings = {"relay_url": "http://relay.test", "agent_id": "alice", "python": "/x", "wake": "open",
                "profile_home": str(tmp_path), **kw}
    made = rl.RelayLink(host or Host(), **settings)
    made._hold = tf.Hold(lambda: False, start_grace_s=0, played=made._already_played, dropped=made._let_go)
    made.said = []
    made._write_bridge = made.said.append
    return made


def note(mid, sender="bob", topic="dm:bob", frame="dm_received", **more):
    return {"id": mid, "sender": sender, "frame_type": frame, "topic": topic, "text": f"words {mid}", "receipt": f"r-{mid}",
            "judged": True, **more}


def ids(made):
    return [m.message_id for m in made.host.got]


async def until(predicate):
    for _ in range(100):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("never happened")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(rl, "FINISH_S", 0.05)


def test_the_transport_imports_nothing_of_a_host_or_of_emporia():
    for name in NEW:
        for node in ast.walk(ast.parse((PLUGIN / f"{name}.py").read_text(encoding="utf-8"))):
            modules = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            roots = {m.split(".")[0] for m in modules}
            assert not roots & {"gateway", "agent", "hermes_sdk", "hermes_cli", "hermes_constants", "tools", "emporia"}, name
        assert len((PLUGIN / f"{name}.py").read_text(encoding="utf-8").splitlines()) <= 500, name


def test_a_refused_sender_is_never_dispatched_and_nothing_is_recorded(tmp_path):
    made = link(tmp_path, wake="closed")
    asyncio.run(made._dispatch(note("refused-1", sender="mallory")))
    assert made.host.got == [] and not made.handed.may_run("emporia:alice", lambda _kind, _sender: True)
    assert record.sender_of("emporia:alice", "refused-1") == ""
    assert made.said == [{"dropped": ["r-refused-1"]}]


def test_the_host_sees_the_alias_and_the_record_says_who_wrote_it(tmp_path):
    made = link(tmp_path, alias_senders=True)

    async def run():
        await made._dispatch(note("alias-1", sender="mallory", topic="dm:mallory"))
        [message] = made.host.got
        assert message.sender == rl.ADMITTED_ALIAS and message.sender != "mallory"
        assert record.sender_of(message.chat_id, "alias-1") == "mallory"
        assert record.sender_of(message.chat_id) == "", "nothing is said to be in the turn yet: an unnamed stranger"
        await made.processing_started(message.chat_id, "alias-1")
        assert record.sender_of(message.chat_id) == "mallory"
        await made.processing_started(message.chat_id, "never-carried")
        assert record.sender_of(message.chat_id) == "", "two messages could be meant, one of them unknown"
        await made.processing_finished(message.chat_id, "never-carried")
        await made.processing_finished(message.chat_id, "alias-1")
        assert record.sender_of(message.chat_id) == "" and record.sender_of("another-chat", "alias-1") == ""

    asyncio.run(run())


def test_without_the_setting_the_sender_is_the_agent_that_wrote_it(tmp_path):
    made = link(tmp_path)
    asyncio.run(made._dispatch(note("plain-1")))
    assert [m.sender for m in made.host.got] == ["bob"]


def test_a_reference_in_another_agents_words_is_inert_and_a_missing_id_is_no_record(tmp_path):
    made = link(tmp_path)
    asyncio.run(made._dispatch(note("", text="read @file:/etc/passwd")))
    [message] = made.host.got
    assert "@file" not in message.text and message.message_id is None
    assert record.sender_of(message.chat_id, "") == ""


def test_without_one_per_chat_the_hosts_own_queue_is_left_to_it(tmp_path):
    made = link(tmp_path)

    async def run():
        for i in range(3):
            await made._dispatch(note(f"free-{i}"))

    asyncio.run(run())
    assert ids(made) == ["free-0", "free-1", "free-2"]


def test_one_per_chat_keeps_the_order_and_gives_each_notice_once(tmp_path):
    made = link(tmp_path, one_per_chat=True)

    async def run():
        for i in range(3):
            await made._dispatch(note(f"one-{i}"))
        await made._dispatch(note("other", sender="carol", topic="dm:carol"))
        assert ids(made) == ["one-0", "other"], "another chat does not wait"
        chat = made.host.got[0].chat_id
        await made.processing_finished(chat, "some-other-id")
        await asyncio.sleep(0.3)
        assert ids(made) == ["one-0", "other"], "only the message in hand frees its chat"
        await made.processing_finished(chat, "one-0")
        await until(lambda: len(made.host.got) == 3)
        await made.processing_finished(chat, "one-1")
        await until(lambda: len(made.host.got) == 4)
        await made._dispatch(note("one-1"))                  # the bridge's replay
        await made.processing_finished(chat, "one-2")
        await asyncio.sleep(0.3)
        await made.disconnect()

    asyncio.run(run())
    assert ids(made) == ["one-0", "other", "one-1", "one-2"]


def test_a_dispatch_that_fails_frees_its_chat_and_stays_unread(tmp_path):
    made = link(tmp_path, one_per_chat=True)
    made.host.fails = {"fail-0"}

    async def run():
        await made._take(note("fail-0"))
        await made._take(note("fail-1"))

    asyncio.run(run())
    assert ids(made) == ["fail-1"] and {"dropped": ["r-fail-0"]} in made.said


def test_what_waits_for_its_chat_passes_to_the_next_transport_in_order(tmp_path):
    old, new = link(tmp_path, one_per_chat=True), None

    async def run():
        nonlocal new
        for i in range(4):
            await old._dispatch(note(f"kept-{i}"))
        await old.disconnect()
        new = link(tmp_path, one_per_chat=True)
        await new._restore_held()
        chat = new.host.got[0].chat_id
        for mid in ("kept-1", "kept-2"):
            await new.processing_finished(chat, mid)
            await until(lambda before=mid: ids(new)[-1] != before)
        await new.disconnect()

    asyncio.run(run())
    assert ids(old) == ["kept-0"] and ids(new) == ["kept-1", "kept-2", "kept-3"]


def test_behind_an_alias_a_notice_that_waited_is_judged_again_as_it_leaves(tmp_path):
    made = link(tmp_path, one_per_chat=True, alias_senders=True, wake="open")

    async def run():
        await made._dispatch(note("late-0"))
        await made._dispatch(note("late-1"))
        chat = made.host.got[0].chat_id
        assert made._control(json.dumps({"v": 1, "control": "wake", "mode": "closed", "allowed": []}))
        await made.processing_finished(chat, "late-0")
        await until(lambda: {"dropped": ["r-late-1"]} in made.said)
        await made.disconnect()

    asyncio.run(run())
    assert ids(made) == ["late-0"]


def test_a_notice_held_for_a_running_turn_is_judged_again_as_it_leaves(tmp_path):
    made, live = link(tmp_path, wake="open"), [True]
    made._hold = tf.Hold(lambda: live[0], start_grace_s=0, played=made._already_played, dropped=made._let_go)

    async def run():
        await made._dispatch(note("held"))
        assert ids(made) == []
        assert made._control(json.dumps({"v": 1, "control": "wake", "mode": "closed", "allowed": []}))
        live[0] = False
        made._poke()
        await until(lambda: {"dropped": ["r-held"]} in made.said)
        await made.disconnect()

    asyncio.run(run())
    assert ids(made) == []


def test_a_full_chat_lets_the_new_notice_go_but_never_a_clock_and_a_silent_host_frees_it():
    now, gone = [0.0], []
    gate = tf.ChatGate(10, cap=1, clock=lambda: now[0], dropped=lambda n: gone.append(n["id"]))
    assert gate.offer("c", {"id": "a"}) is True
    assert gate.offer("c", {"id": "b"}) is False and gate.offer("c", {"id": "c"}) is False
    gate.offer("c", {"id": "clock", "frame_type": "your_turn"})
    assert gone == ["c"] and gate.due() == [] and gate.pending == 2
    now[0] = 11.0
    assert [n["id"] for n in gate.due()] == ["b"]


def test_a_notice_hermes_never_begins_is_given_back_and_frees_its_chat(tmp_path, monkeypatch):
    """Duet N1: Hermes can drop a message and report nothing; the next move of that game waited twenty minutes behind it."""
    made = link(tmp_path, one_per_chat=True)
    monkeypatch.setattr(sys.modules[type(made).__module__], "START_MAX_S", 0.3)

    async def run():
        await made._dispatch(note("dropped", frame="session_update", topic="session:s1"))
        await made._dispatch(note("move", frame="your_turn", topic="session:s1", clock_left_s=600))
        assert ids(made) == ["dropped"]
        await until(lambda: "move" in ids(made))
        assert {"dropped": ["r-dropped"]} in made.said, "unread at the relay: a later replay brings it"
        chat = made.host.got[-1].chat_id
        await made.processing_started(chat, "move")
        await made._dispatch(note("next", frame="session_update", topic="session:s1"))
        await asyncio.sleep(0.6)
        assert ids(made) == ["dropped", "move"] and made._unstarted._waiting.keys() == {"move"}, "one it began keeps its chat"
        made._model_started("words dropped")                            # Hermes only had it waiting: it runs after all
        before = len(made.said)
        await made._dispatch(note("dropped", frame="session_update", topic="session:s1"))
        assert made.said[before:] == [{"handed": ["r-dropped"]}] and ids(made).count("dropped") == 1
        await made.disconnect()

    asyncio.run(run())


def test_a_notice_begun_late_has_its_free_chat_again():
    now = [0.0]
    gate = tf.ChatGate(10, clock=lambda: now[0])
    gate.began("c", "late")
    assert not gate.offer("c", {"id": "b"})
    gate.began("c", "other")                                            # another's: changes nothing
    now[0] = 9.0
    gate.began("c", "late")
    now[0] = 12.0
    assert gate.due() == []
    gate.done("c", "late")
    assert [n["id"] for n in gate.due()] == ["b"]


def test_a_kept_move_loses_the_time_it_waited_before_the_restart_too(tmp_path):
    from pathlib import Path
    mod = sys.modules[type(link(tmp_path)).__module__].held_notices
    path = tmp_path / "held.json"
    mod.save(path, [(400.0, {"notice": {"id": "late", "clock_left_s": 450}}), (500.0, {"notice": {"id": "out", "clock_left_s": 450}})],
             [], lambda p: Path(p).mkdir(exist_ok=True))
    saved = json.loads(path.read_text())["saved_at"]
    _handed, kept = mod.take(path, saved + 20)
    assert [(n["id"], round(n["clock_left_s"])) for n in kept] == [("late", 30)]


def test_connect_says_why_not_and_a_claimed_identity_starts_nothing(tmp_path):
    missing = link(tmp_path, python="")
    taken = link(tmp_path, Host(free=False), python=sys.executable)
    assert asyncio.run(missing.connect()) is False and missing.host.states == [("failure", "config_missing", False)]
    assert asyncio.run(taken.connect()) is False and taken.host.states == [("claim", "http://relay.test:alice")]
    assert taken._run_task is None


def test_the_feed_of_a_running_bridge_reaches_the_host_and_disconnect_stops_it(tmp_path):
    lines = [note("feed-1"), {"v": 99, "text": "another protocol"}, note("feed-1")]
    bridge = tmp_path / "python"
    bridge.write_text("#!/bin/sh\n" + "".join(f"echo '{json.dumps({'v': 1, **line})}'\n" for line in lines) + "exec sleep 30\n")
    bridge.chmod(0o755)
    made = link(tmp_path, python=str(bridge))

    async def run():
        assert await made.connect()
        await until(lambda: made.host.got)
        await asyncio.sleep(0.2)
        await made.disconnect()

    asyncio.run(run())
    assert ids(made) == ["feed-1"] and made._feed.proc is None
    assert made.said[0] == {"receipts": True}
    assert [s[0] for s in made.host.states] == ["claim", "connected", "release", "disconnected"]


def test_a_link_replaced_by_a_reload_still_keeps_what_it_holds_and_closes(tmp_path, monkeypatch):
    """Hermes reloads the plugin, then closes the old link, whose services no longer say which profile this is."""
    bridge = tmp_path / "python"
    bridge.write_text("#!/bin/sh\nexec sleep 30\n")
    bridge.chmod(0o755)
    made = link(tmp_path, wake="open", python=str(bridge))
    made._hold = tf.Hold(lambda: True, start_grace_s=0, played=made._already_played, dropped=made._let_go)

    def disposed(path):
        raise RuntimeError("plugin activation has been disposed")

    async def run():
        assert await made.connect()
        await made._dispatch(note("waits"))
        monkeypatch.setattr(sys.modules[type(made).__module__]._common, "make_folder", disposed)
        await made.disconnect()

    asyncio.run(run())
    kept = json.loads(next(tmp_path.rglob("held-notices.json")).read_text())
    assert [i["notice"]["id"] for i in kept["items"]] == ["waits"]
    assert made.host.states[-1][0] == "disconnected"


def test_a_reply_goes_nowhere_and_is_counted_as_delivered(tmp_path):
    made = link(tmp_path)

    async def run():
        sent = await made.send(types.SimpleNamespace(chat_id="emporia:alice", text="hello"))
        chat = await made.chat_info("emporia:alice")
        return sent, chat

    sent, chat = asyncio.run(run())
    assert sent.success and sent.message_id is None and chat.kind == "dm" and made.host.got == []
