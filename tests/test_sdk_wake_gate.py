"""The wake setting at the moment a turn begins, under the `hermes_sdk` entry. Hermes knows only the one admitted id, so a
notice waiting in its queue is not asked about there again: the plugin's own record of what it handed over is, by the link
of that profile, before the turn runs."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers import fake_sdk
from tests.helpers.sdk_entries import ALIAS, Sdk


class Host:
    def __init__(self):
        self.got = []

    def ready(self):
        return True

    def prepare(self, message):
        return message

    async def dispatch(self, message):
        self.got.append(message)

    def release(self):
        pass

    def report_disconnected(self):
        pass


def _profile(root: Path, name: str) -> Path:
    home = root / "hermes" / "profiles" / name
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("{}")
    return home


class World:
    def __init__(self, tmp_path, monkeypatch):
        fake_sdk.install(monkeypatch)
        self.home, self.other = _profile(tmp_path, "a"), _profile(tmp_path, "b")
        monkeypatch.setenv("HERMES_HOME", str(self.home))
        for name in ("EMPORIA_ALLOWED_USERS", "EMPORIA_DAILY_TURNS", "GATEWAY_ALLOWED_USERS"):
            monkeypatch.delenv(name, raising=False)
        self.sdk = Sdk(tmp_path / "package", "emporia_sdk_wake", monkeypatch, str(self.home), str(tmp_path))
        monkeypatch.setattr(self.part("relay_link"), "FINISH_S", 0.0)
        self.sessions = 0

    def part(self, name):
        return sys.modules[f"{self.sdk.mod.__name__}.{name}"]

    def link(self, wake="open", home=None):
        """A link as the platform makes one, its hold open: these tests end no turn through the hold's own record."""
        made = self.part("relay_link").RelayLink(
            Host(), relay_url="http://relay.test", agent_id="alice", python="/x", wake=wake,
            allowed_users="emporia:relay", profile_home=str(home or self.home), one_per_chat=True, alias_senders=True)
        flight = self.part("turn_flight")
        made._hold = flight.Hold(lambda: False, start_grace_s=0, played=made._already_played, dropped=made._let_go)
        made.said = []
        made._write_bridge = made.said.append
        return made

    def took(self, link, mid="m1", sender="friend", frame="room_message", topic="room:r1"):
        """One notice through the link; the chat it went to."""
        asyncio.run(link._dispatch({"id": mid, "sender": sender, "frame_type": frame, "topic": topic, "text": f"words {mid}",
                                    "receipt": f"r-{mid}", "judged": True}))
        return next(m.chat_id for m in link.host.got if m.message_id == mid)

    def held(self, chat):
        """Whether the turn Hermes begins in `chat` is held for the wake setting."""
        self.sessions += 1
        session = f"s{self.sessions}"
        self.sdk.origins[session] = SimpleNamespace(platform="emporia", chat_id=chat, user_id=ALIAS, chat_type="dm",
                                                    thread_id="", user_name="")
        out = self.sdk._run("before_start", self.sdk.ctx(session, "emporia"), SimpleNamespace(
            session_id=session, task_id=session, platform="emporia", sender_id=ALIAS, user_message="words", model="m",
            conversation_history=[], is_first_turn=True, parent_session_id=""))
        said = [v.message for v in out if v is not None and type(v).__name__ == "BlockTurn"]
        assert said in ([], [self.part("sdk_entry").HELD_BY_WAKE])
        return bool(said)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def _later(monkeypatch, seconds):
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + seconds)


def _run(link, call, chat, mid):
    asyncio.run(getattr(link, call)(chat, mid))


def _file(world, home=None):
    return (home or world.home) / "plugin-data" / "emporia" / "admitted-senders.json"


@pytest.mark.parametrize("wait, held", [(1202, False), (6 * 3600, False), (25 * 3600, True)])
def test_a_message_behind_a_long_turn_is_still_taken_for_a_day(world, monkeypatch, wait, held):
    link = world.link()
    chat = world.took(link)
    _run(link, "processing_started", chat, "m1")
    _later(monkeypatch, wait)
    assert world.held(chat) is held


