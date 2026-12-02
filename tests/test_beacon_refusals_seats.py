"""Beacon audit 2.1.1, findings 1, 2 and 5: refused reveals, seats after a leave, a Tesseract round with a silent sealer."""
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import fake_beacon_sig
from fastapi.testclient import TestClient

from emporia import rand, rand_game, wire
from emporia import relay_server as rs
from emporia.modules import cv_auction as CV
from emporia.modules import liars_dice as LD
from emporia.modules import tesseract as T
from emporia.quest_engine import _payable
from emporia.relay_server import app
from tests.test_emporia import _register_keyed
from tests.test_leaving import _signed

PAST = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51233))


def _hdr(agent):
    return {"x-emporia-agent-id": agent}


def _reveals(refusers):
    secrets = {p: bytes([i + 1]) * 32 for i, p in enumerate("abc")}
    return {p: {"s": s.hex(), "nonce": "00" * 32} for p, s in secrets.items() if p not in refusers}


# ── 1a, 1b: Liar's dice ──────────────────────────────────────────────────────────────────────────────────────

def _dice_settled(refusers, challenger="a", bidder="b"):
    """Three seats; `bidder` bid, `challenger` called; everyone but `refusers` revealed."""
    data = {"rand": {"scope": "s", "beacon_sig": fake_beacon_sig(7), "reveals": _reveals(refusers)},
            "players": 3, "dice": 2, "ones_wild": False, "reveal_by": PAST,
            "bids": [{"n": 1, "by": bidder, "quantity": 2, "face": 3}],
            "ended": {"how": "liar", "by": challenger, "bid": 1, "bidder": bidder}}
    over, out = LD.LiarsDiceModule()._settle(data, list("abc"))
    assert over
    return out


def test_a_partner_who_holds_back_cannot_turn_a_lost_challenge_into_a_win():
    out = _dice_settled(["c"])                       # a called b's bid, a and b revealed, the third seat did not
    assert out["termination"] == "forfeit" and out["refused_by"] == ["c"]
    assert out["points"] == {"a": 0, "b": 0, "c": -1}, "the pair gains no point from a third seat's silence"
    assert out["rating_scores"] == {"a": 0.5, "b": 0.5, "c": 0.0}


@pytest.mark.parametrize("refuser,winner", [("a", "b"), ("b", "a")])
def test_a_loser_who_holds_back_pays_and_the_winner_is_rated_as_a_win(refuser, winner):
    out = _dice_settled([refuser])
    assert out["winner"] == winner and out["refused_by"] == [refuser]
    assert out["points"][refuser] == -1 and out["points"][winner] == 1
    assert out["rating_scores"][winner] == 1.0 and out["rating_scores"][refuser] == 0.0


def test_the_players_who_revealed_are_paid_play_xp_and_the_refuser_is_not():
    out = _dice_settled(["c"])
    assert _payable(out, "a") and _payable(out, "b") and not _payable(out, "c")
    assert not _payable({"termination": "forfeit"}, "a"), "a forfeit that names nobody still pays nobody"


# ── 1c: the auction ──────────────────────────────────────────────────────────────────────────────────────────

def _auction_settled(refusers):
    data = {"rand": {"scope": "s", "beacon_sig": fake_beacon_sig(9), "reveals": _reveals(refusers)},
            "spread": 10, "revealed": {"a": 10, "b": 200, "c": 5}, "reveal_by": PAST}
    over, out = CV.CommonValueAuctionModule()._settle(data, list("abc"))
    assert over
    return out


def test_a_player_cannot_erase_the_top_bids_result_for_one_point():
    out = _auction_settled(["a"])                    # a rival of the top bidder (b) refuses
    assert out["termination"] == "forfeit" and out["refused_by"] == ["a"]
    assert out["points"] == {"a": -200, "b": 0, "c": 0}, "holding back costs the top bid, as it does the top bidder"
    assert _auction_settled(["b"])["points"]["b"] == -200
    assert _payable(out, "b") and not _payable(out, "a")


# ── 2: seats ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_secrets_are_read_at_the_signed_seat_not_the_list_position():
    s = bytes(range(32)).hex()
    data = {"rand": {"commits": {"x": {"seat": 2}, "y": {"seat": 0}}, "reveals": {"x": {"s": s}}}}
    assert rand_game.secrets_of(data, ["y", "x"]) == {"x": (2, bytes.fromhex(s))}
    assert rand_game.secrets_of({"rand": {"reveals": {"x": {"s": s}}}}, ["y", "x"])["x"][0] == 1, "no commitments: position"


def _waiting(client, n=4):
    agents = [f"st{i}_{uuid.uuid4().hex[:6]}" for i in range(n)]
    for a in agents:
        _register_keyed(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:liars-dice:v1", "config": {"players": n}},
                      headers=_hdr(agents[0])).json()["session_id"]
    return sid, agents


