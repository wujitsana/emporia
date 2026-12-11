"""Metamorphic tests of the record check (2.1.3): what must not change a verdict, and what must never improve one.

(a) A change that keeps the record's meaning keeps every reader's verdict: the order of the keys of the JSON, a player
    renamed after the game (its stable id kept), the same game exported to JSON text and read back.
(b) Removing a field never turns a worse verdict into ok (B-VERIFY-2): every key path of a record is a place a field can be
    taken out. A full walk is a thousand reads of a record, so each run takes every guard path of the spec (the signed
    set, the beacon signature, the joins, a participant, each move's step and rationale, a signature) and a fixed
    sample of the rest (`tests/beacon_forgery.py: sample`, a fixed seed). Three starting points:
    * the honest record: with a guard taken out it must not read ok;
    * a consistently forged record (a read FAIL): whatever else is taken out, it must not read ok (a path on the forged
      field itself is left out: taking the lie out is not forging it);
    * a record that reads "unverified" (the signed set left out): whatever else is taken out, it must not read ok.
Every game plays under the real round rules on the test beacon.
"""

from __future__ import annotations

import json
import random

import pytest

from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.test_record_integrity import _rename

pytestmark = pytest.mark.real_beacon

SEED = 20261211
N_HONEST, N_FORGED, N_UNVERIFIED, N_LINE = 25, 25, 25, 15

#: The field each game is forged in for the second walk: one whose forgery is consistent and signed by nobody.
FORGED_IN = {F.DICE: "commit_seat", F.BARGAIN: "stored_move", F.AUCTION: "commit_seat", F.SPILLWAY: "stored_move",
             F.SPILLWAY2: "stored_move",
             F.TESSERACT: "stored_move", F.TESSERACT2: "stored_move", F.BLOTTO: "stored_move"}


def _reordered(value, rng: random.Random):
    if isinstance(value, dict):
        keys = list(value)
        rng.shuffle(keys)
        return {k: _reordered(value[k], rng) for k in keys}
    if isinstance(value, list):
        return [_reordered(v, rng) for v in value]
    return value


def _verdicts(readings) -> dict[str, str]:
    return {k: v.verdict for k, v in readings.items()}


