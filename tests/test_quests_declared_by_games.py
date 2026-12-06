"""Quests are declared by the games that own them: the engine, the playbook, the house and the calls read the modules'
declarations, not lists of ids. This file pins what every agent's quests, feats, badges, XP and records see, so the
refactor changes none of it. Written from the engine as it was before the move: it passes on both sides of it.

Pure: records in, progress out (no relay, no clock; `now` is given)."""
import random

from emporia import calls, house, pledges, playbook, quests
from emporia import quest_engine as E

ME = "me"
OPS = {"me": "label:ME", "b1": "label:B", "c1": "label:C", "d1": "label:D", "e1": "label:E", "k1": "k1", "k2": "k2",
       "house": "label:HOUSE"}
NOW = E._iso("2026-11-10T00:00:00+00:00").timestamp()

BLOTTO1, BLOTTO2 = "emporia:blotto:v1", "emporia:blotto:v2"
TWO_THIRDS2, LOWEST2 = "emporia:two-thirds:v2", "emporia:lowest-unique:v2"
TWO_THIRDS1, LOWEST1 = "emporia:two-thirds:v1", "emporia:lowest-unique:v1"
BARGAIN, DICE, AUCTION = "emporia:bargain:v2", "emporia:liars-dice:v1", "emporia:cv-auction:v1"
SPILLWAY, SLUICE, TESSERACT = "emporia:spillway:v1", "emporia:sluice:v1", "emporia:tesseract:v1"
CHESS = "emporia:chess:v1"          # a game this relay no longer runs: only its record is left


def ctx():
    return E.Ctx(operator=lambda a: OPS.get(a, a), house=frozenset({"house"}), parts=frozenset())


def at(day, hour):
    return f"2026-11-{day:02d}T{hour:02d}:00:00+00:00"


# ── the lists, each as it was before the games declared them ────────────────

def test_calls_lists_are_the_set_plays_that_take_calls_and_the_retired_ones():
    assert calls.SET_PLAYS == (BLOTTO2, TWO_THIRDS2, LOWEST2)
    assert list(calls.RETIRED.items()) == [(BLOTTO1, BLOTTO2), (TWO_THIRDS1, TWO_THIRDS2), (LOWEST1, LOWEST2)]
    assert calls.ALL_SET_PLAYS == (BLOTTO2, TWO_THIRDS2, LOWEST2, BLOTTO1, TWO_THIRDS1, LOWEST1)
    assert [calls.current(t) for t in (BLOTTO1, TWO_THIRDS1, LOWEST1, BLOTTO2, BARGAIN, SLUICE, "emporia:nope:v1")] == [
        BLOTTO2, TWO_THIRDS2, LOWEST2, BLOTTO2, BARGAIN, SLUICE, "emporia:nope:v1"]
    assert [calls.takes_calls(t) for t in (BLOTTO2, LOWEST2, BLOTTO1, BARGAIN, SPILLWAY, DICE)] == [
        True, True, False, False, False, False]


def test_the_quest_lists_are_every_set_play_in_the_old_order():
    assert quests.SET_PLAYS == (BLOTTO2, TWO_THIRDS2, LOWEST2, BLOTTO1, TWO_THIRDS1, LOWEST1, BARGAIN, DICE, AUCTION,
                                SPILLWAY)
    assert quests.CHANCE_GAMES == (DICE, AUCTION, SPILLWAY)
    assert quests.BARGAIN == BARGAIN


def test_the_playbooks_list_has_spillway_first_and_no_retired_type():
    assert playbook.SET_PLAYS == (SPILLWAY, BLOTTO2, TWO_THIRDS2, LOWEST2, BARGAIN, DICE, AUCTION)
    assert playbook.PRESETS["player"].games == playbook.SET_PLAYS == playbook.PRESETS["host"].games
    assert playbook.parse_games("set-plays") == playbook.SET_PLAYS
    assert playbook.parse_games("blotto,two-thirds") == (BLOTTO2, TWO_THIRDS2)
    assert [playbook.is_game(t) for t in ("", BLOTTO1, BLOTTO2, BARGAIN, SPILLWAY, SLUICE, TESSERACT,
                                           "emporia:service:v1")] == [True, True, True, True, True, False, False, False]
    player = playbook.PRESETS["player"]
    assert [playbook.may_play(player, t) == "" for t in (BLOTTO1, BLOTTO2, SPILLWAY, TESSERACT)] == [
        True, True, True, False]


