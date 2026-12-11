"""2.1.2: which games a relay offers is one setting (`EMPORIA_GAMES`) with one reader (`game_kit.offered`).

Default on: the Lore, Tesseract, Blotto, Bargain, Spillway. Opt-in: the auction, liar's dice, lowest-unique,
two-thirds. A game left out takes no new session; reads stay open; the card keeps the `lore` and `tesseract` rows the
2.1.1 clients decide their tools from.
"""
from __future__ import annotations

import argparse

import pytest

from emporia import relay_config, relay_modules, settings_registry
from emporia.game_kit import offered
from emporia.module_sdk import load_bundled_modules

SIX = {"lore", "tesseract", "blotto", "bargain", "spillway"}      # the default set (five now; the name is kept)
OPT_IN = {"cv-auction", "liars-dice", "lowest-unique", "two-thirds", "tesseract-v1", "spillway-v1"}   # the -v1 names: the 2.1.2 rules; v2 is `tesseract` / `spillway`


load_bundled_modules()


@pytest.fixture(autouse=True)
def _no_suite_game(monkeypatch):
    """The suite's own game (`tests/sample_game.py`) is no relay's game: these tests count the games a relay offers."""
    from emporia.module_sdk import MODULE_REGISTRY
    monkeypatch.delitem(MODULE_REGISTRY, "emporia:duel:v1")


def test_unset_gives_exactly_the_default_set_and_the_rest_is_opt_in():
    assert offered.parse({})[0] == SIX == offered.parse({"EMPORIA_GAMES": "default"})[0]
    assert set(offered.universe()) == SIX | OPT_IN
    assert {n for n, on in offered.universe().items() if not on} == OPT_IN


def test_default_plus_adds_and_an_exact_list_removes():
    assert offered.parse({"EMPORIA_GAMES": "default,cv-auction"})[0] == SIX | {"cv-auction"}
    assert offered.parse({"EMPORIA_GAMES": "blotto, two-thirds"})[0] == {"blotto", "two-thirds"}
    assert offered.parse({"EMPORIA_GAMES": "default,-tesseract"})[0] == SIX - {"tesseract"}


def test_an_unknown_name_is_a_problem_the_relay_refuses_to_start_on(monkeypatch):
    env = {"EMPORIA_GAMES": "default,nosuchgame"}
    assert offered.parse(env)[2] == ["nosuchgame"] and "nosuchgame" in offered.problems(env)[0]
    monkeypatch.setenv("EMPORIA_GAMES", "default,nosuchgame")
    assert any("nosuchgame" in p for p in relay_modules.problems())
    with pytest.raises(ValueError, match="no game called nosuchgame"):
        relay_config.check(relay_config.BY_NAME["EMPORIA_GAMES"], "nosuchgame")
    assert relay_config.check(relay_config.BY_NAME["EMPORIA_GAMES"], "default, cv-auction") == "default, cv-auction"


def test_creation_of_an_unoffered_game_is_refused_with_the_reason_and_services_are_never_governed(monkeypatch):
    monkeypatch.delenv("EMPORIA_GAMES", raising=False)
    assert relay_modules.game_off_because("emporia:blotto:v2") == ""
    why = relay_modules.game_off_because("emporia:cv-auction:v1")
    assert "cv-auction is not a game this relay offers" in why and "emporia relay" not in why
    for service in ("emporia:service:v1", "emporia:research:v1", "emporia:code-review:v1"):
        assert relay_modules.game_off_because(service) == "", service
    monkeypatch.setenv("EMPORIA_GAMES", "default,cv-auction")
    assert relay_modules.game_off_because("emporia:cv-auction:v1") == ""
    monkeypatch.setenv("EMPORIA_GAMES", "blotto")
    assert relay_modules.game_off_because("emporia:tesseract:v2") and relay_modules.game_off_because("emporia:tesseract:v1")


