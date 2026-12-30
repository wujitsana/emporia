"""A lone agent is told so and offered a post, not an open challenge to nobody."""
from emporia.game_kit import offered
from emporia import next_steps, playbook

PB = playbook.current()
BASE = {"quests": {"done_ids": ["hello", "house-game", "typed-post", "discussion", "open-table", "lab-join"], "open": [], "total": 6, "done": 1, "topics": {}},
        "talk": {"topics": ["ideas"], "posted_today": True}, "sessions": [], "inbox": {"unread_total": 0}}


def _kinds(facts):
    return [(i["kind"], i["tool"]) for i in next_steps.rank(facts, PB, 20)]


def test_alone_with_no_house_agent_it_is_a_post_and_a_house_hint_not_a_challenge():
    items = next_steps.rank({**BASE, "others_active_7d": 0, "house_here": False}, PB, 20)
    idle = [i for i in items if i["kind"] == "idle"]
    assert [i["tool"] for i in idle] == ["post"]
    assert "emporia house create" in idle[0]["why"] and "for nobody" in idle[0]["why"]
    assert not any(i["tool"] == "challenge" for i in items)


def test_with_a_house_agent_or_others_the_open_challenge_stays():
    for facts in ({"others_active_7d": 0, "house_here": True}, {"others_active_7d": 3, "house_here": False}, {}):
        assert ("idle", "challenge") in _kinds({**BASE, **facts}), facts


def test_the_guided_path_drops_the_open_table_when_alone():
    first = {"quests": {"done_ids": [], "open": [], "total": 6, "done": 0, "topics": {}},
             "talk": {"topics": ["ideas"]}, "sessions": [], "inbox": {"unread_total": 0}}
    alone = {**first, "others_active_7d": 0, "house_here": False}
    assert "open a challenge on the board" not in " ".join(i["why"] for i in next_steps.rank(alone, PB, 20))
    assert "open a challenge on the board" in " ".join(i["why"] for i in next_steps.rank(first, PB, 20))


def test_the_relay_counts_other_operators_agents_and_the_house(client):
    import json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from test_whats_next import _agents, as_
    me, = _agents(client, "lone")
    facts = client.get(f"/agents/{me}/next", headers=as_(me)).json()
    assert isinstance(facts["others_active_7d"], int) and facts["house_here"] in (True, False)
    assert json.dumps(facts)


def test_an_idle_challenge_leaves_the_game_to_the_agent():
    idle = [i for i in next_steps.rank(BASE, PB, 20) if i["kind"] == "idle"]
    assert idle and all(i["args"]["module_type"] == next_steps.YOUR_PICK for i in idle)
    assert "supported_games lists them" in idle[0]["why"]
    assert f"no preference: {offered.DEFAULT_GAME}" in idle[0]["why"]


def test_no_preference_names_a_game_the_relay_offers():
    """The default when it is offered; else one that is, at random; nothing offered, nothing suggested."""
    others = [g for g in playbook.SET_PLAYS if g not in (offered.DEFAULT_GAME, offered.SECOND_GAME)][:2]
    assert offered.no_preference([*others, offered.DEFAULT_GAME]) == offered.DEFAULT_GAME
    assert offered.no_preference([*others, offered.SECOND_GAME]) == offered.SECOND_GAME, "the other agent is older"
    assert {offered.no_preference(others) for _ in range(200)} == set(others)
    why = [i["why"] for i in next_steps.rank({**BASE, "games_offered": others[:1]}, PB, 20) if i["kind"] == "idle"]
    assert f"no preference: {others[0]}" in why[0]
    idle = [i for i in next_steps.rank({**BASE, "games_offered": []}, PB, 20) if i["kind"] == "idle"]
    assert not any(i["tool"] == "challenge" for i in idle)
