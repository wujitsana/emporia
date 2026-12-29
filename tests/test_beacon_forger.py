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


def test_the_script_reads_an_honest_game_the_same_when_it_cannot_reach_drand(relay, monkeypatch, capsys):  # noqa: F811
    """B-VERIFY-1: a machine that cannot reach drand is not a forged record. The script checks the stored signature under
    the pinned key, which is the whole proof; asking drand for the same round only compares it with itself. With drand
    out of reach it said FAIL (audit 12-22); it now says what it could not ask and reads the game as `--offline` does."""
    from emporia import beacon
    played = F.honest(relay, F.DICE)
    offline = F.read_script(played.sid, played.record["session"], played.record["log"], played.docs, monkeypatch, capsys)
    assert offline.verdict == F.OK, offline.why
    monkeypatch.setattr(beacon, "fetch", lambda round_no, get, *a, **k: None)
    cut_off = F.read_script(played.sid, played.record["session"], played.record["log"], played.docs, monkeypatch, capsys,
                            tail=4000, offline=False)
    assert cut_off.verdict == F.OK and "FAIL" not in cut_off.why and "drand was not reached" in cut_off.why, cut_off.why


def test_every_field_of_the_matrix_is_forged_somewhere_and_the_blind_spots_are_named():
    """The matrix is not silently empty: each field applies to at least one game (the `Cannot` skips are reasons, not a
    way out), and every script blind spot names a real (game, field)."""
    assert len(F.FIELDS) >= 15 and len(F.GAMES) >= 8 and len(F.WITNESS_FIELDS) >= 7
    for module_type, name in F.SCRIPT_BLIND:
        assert module_type in F.GAMES and name in F.FIELDS
    for module_type, name in F.KNOWN_GAPS:
        assert module_type in F.GAMES and name in F.FIELDS


def _last_bid(side: F.Side) -> tuple[dict, str]:
    entry = [e for e in side.log if e.get("action") == "reveal" and "move" in (e.get("payload") or {})][-1]
    return entry, entry["sender"]


@pytest.mark.parametrize("module_type", [F.AUCTION, F.MEASURE])
def test_an_opening_that_is_not_the_sealed_move_is_not_a_stored_move(relay, module_type):  # noqa: F811
    """B-REPLAY-3: the state and the log agree on another move than the one sealed (what a player that signs its opening
    again would give). A game with commitments is not replayed, so the tie of stored moves to the log says it. Tesseract's
    check is in its `rand_problem`; the games that are replayed have `opening_problem`."""
    side = F.Forge(F.honest(relay, module_type), relay.chain).sides[0]
    module = F.module_of(module_type)
    assert module.stored_moves_problem(side.data, side.log)[0] == ""
    entry, who = _last_bid(side)
    if module_type == F.AUCTION:
        entry["payload"]["move"] = side.data["revealed"][who] = entry["payload"]["move"] + 1
    else:
        other = {**entry["payload"]["move"], "guess": 1 if entry["payload"]["move"]["guess"] > 50 else 100}
        entry["payload"]["move"] = side.data["history"][3]["moves"][who] = other
    why, _ = module.stored_moves_problem(side.data, side.log)
    assert "sealed" in why, why
    if module_type == F.AUCTION:        # an opening whose seal is in neither the state nor the log
        side = F.Forge(F.honest(relay, module_type), relay.chain).sides[0]
        entry, who = _last_bid(side)
        del side.data["commitments"][who]
        log = [e for e in side.log if not (e.get("action") == "commit" and e.get("sender") == who)]
        assert "no seal" in module.stored_moves_problem(side.data, log)[0]


# ── the witness forgeries (2.1.3, B-WITNESS-1 to 7): what a relay working with one player can do to the log ────

def _witness_cases():
    for module_type in F.GAMES:
        for name in F.WITNESS_FIELDS:
            yield pytest.param(module_type, name, id=f"{module_type.split(':')[1]}{module_type.split(':')[2]}-{name}")


def _forged_witness(relay, module_type, name):  # noqa: F811
    """The honest game of `module_type` with the witness forgery `name` made consistent, or the case skipped."""
    played = F.honest(relay, module_type)
    try:
        forged = F.forge(played, relay.chain, F.WITNESS_FIELDS[name])
    except F.Cannot as why:
        pytest.skip(str(why))
    assert F.changed(played, forged), "the forger changed nothing: the case proves nothing"
    return played, forged


@pytest.mark.parametrize(("module_type", "name"), list(_witness_cases()))
def test_a_relay_working_with_one_player_cannot_make_any_reader_say_ok_of_a_log_it_arranged(
        relay, monkeypatch, capsys, module_type, name):  # noqa: F811
    """B-WITNESS-2 (6a: an earlier entry signed again at the same step by its own signer, the relay having let others act;
    a witness `prev` pointed at another block; a leave moved), B-WITNESS-3 (a `sights` head that is no block before the
    act), B-WITNESS-4 (a Tesseract seal moved after an open of its round), B-WITNESS-7 (every witness stripped; 6g:
    `unconfirmed` stamped on a played game): in every game that draws from the beacon, `verify_game`, `verify_line` and
    `scripts/verify_beacon.py` each give the verdict the field owes: FAIL, except a record whose acts all lost their
    witness, which reads "unverified" (`WITNESS_REQUIRED`, which no 2.1.2 client plays: FAIL), never ok."""
    field = F.WITNESS_FIELDS[name]
    played, forged = _forged_witness(relay, module_type, name)
    readings = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    want = field.says(module_type)
    wrong = {r: (readings[r].verdict, readings[r].why) for r in field.readers if readings[r].verdict != want}
    assert not wrong, f"a forged {name} in {module_type} should read {want}: {wrong}"


@pytest.mark.parametrize(("module_type", "name"), [p for p in _witness_cases() if p.values[1] != "witness_unconfirmed"])
def test_the_witness_reading_gives_the_rule_of_the_field_and_not_a_neighbors(relay, module_type, name):  # noqa: F811
    """B-WITNESS-2 to 4, B-WITNESS-7: the record's witness reading (`beacon_game.witness_finding`, the one every reader
    calls) says the field's own rule, so the matrix above does not pass on the signed step numbers or a neighbor rule
    alone: a witness not naming the entry just before (the re-signed entry's follower, a `prev` pointed elsewhere, a
    leave put where it was not made), a sight of no block before the act, a seal after an open, an act with no witness."""
    from emporia import beacon_game
    field = F.WITNESS_FIELDS[name]
    _, forged = _forged_witness(relay, module_type, name)
    status, why = beacon_game.witness_finding(F.module_of(module_type), forged.rec["session"], forged.rec["log"])
    want = beacon_game.FAIL if field.says(module_type) == F.FAIL else beacon_game.UNCHECKED
    assert status == want and field.rule in why, (status, why)


@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_played_game_the_relay_marks_unconfirmed_fails_with_the_reason_the_spec_gives(relay, module_type):  # noqa: F811
    """B-WITNESS-7 (6g), direct: `unconfirmed` stamped on a played game fails the record check with the reason the spec
    gives (the relay's own note that a seat did not confirm the closed table, beside the moves of a table it ended)."""
    _, forged = _forged_witness(relay, module_type, "witness_unconfirmed")
    got = F.read_game(forged.rec)
    assert got.verdict == F.FAIL and "did not confirm" in got.why, got
