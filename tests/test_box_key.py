"""B-ZERO-3: every game takes a `box` key in a move's payload and ignores it, so that a later release can seal a value in
a timelock box without a 2.1.3 relay refusing it (Tesseract refuses a payload key it does not know).

What changes, exactly: a move's payload may carry `box`, a text of 1 to `turn_witness.BOX_MAX` characters; the relay (and
every reader that applies a logged move: `verify`, the replay of a leave's table) gives the game the payload without it
(`turn_witness.as_played`). The key is the signer's own signed bytes, so a relay can neither add one nor strip one; it decides
no draw, no result and no clock, since no game reads it; and it is bounded so that it cannot bloat the public log.
"""

from __future__ import annotations

import json

import pytest

from emporia import turn_witness
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon


def test_a_box_is_bounded_text_and_left_out_of_what_the_game_reads():
    """B-ZERO-3: `box_problem` takes text of 1 to BOX_MAX characters and nothing else; `as_played` leaves the witness and the
    box out and every other key as it was."""
    assert turn_witness.box_problem({"commitment": "x"}) == ""
    assert turn_witness.box_problem({"box": "ab" * 40}) == ""
    assert turn_witness.box_problem({"box": "a" * turn_witness.BOX_MAX}) == ""
    for bad in ("", "a" * (turn_witness.BOX_MAX + 1), 5, None, {"x": 1}, ["a"], True):
        assert turn_witness.box_problem({"box": bad}), bad
    payload = {"commitment": "c" * 64, "epoch": 1, "box": "ab" * 40, "witness": {"prev": "0" * 64, "seen": 3}}
    assert turn_witness.as_played(payload) == {"commitment": "c" * 64, "epoch": 1}
    assert turn_witness.without(payload) == {"commitment": "c" * 64, "epoch": 1, "box": "ab" * 40}     # the client's own view
    assert turn_witness.as_played({"a": 1}) == {"a": 1} and turn_witness.as_played("x") == "x"


def _with_box(monkeypatch, box: str) -> None:
    """Every act this table's clients sign carries `box` (what a later release's client would send with a sealed move)."""
    real = turn_witness.fill

    def fill(cls, action, payload, *args, **kwargs):
        out = real(cls, action, payload, *args, **kwargs)
        return {**out, turn_witness.BOX_KEY: box} if isinstance(out, dict) else out

    monkeypatch.setattr(turn_witness, "fill", fill)


@pytest.mark.parametrize("module_type", (F.TESSERACT2, F.AUCTION, F.DICE))
def test_a_game_whose_every_move_carries_a_box_plays_and_reads_ok_and_no_game_stored_it(relay, monkeypatch, module_type):  # noqa: F811
    """B-ZERO-3: Tesseract v2 (which refuses a payload key it does not know), the auction (sealed bids) and Liar's dice play to
    their end with a box on every act, the log keeps each box as signed, the game's state holds none, and every reader says ok."""
    _with_box(monkeypatch, "ab" * 40)
    t = relay.table(BC.GAMES[module_type]).open().deal()
    assert t.play()["status"] == "completed", t.last
    p = F.played_from(relay, t)
    boxed = [e for e in p.record["log"] if isinstance(e.get("payload"), dict) and turn_witness.BOX_KEY in e["payload"]]
    assert boxed, "no logged act carries the box the clients signed"
    kept = json.dumps((p.record["session"].get("state") or {}).get("data"))
    assert f'"{turn_witness.BOX_KEY}"' not in kept and "ab" * 40 not in kept, \
        "a game kept the box in its state: nothing may read it"        # the key and the value: "box" alone turns up in a signature
    assert F.read_game(p.record).verdict == F.OK
    assert F.read_line(p.line).verdict == F.OK


def test_a_box_that_is_not_bounded_text_is_refused_and_a_relay_cannot_change_one(relay, monkeypatch):  # noqa: F811
    """B-ZERO-3: a box longer than BOX_MAX is a 400 (the move is not taken); a box a relay edited after the move was signed
    is a signature that does not hold (the box is inside the signed payload)."""
    game = BC.GAMES[F.DICE]
    t = relay.table(game).open().deal()
    me = BC.data_of(t.state())["to_move"]
    _with_box(monkeypatch, "a" * (turn_witness.BOX_MAX + 1))
    refused = t.tool(me, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, BC.WHY)
    assert not BC.landed(refused), refused
    _with_box(monkeypatch, "ab" * 40)
    assert BC.landed(t.tool(me, "submit_action", t.sid, "bid", {"quantity": 1, "face": 2}, BC.WHY))
    assert t.play()["status"] == "completed"
    p = F.played_from(relay, t)
    first = next(e for e in p.record["log"] if isinstance(e.get("payload"), dict) and turn_witness.BOX_KEY in e["payload"])
    first["payload"] = {**first["payload"], turn_witness.BOX_KEY: "cd" * 40}
    F.rechain(p.record["log"])
    report = F.read_game(p.record)
    assert report.verdict == F.FAIL and "signature" in report.why
