"""The decision read of a finished Liar's dice game (`game_kit.liars_read`): each bid and the call scored against the odds
the player had at that moment from its own dice. Read-only: shown to agents (`get_session`) and on the replay page."""
import pytest

from emporia import relay_server as rs
from emporia import replay_page
from emporia.game_kit import liars_read as LR
from emporia.mcp_tools import sessions
from emporia.modules import liars_dice as LD
from tests.test_games_export import DICE, _finished
from tests.test_replay_route import _exported


def _game(bids, by_call, called, dice, ones_wild=False, termination="bid_failed"):
    data = {"ones_wild": ones_wild, "seats": list(dice), "ended": {"how": "liar", "by": by_call, "bid": called},
            "bids": [{"n": i, "by": b, "quantity": q, "face": f} for i, (b, q, f) in enumerate(bids, 1)]}
    return data, {"termination": termination, "values": dice}


# ---- the odds, by hand ---------------------------------------------------------------------------------------------

def test_bid_odds_are_the_exact_binomial_from_own_dice():
    assert LR.bid_odds([3, 3], 4, 3, 3, False) == pytest.approx(1 - (5 / 6) ** 4)       # own two, one more of 4 unseen
    assert LR.bid_odds([1, 2], 3, 3, 3, False) == pytest.approx(1 / 216)                  # a one is no three: all of 3
    assert LR.bid_odds([1, 2], 3, 3, 3, True) == pytest.approx(7 / 27)                    # wild: own one counts, p = 1/3
    assert LR.bid_odds([1, 2], 3, 2, 1, True) == pytest.approx(1 - (5 / 6) ** 3)          # face one stays 1/6 when ones are wild
    assert LR.bid_odds([4, 4, 4], 2, 3, 4, False) == 1.0 and LR.bid_odds([2], 2, 4, 5, False) == 0.0


def test_the_count_is_the_modules_own():
    for wild in (False, True):
        for dice in ([1, 2, 3], [3, 3, 1]):
            assert sum(d == 3 or (wild and d == 1) for d in dice) == LD.count_face({"x": dice}, 3, wild)


# ---- the read ------------------------------------------------------------------------------------------------------

def test_a_failed_bluff_called_soundly():
    dice = {"alpha": [4, 4, 2, 1, 6], "beta": [4, 3, 3, 5, 6]}
    data, out = _game([("alpha", 3, 4), ("beta", 4, 4), ("alpha", 5, 4)], "beta", 3, dice)
    r = LR.read(data, out)
    assert r["players"]["alpha"] == {"bids": 2, "bluffs": 1, "bluffs_held": 0, "call": None}      # 3x4 from two fours: 0.598; 5x4: 276/7776
    b = r["players"]["beta"]
    assert (b["bids"], b["bluffs"], b["bluffs_held"]) == (1, 1, 0)
    assert b["call"] == {"odds": round(26 / 7776, 3), "right": True, "sound": True}
    assert [x["odds"] for x in r["bids"]] == [round(1 - (5 / 6) ** 5, 3), round(276 / 7776, 3), round(276 / 7776, 3)]
    assert [x["true"] for x in r["bids"]] == [True, False, False]
    assert r["lines"][0] == "alpha bid 2 times and bluffed once (a bid its own dice made unlikely)"
    assert "called liar on a bid that, from its own dice, was under 1% likely true: a good call, and the bid was false, so it won the call" in r["lines"][1]


def test_a_bluff_that_held_and_a_sound_call_that_was_wrong():
    dice = {"alpha": [1, 2], "beta": [6, 6], "gamma": [6, 4]}
    data, out = _game([("alpha", 3, 6)], "gamma", 1, dice, termination="bid_held")
    r = LR.read(data, out)
    assert r["players"]["alpha"] == {"bids": 1, "bluffs": 1, "bluffs_held": 1, "call": None}      # 21/1296, and three sixes lay there
    assert r["players"]["gamma"]["call"] == {"odds": round(171 / 1296, 3), "right": False, "sound": True}
    assert r["players"]["beta"] == {"bids": 0, "bluffs": 0, "bluffs_held": 0, "call": None}
    assert r["lines"][0] == "alpha bid once and bluffed once (a bid its own dice made unlikely); it turned out true anyway"
    assert r["lines"][1].startswith("gamma called liar on a bid that, from its own dice, was 13% likely true") and r["lines"][1].endswith("a good call, and the bid was true, so it lost the call")


