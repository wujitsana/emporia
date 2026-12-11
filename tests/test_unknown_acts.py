"""B-ZERO-2: an act of a newer version reads "unverified", never "fail".

A signed table act of a kind this release does not know (a future `lapse`, `box`) is skipped for every move and draw, read
"unverified" in every reader, and never makes a client reveal a secret or settle a phase. The forger matrix
(`tests/beacon_forgery.py`: `unknown_table_act`) runs it over every game in every reader (`tests/test_beacon_forger.py`);
these tests name the parts.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from emporia import beacon_game, signed_end, turn_witness, verdict_words
from emporia.game_kit import leavers
from emporia.verify import verify_game
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)
from tests.test_witness_guard import GENESIS, START, block, move

OK, FAIL, UNCHECKED = beacon_game.OK, beacon_game.FAIL, beacon_game.UNCHECKED


def lapse(i: int, who: str, witness: dict[str, Any] | None = None) -> dict[str, Any]:
    pl: dict[str, Any] = {"type": "emporia:lapse:v1", "agent_id": who, "due": 1}
    if witness is not None:
        pl["witness"] = witness
    return {"sender": leavers.LEAVE_SENDER, "action": "lapse", "payload": pl, "signature": "ab" * 32,
            "block_hash": block(i)}


# ── an act of a newer version ────────────────────────────────────────────────────────────────────────────────

def test_what_an_unknown_act_is_and_what_is_never_one():
    """B-ZERO-2: a signed table act (a `type` "emporia:<name>:v<n>", no step) whose action is not in `TABLE_ACTIONS`. A known
    action, a move (a step), or a payload with no `type` is read by the rules that already apply."""
    act = lapse(1, "a")
    assert leavers.is_unknown_act(act) and leavers.not_a_move(act)
    assert not leavers.is_unknown_act({**act, "action": leavers.LEAVE})
    assert not leavers.is_unknown_act({**act, "step_number": 0})
    assert not leavers.is_unknown_act({**act, "payload": {"agent_id": "a"}})
    assert not leavers.is_unknown_act({**act, "payload": {"type": "lapse"}})
    assert not leavers.is_unknown_act({**act, "action": ""})
    assert not leavers.is_unknown_act(GENESIS) and not leavers.is_unknown_act(None)
    assert set(leavers.TABLE_ACTIONS) == {"leave", "leave_unsigned", "rand_confirm", "round_proof"}
    assert not any(leavers.is_unknown_act({**act, "action": a}) for a in leavers.TABLE_ACTIONS)


def test_an_unknown_act_is_skipped_by_the_witness_reading_and_covers_nothing():
    """B-ZERO-2: the witness reading says "unchecked" for it, never a failure (a bare one, a malformed witness, a guarded
    seat's); and its witness is not another seat's cover for a round a move names (a relay could have made it)."""
    first = move(1, "a", {"prev": START, "seen": 5})
    cover = {"prev": block(1), "seen": 1}           # a reading far before round 100, naming the move's block
    status, why = turn_witness.read([GENESIS, first, lapse(2, "b", cover)], ["", "a", "b"], START, {1: 100},
                                    guarded={"a", "b"})
    assert status == UNCHECKED and leavers.UNKNOWN_NOTE in why and "no other seat's signed witness" in why, (status, why)
    real = move(2, "b", {"prev": block(1), "seen": 1})
    assert turn_witness.read([GENESIS, first, real], ["", "a", "b"], START, {1: 100})[0] == OK
    for odd in (lapse(2, "b"), lapse(2, "b", {"junk": 1})):
        assert turn_witness.read([GENESIS, first, odd], ["", "a", "b"], START, {}, guarded={"a", "b"})[0] == UNCHECKED
        assert turn_witness.read([GENESIS, first, odd], ["", "a", "b"], START, {}, required=True)[0] == UNCHECKED


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", F.GAMES)
def test_an_act_of_a_newer_version_reads_unverified_in_every_reader_of_every_game(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-ZERO-2: the honest game with a signed table act of a kind this release does not know after its last act reads
    "unverified" (not ok, not fail) in `verify_game`, the export check and `scripts/verify_beacon.py`; `verify_game` names
    it in its own finding and the plain reason is the one `verdict_words` has for it."""
    played = F.honest(relay, module_type)
    forged = F.forge(played, relay.chain, F.WITNESS_FIELDS["unknown_table_act"])
    got = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.UNVERIFIED for k in F.READERS}, {k: v.why for k, v in got.items()}
    report = verify_game(**copy.deepcopy(forged.rec))
    assert any(f["check"] == "unknown_act" and f["status"] == "unchecked" for f in report["findings"]), report["findings"]
    assert verdict_words.REASONS["unknown_act"] in verdict_words.reasons_of(report["findings"])
    assert not any(f["status"] == "fail" for f in report["findings"]), report["findings"]
    status, _ = beacon_game.check_record(F.module_of(module_type), forged.rec["session"], None, None, forged.rec["log"]) \
        or (OK, "")
    assert status != FAIL


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [m for m in F.GAMES if m != F.BLOTTO])
def test_a_client_reading_the_log_takes_nothing_from_an_unknown_act(relay, module_type):  # noqa: F811
    """B-ZERO-1, B-ZERO-2: the moves a client lets a secret go out on (`signed_end.signed_entries`) are the same with an act
    of a newer version in the log: it is no move, no leave and no end, so it releases nothing and settles no phase."""
    played = F.honest(relay, module_type)
    session, log = played.record["session"], played.record["log"]
    commits = signed_end.commitments(session)
    keys, why = signed_end.pinned_keys(played.sid, commits, played.docs)
    assert not why, why
    before = signed_end.signed_entries(played.sid, commits, keys, log, session)
    assert before, "the honest game has signed moves"
    after = signed_end.signed_entries(played.sid, commits, keys, [*log, lapse(len(log) + 1, played.agents[0])], session)
    assert after == before