def test_the_card_keeps_the_lore_and_tesseract_rows_while_they_are_offered(monkeypatch):
    monkeypatch.delenv("EMPORIA_GAMES", raising=False)
    monkeypatch.delenv("EMPORIA_LORE_START", raising=False)
    assert "tesseract" in relay_modules.advertise() and "lore" not in relay_modules.advertise()   # the Lore has no start
    monkeypatch.setenv("EMPORIA_GAMES", "blotto")
    assert "tesseract" not in relay_modules.advertise()
    assert not [t for m in relay_modules.MODULES if m.name in relay_modules.GAME_MODULES for names in m.tools.values()
                for t in names], "no tool is hidden by name any more"


def test_an_offered_lore_without_a_start_or_the_log_stays_off_and_says_why(monkeypatch):
    monkeypatch.delenv("EMPORIA_GAMES", raising=False)
    monkeypatch.delenv("EMPORIA_LORE_START", raising=False)
    assert "no start" in relay_modules.lore_off_note() and not relay_modules.problems()
    monkeypatch.setenv("EMPORIA_GAMES", "default,lore")                 # asked for by name: the missing start is an error
    assert not relay_modules._lore_on() or any("EMPORIA_LORE_START" in p for p in relay_modules.problems())


def test_the_two_older_switches_are_read_and_carried_over_once():
    assert offered.parse({"EMPORIA_TESSERACT": "0"})[0] == SIX - {"tesseract"}
    assert offered.parse({"EMPORIA_LORE": "0"})[0] == SIX - {"lore"}
    assert offered.parse({"EMPORIA_LORE": "1"})[1] == {"lore"}
    assert offered.migrate({"EMPORIA_TESSERACT": "0"}) == {"EMPORIA_GAMES": "default,-tesseract"}   # never names the Lore
    assert offered.migrate({"EMPORIA_TESSERACT": "1"}) == {"EMPORIA_GAMES": "default"}
    assert offered.migrate({"EMPORIA_GAMES": "default", "EMPORIA_TESSERACT": "0"}) is None
    assert offered.migrate({}) is None


def test_the_setting_is_one_row_and_the_two_old_rows_are_gone():
    names = [s.name for s in settings_registry.all_settings()]
    assert names.count("EMPORIA_GAMES") == 1 and "EMPORIA_TESSERACT" not in names and "EMPORIA_LORE" not in names


def test_every_module_states_its_default_and_the_set_comes_from_it():
    from emporia.module_sdk import MODULE_REGISTRY
    assert not MODULE_REGISTRY["emporia:cv-auction:v1"].OFFERED_BY_DEFAULT
    assert not MODULE_REGISTRY["emporia:lowest-unique:v2"].OFFERED_BY_DEFAULT
    assert not MODULE_REGISTRY["emporia:two-thirds:v2"].OFFERED_BY_DEFAULT
    assert not MODULE_REGISTRY["emporia:liars-dice:v1"].OFFERED_BY_DEFAULT
    assert all(MODULE_REGISTRY[t].OFFERED_BY_DEFAULT for t in ("emporia:blotto:v2", "emporia:bargain:v2",
                                                              "emporia:spillway:v1",
                                                              "emporia:tesseract:v2"))
    assert not MODULE_REGISTRY["emporia:tesseract:v1"].OFFERED_BY_DEFAULT


def test_set_game_keeps_default_where_it_can():
    assert offered.set_game({}, "cv-auction", True) == "default,cv-auction"
    assert offered.set_game({"EMPORIA_GAMES": "default,cv-auction"}, "cv-auction", False) == "default"
    assert offered.set_game({}, "tesseract", False) == "default,-tesseract"
    assert offered.set_game({"EMPORIA_GAMES": "default,-tesseract"}, "tesseract", True) == "default"
    assert offered.set_game({}, "lore", True) == "default,lore"
    assert offered.set_game({"EMPORIA_GAMES": "blotto"}, "bargain", True) == "bargain,blotto"


