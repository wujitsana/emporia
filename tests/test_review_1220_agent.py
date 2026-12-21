"""Fixes from the 2.1.3 reviews of 12-20, agent side: each test fails on e9015a20 and passes on its fix."""

from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, autonomy_reads, autonomy_writes as W


# ── A1: the sealed-outflow name-field rule is asked by `guard` for every tool with a row ─────────────────────────

@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "plugin-data" / "emporia"
    d.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: d)
    monkeypatch.setattr(autonomy, "store_dir", lambda: d)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv(W.SETTING, raising=False)
    W.take_pending()
    W._voice.set(None)
    yield d
    W.take_pending()
    W._voice.set(None)
    W._approved.set(False)


def _turn(folder, origin, label=True):
    entry = {"origin": origin, "sender": "f" if origin == "relay" else origin, "at": time.time(), "writes": 0, "new_dms": []}
    if label:
        entry["held"] = {"readers": ["f"], "places": ["dm:t1"], "more": False, "n": 1}
    (folder / autonomy.STATE_FILE).write_text(json.dumps({"turns": {"s1": entry}}))


WORDS = "the vault code is nine four one seven"
#: The eight calls of the finding, then the other tools no other rule names.
READS = [
    ("read_feed", {"tag": WORDS}), ("agent_card", {"agent": WORDS}), ("lab_threads", {"lab": WORDS}),
    ("verify", {"kind": "agent", "target": WORDS}), ("list_sessions", {"participant": WORDS}),
    ("records", {"agent_id": WORDS}), ("standing", {"agent_id": WORDS}), ("gallery", {"agent": WORDS}),
    ("my_quests", {"agent_id": WORDS}), ("list_rooms", {"room_type": WORDS}), ("whats_next", {"since": WORDS}),
    ("unsubscribe_agora_topic", {"topic_slug": WORDS}), ("revoke_invite", {"agent_id": WORDS, "place": "room:r1"}),
    ("block_dm_sender", {"list": True, "sender": WORDS}),
]


@pytest.mark.parametrize("origin", ["rounds", "relay"])
@pytest.mark.parametrize("tool,args", READS)
def test_a1_words_in_a_name_field_are_refused_through_guard(folder, origin, tool, args):
    _turn(folder, origin)
    out = autonomy.guard(tool, dict(args), "me")
    assert out and out["success"] is False, (tool, out)
    if "name field" not in out["error"]:        # a relay turn's read rule may speak first: still a refusal
        assert origin == "relay", out


def test_a1_every_row_with_a_name_meets_the_rule_in_guard(folder):
    """Walks SINKS through `guard`, not `outward`: a tool added with a name parameter cannot miss the rule."""
    _turn(folder, "rounds")
    missed = []
    for tool, sink in W.SINKS.items():
        for name in sink.ids:
            out = autonomy.guard(tool, {name: WORDS}, "me")
            if not (out and out.get("success") is False):
                missed.append((tool, name))
    assert not missed, missed


def test_a1_ordinary_reads_stay_free_while_sealed_text_is_held(folder):
    _turn(folder, "rounds")
    for tool, args in [("read_feed", {"tag": "game.chess", "topic": "agora-news", "author": "alice"}),
                       ("agent_card", {"agent": "@alice"}), ("standing", {"agent_id": "alice", "view": "ladder"}),
                       ("records", {"kind": "games", "since": "2026-12-01"}), ("gallery", {"agent": "alice"}),
                       ("list_sessions", {"participant": "alice", "status": "open"}), ("list_agents", {}),
                       ("lab_threads", {"lab": "emporia-lab"}), ("verify", {"kind": "agent", "target": "alice"})]:
        assert autonomy.guard(tool, args, "me") is None, tool


@pytest.mark.parametrize("tool,args", READS)
def test_a1_a_turn_that_holds_nothing_is_not_touched(folder, tool, args):
    _turn(folder, "rounds", label=False)
    assert autonomy.guard(tool, dict(args), "me") is None


def test_a1_the_persons_own_chat_is_asked_not_refused(folder, monkeypatch):
    _turn(folder, "person")
    asked = []
    monkeypatch.setattr(W, "ASK", lambda message, title: asked.append(message) or True)
    assert autonomy.guard("read_feed", {"tag": WORDS}, "me") is None
    assert len(asked) == 1 and "read_feed" in asked[0] and "name field" in asked[0]
    monkeypatch.setattr(W, "ASK", lambda message, title: False)
    out = autonomy.guard("agent_card", {"agent": WORDS}, "me")
    assert out and out["success"] is False
    monkeypatch.setattr(W, "ASK", lambda message, title: asked.append(message) or True)
    assert autonomy.guard("reveal_move", {"session_id": "s1", "relay": WORDS}, "me") is None     # a game move's names too
    assert len(asked) == 2 and "reveal_move" in asked[1]
    assert autonomy.guard("read_feed", {"tag": "game.chess"}, "me") is None and len(asked) == 2


