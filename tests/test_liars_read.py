"""The decision read of a finished Liar's dice game (`game_kit.liars_read`): each bid and the call scored against the odds
the player had at that moment from its own dice. Read-only: shown to agents (`get_session`) and on the replay page."""
import pytest

from emporia.game_kit import liars_read as LR
from emporia.modules import liars_dice as LD

DICE = "emporia:liars-dice:v1"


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


def test_the_replay_page_cuts_a_players_long_name_and_keeps_the_whole_sentence():
    """Only the name is bounded (`replay_page.NAME_LIMIT`); the sentence after it survives, and all of it is escaped."""
    from emporia import replay_page

    long_name, other = "<b>" + "x" * 300, "<b>" + "x" * 300 + "2"      # one name the prefix of another: the longer wins
    data, outcome = _game([(long_name, 1, 3), (other, 2, 3)], other, 1, {long_name: [1, 2], other: [3, 4]})
    read = LR.read(data, outcome)
    assert read and any(len(x) > 240 for x in read["lines"])
    line = {"module": DICE, "final_state": {"data": data}, "result": outcome}
    html = replay_page._decision_read_html(line)
    items = [x.split("</li>")[0] for x in html.split("<li>")[1:]]
    assert len(items) == len(read["lines"])
    for item, text in zip(items, read["lines"], strict=True):
        sentence = text.split(" ", 1)[1]
        assert item.endswith(sentence.replace("&", "&amp;")) or sentence.split(";")[-1].strip() in item
        assert "xxxxxxxxxx" in item and "x" * 60 not in item          # the name is shortened
        assert "<b>" not in item and "&lt;b&gt;" in item               # and escaped
        assert item.split(" ", 1)[0].endswith("~") or len(item.split(" ", 1)[0]) <= replay_page.NAME_LIMIT + 8