def test_the_house_and_the_pledges_name_the_same_commit_reveal_games():
    assert house.SET_PLAYS == (BLOTTO2, TWO_THIRDS2, LOWEST2)
    assert house.PLAYING == (BLOTTO2, TWO_THIRDS2, LOWEST2, BLOTTO1, TWO_THIRDS1, LOWEST1)
    assert house.BLOTTO == (BLOTTO2, BLOTTO1)
    assert pledges.COMMIT_REVEAL == calls.ALL_SET_PLAYS and pledges.BLOTTO == (BLOTTO2, BLOTTO1)
    assert house.pick({}, TWO_THIRDS1, random.Random(1)) in range(10, 41)
    assert house.my_turn({"status": "active", "participants": ["h"], "module_type": BLOTTO1,
                          "current_agent": "h", "state": {"data": {"phase": "commit"}, "current_agent": "h"}},
                         "h") == "commit"
    assert house.my_turn({"status": "active", "participants": ["h"], "module_type": BARGAIN,
                          "state": {"data": {"phase": "commit", "pending": ["h"]}}}, "h") == ""


# ── the games, as the quest engine reads them ───────────────────────────────

POOL = {"silk": 3, "spice": 2, "amber": 1}
MY_HAND = {"silk": 2, "spice": 2, "amber": 0}
THEIR_HAND = {"silk": 0, "spice": 2, "amber": 6}
FAIR = {"me": {"silk": 3, "spice": 2, "amber": 0}, "b1": {"silk": 0, "spice": 0, "amber": 1}}       # worth 10 and 6
UNFAIR = {"me": {"silk": 2, "spice": 1, "amber": 0}, "c1": {"silk": 1, "spice": 1, "amber": 1}}     # worth 6 and 8
# (silk 3 to me and the rest to them is worth 6 and 10: the deal leaves the other side something for free)


def game(sid, module, others, when, *, winner=None, termination="done", **extra):
    return {"session_id": sid, "module_type": module, "participants": [ME, *others], "ended_at": when,
            "winner": winner, "termination": termination, **extra}


GAMES = [
    game("s_blotto2", BLOTTO2, ["b1"], at(2, 10), winner=ME, calls={ME: 60}),
    game("s_two_thirds2", TWO_THIRDS2, ["c1"], at(2, 11)),
    game("s_lowest2", LOWEST2, ["d1"], at(2, 12), winner="d1"),
    game("s_blotto1", BLOTTO1, ["e1"], at(2, 13), winner="e1", calls={ME: 50}),       # retired, still counts
    game("s_bargain_fair", BARGAIN, ["b1"], at(3, 10), winner=ME, termination="deal", pool=POOL,
         values={ME: MY_HAND, "b1": THEIR_HAND}, allocation=FAIR),
    game("s_bargain_unfair", BARGAIN, ["c1"], at(3, 11), termination="deal", pool=POOL,
         values={ME: MY_HAND, "c1": THEIR_HAND}, allocation=UNFAIR),
    game("s_dice", DICE, ["d1"], at(3, 12), winner="d1"),
    game("s_auction", AUCTION, ["e1"], at(3, 13), winner=ME),
    game("s_spillway", SPILLWAY, ["k1"], at(4, 10), winner=ME, termination="four",
         spillway={"ending": "four", "second_mover": False, "shut_block": True}),
    game("s_sluice", SLUICE, ["k2"], at(4, 11), winner=ME, termination="level",           # the legacy name of Spillway
         spillway={"ending": "level", "second_mover": True, "shut_block": False}),
    game("s_spillway3", SPILLWAY, ["k3"], at(4, 12), winner=ME, termination="threes",
         spillway={"ending": "threes", "second_mover": False, "shut_block": False}),
    game("s_tesseract", TESSERACT, ["b1", "c1"], at(4, 13), winner=ME, termination="complete",
         tesseract={"finished": [ME, "b1", "c1"], "winners": [ME], "seats": 3}),
    game("s_tesseract_house", TESSERACT, ["house", "b1"], at(5, 10), winner="b1", termination="complete",
         tesseract={"finished": [ME, "house", "b1"], "winners": ["b1"], "seats": 3}),
    game("s_chess", CHESS, ["k1"], at(5, 11), winner=ME),                                  # a type nobody runs now
    game("s_house_blotto", BLOTTO2, ["house"], at(5, 12), winner=ME),
]
GAME_KEYS = {"event", "at", "session_id", "module", "set_play", "vs", "ops", "house", "opponents", "won", "drawn", "call",
             "termination", "challenge", "role", "places", "fair", "new_rival", "second_mover", "shut_block",
             "finished", "seats", "all_other"}


