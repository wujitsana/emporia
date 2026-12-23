"""B-VERIFY-11: the rules a record is checked and settled under are the signed settings', not the state's own copy.

A game copies its settings into its state at the start and reads them there from then on. The players sign the
settings; the copy is the relay's. `game_settings.state_problem` holds the copy to the settings for every game, with
nothing for a game to declare, and `beacon_game.check_record` (every reader's one record check) FAILS a difference.
The forger's matrix (`tests/test_beacon_forger.py`: `state_rule`, `state_practice`, `config_rule_only`) shows it on real
signed games in the three readers; here every game and every setting is walked on the game's own starting state, with
no relay and no clock.
"""

from __future__ import annotations

import copy
import json
import sys
from typing import Any

import pytest

from emporia import game_settings
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules

load_bundled_modules()
pytestmark = [pytest.mark.real_beacon, pytest.mark.usefixtures("beacon_chain")]


def _commits(n: int) -> dict[str, dict[str, Any]]:
    return {f"p{i}": {"hash": f"{i + 1:02x}" * 32, "beacon_round": 5000 + i, "seat": i, "stable_id": f"s{i}",
                      "at": "2026-01-01T00:00:00+00:00", "signature": "x"} for i in range(n)}


def _tables() -> list[Any]:
    """One table per game that draws from the beacon (the games `beacon_game.check_record` reads) and seat count the game
    takes, under plain settings and a few that are not the defaults: `(module, players, config)`."""
    out = []
    for module_type, cls in sorted(MODULE_REGISTRY.items()):
        if not (getattr(cls, "USES_RAND", False) or module_type.startswith("emporia:blotto:")):
            continue        # a game that draws nothing is replayed from its settings and the signed log (B-REPLAY-1)
        for n in range(2, 7):
            if not getattr(cls, "MIN_PARTICIPANTS", 2) <= n <= getattr(cls, "MAX_PARTICIPANTS", 2):
                continue
            for extra in ({}, {"ones_wild": True}, {"practice": True}, {"dealt": True, "weights_round": 6000}):
                config: dict[str, Any] = {"players": n, **extra}
                if getattr(cls, "USES_RAND", False):
                    config["rand"] = {"scope": "sess_x", "commits": _commits(n)}
                players = [f"p{i}" for i in range(n)]
                try:
                    ok, _ = cls().validate_config({k: v for k, v in config.items() if k != "rand"})
                    cls().initial_state(players, config)
                except Exception:  # noqa: BLE001 - settings this game does not take: not a table of it
                    continue
                if ok:
                    out.append(pytest.param(cls, players, config, id=f"{module_type.split(':')[1]}-{n}-{'-'.join(extra) or 'plain'}"))
    return out


TABLES = _tables()


def _session(cls: Any, players: list[str], config: dict[str, Any]) -> dict[str, Any]:
    data = json.loads(json.dumps(cls().initial_state(players, config).data, default=str))
    return {"participants": players, "config": config, "state": {"data": data}}


def _others(value: Any) -> list[Any]:
    """Other values a relay could write over a stored number or yes/no: of its kind, and of another type that the
    game's code would read much the same way."""
    if isinstance(value, bool):
        return [not value, 0 if value else 1, "" if value else "yes"]
    return [value + 1, value - 1, str(value + 1), value + 0.5]


def _settings_in_state(cls: Any, players: list[str], config: dict[str, Any], data: dict[str, Any]) -> list[str]:
    return [k for k, v in data.items() if k not in game_settings.EXCLUDED and isinstance(v, (bool, int, float))
            and game_settings._is_setting(cls(), players, config, k, v, v)]


def test_the_walk_covers_every_game_that_draws_and_finds_their_rules():
    """The walk below is not empty: every bundled game is in it, and the rules the audit named are found as settings
    of their state (Liar's dice: the dice and `ones_wild`; the auction: the spread; Tesseract: the move limit)."""
    walked = {p.values[0].__module__.rsplit(".", 1)[-1] for p in TABLES}
    assert {"liars_dice", "bargain", "cv_auction", "spillway", "spillway_v2", "tesseract", "blotto"} <= walked, walked
    found: dict[str, set[str]] = {}
    for p in TABLES:
        cls, players, config = p.values
        found.setdefault(cls.__module__.rsplit(".", 1)[-1], set()).update(
            _settings_in_state(cls, players, config, _session(cls, players, config)["state"]["data"]))
    assert {"dice", "ones_wild", "players", "max_bids", "move_time_limit_s", "reveal_window_s"} <= found["liars_dice"]
    assert "spread" in found["cv_auction"] and "drops" in found["spillway_v2"] and "max_offers" in found["bargain"]
    assert {"move_time_limit_s", "practice"} <= found["tesseract"] and "battlefields" in found["blotto"]