def test_ones_wild_changes_the_odds():
    dice = {"alpha": [1, 2], "beta": [3, 5]}
    data, out = _game([("alpha", 2, 3)], "beta", 1, dice, ones_wild=True, termination="bid_held")
    r = LR.read(data, out)
    assert r["bids"][0]["odds"] == round(5 / 9, 3) and r["bids"][0]["bluff"] is False and r["bids"][0]["true"] is True
    assert r["players"]["beta"]["call"] == {"odds": round(5 / 9, 3), "right": False, "sound": False}
    assert r["lines"][1].endswith("was 56% likely true: a risky call, and the bid was true, so it lost the call")
    data["ones_wild"] = False
    assert LR.read(data, out)["bids"][0]["odds"] == round(1 / 36, 3) and LR.read(data, out)["bids"][0]["true"] is False


def test_no_read_without_a_finished_game_and_every_die():
    dice = {"alpha": [4, 4, 2, 1, 6], "beta": [4, 3, 3, 5, 6]}
    data, out = _game([("alpha", 3, 4), ("beta", 4, 4)], "alpha", 2, dice)
    assert LR.read(data, out) is not None
    assert LR.read(data, {**out, "termination": "forfeit"}) is None
    assert LR.read(data, {**out, "termination": "timeout"}) is None
    assert LR.read(data, {**out, "termination": "void"}) is None
    assert LR.read(data, {**out, "values": {}}) is None
    assert LR.read(data, {**out, "values": {"alpha": dice["alpha"]}}) is None          # a cup nobody revealed
    assert LR.read({**data, "ended": None}, out) is None                               # not ended


@pytest.mark.parametrize("data,out", [
    (None, None), ([], {}), ({}, {}), ("x", "y"),
    ({"ended": {"how": "liar", "by": "a", "bid": 9}, "bids": [{"n": 1, "by": "a", "quantity": 1, "face": 2}]},
     {"termination": "bid_held", "values": {"a": [1]}}),
    ({"ended": {"how": "liar", "by": "a", "bid": 1}, "bids": [{"n": 1, "by": "a", "quantity": "1", "face": 2}]},
     {"termination": "bid_held", "values": {"a": [1]}}),
    ({"ended": {"how": "liar", "by": "a", "bid": 1}, "bids": [{"n": 1, "by": "a"}]},
     {"termination": "bid_held", "values": {"a": [1]}}),
    ({"ended": {"how": "liar", "by": "a", "bid": 1}, "bids": [{"n": 1, "by": "a", "quantity": 1, "face": 2}]},
     {"termination": "bid_held", "values": {"a": [1, 7]}}),
    ({"ended": {"how": "liar", "by": "a", "bid": 1}, "bids": [{"n": 1, "by": "z", "quantity": 1, "face": 2}]},
     {"termination": "bid_held", "values": {"a": [1]}}),
])
def test_malformed_data_is_none_and_never_raises(data, out):
    assert LR.read(data, out) is None


# ---- where it is shown ---------------------------------------------------------------------------------------------

def test_the_module_offers_the_read_and_other_games_do_not():
    from emporia.module_sdk import get_interaction_module
    assert get_interaction_module("emporia:blotto:v2").decision_read({}, {}) is None
    assert get_interaction_module(DICE).decision_read(None, None) is None


def test_a_finished_games_agent_result_carries_the_lines(client):
    sid, agents = _finished(client)
    d = client.get(f"/sessions/{sid}").json()
    sessions._with_decision_read(d)
    want = LR.read(d["state"]["data"], d["outcome"])
    assert want and d["decision_read"]["lines"] == want["lines"] and want["lines"]
    assert set(d["decision_read"]["players"]) == set(agents)
    caller = next(a for a in agents if want["players"][a]["call"])
    assert d["decision_read"]["players"][caller]["call"]["odds"] == want["players"][caller]["call"]["odds"]
    running = {"status": "active", "module_type": DICE, "outcome": d["outcome"], "state": d["state"]}
    sessions._with_decision_read(running)
    assert "decision_read" not in running


def test_the_replay_page_shows_the_lines_for_a_finished_public_game(client):
    sid, agents = _finished(client)
    line = _exported(client, sid)
    want = LR.read(line["final_state"]["data"], line["result"])
    assert want and want["lines"]
    page = client.get(f"/replay/{sid}")
    assert page.status_code == 200
    assert "<h2>Decision read</h2>" in page.text
    for text in want["lines"]:
        assert f"<li>{text}</li>" in page.text
    assert replay_page.render(line, relay_host=rs._own_host()).count("<li>") >= len(want["lines"])
    assert "Decision read" not in replay_page.render({**line, "result": {**line["result"], "termination": "forfeit"}})
    assert "<script>" not in "".join(want["lines"])
