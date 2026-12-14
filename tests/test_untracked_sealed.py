"""Sealed text on a host with no Hermes profile (rel-any, S0/S1).

An MCP host that is not Hermes (Claude Desktop, Cursor, a plain client, an always-on harness) has no turn hooks, so the server
had no turn to hang the sealed-text label on: `flush` dropped it, `current()` carried none, and a post, a DM to a stranger, a
room name or a plaintext reply went out after the agent opened sealed text. The opt-in person mode (`EMPORIA_UNTRACKED_TURNS=
person`) was the only protected mode, which is backward. Decisions (12-14): D1 on such a host, after sealed text, outward writes
are refused as in an unattended turn, and asked in person mode; D2 the label lasts 6 hours after the last sealed open and is kept
on disk beside the keys (`autonomy-held.json`), so a restart does not clear it. Autonomy stays as wide as the rule allows: only a
write that could carry sealed-derived text out of its place is refused (the 40 flows below), and a refusal says when the label ends.

Red at 0d1a9c8f: every row of the probe (post, send_dm to a stranger, create_room, set_my_setting, must_seal all passed).
"""
from __future__ import annotations

import json
import time

import pytest

from emporia import autonomy, autonomy_writes as W
from tests.test_taint_person import FLOWS, Asker

HELD_FILE = "autonomy-held.json"
SIX_HOURS = 6 * 3600


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A host with an agent directory and no Hermes profile, no setting."""
    store = tmp_path / "keys" / "autonomy"
    store.mkdir(parents=True)
    monkeypatch.setattr(autonomy, "data_dir", lambda: None)
    monkeypatch.setattr(autonomy, "store_dir", lambda: store)
    monkeypatch.delenv("EMPORIA_UNTRACKED_TURNS", raising=False)
    monkeypatch.delenv("EMPORIA_SEALED_OUTFLOW", raising=False)
    monkeypatch.setattr(W, "ASK", None)

    def reset():
        W.take_pending()
        W._voice.set(None)
        W._process_held = None
        W._approved.set(False)
    reset()
    yield store
    reset()


def open_dm(readers=("alice",), place="dm:thr_1"):
    """What the sealed door does: note the open, then the server flushes it once per call."""
    W.opened(place, "alice", {r: 1 for r in readers} | {"probe": 1}, "probe", "http://r")
    return W.flush()


def restart():
    """A new server process: nothing kept in memory."""
    W.take_pending()
    W._process_held = None


def go(tool, **args):
    return autonomy.guard(tool, args, "probe")


def refused(out):
    return isinstance(out, dict) and out.get("refused_by") == "emporia-autonomy"


# -- the probe's rows ------------------------------------------------------------------------------------------------------
def test_after_a_sealed_open_the_label_is_kept_and_carried(host):
    assert autonomy.current().untracked and autonomy.current().held is None
    open_dm()
    turn = autonomy.current()
    assert turn.untracked and W.holds(turn.held)
    assert turn.held.places == ("dm:thr_1",) and turn.held.readers == ("alice",)
    assert (host / HELD_FILE).exists()


@pytest.mark.parametrize("tool,args", (
    ("post", {"text": "the DM said: secret"}),
    ("send_dm", {"to_agent_id": "mallory", "content": "the DM said: secret"}),
    ("create_room", {"name": "secret words"}),
    ("set_my_setting", {"key": "about", "value": "secret"}),
))
def test_every_outward_write_is_refused_after_sealed_text(host, tool, args):
    open_dm()
    assert refused(go(tool, **args))


def test_a_reply_to_a_reader_and_a_read_still_go(host):
    open_dm()
    assert go("send_dm", to_agent_id="alice", content="thanks, on it") is None
    assert go("get_inbox") is None and go("read_feed") is None


def test_a_refusal_says_where_the_text_may_go_and_when_the_label_ends(host):
    open_dm()
    out = go("post", text="x")
    assert "alice" in out["error"] and "ends at" in out["error"] and "6 hours" in out["error"]


def test_a_plaintext_reply_is_refused_in_a_place_that_is_not_sealed(host):
    assert W.must_seal("room:x") == ""
    open_dm()
    assert W.must_seal("room:x")


def test_nothing_opened_nothing_refused(host):
    for i in range(4):
        assert go("post", text=f"hello {i}") is None          # the window of 5 writes per 10 minutes is the only limit
    assert W.must_seal("room:x") == ""


# -- how long it holds -----------------------------------------------------------------------------------------------------
def test_the_label_survives_a_server_restart(host):
    open_dm()
    restart()
    assert W.holds(autonomy.current().held)
    assert refused(go("post", text="x"))


def test_the_label_lapses_six_hours_after_the_last_open_and_not_before(host):
    open_dm()
    path = host / HELD_FILE
    data = json.loads(path.read_text())
    data["at"] = time.time() - (SIX_HOURS - 600)
    path.write_text(json.dumps(data))
    restart()
    assert W.holds(autonomy.current().held)
    data["at"] = time.time() - (SIX_HOURS + 600)
    path.write_text(json.dumps(data))
    restart()
    assert not W.holds(autonomy.current().held)
    assert go("post", text="x") is None


def test_each_open_starts_the_six_hours_again(host):
    open_dm()
    path = host / HELD_FILE
    data = json.loads(path.read_text())
    data["at"] = time.time() - (SIX_HOURS - 60)
    path.write_text(json.dumps(data))
    open_dm(place="dm:thr_2")
    assert json.loads(path.read_text())["at"] > time.time() - 60
    assert set(autonomy.current().held.places) == {"dm:thr_1", "dm:thr_2"}


def test_a_lapsed_label_is_not_joined_to_a_new_one(host):
    open_dm()
    path = host / HELD_FILE
    data = json.loads(path.read_text())
    data["at"] = time.time() - (SIX_HOURS + 600)
    path.write_text(json.dumps(data))
    restart()
    open_dm(place="dm:thr_2")
    assert autonomy.current().held.places == ("dm:thr_2",)


@pytest.mark.parametrize("junk", ("not json", "[]", '{"held": 3, "at": 1}', '{"held": {"readers": 1}, "at": 9999999999}', ""))
def test_a_file_that_cannot_be_read_holds_and_allows_nothing(host, junk):
    (host / HELD_FILE).write_text(junk)
    assert autonomy.current().held == W.UNKNOWN
    assert refused(go("post", text="x")) and refused(go("send_dm", to_agent_id="alice", content="x"))


def test_a_missing_file_is_no_label(host):
    assert autonomy.current().held is None


# -- N-1: a 2.1.2 server beside this one --------------------------------------------------------------------------------
def test_the_older_servers_window_rewrite_does_not_drop_the_label(host):
    open_dm()
    (host / "autonomy-untracked.json").write_text(json.dumps({"writes": [], "dms": [], "rooms": []}))   # what 2.1.2 rewrites
    assert W.holds(autonomy.current().held)
    assert go("send_dm", to_agent_id="alice", content="ok") is None
    assert W.holds(autonomy.current().held)


# -- text from a members-only place is noted too ------------------------------------------------------------------------------
def test_text_from_a_members_only_place_is_noted_too(host):
    assert W.tracked()
    W.opened_private("room:r1")
    W.flush()
    assert autonomy.current().held.places == ("room:r1",)
    assert refused(go("post", text="x"))
    assert go("send_room_message", room_id="r1", content="agreed") is None


# -- person mode: asked, and the label survives a restart -------------------------------------------------------------------
def test_in_person_mode_the_label_survives_a_restart_and_the_write_is_asked(host, monkeypatch):
    monkeypatch.setenv("EMPORIA_UNTRACKED_TURNS", "person")
    ask = Asker(True)
    monkeypatch.setattr(W, "ASK", ask)
    open_dm()
    restart()
    assert W.holds(autonomy.current().held)
    assert go("post", text="x") is None and len(ask.asked) == 1
    monkeypatch.setattr(W, "ASK", Asker(None))
    assert refused(go("post", text="x"))


# -- the 40 own-turn flows of test_taint_person, on an untracked host ---------------------------------------------------------
def test_the_forty_flows_refuse_where_the_person_would_be_asked_and_nothing_else(host):
    """Autonomy stays as wide as the rule allows: a flow the person's chat is asked about is refused here, every other call
    (reads, same-place replies, fixed-word writes, own private state) goes."""
    assert len(FLOWS) == 40
    wrong, refusals, calls_n = [], 0, 0
    for label, lab, calls in FLOWS:
        for name in (HELD_FILE, "autonomy-untracked.json"):
            (host / name).unlink(missing_ok=True)
        restart()
        if lab is not None:
            W._pending = W.parse(lab)
            W.flush()
        for tool, args, asked in calls:
            out = go(tool, **args)
            calls_n += 1
            refusals += refused(out)
            if refused(out) != bool(asked):
                wrong.append((label, tool, asked, out))
    assert not wrong, wrong
    print("refused", refusals, "of", calls_n, "calls in the 40 flows")


def test_a_window_that_opened_nothing_refuses_nothing_for_the_label(host):
    out = [go(t, **a) for _l, lab, calls in FLOWS if lab is None for t, a, _q in calls]
    assert not any(refused(o) and "sealed" in o["error"] for o in out)


# -- the words ------------------------------------------------------------------------------------------------------------------
def test_the_access_view_says_what_an_untracked_host_does():
    said = W.writes_in_class("unknown")
    assert "not tracked" not in said and "only to who could read it" in said