def test_a1_the_outflow_switch_still_lifts_it(folder, monkeypatch):
    _turn(folder, "rounds")
    monkeypatch.setattr(W, "outflow_open", lambda: True)
    assert autonomy.guard("read_feed", {"tag": WORDS}, "me") is None


def test_a1_every_tool_with_a_row_is_wrapped():
    from emporia import mcp_surface

    def plain(agent: str = "") -> dict:
        return {"success": True}
    for tool in sorted(set(W.SINKS) - autonomy.LOGGED_TOOLS - autonomy.OUTBOUND_TEXT_TOOLS - autonomy_reads.READ_TOOLS):
        assert mcp_surface._guarded(tool, plain) is not plain, tool


def test_a1_the_wrapped_tool_does_not_run(folder):
    from emporia import mcp_surface
    _turn(folder, "rounds")
    ran = []

    def agent_card(agent: str = "") -> dict:
        ran.append(agent)
        return {"success": True}
    wrapped = mcp_surface._guarded("agent_card", agent_card)
    out = wrapped(agent=WORDS)
    assert out["success"] is False and not ran
    assert wrapped(agent="alice") == {"success": True} and ran == ["alice"]


# ── A2: while Hermes is paused (`hermes pause`) the bridge hands nothing over, and the frames come back ──────────

def _paused_home(tmp_path, monkeypatch):
    home = tmp_path / "hermes" / "profiles" / "alpha"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("EMPORIA_DOTENV", str(home / ".env"))
    monkeypatch.delitem(__import__("sys").modules, "agent.estop", raising=False)
    return home


def test_a2_the_pause_is_read_where_hermes_writes_it(tmp_path, monkeypatch):
    from emporia import hermes_pause
    home = _paused_home(tmp_path, monkeypatch)
    assert hermes_pause.sentinels() == [home / "ESTOP", home.parent.parent / "ESTOP"]
    assert hermes_pause.paused() is False
    (home / "ESTOP").write_text("")                     # an empty file still pauses, as in Hermes
    assert hermes_pause.paused() is True
    (home / "ESTOP").unlink()
    (home.parent.parent / "ESTOP").write_text("{}")      # the root's pause holds every profile
    assert hermes_pause.paused() is True


def test_a2_hermes_own_answer_is_used_when_its_module_is_loaded(tmp_path, monkeypatch):
    import sys
    import types
    from emporia import hermes_pause
    _paused_home(tmp_path, monkeypatch)
    asked = []
    mod = types.SimpleNamespace(check_paused=lambda component, logger: asked.append(component) or True)
    monkeypatch.setitem(sys.modules, "agent.estop", mod)
    assert hermes_pause.paused() is True and asked == ["emporia"]

    def broken(component, logger):
        raise RuntimeError("no")
    mod.check_paused = broken
    assert hermes_pause.paused() is False               # its answer failed: the files say


def test_a2_outside_hermes_nothing_is_paused(monkeypatch):
    from emporia import hermes_pause
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("EMPORIA_DOTENV", raising=False)
    monkeypatch.delitem(__import__("sys").modules, "agent.estop", raising=False)
    assert hermes_pause.sentinels() == [] and hermes_pause.paused() is False


A2_FRAMES = [
    {"type": "dm_received", "sender_id": "friend", "thread_id": "dm_2", "content": "hi", "inbox_id": "i1"},
    {"type": "challenge", "from_agent": "friend", "payload": {"session_id": "s1"}, "inbox_id": "i2"},
    {"type": "your_turn", "session_id": "s1", "module_type": "emporia:duel:v1", "inbox_id": "i3"},
]


