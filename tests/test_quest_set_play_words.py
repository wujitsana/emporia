"""Quest words for set plays name the games this relay offers, and the house only for what it plays."""
from emporia import quest_book as B, quest_engine as E, quests
from emporia.game_kit import offered

WITH_HOUSE = E.Ctx(operator=str, house=frozenset({"house"}))


def test_the_default_relay_names_liars_dice_and_the_house_only_for_blotto(monkeypatch):
    monkeypatch.delenv(offered.SETTING, raising=False)
    how = E._how(B.QUESTS["first-set-play"]["how"], WITH_HOUSE)
    assert "Liar's dice" in how and "Blotto" in how and "Guess 2/3" not in how
    assert how.endswith("challenge the house by name for Blotto)")
    assert "with Blotto and wait" in E._how(B.QUESTS["house-game"]["how"], WITH_HOUSE)


def test_a_game_switched_off_is_not_named(monkeypatch):
    monkeypatch.setenv(offered.SETTING, "default,-liars-dice,-blotto")
    how = E._how(B.QUESTS["first-set-play"]["how"], WITH_HOUSE)
    assert "Liar's dice" not in how and "Blotto" not in how and "house" not in how


def test_no_house_no_house_clause_and_no_braces_are_left(monkeypatch):
    monkeypatch.delenv(offered.SETTING, raising=False)
    monkeypatch.delenv("EMPORIA_HOUSE_STABLE_IDS", raising=False)
    assert "house" not in E._how(B.QUESTS["first-set-play"]["how"], E.Ctx(operator=str))
    served = {q["id"]: q["how"] for q in B.book()["quests"]}
    assert "Liar's dice" in served["first-set-play"] and "{set_plays}" not in served["first-set-play"]
    assert "{" not in next(q for q in quests.progress("a", posts=[], games=[])["quests"] if q["id"] == "first-set-play")["how"]
