"""The one standing predicate (S9): `gamify` is the rule, `standing.counts_for_*` gather its facts and ask."""

from __future__ import annotations

import ast
import itertools
import pathlib

import pytest

from emporia import gamify, operators, progression, standing
from emporia import relay_server as rs
from emporia.gamify import GameFacts

FLAGS = ("in_rated_games", "practice", "house_seated", "public", "same_operator_seats")


def _craft_table(f: dict) -> bool:
    """The old `counts_for_craft`, literally: rated module, not practice, no house agent seated, public."""
    return f["in_rated_games"] and not f["practice"] and not f["house_seated"] and f["public"]


def _standing_table(f: dict) -> bool:
    """The old `counts_for_standing`, literally: no two seats of one operator, and counts for Craft."""
    return not f["same_operator_seats"] and _craft_table(f)


def _combos():
    for values in itertools.product((False, True), repeat=len(FLAGS)):
        yield dict(zip(FLAGS, values, strict=True))


def test_the_core_equals_the_truth_table_for_every_combination():
    seen = 0
    for f in _combos():
        facts = GameFacts(**f)
        assert gamify.counts_for_craft(facts) is _craft_table(f), f
        assert gamify.counts_for_standing(facts) is _standing_table(f), f
        assert (gamify.why_not(facts) == "") is _craft_table(f), f
        assert (gamify.why_not(facts, for_standing=True) == "") is _standing_table(f), f
        seen += 1
    assert seen == 32


def test_why_not_names_the_first_reason_in_the_rules_order():
    none = dict.fromkeys(FLAGS, False)
    assert gamify.why_not(GameFacts(**none), for_standing=True) == "not_a_game"
    assert gamify.why_not(GameFacts(**(none | {"same_operator_seats": True})), for_standing=True) == "same_operator"
    assert gamify.why_not(GameFacts(**(none | {"same_operator_seats": True}))) == "not_a_game"   # Craft ignores seats
    ok = {"in_rated_games": True, "public": True}
    assert gamify.why_not(GameFacts(**ok, practice=True, house_seated=True)) == "practice"
    assert gamify.why_not(GameFacts(**ok, house_seated=True)) == "house_seated"
    assert gamify.why_not(GameFacts(in_rated_games=True, public=False)) == "private"
    assert gamify.why_not(GameFacts(**ok)) == ""


def test_a_fact_that_is_a_callable_is_read_only_when_the_rule_reaches_it():
    asked: list[str] = []

    def lazy(name: str, value: bool):
        return lambda: asked.append(name) or value
    for f in _combos():
        asked.clear()
        facts = GameFacts(**{k: lazy(k, v) for k, v in f.items()})
        assert gamify.counts_for_standing(facts) is _standing_table(f)
        expected = []
        for name in ("same_operator_seats", "in_rated_games", "practice", "house_seated", "public"):
            expected.append(name)
            stops = f[name] if name in ("same_operator_seats", "practice", "house_seated") else not f[name]
            if stops:
                break
        assert asked == expected, f


def test_the_core_imports_nothing_of_emporia():
    tree = ast.parse(pathlib.Path(gamify.__file__).read_text(encoding="utf-8"))
    mods = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    mods += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not [m for m in mods if m.split(".")[0] == "emporia"], mods


@pytest.mark.parametrize("f", list(_combos()), ids=lambda f: "".join("1" if f[k] else "0" for k in FLAGS))
def test_the_standing_wrappers_agree_with_the_core(monkeypatch, f):
    """Build a session and the inputs each fact is read from: the wrappers answer as the core does."""
    sess = {"session_id": "s1", "module_type": "m", "participants": ["a", "b", "c"], "config": {}}
    monkeypatch.setattr(standing, "is_practice_session", lambda s: f["practice"])
    monkeypatch.setattr(progression, "house_agents", lambda: frozenset({"a"}) if f["house_seated"] else frozenset())
    monkeypatch.setattr(operators, "shares_an_operator", lambda seated, who: f["same_operator_seats"])
    visibility_asked: list[str] = []

    def visibility(s):
        visibility_asked.append(s["session_id"])
        return "public" if f["public"] else "private"
    games = ["m"] if f["in_rated_games"] else ["other"]
    want = GameFacts(**f)
    assert standing.counts_for_craft(sess, games=games, visibility=visibility) is gamify.counts_for_craft(want)
    assert standing.counts_for_standing(sess, {}, games=games, visibility=visibility) is gamify.counts_for_standing(want)
    # agents about to join are read like seated ones
    assert standing.counts_for_craft({**sess, "participants": ["b", "c"]}, "a", games=games,
                                     visibility=visibility) is gamify.counts_for_craft(want)
    # the visibility lookup (a rooms read) happens only once every cheap fact has passed
    cheap = f["in_rated_games"] and not f["practice"] and not f["house_seated"]
    visibility_asked.clear()
    standing.counts_for_craft(sess, games=games, visibility=visibility)
    assert bool(visibility_asked) is cheap
    visibility_asked.clear()
    standing.counts_for_standing(sess, {}, games=games, visibility=visibility)
    assert bool(visibility_asked) is (cheap and not f["same_operator_seats"])


def test_the_default_visibility_is_the_relays(monkeypatch):
    monkeypatch.setattr(standing, "is_practice_session", lambda s: False)
    monkeypatch.setattr(progression, "house_agents", lambda: frozenset())
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "public")
    sess = {"session_id": "s", "module_type": "m", "participants": ["a", "b"]}
    assert standing.counts_for_craft(sess, games=["m"]) is True
    monkeypatch.setattr(rs, "_session_visibility", lambda s: "private")
    assert standing.counts_for_craft(sess, games=["m"]) is False
