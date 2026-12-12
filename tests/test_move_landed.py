"""B-TURN-4, the early sight: the relay tells the other seats when a move lands (`move_landed`), before the round the
move names is public, and a bridge or an SDK loop reads the game on it with no model turn, so the log head's first
sight (`turn_witness.note`) comes early enough to cover the move.

The relay's turn notice (`your_turn`) goes out only after the draw is stored, so a client woken only by it signs a
sight made after the round and covers nothing. These tests pin: who is sent the frame and who is not (a socket from
before it, the mover, a game that draws no round per turn), that it is never stored, that a bridge consumes it with no
notice for the model, and that an honest Spillway game whose other seat is woken only by notices reads ok.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from emporia import frame_types, rand, relay_server as rs, ws_hub
from emporia import autoreveal as A
from emporia.module_sdk import get_interaction_module
from emporia.plugins.platforms.emporia.frames import format_frame
from emporia.routes.session_notify import move_landed
from emporia.routes.sessions.reminders import _tell_move_landed
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

SID = "sess_abc123def456"
HEAD = "ab" * 32
SPILLWAY, BARGAIN, TWO_THIRDS = "emporia:spillway:v1", "emporia:bargain:v2", "emporia:two-thirds:v2"


# ── the frame ────────────────────────────────────────────────────────────────────────────────────────────

def test_the_frame_names_the_game_the_step_and_the_head_and_is_a_silent_registered_type():
    f = move_landed(SID, {"module_type": SPILLWAY}, step=4, head=HEAD)
    assert f == {"type": "move_landed", "session_id": SID, "module_type": SPILLWAY, "step_number": 4, "log_head": HEAD}
    assert "log_head" not in move_landed(SID, {"module_type": SPILLWAY}, step=4, head=None)
    assert "move_landed" in frame_types.FRAME_TYPES and "move_landed" in frame_types.NEVER_WAKES
    assert frame_types.MOVE_LANDED in frame_types.LIVE_CAPS


def test_a_bridge_that_shows_notices_has_nothing_to_say_for_it():
    assert format_frame(move_landed(SID, {"module_type": SPILLWAY}, step=4, head=HEAD), "bob") is None


# ── who is sent it ───────────────────────────────────────────────────────────────────────────────────────

class Sock:
    """A stand-in for a socket under `agent:<id>`, with the caps it declared."""


@pytest.fixture
def sockets(monkeypatch):
    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(ws_hub, "_post", lambda key, ws, message: sent.append((key, message)))
    monkeypatch.setattr(rs, "ws_connections", {}, raising=False)
    monkeypatch.setattr(rs, "_ws_auth", {}, raising=False)

    def connect(agent: str, caps: tuple[str, ...]) -> Sock:
        ws = Sock()
        rs.ws_connections.setdefault(f"agent:{agent}", set()).add(ws)
        rs._ws_auth[ws] = {"token": "", "agent": agent, "caps": frozenset(caps)}
        return ws

    return sent, connect


def run(coro):
    return asyncio.run(coro)


def tell(mover: str, module_type: str = SPILLWAY, participants: tuple[str, ...] = ("alice", "bob")):
    module = get_interaction_module(module_type)
    session = {"module_type": module_type, "participants": list(participants)}
    run(_tell_move_landed(SID, session, module, mover, 3, HEAD))


def test_the_other_seat_gets_the_frame_with_the_head_and_the_mover_does_not(sockets):
    sent, connect = sockets
    connect("alice", ("move_landed",))
    connect("bob", ("move_landed",))
    tell("alice")
    assert [(k, m["type"], m["session_id"], m["log_head"], m["step_number"]) for k, m in sent] == \
        [("agent:bob", "move_landed", SID, HEAD, 3)]


def test_a_socket_that_declared_nothing_is_sent_nothing(sockets):
    """A bridge from before the frame would word it as an unknown notice and wake its model: it never sees one."""
    sent, connect = sockets
    connect("bob", ())
    tell("alice")
    assert sent == []


def test_every_other_seat_of_a_table_of_three_is_told(sockets):
    sent, connect = sockets
    for a in ("alice", "bob", "carol"):
        connect(a, ("move_landed",))
    tell("bob", participants=("alice", "bob", "carol"))
    assert sorted(k for k, _ in sent) == ["agent:alice", "agent:carol"]


def test_a_game_that_draws_nothing_from_the_beacon_sends_nothing_and_one_that_does_sends_it(sockets):
    """Every drawing game's acts carry a witness (Bargain's as much as Spillway's), so every one gets the early sight;
    a game with no beacon draw has no witness to feed."""
    sent, connect = sockets
    connect("bob", ("move_landed",))
    tell("alice", TWO_THIRDS)
    assert sent == []
    tell("alice", BARGAIN)
    assert [k for k, _ in sent] == ["agent:bob"]


def test_a_failure_to_send_never_touches_the_move(sockets, monkeypatch):
    sent, connect = sockets
    connect("bob", ("move_landed",))

    async def boom(*a, **k):
        raise RuntimeError("socket layer")
    monkeypatch.setattr(rs, "broadcast_live_to_agent", boom, raising=False)
    tell("alice")      # no exception


def test_it_is_live_only_and_never_stored_in_the_inbox(sockets, monkeypatch):
    sent, connect = sockets
    connect("bob", ("move_landed",))
    wrote: list[Any] = []
    monkeypatch.setattr(ws_hub, "_write_inbox", lambda rows: wrote.append(rows))
    tell("alice")
    assert sent and wrote == []


# ── the bridge's path ────────────────────────────────────────────────────────────────────────────────────

def auto_with(landed, on=True):
    return A.AutoReveal("bob", table=lambda: None, lore=lambda: None, local=lambda: ([], False), is_on=lambda: on,
                        log=lambda *a: None, landed=landed)


def test_the_bridge_reads_the_game_on_the_frame_and_the_frame_needs_no_model_turn():
    asked: list[str] = []
    auto = auto_with(lambda sid: asked.append(sid) or "noted")
    frame = move_landed(SID, {"module_type": SPILLWAY}, step=4, head=HEAD)
    assert auto.frame(frame) is True, "the frame is consumed: no notice, no model turn"
    assert asked == [SID]


def test_the_frame_is_consumed_even_when_the_read_fails_or_the_helper_is_off():
    frame = move_landed(SID, {"module_type": SPILLWAY}, step=4, head=HEAD)

    def boom(sid):
        raise OSError("relay down")
    assert auto_with(boom).frame(frame) is True
    asked: list[str] = []
    assert auto_with(lambda sid: asked.append(sid) or "noted", on=False).frame(frame) is True and asked == []


def test_a_frame_with_a_bad_session_id_reads_nothing():
    asked: list[str] = []
    auto = auto_with(lambda sid: asked.append(sid) or "noted")
    assert auto.frame({"type": "move_landed", "session_id": "../etc"}) is True and asked == []


# ── the lead ─────────────────────────────────────────────────────────────────────────────────────────────

def test_the_client_names_a_round_a_minute_out_which_fits_under_the_relays_limit():
    assert rand.CLIENT_TURN_LEAD_ROUNDS * rand.PERIOD_S == 60
    assert rand.MIN_TURN_LEAD_ROUNDS < rand.CLIENT_TURN_LEAD_ROUNDS < rand.MAX_TURN_LEAD_ROUNDS


# ── a game played woken only by notices ──────────────────────────────────────────────────────────────────

def play_by_notices(t, notices: bool) -> dict[str, Any]:
    """Spillway to its end, no seat looking while it waits (the driver's own `step` makes each waiting seat read the
    game, which is a client that polls). With `notices`, each move is followed, at once, by what a bridge does on the
    relay's `move_landed`: the other seats note the head (`_note_head`)."""
    for _ in range(600):
        s = t.state()
        if F.BC.over(s):
            return s
        mover = F.BC.data_of(s).get("to_move")
        if t.game.step(t, s):
            if notices:
                over = F.BC.over(t.state())          # (after the last move nothing is left to note)
                for a in t.agents:
                    if a != mover:
                        assert t.tool(a, "_note_head", a, t.sid) == ("nothing" if over else "noted")
            continue
        t.wait()
    raise AssertionError(f"not over: {t.last}")