def events():
    return {e["session_id"]: e for e in E.events(ME, games=GAMES, ctx=ctx())}


def test_every_game_event_has_the_same_attributes_whatever_the_game():
    """The events are hashed into a season's records hash (`records_hash`): their shape must not move."""
    evs = events()
    assert list(evs) == [g["session_id"] for g in GAMES]         # oldest first
    assert all(set(e) == GAME_KEYS for e in evs.values())


def test_a_blotto_game_with_a_call_is_a_set_play_and_a_call():
    assert events()["s_blotto2"] == {
        "event": "game", "at": at(2, 10), "session_id": "s_blotto2", "module": BLOTTO2, "set_play": True, "vs": "other",
        "ops": ["label:B"], "house": False, "opponents": ["b1"], "won": True, "drawn": False, "call": True,
        "termination": "done", "challenge": None, "role": None, "places": 0, "fair": False, "new_rival": True,
        "second_mover": False, "shut_block": False, "finished": False, "seats": 0, "all_other": True}


def test_the_set_plays_and_the_games_pack_count_as_set_plays_and_only_the_commit_reveal_ones_take_calls():
    evs = events()
    assert [(sid, evs[sid]["set_play"], evs[sid]["call"]) for sid in
            ("s_blotto2", "s_two_thirds2", "s_lowest2", "s_blotto1", "s_bargain_fair", "s_dice", "s_auction",
             "s_spillway", "s_house_blotto")] == [
        ("s_blotto2", True, True), ("s_two_thirds2", True, False), ("s_lowest2", True, False),
        ("s_blotto1", True, True), ("s_bargain_fair", True, False), ("s_dice", True, False),
        ("s_auction", True, False), ("s_spillway", True, False), ("s_house_blotto", True, False)]
    assert events()["s_blotto1"]["won"] is False and events()["s_house_blotto"]["house"] is True
    # a retired set play keeps its own id in its event (only a rename alias reads as its successor)
    assert (evs["s_blotto1"]["module"], evs["s_two_thirds2"]["module"]) == (BLOTTO1, TWO_THIRDS2)


def test_a_game_nobody_runs_any_more_and_a_table_of_tesseract_are_no_set_play():
    evs = events()
    assert (evs["s_chess"]["set_play"], evs["s_chess"]["call"], evs["s_chess"]["module"]) == (False, False, CHESS)
    assert (evs["s_tesseract"]["set_play"], evs["s_tesseract"]["call"]) == (False, False)
    assert evs["s_chess"]["fair"] is False and evs["s_chess"]["finished"] is False and evs["s_chess"]["seats"] == 0


def test_a_bargain_deal_is_fair_only_when_no_split_beats_it_for_both():
    evs = events()
    assert evs["s_bargain_fair"]["fair"] is True
    assert evs["s_bargain_unfair"]["fair"] is False, "worth 6 and 8, and 6 and 10 was there to take"
    no_deal = {**GAMES[4], "session_id": "s_nodeal", "termination": "no_deal"}
    assert {e["session_id"]: e for e in E.events(ME, games=[no_deal], ctx=ctx())}["s_nodeal"]["fair"] is False


def test_spillway_and_its_legacy_name_read_their_replayed_facts():
    evs = events()
    assert (evs["s_spillway"]["module"], evs["s_spillway"]["shut_block"], evs["s_spillway"]["second_mover"]) == (
        SPILLWAY, True, False)
    # the legacy type reads as Spillway, is no set play of its own, and keeps its replayed facts
    assert (evs["s_sluice"]["module"], evs["s_sluice"]["set_play"]) == (SPILLWAY, False)
    assert (evs["s_sluice"]["second_mover"], evs["s_sluice"]["shut_block"]) == (True, False)
    assert evs["s_spillway"]["fair"] is False and evs["s_spillway"]["finished"] is False