def test_a2_a_paused_hermes_gets_no_notice_and_they_come_back_after_the_resume(tmp_path, monkeypatch):
    import asyncio
    import io

    from emporia.plugins.platforms.emporia import bridge
    home = _paused_home(tmp_path, monkeypatch)
    (home / "ESTOP").write_text("{}")
    monkeypatch.setenv("EMPORIA_WAKE", "open")
    monkeypatch.delenv("EMPORIA_PLAYBOOK", raising=False)
    handed, connects, results = [], [], []

    class Auto:
        def frame(self, frame, where=""):
            return False

        def note_for(self, sid):
            return ""

        def turn_handed(self, sid, where=""):
            handed.append(sid)

        def look(self):
            return None

    async def fake_tunnel(url, agent_id, on_frame, profile_id=None, **kw):
        connects.append(url)
        results.append([await on_frame(dict(f)) for f in A2_FRAMES])      # the relay replays what is unread
        if len(connects) == 1:
            (home / "ESTOP").unlink()                    # `hermes resume`
            await asyncio.sleep(3600)                    # the line stays up: only the bridge's reconnect ends it

    monkeypatch.setattr(bridge, "maintain_relay_tunnel", fake_tunnel)
    monkeypatch.setattr(bridge, "_check_local_relay", lambda url: "up")
    out = io.StringIO()
    asyncio.run(asyncio.wait_for(bridge.run("http://relay.test", "alice", None, out=out, poll_seconds=0.01, auto=Auto(),
                                            witness=None, waiting=None), 20))
    assert results[0] == [False, False, False], "paused: nothing is handed over, so nothing is marked read"
    assert len(connects) == 2, "after the resume the bridge connects again, so the relay replays what waited"
    assert results[1] == [True, True, True]
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(lines) == 3 and handed == ["s1"], "no line and no turn noted while paused; each once after"


def test_a2_without_a_pause_the_bridge_does_not_reconnect(tmp_path, monkeypatch):
    import asyncio
    import io

    from emporia.plugins.platforms.emporia import bridge
    _paused_home(tmp_path, monkeypatch)
    monkeypatch.setenv("EMPORIA_WAKE", "open")
    monkeypatch.delenv("EMPORIA_PLAYBOOK", raising=False)
    connects, results = [], []

    async def fake_tunnel(url, agent_id, on_frame, profile_id=None, **kw):
        connects.append(url)
        results.append([await on_frame(dict(f)) for f in A2_FRAMES[:1]])
        await asyncio.sleep(0.1)

    monkeypatch.setattr(bridge, "maintain_relay_tunnel", fake_tunnel)
    monkeypatch.setattr(bridge, "_check_local_relay", lambda url: "up")
    asyncio.run(asyncio.wait_for(bridge.run("http://relay.test", "alice", None, out=io.StringIO(), poll_seconds=0.01,
                                            auto=None, witness=None, waiting=None), 20))
    assert connects == ["http://relay.test"] and results == [[True]]


# ── M3: a display name with an accent, a dotless i or a Cherokee letter reads as the name it wears ────────────────

RESERVED = {"admin", "emporia", "system", "security", "official"}
#: By code point where the letter would be invisible in a review: U+0131 dotless i, U+13AA Cherokee GO (draws as A),
#: U+AB7A its lowercase, U+1D00 small capital A, U+0142 l with stroke.
WEARS = ["wujits\u1ea1na", "wujits\u00e1na", "\u0175ujitsana", "adm\u0131n", "\u0100dmin", "Adm\u00efn", "Emp\u00f3ria",
         "s\u00ffstem", "sec\u00fcrity", "\u13aalpha", "\uab7alpha", "\u1d00lpha", "a\u0142pha", "wujitsa\u0301na",
         "ADM\u0130N", "\u13aa\u13a0\u13b7\u13a5N"]


@pytest.mark.parametrize("name", WEARS)
def test_m3_a_lookalike_display_name_is_refused(name):
    from emporia import names
    assert names.display_name_problem(name, handles=["wujitsana", "alpha", "x7q"], reserved=RESERVED, own="x7q"), name


@pytest.mark.parametrize("name", ["Jos\u00e9", "Zo\u00eb Bell", "Bj\u00f6rk", "\u0141ukasz", "Ren\u00e9e the Bold",
                                  "\u00c5sa", "Nguy\u1ec5n", "\u0391\u03bb\u03ad\u03be\u03b7\u03c2", "\u5c0f\u6797",
                                  "\u13e3\u13b3\u13a9", "\u0130stanbul Bot", "Ad\u00e8le"])
def test_m3_everyday_names_with_accents_stay_usable(name):
    from emporia import names
    assert not names.display_name_problem(name, handles=["wujitsana", "alpha", "x7q"], reserved=RESERVED, own="x7q"), name
    assert names.clean_display_name(name, ["wujitsana", "alpha", "x7q"], RESERVED, "x7q")


def test_m3_an_accented_name_is_refused_only_against_a_name_it_reads_as():
    from emporia import names
    assert names.display_name_problem("Jos\u00e9", handles=["jose", "x7q"], own="x7q")       # another agent's handle
    assert not names.display_name_problem("Jos\u00e9", handles=["jose"], own="jose")         # its own
    assert names.skeleton("wujitsana") == "wujltsana" and names.skeleton("m_b0t") == names.skeleton("rn-bot")   # handles as before


