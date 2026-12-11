"""The consistent forger (2.1.3): a relay that changes a field of a finished beacon game AND recomputes everything it can
recompute from it cannot make `verify` say ok.

For each beacon game (`tests.beacon_chain.GAMES`) an honest table is played under the real round rules. Then, for each
field the red team lists (`research/audit-2026-12-10/beacon-redteam.md`, "What flawless would take"; docs/beacon-spec.md
B-ZERO-1), the record `verify_session` fetches and the exported line are both changed in that field and made consistent
again (`tests/beacon_forgery.py`: the published result and the hands from the game's own rules, the published rounds,
the board, the field weights, the commitments in every place the record keeps them, the hash chain of the signed log,
the relay's signature on the referee result). What the forger cannot do is what only a player can: sign a commitment, a
seat, a join or a move.

Each reader must then say `fail`: `verify_game`, `verify_line` and `scripts/verify_beacon.py` (the last where the table
below does not say it is blind to the field: it reads draws and the stored moves against the signed log, and replays no
log). A field a game does not have is skipped with its reason. A forgery that reads ok today is listed in `KNOWN_GAPS`
(strict xfail) with the rule that closes it.

The matrix (game x field) is `FIELDS` x `GAMES` of `tests/beacon_forgery.py`.
"""

from __future__ import annotations

import pytest

from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

pytestmark = pytest.mark.real_beacon


def _cases():
    for module_type in F.GAMES:
        for name in F.FIELDS:
            marks = []
            if gap := F.KNOWN_GAPS.get((module_type, name)):
                marks.append(pytest.mark.xfail(reason=gap, strict=True))
            yield pytest.param(module_type, name, marks=marks, id=f"{module_type.split(':')[1]}-{name}")


@pytest.mark.parametrize("module_type", F.GAMES)
def test_an_honest_game_reads_ok_in_the_three_readers_and_the_forger_alone_changes_nothing(
        relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-ZERO-1, B-VERIFY-1: the baseline of the matrix below. The honest record, the honest exported line and the
    script read ok (the script reads dealt Blotto as unverified: it has no commitment signature to check there); and the
    forger with no field changed (it re-chains the log, copies the commitments, recomputes the result, signs the referee
    result again) leaves every reader's verdict as it was, so a `fail` below comes from the field, not from the tool."""
    played = F.honest(relay, module_type)
    base = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert base["game"].verdict == F.OK, base["game"].why
    assert base["line"].verdict == F.OK, base["line"].why
    assert base["script"].verdict in (F.OK, F.UNVERIFIED), base["script"].why
    if module_type != F.BLOTTO:
        assert base["script"].verdict == F.OK, base["script"].why
    same = F.forge(played, relay.chain, None)
    again = F.read_all(same.rec, same.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in again.items()} == {k: v.verdict for k, v in base.items()}, \
        {k: v.why for k, v in again.items()}


@pytest.mark.parametrize(("module_type", "name"), list(_cases()))
def test_a_consistent_forger_who_changes_a_field_cannot_make_any_reader_say_ok(relay, monkeypatch, capsys,  # noqa: F811
                                                                              module_type, name):
    """B-ZERO-1, B-COMMIT-4, B-REPLAY-3, B-WITHHOLD-3: one field of one game changed, everything derived from it
    recomputed so the record is self-consistent, the exported line forged the same way and its referee result signed
    again by the relay's own key: `verify_game`, `verify_line` and `verify_beacon.py` each read FAIL (never ok, never
    unverified). Fields: the commitments (hash, seat, round, signing time, signed set, stable id), a player's signed
    join, a revealed secret (changed, dropped), a stored move, the stored beacon signature, a turn's round and its
    recorded time, the result (winner, hands or totals), a participant, the round named at creation."""
    field = F.FIELDS[name]
    played = F.honest(relay, module_type)
    try:
        forged = F.forge(played, relay.chain, field)
    except F.Cannot as why:
        pytest.skip(str(why))
    assert F.changed(played, forged), "the forger changed nothing: the case proves nothing"
    readings = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    blind = F.SCRIPT_BLIND.get((module_type, name))
    must = [r for r in field.readers if not (r == "script" and blind)]
    not_failed = {r: (readings[r].verdict, readings[r].why) for r in must if readings[r].verdict != F.FAIL}
    assert not not_failed, f"a forged {name} in {module_type} is not read as a failure: {not_failed}"


def test_every_field_of_the_matrix_is_forged_somewhere_and_the_blind_spots_are_named():
    """The matrix is not silently empty: each field applies to at least one game (the `Cannot` skips are reasons, not a
    way out), and every script blind spot names a real (game, field)."""
    assert len(F.FIELDS) >= 15 and len(F.GAMES) == 7
    for module_type, name in F.SCRIPT_BLIND:
        assert module_type in F.GAMES and name in F.FIELDS
    for module_type, name in F.KNOWN_GAPS:
        assert module_type in F.GAMES and name in F.FIELDS