def test_a_message_queued_before_a_restart_is_still_taken(world):
    chat = world.took(world.link())
    world.link()                                             # the adapter Hermes builds after it
    assert not world.held(chat), "replayed: Hermes names no message it is working on"
    assert "words" not in _file(world).read_text()


@pytest.mark.parametrize("mode, dm, challenge", [("open", False, False), ("direct", True, False), ("closed", True, True)])
def test_a_restart_obeys_a_wake_mode_the_person_narrowed(world, mode, dm, challenge):
    first = world.link()
    chats = [world.took(first), world.took(first, "m2", sender="player", frame="challenge", topic="session:s1")]
    world.link(mode)
    assert [world.held(chat) for chat in chats] == [dm, challenge]


def test_a_wake_mode_narrowed_while_it_runs_is_obeyed_at_once(world):
    link = world.link()
    chat = world.took(link)
    _run(link, "processing_started", chat, "m1")
    assert not world.held(chat)
    link._control(json.dumps({"v": 1, "control": "wake", "mode": "closed", "allowed": []}))
    assert world.held(chat)
    link._control(json.dumps({"v": 1, "control": "wake", "mode": "closed", "allowed": ["friend"]}))
    assert not world.held(chat), "a sender the person lists wakes it in every mode"


def test_a_chat_is_not_held_for_good_by_a_message_hermes_never_said_it_was_done_with(world, monkeypatch):
    link = world.link()
    chat = world.took(link)
    _run(link, "processing_started", chat, "m1")
    _later(monkeypatch, 25 * 3600)
    assert world.held(chat), "its own row lapsed"
    link.handed.put(chat, "m2", "friend", "room_message")
    assert not world.held(chat)


def test_a_turn_hermes_starts_in_a_strangers_chat_after_narrowing_is_held(world):
    link = world.link()
    chat = world.took(link)
    _run(link, "processing_started", chat, "m1")
    _run(link, "processing_finished", chat, "m1")
    assert not world.held(chat)
    link.wake_mode = "direct"
    assert world.held(chat)


def test_a_replayed_message_is_judged_though_a_newer_one_came_after_it(world):
    world.took(world.link(), "m1", sender="stranger")
    link = world.link("direct")                                          # the restart, narrowed
    chat = world.took(link, "m2", sender="player", frame="challenge")
    assert world.held(chat), "the stranger's words may be what Hermes replays"


def test_a_merged_turn_is_judged_by_every_message_not_done_with(world):
    world.took(world.link(), "m1", sender="stranger")
    link = world.link("direct")
    chat = world.took(link, "m2", sender="player", frame="challenge")
    _run(link, "processing_started", chat, "m2")                         # a merged message names one id only
    assert world.held(chat)


def test_a_held_turn_is_neither_counted_nor_taken_as_read(world, monkeypatch):
    read = []                                                # what tells the bridge a notice is the agent's
    monkeypatch.setattr(world.part("turn_flight"), "started", read.append)
    link = world.link()
    chat = world.took(link)
    used = lambda: world.part("turn_cap").used(world.home)
    link.wake_mode = "closed"
    assert world.held(chat) and used() == 0 and read == []
    link.wake_mode = "open"
    assert not world.held(chat) and used() == 1 and read == ["words"]


def test_a_held_turn_keeps_no_other_notice_waiting(world):
    link = world.link()
    chat = world.took(link)
    link.wake_mode = "closed"
    assert world.held(chat)
    data = world.part("_common").data_of(world.home)
    assert world.part("turn_flight").live_turns(data) == []


def test_no_row_and_no_link_hold_the_turn(world):
    assert world.held("emporia:alice:never"), "no link"
    link = world.link()
    assert world.held("emporia:alice:never"), "no row"
    chat = world.took(link)
    _run(link, "processing_started", chat, "m1")
    _run(link, "processing_started", chat, "unknown")
    assert world.held(chat), "a message with no row may be in the turn"