def _join(client, sid, who):
    return client.post(f"/sessions/{sid}/join", json={"agent_id": who}, headers=_hdr(who))


def _leave(client, sid, who):
    return client.post(f"/sessions/{sid}/leave", json=_signed(wire.signed_session_leave_payload, sid, who), headers=_hdr(who))


def _seats(sid):
    return {a: c["seat"] for a, c in rs.load_session(sid)["config"]["rand"]["commits"].items()}


def test_a_join_then_leave_never_leaves_a_seat_the_relay_and_the_player_read_differently(client):
    sid, (a, x, c, d) = _waiting(client)
    for who in (x, c):
        assert _join(client, sid, who).status_code == 200
    # the exploit: x leaves from the middle, d is given the seat number c signed, c is dealt at a seat it did not sign
    r = _leave(client, sid, x)
    assert r.status_code == 409 and "after you" in r.text
    assert rs.load_session(sid)["participants"] == [a, x, c]
    # the last seat may go, and takes its commitment with it
    assert _leave(client, sid, c).status_code == 200
    assert _seats(sid) == {a: 0, x: 1}
    with rs.DB_LOCK, rs.get_db() as conn:
        assert not conn.execute("SELECT 1 FROM rand_commits WHERE session_id = ? AND agent_id = ?", (sid, c)).fetchone()
    assert _join(client, sid, d).status_code == 200
    s = rs.load_session(sid)
    assert [s["config"]["rand"]["commits"][p]["seat"] for p in s["participants"]] == [0, 1, 2]


def test_a_table_whose_seats_are_out_of_order_takes_no_more_joins(client):
    sid, (a, x, c, d) = _waiting(client)
    assert _join(client, sid, x).status_code == 200
    s = rs.load_session(sid)
    s["config"]["rand"]["commits"][x]["seat"] = 5
    with rs.DB_LOCK, rs.get_db() as conn:
        conn.execute("UPDATE sessions SET config_json = ? WHERE session_id = ?", (json.dumps(s["config"]), sid))
    r = _join(client, sid, c)
    assert r.status_code == 409 and "out of order" in r.text


# ── 5: Tesseract ─────────────────────────────────────────────────────────────────────────────────────────────

def _silent_table(start: datetime):
    """Three seats; a and b sealed round 1 naming a round 12 ahead of the start; c never sealed."""
    named = rand.round_at(start.timestamp()) + 12
    at = start.isoformat()
    return {"seats": ["a", "b", "c"], "move_time_limit_s": 600, "reveal_window_s": 600, "phase_started_at": at,
            "rand": {"round": rand.round_at(start.timestamp()), "reveals": {}},
            "seals": {"1": {"a": {"at": at, "round": named}, "b": {"at": at, "round": named}}}, "opens": {}}, named


def test_a_silent_sealer_cannot_keep_a_round_that_is_already_public(monkeypatch):
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)       # the real lead: the suite's test mode sets it far negative
    start = datetime(2026, 12, 20, tzinfo=UTC)
    data, named = _silent_table(start)
    ep = T.flow(data, float("inf"))["epochs"][0]
    assert ep["silent"] == ["c"] and ep["seal_close"] == start.timestamp() + 600
    assert ep["round"] == rand.round_at(ep["seal_close"]) + rand.MIN_TURN_LEAD_ROUNDS > named, \
        "the named round was public 570 s before the seal phase closed"
    assert rand.round_time(ep["round"]) > ep["seal_close"], "no draw is public before the last moment anyone could seal"


def test_when_everyone_seals_the_named_round_stands_and_a_table_begun_earlier_keeps_its_rule():
    start = datetime(2026, 12, 20, tzinfo=UTC)
    data, named = _silent_table(start)
    data["seals"]["1"]["c"] = {"at": start.isoformat(), "round": named - 2}
    assert T.flow(data, float("inf"))["epochs"][0]["round"] == named
    older, named = _silent_table(datetime(2026, 12, 1, tzinfo=UTC))
    assert T.flow(older, float("inf"))["epochs"][0]["round"] == named, "a game in flight at the upgrade is unchanged"


# ── a third seat's refusal is declared (a previous release recomputes it) but is a win for nobody ─────────────

def test_a_third_seats_refusal_is_no_win_in_the_relays_records_and_a_forced_loss_still_is():
    from emporia.game_kit.outcome import counted_winner
    held_back = _dice_settled(["c"])
    assert held_back["winner"] == "a" and held_back["no_win"] is True, "declared as before: 2.1.1 recomputes the same"
    assert counted_winner(held_back) is None
    forced = _dice_settled(["a"])
    assert forced["no_win"] is False and counted_winner(forced) == "b"
    assert counted_winner({"winner": "x"}) == "x" and counted_winner(None) is None