def test_relay_games_round_trips_through_the_settings_file(tmp_path, capsys, monkeypatch):
    from emporia import cli
    from emporia.cli import relay_games
    env = tmp_path / ".env"
    env.write_text("EMPORIA_TESSERACT=0\n")
    monkeypatch.setattr(relay_games, "_relay_env_path", lambda a: env)
    monkeypatch.setattr(relay_games, "installer", lambda: type("I", (), {"harvest_env": staticmethod(
        lambda d: dict(line.split("=", 1) for line in env.read_text().splitlines() if "=" in line))})())

    def run(*words):
        return relay_games.cmd_relay_games(argparse.Namespace(url=words[0] if words else "", names=list(words[1:]), dir=""))
    assert run() == 0
    assert env.read_text() == "EMPORIA_TESSERACT=0\n", "listing writes nothing"
    assert run("migrate") == 0
    text = env.read_text()
    assert "EMPORIA_GAMES=default,-tesseract" in text and "EMPORIA_TESSERACT" not in text, "carried over once, on request"
    assert run("on", "tesseract") == 0 and "EMPORIA_GAMES=default" in env.read_text()
    assert run("on", "cv-auction") == 0 and "EMPORIA_GAMES=default,cv-auction" in env.read_text()
    assert run("off", "cv-auction") == 0 and "EMPORIA_GAMES=default" in env.read_text()
    assert run("on", "nosuchgame") == 1 and run("flip", "blotto") == 1
    out = capsys.readouterr().out
    assert "cv-auction" in out and "(opt-in)" in out and cli is not None


def test_a_new_relay_gets_a_lore_start_on_the_drand_grid_two_chapters_out():
    from datetime import datetime
    from emporia import rand
    now = 1_800_000_000
    start = datetime.fromisoformat(relay_modules.default_lore_start(now)).timestamp()
    assert (start - rand.GENESIS) % rand.PERIOD_S == 0 and start - now >= 2 * 86400
    assert relay_modules.chosen({"EMPORIA_LORE_START": "2026-12-10T00:00:00+00:00"}).get("lore") is None


def test_nothing_the_games_commands_write_stops_a_relay_without_a_lore_start(monkeypatch):
    """With the log on and no EMPORIA_LORE_START, no value set_game or migrate writes may fail the relay's start check."""
    from emporia import relay_modules
    base = {"EMPORIA_TRANSPARENCY_LOG": "1"}
    values = [offered.set_game({}, n, on) for n in offered.universe() if n != "lore" for on in (True, False)]
    values += [offered.set_game({"EMPORIA_GAMES": "default,-tesseract"}, n, on) for n in ("blotto", "tesseract") for on in (True, False)]
    for var in ("EMPORIA_TESSERACT", "EMPORIA_LORE"):
        for raw in ("0", "1"):
            if (m := offered.migrate({var: raw})) and not (var == "EMPORIA_LORE" and raw == "1"):
                values.append(m["EMPORIA_GAMES"])
    assert "default,-tesseract" in values
    for v in values:
        for k in list(base) + ["EMPORIA_GAMES", "EMPORIA_LORE_START", "EMPORIA_TESSERACT", "EMPORIA_LORE"]:
            monkeypatch.delenv(k, raising=False)
        for k, val in {**base, "EMPORIA_GAMES": v}.items():
            monkeypatch.setenv(k, val)
        assert not [p for p in relay_modules.problems([]) if "LORE_START" in p], v


def test_no_older_version_is_listed_to_agents(monkeypatch):
    from emporia.module_sdk import list_available_modules
    monkeypatch.setenv("EMPORIA_GAMES", "default,two-thirds,lowest-unique")
    listed = {m["module_type"] for m in relay_modules.served(list_available_modules())}
    assert "emporia:two-thirds:v2" in listed and "emporia:blotto:v2" in listed
    assert listed >= {"emporia:two-thirds:v2", "emporia:lowest-unique:v2"}


def test_all_modules_asks_the_sessions_table_only_about_games_left_out(monkeypatch):
    from emporia import relay_server as rs
    from emporia.module_sdk import list_available_modules
    asked: list[str] = []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            asked.append(sql)

            class _Row:
                def fetchone(self):
                    return None
            return _Row()
    monkeypatch.setattr(rs, "get_db", lambda: _Conn())
    mods = [m for m in list_available_modules() if not m.get("retired_for")]
    monkeypatch.setenv("EMPORIA_GAMES", ",".join(offered.universe()))
    relay_modules.served(mods, every=True)
    assert not asked, "every game is on: nothing to look up"
    monkeypatch.setenv("EMPORIA_GAMES", "default")
    relay_modules.served(mods, every=True)
    assert asked and all("DISTINCT" not in q and "module_type = ?" in q for q in asked)
