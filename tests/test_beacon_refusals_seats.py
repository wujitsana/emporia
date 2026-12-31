"""Beacon audit 2.1.1, findings 1, 2 and 5: refused reveals, seats after a leave, a Tesseract round with a silent sealer.

Under the real round rules on the test beacon (`tests/beacon_chain.py`): a settled game holds the chain's true
signature of its round, and the shim's commitments name a round a relay takes."""
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from emporia import rand, rand_game, wire
from emporia import relay_server as rs
from emporia.modules import cv_auction as CV
from emporia.modules import liars_dice as LD
from emporia.modules import tesseract as T
from emporia.quest_engine import _payable
from emporia.relay_server import app
from emporia import relay_state
from tests.emporia_helpers import _register_keyed
from tests.test_leaving import _signed
from tests.helpers.http import agent_header as _hdr
from tests.helpers.http import join_session as _join
from tests.helpers.relay import true_beacon_sig as _sig

PAST = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()

pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 51233))


def _reveals(refusers):
    secrets = {p: bytes([i + 1]) * 32 for i, p in enumerate("abc")}
    return {p: {"s": s.hex(), "nonce": "00" * 32} for p, s in secrets.items() if p not in refusers}


# ── 1a, 1b: Liar's dice ──────────────────────────────────────────────────────────────────────────────────────

#: A table whose players did not all sign the `withhold-v2` marker, and one whose players all did (the relay states it
#: in the metadata, and a verifier fails a record whose stored value is not what the signed claims say).
OLD_TABLE = {}
NEW_TABLE = {"withhold_v2": True}