@pytest.mark.parametrize(("cls", "players", "config"), TABLES)
def test_a_rule_changed_only_in_the_stored_state_is_found_for_every_setting_of_every_game(cls, players, config):
    """The state the game starts from passes; so does the same state after play moved every key that is not a setting;
    and every setting the state keeps, written over with another value (of its kind or of another type), is named."""
    sess = _session(cls, players, config)
    assert game_settings.state_problem(cls(), sess) == ""
    data = sess["state"]["data"]
    settings = _settings_in_state(cls, players, config, data)
    moved = copy.deepcopy(sess)
    for k, v in data.items():
        if k in settings or k in game_settings.EXCLUDED:
            continue
        moved["state"]["data"][k] = ([{"x": 1}] if isinstance(v, list) else {"a": 1} if isinstance(v, dict) or v is None
                                     else (not v) if isinstance(v, bool) else v + 1 if isinstance(v, (int, float))
                                     else "2027-01-01T00:00:00+00:00")
    assert game_settings.state_problem(cls(), moved) == "", "a key the play moves was read as a changed rule"
    for k in settings:
        for other in _others(data[k]):
            forged = copy.deepcopy(sess)
            forged["state"]["data"][k] = other
            why = game_settings.state_problem(cls(), forged)
            assert k in why and "no player signed" in why, (k, data[k], other, why)


@pytest.mark.parametrize(("cls", "players", "config"), TABLES)
def test_every_setting_a_game_takes_is_kept_in_its_state_under_its_own_name(cls, players, config):
    """What a new game gets for free rests on one habit of every game here: a setting that changes the starting state
    changes the key of its own name there (and at most keys the check also reads as settings, or a time). A game that
    kept a rule under another name would be outside the check, and fails here."""
    module = sys.modules[cls.__module__]
    defaults = {k: v for k, v in (getattr(module, "DEFAULTS", None) or {}).items() if k != "players"}
    base = _session(cls, players, config)["state"]["data"]
    settings = set(_settings_in_state(cls, players, config, base))
    for key, value in {**defaults, "ones_wild": False, "practice": False}.items():
        if key in config:
            continue
        for other in ([not value] if isinstance(value, bool) else [value + 1, value - 1]):
            try:
                ok, _ = cls().validate_config({**{k: v for k, v in config.items() if k != "rand"}, key: other})
                changed = _session(cls, players, {**config, key: other})["state"]["data"] if ok else None
            except Exception:  # noqa: BLE001 - a value this game does not take
                changed = None
            if changed is None:
                continue
            differs = {k for k in set(base) | set(changed) if base.get(k) != changed.get(k) and not k.endswith("_at")}
            assert differs <= settings, (key, other, sorted(differs - settings))
            break


def test_a_record_of_another_release_and_a_state_that_cannot_be_started_are_left_to_the_other_checks():
    """A key only the stored state holds is not compared, and a record the module cannot start a game from (no players, settings it refuses) is answered by the other checks, never here."""
    cls = MODULE_REGISTRY["emporia:liars-dice:v1"]
    players = ["p0", "p1"]
    config = {"players": 2, "rand": {"scope": "sess_x", "commits": _commits(2)}}
    sess = _session(cls, players, config)
    older = copy.deepcopy(sess)
    older["state"]["data"]["a_key_of_a_later_release"] = 7
    assert game_settings.state_problem(cls(), older) == ""
    assert game_settings.state_problem(cls(), {**sess, "participants": []}) == ""
    assert game_settings.state_problem(cls(), {**sess, "config": {"players": "many"}}) == ""
    assert game_settings.state_problem(cls(), {**sess, "state": {"data": [1, 2]}}) == ""
    same_value = copy.deepcopy(sess)
    same_value["state"]["data"]["ones_wild"] = False
    assert game_settings.state_problem(cls(), same_value) == ""


@pytest.mark.parametrize(("cls", "players", "config"), TABLES)
def test_a_rule_taken_out_of_the_stored_state_is_found(cls, players, config):
    """The rules read a missing key as some default (`data.get("ones_wild") is True`): a game signed with ones wild whose
    stored state lacks the key would settle, and read, as one without."""
    sess = _session(cls, players, config)
    for k in _settings_in_state(cls, players, config, sess["state"]["data"]):
        forged = copy.deepcopy(sess)
        del forged["state"]["data"][k]
        why = game_settings.state_problem(cls(), forged)
        assert f"has no {k}" in why and "no player signed" in why, (k, why)


def test_a_game_that_draws_nothing_is_held_to_its_settings_too():
    """Sealed Blotto draws no round, so the draws' check had nothing to say of it, and a stored `rounds` of 0 turned a win
    on the clock into a draw that read "unverified" like any end on the clock (found on real records, 12-22)."""
    from emporia import beacon_game
    cls = MODULE_REGISTRY["emporia:blotto:v2"]
    sess = _session(cls, ["p0", "p1"], {"move_time_limit_s": 30})
    assert beacon_game.check_record(cls(), sess, None)[0] == beacon_game.UNCHECKED      # (nobody signed the settings here)
    sess["state"]["data"]["rounds"] = 0
    status, why = beacon_game.check_record(cls(), sess, None)
    assert status == beacon_game.FAIL and "rounds = 0" in why
