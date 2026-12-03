"""Taking the Lore out (`games off lore`) lets a chapter already sealed finish, and starts nothing new."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import e2e_lore as E

from tests.test_lore_relay import _to, raw_passage, raw_reveal, roles, wire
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
    rid = w.get("/lore").json()["relay_id"]                              # read while the Lore is still offered
    monkeypatch.setenv("EMPORIA_GAMES", "default,-lore")               # the operator takes the Lore out
    assert _seal(w, rid, scr[1], "0" * 64).status_code == 404, "no new seal"
    _to(w, 1, 0.40)
    assert raw_reveal(w, scr[0], sealed).status_code == 200, "a seal already made still opens"
    assert raw_reveal(w, scr[1], late).status_code == 404, "and nothing unsealed does"


def _seal(w, rid: str, agent: str, commitment: str):
    """`raw_seal` with the relay id already in hand (the Lore's own read is closed once it is taken out)."""
    from emporia import identity
    at = w.clock.iso()
    sig = identity.sign(wire.signed_lore_seal_payload(rid, "1", "passage", commitment, w.stable(agent), at), agent)
    return w.client.post("/lore/chapters/1/seal", headers=w.token(agent),
                         json={"what": "passage", "commitment": commitment, "at": at, "signature": sig})
