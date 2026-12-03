"""Taking the Lore out (`games off lore`) lets a chapter already sealed finish, and starts nothing new."""

from __future__ import annotations

import e2e_lore as E

from tests.test_lore_relay import _to, raw_passage, raw_reveal, raw_seal, roles
from tests import test_lore_relay as LR

mk = LR.mk                                                          # the fixture


def test_taking_the_lore_out_lets_a_chapter_already_sealed_open_but_starts_nothing_new(mk, monkeypatch):
    w, names = mk(6)
    w.activity(w.start + 0.8 * w.epoch, names)
    _to(w, 1, 0.04)
    scr = [n for n, r in roles(w, names).items() if r == "scribe"]
    cites = E.pick_cites(w, "1")
    sealed = raw_passage(w, scr[0], "Nothing of the drawn word here at all.", cites)
    assert sealed["seal"].status_code == 200
    late = raw_passage(w, scr[1], "Another page that never meets the drawn word.", cites, seal=False)
    monkeypatch.setenv("EMPORIA_GAMES", "default,-lore")               # the operator takes the Lore out
    assert raw_seal(w, scr[1], "1", "passage", "0" * 64).status_code == 404, "no new seal"
    _to(w, 1, 0.40)
    assert raw_reveal(w, scr[0], sealed).status_code == 200, "a seal already made still opens"
    assert raw_reveal(w, scr[1], late).status_code == 404, "and nothing unsealed does"