def _dice_settled(refusers, challenger="a", bidder="b", metadata=OLD_TABLE):
    """Three seats; `bidder` bid, `challenger` called; everyone but `refusers` revealed. A table that started before
    the new-rule marker unless `metadata` says otherwise."""
    data = {"rand": {"scope": "s", "beacon_sig": _sig(7), "reveals": _reveals(refusers)},
            "players": 3, "dice": 2, "ones_wild": False, "reveal_by": PAST,
            "bids": [{"n": 1, "by": bidder, "quantity": 2, "face": 3}],
            "ended": {"how": "liar", "by": challenger, "bid": 1, "bidder": bidder}}
    over, out = LD.LiarsDiceModule()._settle(data, list("abc"), metadata)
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
    data = {"rand": {"scope": "s", "beacon_sig": _sig(9), "reveals": _reveals(refusers)},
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


def test_the_rules_an_agent_reads_name_the_numbers_a_scored_refusal_gives():
    """Golden: each RULES sentence about a refused reveal is checked against a refusal the module scores."""
    dice, auction = (" ".join(m.RULES.split()) for m in (LD.LiarsDiceModule, CV.CommonValueAuctionModule))
    pair, third = _dice_settled(["a"]), _dice_settled(["c"], metadata=NEW_TABLE)
    assert pair["points"] == {"a": -1, "b": 1, "c": 0} and "each refuser scores -1" in dice
    assert third["points"] == {"a": -1, "b": -1, "c": -1} and third["no_win"] is True      # B-WITHHOLD-2
    assert "if only a third seat refused, a bid the revealed dice already make true stands" in dice
    low = _auction_settled(["a"])                    # the top bid is 200
    assert low["points"]["a"] == -200 and "every refuser scores minus the top bid (at least -1)" in auction
    zero = CV.CommonValueAuctionModule()._settle(
        {"rand": {"scope": "s", "beacon_sig": _sig(9), "reveals": _reveals(["a"])}, "spread": 10,
         "revealed": {"a": 0, "b": 0, "c": 0}, "reveal_by": PAST}, list("abc"))[1]
    assert zero["points"]["a"] == -1, "at least -1 when the top bid is 0"
    for text in (dice, auction):
        assert "last seat first" in text and "3 seconds" in text


# ── 2: seats ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_secrets_are_read_at_the_signed_seat_not_the_list_position():
    s = bytes(range(32)).hex()
    data = {"rand": {"commits": {"x": {"seat": 2}, "y": {"seat": 0}}, "reveals": {"x": {"s": s}}}}
    assert rand_game.secrets_of(data, ["y", "x"]) == {"x": (2, bytes.fromhex(s))}
    assert rand_game.secrets_of({"rand": {"reveals": {"x": {"s": s}}}}, ["y", "x"])["x"][0] == 1, "no commitments: position"


def _waiting(client, n=4):
    agents = [f"seat{i}_{uuid.uuid4().hex[:6]}" for i in range(n)]      # not "st": st3_4af54f reads as "staff"
    for a in agents:
        _register_keyed(client, a)
    sid = client.post("/sessions", json={"module_type": "emporia:liars-dice:v1", "config": {"players": n}},
                      headers=_hdr(agents[0])).json()["session_id"]
    return sid, agents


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
    # the last seat may go, and takes its commitment off the table: the signed row is kept, marked (D6, schema 70)
    assert _leave(client, sid, c).status_code == 200
    assert _seats(sid) == {a: 0, x: 1}
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
        row = conn.execute("SELECT left_at FROM rand_commits WHERE session_id = ? AND agent_id = ?", (sid, c)).fetchone()
        assert row is not None and row["left_at"], "the commitment survives the leave, marked"
    assert _join(client, sid, d).status_code == 200
    s = rs.load_session(sid)
    assert [s["config"]["rand"]["commits"][p]["seat"] for p in s["participants"]] == [0, 1, 2]


def test_a_table_whose_seats_are_out_of_order_takes_no_more_joins(client):
    sid, (a, x, c, d) = _waiting(client)
    assert _join(client, sid, x).status_code == 200
    s = rs.load_session(sid)
    s["config"]["rand"]["commits"][x]["seat"] = 5
    with relay_state.DB_LOCK, relay_state.get_db() as conn:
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


def _flagged(data):
    """The table as the relay that started it states it: `state.metadata["seal_round"]`, read with the data."""
    return rand_game.ruled(data, {"seal_round": rand_game.SEAL_ROUND_DEADLINE})


def test_a_flagged_table_with_a_silent_sealer_takes_the_deadline_round():
    start = datetime(2026, 12, 20, tzinfo=UTC)
    data, named = _silent_table(start)
    ep = T.flow(_flagged(data), float("inf"))["epochs"][0]
    assert ep["silent"] == ["c"] and ep["seal_close"] == start.timestamp() + 600
    assert ep["round"] == rand.round_at(ep["seal_close"]) + rand.MIN_TURN_LEAD_ROUNDS > named, \
        "the named round was public 570 s before the seal phase closed"
    assert rand.round_time(ep["round"]) > ep["seal_close"], "no draw is public before the last moment anyone could seal"


def test_an_unflagged_table_keeps_the_named_round_and_so_does_a_full_one():
    start = datetime(2026, 12, 20, tzinfo=UTC)
    data, named = _silent_table(start)
    assert T.flow(data, float("inf"))["epochs"][0]["round"] == named, "no statement: the round the seals name"
    data["seals"]["1"]["c"] = {"at": start.isoformat(), "round": named - 2}
    assert T.flow(_flagged(data), float("inf"))["epochs"][0]["round"] == named, "everyone sealed: nothing to change"


def test_a_new_table_records_the_rule_in_its_metadata_and_never_in_its_data():
    st = T.TesseractModule().initial_state(["a", "b", "c"], {"rand": {"commits": {}}})
    assert st.metadata["seal_round"] == "deadline" and "seal_round" not in st.data and "_seal_round" not in st.data


# ── a third seat's refusal is declared (a previous release recomputes it) but is a win for nobody ─────────────

def test_a_third_seats_refusal_is_no_win_in_the_relays_records_and_a_forced_loss_still_is():
    from emporia.game_kit.outcome import counted_winner
    held_back = _dice_settled(["c"])
    assert held_back["winner"] == "a" and held_back["no_win"] is True, "declared as before: 2.1.1 recomputes the same"
    assert counted_winner(held_back) is None
    forced = _dice_settled(["a"])
    assert forced["no_win"] is False and counted_winner(forced) == "b"
    assert counted_winner({"winner": "x"}) == "x" and counted_winner(None) is None


# ── B-WITHHOLD-2: a seat that withholds its reveal cannot improve another seat's result ──────────────────────

def _dice_with(refusers, quantity, face, challenger="a", bidder="b", metadata=NEW_TABLE):
    data = {"rand": {"scope": "s", "beacon_sig": _sig(7), "reveals": _reveals(refusers)},
            "players": 3, "dice": 2, "ones_wild": False, "reveal_by": PAST,
            "bids": [{"n": 1, "by": bidder, "quantity": quantity, "face": face}],
            "ended": {"how": "liar", "by": challenger, "bid": 1, "bidder": bidder}}
    over, out = LD.LiarsDiceModule()._settle(data, list("abc"), metadata)
    assert over
    return out


def test_b_withhold_2_a_third_seat_that_withholds_never_improves_the_challenger_or_the_bidder():
    """B-WITHHOLD-2: the third seat (c) holds back after seeing its dice. Whatever c held, neither the bidder nor the
    challenger scores better than it would have had c revealed: a bid the shown dice cannot make good is a loss for
    both (c's dice might have made it good, or not), and one they already make good is the bidder's win."""
    from emporia.game_kit.outcome import counted_winner
    hopeless = _dice_with(["c"], quantity=6, face=3)       # six threes among two seats' four dice: unprovable
    assert hopeless["points"]["a"] == -1 and hopeless["points"]["b"] == -1 and hopeless["points"]["c"] == -1
    assert hopeless["rating_scores"]["a"] == 0.0 and hopeless["rating_scores"]["b"] == 0.0
    assert hopeless["no_win"] is True and counted_winner(hopeless) is None
    sure = _dice_with(["c"], quantity=0, face=3)           # a bid of nothing is made good by the dice shown
    assert sure["winner"] == "b" and sure["no_win"] is False and counted_winner(sure) == "b"
    assert sure["points"]["a"] == -1 and sure["points"]["c"] == -1 and sure["points"]["b"] == 1
    assert sure["rating_scores"]["b"] == 1.0 and sure["rating_scores"]["a"] == 0.0
    # a table whose players did not all sign the marker keeps the 2.1.2 scoring (a 2.1.2 verifier recomputes it): the
    # pair gets nothing from a third seat's silence, the winner is declared as before, and the table is no win
    for metadata in (OLD_TABLE, {"withhold_v2": False}, None):
        old = _dice_with(["c"], quantity=0, face=3, metadata=metadata)
        assert old["points"] == {"a": 0, "b": 0, "c": -1} and old["no_win"] is True
    # the marker is the players' own: every claim must carry it, the relay's stored value must equal that, and a record
    # that says otherwise fails
    from emporia import game_settings as GS
    claims = {p: {"guards": ["commit", "seen", GS.GUARD_WITHHOLD]} for p in "abc"}
    assert GS.marked(claims, list("abc")) and not GS.marked({**claims, "c": {"guards": ["commit"]}}, list("abc"))
    assert not GS.marked({"a": claims["a"]}, list("abc")) and not GS.marked(None, list("abc"))
    # the refuser's own cost is unchanged, and a refusal by the challenger or the bidder is scored as before
    assert _dice_settled(["a"])["points"] == {"a": -1, "b": 1, "c": 0}