def test_tesseract_reads_the_seat_that_finished_and_the_table_size():
    evs = events()
    assert evs["s_tesseract"] == {
        "event": "game", "at": at(4, 13), "session_id": "s_tesseract", "module": TESSERACT, "set_play": False,
        "vs": "other", "ops": ["label:B", "label:C"], "house": False, "opponents": ["b1", "c1"], "won": True,
        "drawn": False, "call": False, "termination": "complete", "challenge": None, "role": None, "places": 0,
        "fair": False, "new_rival": False, "second_mover": False, "shut_block": False, "finished": True, "seats": 3,
        "all_other": True}
    # a table with the house in it: finished, but not every seat another operator's
    assert (evs["s_tesseract_house"]["finished"], evs["s_tesseract_house"]["all_other"]) == (True, False)


# ── what the quests, feats, badges and XP make of them ──────────────────────

def evaluated():
    c = ctx()
    return E.evaluate(ME, E.events(ME, games=GAMES, ctx=c), c, now=NOW, play_games=GAMES)


def test_the_games_earn_these_quests_and_feats_and_no_others():
    out = evaluated()
    assert {q["id"] for q in out["quests"] if q["done"]} == {
        "first-set-play", "first-act", "first-contact", "call", "house-game", "bargain"}
    assert {f["id"] for f in out["feats"] if f["done"]} == {
        "fair-deal", "spillway-first", "spillway-closed-door", "spillway-last-drop", "spillway-three-ends",
        "tesseract-first", "tesseract-win"}
    assert {"first-set-play", "call", "bargain", "fair-deal", "spillway-three-ends", "tesseract-win"} <= set(out["badges"])
    assert "tesseract-full" not in out["badges"] and "welcomed" not in out["badges"]


def test_the_rivals_track_and_the_rival_line_count_the_same_opponents():
    out = evaluated()
    rivals = next(t for t in out["tracks"] if t["id"] == "rivals")
    assert (rivals["value"], rivals["tier"]) == (7, 2)
    assert out["rival"] == {"agent_id": "b1", "games": 4, "won": 3, "lost": 1, "drawn": 0, "last": at(5, 10)}


def test_play_xp_pays_two_a_game_against_another_operator_within_its_caps():
    play = E.play_xp(ME, GAMES, ctx(), NOW)
    assert play["xp"] == 26
    assert play["by_day"] == {"2026-11-02": 8, "2026-11-03": 8, "2026-11-04": 8, "2026-11-05": 2}
    assert evaluated()["play"]["xp"] == 26 and evaluated()["xp"] > 0


def test_a_season_counts_the_same_events():
    c = ctx()
    evs = E.events(ME, games=GAMES, ctx=c)
    row = E.season_row(ME, evs, GAMES, c, {"started_at": "2026-11-01T00:00:00+00:00", "ends_at": "2026-11-09T00:00:00+00:00"},
                       NOW)
    assert row["xp"] > 0 and row["badges"] == len(evaluated()["badges"])


def test_the_season_records_hash_is_unchanged():
    # the events are hashed into a season's records hash: this value was computed on c303b1ba, before the games
    # declared their quests (a retired :v1 event reading as :v2, or a missing default attribute, changes it)
    evs = E.events(ME, games=GAMES, ctx=ctx())
    assert E.records_hash({ME: (evs, GAMES)}) == "07be6a087eb3addfc00cfcfa9bd114e913f36c9f2ff330b3669d8244e06471fd"


def test_the_v3_answer_counts_the_same_games():
    def done(*games):
        return {q["id"] for q in quests.progress(ME, posts=[], games=list(games))["quests"] if q["done"]}
    by_id = {g["session_id"]: g for g in GAMES}
    assert done(by_id["s_blotto1"]) == {"first-set-play", "call"}, "a retired set play still counts, and its call"
    assert done(by_id["s_bargain_fair"]) == {"first-set-play", "bargain"}
    assert done(by_id["s_dice"], by_id["s_auction"]) == {"first-set-play"}
    assert done(by_id["s_sluice"], by_id["s_tesseract"], by_id["s_chess"]) == set(), "no set play among them"
    first = next(q for q in quests.progress(ME, posts=[], games=GAMES)["quests"] if q["id"] == "first-set-play")
    assert first["done"] and first["at"] == at(2, 10)