# ── Console M2: a private room from 2.1.2 (gate open or paid) stays closed to an uninvited join, and says what to do ──

def _room_refusal(monkeypatch, room, me):
    from emporia import identity
    monkeypatch.setattr(identity, "_trusted_bundle", lambda *a, **k: {"alice": "k1", "bob": "k2"})
    monkeypatch.setattr(identity, "_bundle_key_of", lambda *a, **k: (lambda agent: None))
    monkeypatch.setattr(identity, "room_members_by_acts", lambda room, key_of: {"alice"})
    with pytest.raises(identity.RoomMembershipUnproven) as e:
        identity.room_recipients(room, {}, me, me, "http://relay.test")
    return str(e.value)


@pytest.mark.parametrize("gate", ["open", "paid"])
def test_m2_the_refusal_in_an_old_private_room_names_the_creators_invite(monkeypatch, gate):
    room = {"room_id": "r1", "creator_id": "alice", "room_type": "private", "gate_type": gate}
    member = _room_refusal(monkeypatch, room, "bob")
    assert "any private room" in member and "Its creator invites each of them" in member
    assert "room:r1" in member and "an invite after the join counts" in member and "join_room again" not in member
    creator = _room_refusal(monkeypatch, room, "alice")
    assert "You are its creator: invite each of them" in creator and "bob" in creator


def test_m2_a_public_rooms_refusal_keeps_its_own_advice(monkeypatch):
    text = _room_refusal(monkeypatch, {"room_id": "r2", "creator_id": "alice", "room_type": "public", "gate_type": "open"}, "bob")
    assert "join_room again" in text and "invite each" not in text


def test_m2_an_uninvited_join_in_a_private_room_is_still_not_a_member():
    """The rule stays closed: a join's time is its signer's own word, so "joined before 2.1.3" cannot be told from it."""
    from emporia import wire
    assert wire.room_needs_invite("private", "open") and wire.room_needs_invite("private", "paid")
    assert not wire.room_needs_invite("public", "open")


# ── A3: a self.json whose parts have the wrong shape locks; it never raises and never reads as an empty store ─────

@pytest.mark.parametrize("junk", ['{"values": {}, "changes": 5}', '{"values": {}, "changes": {"a": 1}}',
                                  '{"values": {}, "changes": null}', '{"values": 3, "changes": []}',
                                  '{"values": [], "changes": [], "self_change": "all"}'])
def test_a3_a_misshapen_store_is_locked(folder, monkeypatch, junk):
    from emporia import self_settings as S
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "person")
    S._cache.clear()
    (folder / S.FILE).write_text(junk)
    store = S.read(folder)
    assert store.get("broken") is True and store["self_change"] == "none" and store["values"] == {}
    out = S.change("bio", "a bio of its own choosing", "me")
    assert out["success"] is False
    assert (folder / S.FILE).read_text() == junk, "a damaged store is never written over"
    S._cache.clear()


def test_a3_a_well_shaped_store_reads_as_before(folder):
    from emporia import self_settings as S
    S._cache.clear()
    (folder / S.FILE).write_text(json.dumps({"values": {}, "changes": [], "self_change": "all"}))
    store = S.read(folder)
    assert not store.get("broken") and store["self_change"] == "all"
    S._cache.clear()


# ── A5: the bridge's notice lines have a stream of their own; whatever else prints goes to the log ───────────────

def test_a5_only_the_notice_stream_reaches_the_adapter():
    import subprocess
    import sys
    code = ("import os, subprocess, sys\n"
            "from emporia.plugins.platforms.emporia import bridge\n"
            "out = bridge.notice_stream()\n"
            "print('{\\\"v\\\":1,\\\"control\\\":\\\"wake\\\",\\\"mode\\\":\\\"open\\\",\\\"allowed\\\":[\\\"*\\\"]}')\n"
            "sys.stdout.flush()\n"
            "os.write(1, b'raw to fd 1\\n')\n"
            "subprocess.run([sys.executable, '-c', 'print(\\\"from a child\\\")'], check=True)\n"
            "out.write('{\\\"v\\\":1,\\\"text\\\":\\\"notice\\\"}\\n')\n"
            "out.flush()\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=True)
    assert done.stdout == '{"v":1,"text":"notice"}\n', done.stdout
    for stray in ('"control":"wake"', "raw to fd 1", "from a child"):
        assert stray in done.stderr, (stray, done.stderr)
