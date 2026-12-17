"""The beacon rules on what a game draws that had no test of their own (docs/beacon-spec.md, Coverage)."""
from __future__ import annotations

import pytest

from emporia import beacon_game, rand
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules


def _drawing_games():
    load_bundled_modules()
    return {t: c for t, c in MODULE_REGISTRY.items() if getattr(c, "USES_RAND", False) and getattr(c, "DRAWS", None)}


def test_every_draw_point_of_a_game_has_its_own_purpose_and_scope_seat_and_purpose_separate_draws():
    """B-DRAW-2: draws are domain-separated per session (the scope), per seat (every private draw) and per draw point (the
    purpose): no two draw points of one game share a purpose, and changing any of scope, seat or purpose changes the draw."""
    games = _drawing_games()
    assert games, "no drawing game declares its draws"
    for module_type, cls in games.items():
        draws = cls.DRAWS
        names = [d.name for d in (*draws.table, *draws.creation)]
        assert len(names) == len(set(names)), (module_type, names)
    sig, secret = b"\x01" * 48, b"\x02" * 32
    assert rand.rand("sess_a", "deal", sig) != rand.rand("sess_b", "deal", sig) != rand.rand("sess_a", "open", sig)
    assert rand.priv("sess_a", 0, "dice", sig, secret) != rand.priv("sess_a", 1, "dice", sig, secret)
    assert rand.priv("sess_a", 0, "dice", sig, secret) != rand.priv("sess_b", 0, "dice", sig, secret)
    assert rand.priv("sess_a", 0, "dice", sig, secret) != rand.priv("sess_a", 0, "gate", sig, secret)


def test_no_spillway_result_is_drawn_from_a_round_a_mover_already_knows():
    """B-GAME-6: Spillway's level rule stays `second`; the coin rule (a flip from a round a mover may already know) is
    measured, not used."""
    from emporia.modules import spillway
    assert spillway.LEVEL_RULE == "second"


def test_a_game_draws_from_its_creation_round_or_its_commitments_never_both_and_from_one_creation_round():
    """B-GAME-9: a game draws from a round named at its creation or from its players' commitments, never both, and all its
    creation draws come from one round; the declaration is refused when the module loads."""
    for module_type, cls in _drawing_games().items():
        draws = cls.DRAWS
        assert not (draws.creation and (draws.table or draws.turn)), module_type
        assert len({(d.round_key, d.when) for d in draws.creation}) <= 1, module_type
    one = beacon_game.Public("deal", round_key="weights_round", when="created")
    with pytest.raises(ValueError):
        beacon_game.Draws(creation=(one,), table=(beacon_game.Public("open"),))
    with pytest.raises(ValueError):
        beacon_game.Draws(creation=(one, beacon_game.Public("deal2", round_key="other_round", when="created")))