def test_a_link_that_ends_never_takes_the_newer_ones_place(world):
    first = world.link()
    chat = world.took(first)
    second = world.link()
    asyncio.run(first.disconnect())
    assert world.part("relay_link").link_for(world.home) is second and not world.held(chat)
    asyncio.run(second.disconnect())
    assert world.held(chat)


def test_two_profiles_in_one_gateway_keep_their_own_wake_mode(world, monkeypatch):
    mine = world.link("open")
    theirs = world.link("closed", home=world.other)
    chat = world.took(mine)
    theirs.handed.put(chat, "m1", "friend", "room_message")             # the same chat and message ids in the other profile
    assert not world.held(chat)
    world.sdk.services.profile_home = world.other
    monkeypatch.setenv("HERMES_HOME", str(world.other))
    assert world.held(chat)


def test_a_notice_the_wake_mode_stops_leaves_no_row(world):
    link = world.link("closed")
    asyncio.run(link._dispatch({"id": "m1", "sender": "friend", "frame_type": "room_message", "topic": "room:r1",
                                "text": "hi", "judged": True}))
    assert link.host.got == [] and not _file(world).exists()


@pytest.mark.parametrize("junk", [
    "", "[]", "{", '{"x": 1}', '{"friend": {"until": 9e12, "frames": ["room_message"]}}', '{"v": 2, "rows": {}}',
    '{"v": 2, "rows": [["c", "m1", "friend", "room_message", 9e18, false]]}',
    '{"v": 2, "rows": [["c", "m1", "friend", "room_message", true, false], ["c", "m1", "friend", "room_message"]]}',
    "[" * 100_000])
def test_a_junk_record_holds_the_turn_and_loses_no_notice(world, junk):
    _file(world).parent.mkdir(parents=True)
    _file(world).write_text(junk)
    link = world.link()
    assert world.held("c")
    assert not world.held(world.took(link))


def test_a_record_that_cannot_be_written_loses_no_notice(world, monkeypatch):
    def no(path):
        raise RuntimeError("no such profile")
    link = world.link()
    with monkeypatch.context() as only_here:                              # the turn's own records are written as ever
        only_here.setattr(world.part("_common"), "make_folder", no)
        chat = world.took(link)
    assert not _file(world).exists() and not world.held(chat)


def test_the_record_keeps_512_rows_and_lets_the_done_ones_go_first(world):
    record = world.link().handed
    now = time.time()
    record.put("c", "open", "stranger", "room_message", now=now - 100)
    for i in range(600):
        record.put("c", f"m{i}", "friend", "room_message", now=now - 50 + i / 100)
        record.finished("c", f"m{i}")
    rows = json.loads(_file(world).read_text())["rows"]
    assert len(rows) == 512 and "open" in [row[1] for row in rows]


# -- a refused turn's notice starts one when it comes again --

def _say(world, chat, text):
    """The turn Hermes runs in `chat` with `text`; whether it was refused."""
    world.sessions += 1
    session = f"s{world.sessions}"
    world.sdk.origins[session] = SimpleNamespace(platform="emporia", chat_id=chat, user_id=ALIAS, chat_type="dm",
                                                 thread_id="", user_name="")
    out = world.sdk._run("before_start", world.sdk.ctx(session, "emporia"), SimpleNamespace(
        session_id=session, task_id=session, platform="emporia", sender_id=ALIAS, user_message=text, model="m",
        conversation_history=[], is_first_turn=True, parent_session_id=""))
    return any(type(v).__name__ == "BlockTurn" for v in out)


def _arrives(link, mid="m1"):
    """The notice comes from the relay (again); the message the host was given for it."""
    asyncio.run(link._dispatch({"id": mid, "sender": "friend", "frame_type": "room_message", "topic": "room:r1",
                                "text": f"words {mid}", "receipt": f"r-{mid}", "judged": True}))
    return link.host.got[-1]


def _ran(link, message):
    asyncio.run(link.processing_started(message.chat_id, message.message_id))


