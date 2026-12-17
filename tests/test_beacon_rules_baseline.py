"""The test files that play a beacon game with the round rules off, as a list that only gets shorter.

The suite's legacy mode (`conftest.rand_testmode`) lets a test name any round and stands a made-up signature in
for the beacon, so the rules a relay and a player's machine apply are not in force. A test that plays a beacon
game under the real rules asks for the test beacon (`beacon_chain`, or `@pytest.mark.real_beacon`:
`tests/beacon_chain.py`). `tests/fixtures/beacon_rules_off.txt` names the files that still play in legacy mode:

* a file that plays a beacon game and is not on the list fails here: a new file uses `real_beacon`;
* a file on the list that no longer plays one in legacy mode (moved to the real rules, or gone) fails here too,
  so the list is cut when a file is moved.

What counts as playing one is read from the source (`plays_in_legacy_mode`): the file names a beacon game (its
module type, its python module, or one of the suite's game drivers) and enters or steps a game, or it uses the
legacy stand-ins themselves (`make_test_commit`, `fake_beacon_sig`).
"""

from __future__ import annotations

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent
LIST = TESTS / "fixtures" / "beacon_rules_off.txt"

#: The legacy stand-ins: a file that uses one plays with the rules off whatever else it says.
_STAND_INS = re.compile(r"\b(make_test_commit|fake_beacon_sig|RAND_SECRETS)\b")
#: A game is entered or stepped: on the relay, through a module's own functions, or through a suite driver.
_PLAYS = re.compile(r"/sessions\b|\binitial_state\b|\bapply_action\b|\bcreate_session\b|\bchallenge\(|\bWorld\(|"
                    r"\bplay\(|\bDRIVERS\b")
#: A test of the real rules.
_REAL = re.compile(r"\breal_beacon\b|\bbeacon_chain\b")
#: A file that names a beacon game only as text (a filter value, a doc line) and plays none says so on a line of its own.
_TEXT_ONLY = re.compile(r"^# beacon-rules: names a beacon game as text only\b", re.M)


def beacon_game_names() -> re.Pattern[str]:
    """What names a beacon game in a test's source: each registered game that commits to secrets or names a round
    at its creation, by module type and by python module, and the suite's drivers that play them."""
    from emporia.module_sdk import MODULE_REGISTRY, InteractionModule, load_bundled_modules
    load_bundled_modules()
    names = {"e2e_tesseract", "game_golden_driver", "weights_round"}
    for module_type, cls in MODULE_REGISTRY.items():
        if getattr(cls, "USES_RAND", False):
            names.add(module_type.rsplit(":", 1)[0])                    # emporia:spillway
            names.add("modules." + cls.__module__.rsplit(".", 1)[-1])   # modules.spillway
            names.add("modules import " + cls.__module__.rsplit(".", 1)[-1])
        elif cls.creation_round is not InteractionModule.creation_round:
            names.add('"dealt"')
    return re.compile("|".join(re.escape(n) for n in sorted(names)))


def plays_in_legacy_mode(source: str, games: re.Pattern[str]) -> bool:
    if _REAL.search(source):
        return False
    if _TEXT_ONLY.search(source) and not _STAND_INS.search(source):
        return False                                        # a stand-in still counts: the marker covers names, not play
    return bool(_STAND_INS.search(source) or (games.search(source) and _PLAYS.search(source)))


def legacy_files() -> list[str]:
    games = beacon_game_names()
    return sorted(str(p.relative_to(TESTS)) for p in TESTS.rglob("test_*.py")
                  if p.name != Path(__file__).name and plays_in_legacy_mode(p.read_text(), games))


def listed() -> list[str]:
    return [line.strip() for line in LIST.read_text().splitlines() if line.strip() and not line.startswith("#")]


def test_a_new_file_that_plays_a_beacon_game_uses_the_real_rules():
    new = sorted(set(legacy_files()) - set(listed()))
    assert not new, ("these test files play a beacon game with the round rules off and are not in "
                     f"tests/fixtures/beacon_rules_off.txt: {new}. A new file plays under the real rules: ask for "
                     "the `beacon_chain` fixture (tests/beacon_chain.py); the list only gets shorter")


def test_the_list_names_no_file_that_no_longer_needs_it():
    stale = sorted(set(listed()) - set(legacy_files()))
    assert not stale, ("these files are in tests/fixtures/beacon_rules_off.txt and no longer play a beacon game in "
                       f"legacy mode (moved to the real rules, renamed or gone): {stale}. Take them off the list")


def test_the_list_is_sorted_and_names_each_file_once():
    names = listed()
    assert names == sorted(set(names))