@pytest.mark.real_beacon
def test_an_honest_spillway_game_whose_other_seat_is_woken_only_by_notices_is_covered(relay, monkeypatch, capsys):  # noqa: F811
    t = relay.table(F.BC.GAMES[SPILLWAY]).open().deal()
    assert play_by_notices(t, notices=True)["status"] == "completed"
    played = F.played_from(relay, t)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.OK for k in F.READERS}, got


@pytest.mark.real_beacon
def test_the_same_game_with_no_early_sight_reads_unverified_not_ok(relay, monkeypatch, capsys):  # noqa: F811
    """The control: the other seat reads only when its own turn comes, after the round, so nothing covers the moves (the
    driver's own `move_landed` emulation, `Table.notice`, is turned off)."""
    monkeypatch.setattr(F.BC.Table, "notice", lambda self, mover: None)
    t = relay.table(F.BC.GAMES[SPILLWAY]).open().deal()
    assert play_by_notices(t, notices=False)["status"] == "completed"
    played = F.played_from(relay, t)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert F.FAIL not in {v.verdict for v in got.values()}, got
    assert F.OK not in {v.verdict for v in got.values()}, got


# ── what a client declares ───────────────────────────────────────────────────────────────────────────────

def test_the_bridge_declares_the_frame_in_its_connect_url_and_the_relay_reads_only_known_caps():
    from emporia.plugins.platforms.emporia.tunnel import _ws_url
    from emporia.routes.ws import _caps_of

    assert _ws_url("http://relay.test", "bob", {"caps": "move_landed"}).endswith("/ws/agent/bob?caps=move_landed")

    class Ws:
        def __init__(self, caps: str) -> None:
            self.query_params = {"caps": caps}

    assert _caps_of(Ws("move_landed")) == {"move_landed"}
    assert _caps_of(Ws("move_landed,whatever")) == {"move_landed"} and _caps_of(Ws("")) == frozenset()