def _done(link, message):
    asyncio.run(link.processing_finished(message.chat_id, message.message_id))


def test_a_refused_turns_notice_comes_again_under_a_new_id(world):
    link = world.link()
    first = _arrives(link)
    assert first.message_id == "m1"
    _ran(link, first)
    link.wake_mode = "closed"
    assert _say(world, first.chat_id, first.text)
    _done(link, first)
    link.wake_mode = "open"
    second = _arrives(link)
    assert second.message_id == "m1~again1"
    _ran(link, second)
    assert not _say(world, second.chat_id, second.text)                  # the same notice to the wake gate
    assert world.part("wake_scope").sender_of(second.chat_id) == "friend"
    _done(link, second)
    assert not link._unstarted._waiting and link.handed.times_refused("m1") == 1


def test_the_new_id_is_kept_across_a_restart(world):
    link = world.link()
    first = _arrives(link)
    link.wake_mode = "closed"
    assert _say(world, first.chat_id, first.text)
    _done(link, first)
    assert _arrives(world.link()).message_id == "m1~again1"


def test_a_turn_replayed_after_a_restart_and_refused_counts_too(world):
    first = _arrives(world.link())
    link = world.link("closed")                                          # the replay comes with no processing signal
    assert _say(world, first.chat_id, first.text)
    link.wake_mode = "open"
    assert _arrives(link).message_id == "m1~again1"


def test_a_message_hermes_never_ran_keeps_its_id(world):
    link = world.link()
    first = _arrives(link)
    _done(link, first)                                  # a paused conversation: finished, no turn asked about it
    assert _arrives(link).message_id == "m1"


def test_an_id_only_the_plugin_writes_is_not_taken_from_the_relay(world):
    link = world.link()
    asyncio.run(link._dispatch({"id": "m1~again1", "sender": "friend", "frame_type": "room_message", "topic": "room:r1",
                                "text": "words", "judged": True}))
    assert link.host.got == []


def test_a_record_from_before_reads_as_never_refused(world):
    path = _file(world)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 2, "rows": [["c", "m1", "friend", "room_message", time.time(), False]]}))
    handed = world.link().handed
    assert handed.times_refused("m1") == 0 and handed.open_in("c") == {"m1"}


def test_a_turn_replayed_after_a_restart_knows_its_one_sender(world, monkeypatch):
    first = _arrives(world.link())
    world.link()
    entry = world.part("sdk_entry")
    monkeypatch.setattr(entry.session_facts, "turn_origin", lambda: "")
    # nothing in memory says who wrote it: the kept record does
    sys.modules[f"{world.sdk.mod.__name__}.wake_scope"]._senders.clear()
    assert entry._sender(first.chat_id) == "friend"
    handed = world.part("relay_link").link_for(world.home).handed
    handed.put(first.chat_id, "m2", "other", "room_message")
    assert entry._sender(first.chat_id) == ""                            # two could be meant
    for mid in ("m1", "m2"):
        handed.finished(first.chat_id, mid)
    assert entry._sender(first.chat_id) == ""                            # a turn of Hermes's own stands for neither


def test_a_refused_turn_whose_message_came_in_parts_counts_too(world):
    link = world.link()
    first = _arrives(link)
    _ran(link, first)
    link.wake_mode = "closed"
    assert _say(world, first.chat_id, [{"type": "text", "text": first.text}])
    _done(link, first)
    link.wake_mode = "open"
    assert _arrives(link).message_id == "m1~again1"


def test_a_turn_hermes_starts_itself_takes_no_sender_from_the_kept_record(world, monkeypatch):
    first = _arrives(world.link())
    world.link()
    entry = world.part("sdk_entry")
    sys.modules[f"{world.sdk.mod.__name__}.wake_scope"]._senders.clear()
    monkeypatch.setattr(entry.session_facts, "turn_origin", lambda: "")
    assert entry._sender(first.chat_id) == "friend"
    monkeypatch.setattr(entry.session_facts, "turn_origin", lambda: "process_notification")
    assert entry._sender(first.chat_id) == ""
