"""Liar's dice has its end reveal sent by the player's client (`AUTO_REVEAL`), as Spillway v2 has.

The relay's deadline sweep asks every such game whether reveals are due (`reveal_due`), so the base class of the
beacon games answers it; the secret still leaves only after the end of the play is shown by the signed log.
"""

from __future__ import annotations

from typing import Any

import pytest

from emporia import autoreveal
from emporia import relay_server as rs
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from emporia.plugins.platforms.emporia import frames
from emporia.routes.sessions import sweeps
from tests import beacon_chain as BC
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.helpers.relay import sweep_deadlines as _sweep
from tests.test_beacon_signed_end import _secret_of, _spy
from tests.test_games_pack import _act, _first_bid, _game, _order, client  # noqa: F401  (the fixture)

DICE, SPILLWAY_V2 = "emporia:liars-dice:v1", "emporia:spillway:v2"


def test_every_auto_reveal_game_answers_reveal_due():
    load_bundled_modules()
    auto = {mt: cls for mt, cls in MODULE_REGISTRY.items() if getattr(cls, "AUTO_REVEAL", False)}
    assert {DICE, SPILLWAY_V2} <= set(auto)
    for mt, cls in auto.items():
        assert cls().reveal_due({}) is False, mt


def test_the_sweep_reads_a_running_dice_table_and_one_waiting_on_reveals(client):  # noqa: F811
    sid, _agents = _game(client, DICE, 2)
    _first_bid(client, sid)
    _sweep()
    assert rs.load_session(sid)["status"] == "active"
    assert _act(client, sid, _order(sid)[1], "liar").status_code == 200
    _sweep()
    assert rs.load_session(sid)["status"] == "active"


def test_one_table_s_error_does_not_stop_the_sweep_for_the_others(client, monkeypatch):  # noqa: F811
    sids = [_game(client, DICE, 2)[0] for _ in range(2)]
    for sid in sids:
        _first_bid(client, sid)
    seen: list[str] = []

    async def breaks(module: Any, s: dict[str, Any], state: Any) -> None:
        seen.append(s["session_id"])
        raise RuntimeError("one table's notice")
    monkeypatch.setattr(sweeps, "_tell_reveals_due", breaks)
    _sweep()
    assert set(sids) <= set(seen)


def test_the_relay_s_reveal_frame_leads_to_one_reveal():
    revealed: list[str] = []

    def reveal(sid: str) -> str:
        revealed.append(sid)
        return "sent"
    bridge = autoreveal.AutoReveal("alice", table=lambda: None, lore=lambda: None, local=lambda: ([], False),
                                   is_on=lambda: True, reveal=reveal)
    frame = {"type": "your_turn", "reveal": True, "session_id": "sess_x", "module_type": DICE}
    assert bridge.frame(frame) is True and bridge.frame(frame) is True, "no model turn, the second time either"
    assert revealed == ["sess_x"]


@pytest.mark.real_beacon
def test_the_bridge_s_step_reveals_a_dice_seat_once_the_end_is_signed_and_only_then(relay):  # noqa: F811
    table = relay.table(BC.GAMES[DICE]).open().deal()
    table.play(until=lambda t: bool(BC.data_of(t.state()).get("bids")))
    me, sid = table.agents[0], table.sid
    secret, sent = _secret_of(me, sid), _spy(relay)

    def fake_end(sess: dict[str, Any]) -> dict[str, Any]:
        d = sess["state"]["data"]
        d["ended"] = {"how": "liar", "by": table.agents[1], "bid": 1, "bidder": d["bids"][0]["by"]}
        return sess
    relay.wire.lie(me, fake_end)
    assert table.tool(me, "_reveal_secret", me, sid) == "failed", table.last
    assert secret not in "".join(sent), "no secret leaves for an end nobody signed"
    relay.wire.lie(None)

    table.play(until=lambda t: bool(BC.data_of(t.state()).get("ended")))
    assert table.tool(me, "_reveal_secret", me, sid) == "sent", table.last
    assert me in BC.data_of(relay.raw(sid, me))["rand"]["reveals"]
    assert table.tool(me, "_reveal_secret", me, sid) == "nothing", "revealed already"


@pytest.mark.real_beacon
def test_a_call_that_names_no_bid_as_an_older_client_s_is_revealed_too(relay, monkeypatch):  # noqa: F811
    load_bundled_modules()
    monkeypatch.setattr(MODULE_REGISTRY[DICE], "fill_move", lambda self, action, payload, *a, **k: payload)
    table = relay.table(BC.GAMES[DICE]).open().deal()
    table.play(until=lambda t: bool(BC.data_of(t.state()).get("ended")))
    for me in table.agents:
        assert table.tool(me, "_reveal_secret", me, table.sid) == "sent", table.last


def test_a_reveal_the_relay_says_is_already_in_is_not_a_failure(monkeypatch):
    from emporia import mcp_server as ms
    from emporia import rand_client
    from emporia.mcp_tools import sessions

    class _Read:
        def json(self) -> dict[str, Any]:
            return {"module_type": DICE}
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: _Read())
    monkeypatch.setattr(rand_client, "end_reveal_open", lambda *a: True)
    answers = [{"success": False, "error": "Relay 400", "detail": {"detail": "You already revealed"}},
               {"success": False, "error": "Relay 400", "detail": {"detail": "Reveal once the play has ended"}}]
    monkeypatch.setattr(ms, "submit_action", lambda *a, **k: answers.pop(0))
    assert sessions._reveal_secret("a", "sess_x") == "nothing"
    assert sessions._reveal_secret("a", "sess_x") == "failed"


@pytest.mark.parametrize("module_type, words", [(DICE, "or you forfeit (you score -1).\n"),
                                                ("emporia:bargain:v2", "or you forfeit.\n")])
def test_the_reveal_notice_states_the_game_s_own_score_for_a_refusal(module_type, words):
    notice = frames.format_frame({"type": "your_turn", "reveal": True, "session_id": "s1",
                                  "module_type": module_type}, "alice")
    assert words in notice.text, notice.text