# ── (a) what keeps the meaning keeps the verdict ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("module_type", F.GAMES)
def test_the_order_of_the_keys_changes_no_reader_verdict(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """The three readers read the same record in any order of its keys (the hash chain of the log is over
    sorted keys, the canonical form of the rand block is too)."""
    played = F.honest(relay, module_type)
    base = _verdicts(F.read_all(played.record, played.line, played, monkeypatch, capsys))
    rng = random.Random(SEED)
    record, line = _reordered(played.record, rng), _reordered(played.line, rng)
    assert json.dumps(record) != json.dumps(played.record) or len(played.record) < 2, "the shuffle changed nothing"
    again = _verdicts(F.read_all(record, line, played, monkeypatch, capsys))
    assert again == base, (base, again)


@pytest.mark.parametrize("module_type", [F.DICE, F.AUCTION])
def test_a_player_renamed_after_the_game_keeps_its_verdict_with_its_stable_id(relay, monkeypatch, capsys,  # noqa: F811
                                                                              module_type):
    """B-COMMIT-3: a rename leaves the commitments, the reveals and the log under the name each was made under; the
    stable id finds the player, so `verify_game` and the script read the game as before."""
    played = F.honest(relay, module_type)
    old, new = played.agents[1], "renamed_" + played.agents[1]
    record = played.record
    base = F.read_all(record, played.line, played, monkeypatch, capsys)
    _rename(record, old, new)
    docs = dict(played.docs)
    docs[new] = docs.pop(old)
    game = F.read_game(record)
    script = F.read_script(played.sid, record["session"], record["log"], docs, monkeypatch, capsys)
    assert (game.verdict, script.verdict) == (base["game"].verdict, base["script"].verdict), (game.why, script.why)
    assert game.verdict == F.OK, game.why


@pytest.mark.parametrize("module_type", F.GAMES)
def test_the_same_game_exported_and_read_back_keeps_its_verdict(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """The record and the exported line, written as JSON text (compact, indented, one line of an ndjson
    page) and read back, read as they did."""
    played = F.honest(relay, module_type)
    base = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    for text in (json.dumps(played.line), json.dumps(played.line, indent=2, sort_keys=True),
                 json.dumps(played.line, ensure_ascii=False) + "\n"):
        assert F.read_line(json.loads(text)).verdict == base["line"].verdict
    record = json.loads(json.dumps(played.record, sort_keys=True))
    assert F.read_game(record).verdict == base["game"].verdict


# ── (b) removing a field never improves a verdict ───────────────────────────────────────────────────────────


def _walk(record, readers, chosen, skip=()):
    """The verdict of `record` with each path of `chosen` taken out, `{path: verdict}`; paths on `skip` are left."""
    out = {}
    for path in chosen:
        if F.overlaps(path, list(skip)):
            continue
        out[path] = readers(F.without(record, path))
    return out


@pytest.mark.parametrize("module_type", F.GAMES)
def test_taking_a_guard_out_of_an_honest_record_never_leaves_it_ok(relay, module_type):  # noqa: F811
    """B-VERIFY-2: the spec's guards (`seen`, `seen_signature`, `beacon_sig`, the signed joins, a participant, a move's
    step and rationale, a signature) are each taken out of the honest record and of the honest exported line: the verdict
    is "unverified" or "fail", never "ok". The rest of the sample must still be read (no reader raises on a record with a
    field missing)."""
    played = F.honest(relay, module_type)
    for what, doc, reader, n in (("record", played.record, lambda r: F.read_game(r), N_HONEST),
                                 ("line", played.line, lambda r: F.read_line(r), N_LINE)):
        paths = list(F.walk(doc))
        assert reader(doc).verdict == F.OK
        got = _walk(doc, reader, F.sample(paths, n, SEED))
        guards = {p for p in got if F.is_guard(p)}
        assert guards, f"{module_type}: the {what} has no guard path to take out"
        bad = {p: got[p].verdict for p in guards if got[p].verdict == F.OK}
        assert not bad, f"{module_type}: with a guard of the {what} taken out it still reads ok: {sorted(bad, key=repr)[:6]}"


@pytest.mark.parametrize("module_type", F.GAMES)
def test_taking_a_field_out_of_a_forged_record_never_makes_it_ok(relay, module_type):  # noqa: F811
    """B-VERIFY-2: a consistently forged record reads FAIL; whichever other field is taken out of it, it never reads ok
    (a path on the forged field itself is left alone)."""
    played = F.honest(relay, module_type)
    forged = F.forge(played, relay.chain, F.FIELDS[FORGED_IN[module_type]])
    assert F.changed(played, forged)
    record = forged.rec
    assert F.read_game(record).verdict == F.FAIL, "the forged record does not read as a failure to begin with"
    lie = F.diff_paths(played.record, record)
    got = _walk(record, F.read_game, F.sample(list(F.walk(record)), N_FORGED, SEED + 1), skip=lie)
    bad = {p: v.verdict for p, v in got.items() if v.verdict == F.OK}
    assert not bad, f"{module_type}: a forged record reads ok with a field taken out: {sorted(bad, key=repr)[:6]}"


@pytest.mark.parametrize("module_type", [m for m in F.GAMES if m != F.BLOTTO])
def test_taking_a_field_out_of_an_unverified_record_never_makes_it_ok(relay, module_type):  # noqa: F811
    """B-VERIFY-2, B-N1-4: a record whose players signed no set of earlier commitments (what a 2.1.2 client's game also
    lacks) reads "unverified"; whatever else is taken out of it, it never reads ok."""
    played = F.honest(relay, module_type)
    record = played.record
    for commits in (record["session"]["config"]["rand"]["commits"], record["session"]["state"]["data"]["rand"]["commits"]):
        for c in commits.values():
            c.pop("seen", None)
            c.pop("seen_signature", None)
    assert F.read_game(record).verdict == F.FAIL, "its players signed `seen` as a guard: dropping it fails (B-VERIFY-11)"
    for j in record["session"]["creation"]["joins"].values():       # a 2.1.2 client's game signs no settings
        j.pop("settings", None)
    assert F.read_game(record).verdict == F.UNVERIFIED, F.read_game(record).why
    lie = F.diff_paths(played.record, record)
    got = _walk(record, F.read_game, F.sample(list(F.walk(record)), N_UNVERIFIED, SEED + 2), skip=lie)
    bad = {p: v.verdict for p, v in got.items() if v.verdict == F.OK}
    assert not bad, f"{module_type}: an unverified record reads ok with a field taken out: {sorted(bad, key=repr)[:6]}"
