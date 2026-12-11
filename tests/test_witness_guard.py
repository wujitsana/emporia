"""B-WITNESS-8: the `witness` guard.

A 2.1.3 client of a game that draws signs the `witness` guard with its settings claim ("I sign a witness on every act"),
so a verifier reads an act of that seat with no witness as a FAIL, where for a seat without the guard it stays "unverified"
(a 2.1.2 client signs no witness). The forger matrix (`tests/beacon_forgery.py`: `witness_stripped_under_guard`) runs it over
every game in every reader (`tests/test_beacon_forger.py`); these tests name the parts.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from emporia import beacon_game, game_settings, turn_witness
from emporia import mcp_server as ms
from emporia.game_kit import leavers
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

OK, FAIL, UNCHECKED = beacon_game.OK, beacon_game.FAIL, beacon_game.UNCHECKED
START = turn_witness.start_hash("sess_g", "5" * 64, "c" * 64)


def block(n: int) -> str:
    return hashlib.sha256(f"guard block {n}".encode()).hexdigest()


GENESIS = {"genesis": True, "block_hash": "GENESIS"}


def move(i: int, who: str, witness: dict[str, Any] | None) -> dict[str, Any]:
    pl: dict[str, Any] = {"x": 1}
    if witness is not None:
        pl["witness"] = witness
    return {"sender": who, "action": "bid", "payload": pl, "block_hash": block(i), "step_number": i - 1, "rationale": ""}


# ── the guard ────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_claim_with_the_witness_guard_is_a_claim_a_relay_takes():
    """B-WITNESS-8, B-N1-4: the guard list is open (`claim_problem` takes any sorted, distinct names): a relay that keeps
    claims keeps this one. A 2.1.2 relay has no claim at all (`settings_signing` is a 2.1.3 flag), so no client sends it one."""
    claim = {"sha256": "ab" * 32, "guards": game_settings.guards_for(commits=True, creation=False, witness=True),
             "signature": "s" * 128}
    assert claim["guards"] == ["commit", "seen", "witness"]
    assert game_settings.claim_problem(claim) == ""
    assert game_settings.guards_for(commits=True, creation=False) == ["commit", "seen"]
    assert game_settings.GUARD_WITNESS in game_settings.GUARDS


class _Answer:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


@pytest.mark.parametrize(("health", "witness", "signed"), [
    ({"settings_signing": True, "witness": True}, True, True),
    ({"settings_signing": True, "witness": True}, False, False),      # a game that draws nothing
    ({"settings_signing": True}, True, False),                         # a relay that takes no witness: none will be sent
    ({"witness": True}, True, None),                                   # a relay that takes no claim: no claim at all
])
def test_a_client_signs_the_witness_guard_only_where_it_will_sign_a_witness(monkeypatch, health, witness, signed):
    """B-WITNESS-8, B-WITNESS-6: the guard is in the claim exactly when the game draws and the relay's /health says it takes
    a witness; against a relay with no `settings_signing` (a 2.1.2 relay) nothing is signed."""
    from emporia.mcp_tools import sessions
    monkeypatch.setattr(ms, "_base", lambda: "http://relay.invalid")
    monkeypatch.setattr(ms, "_bearer_request", lambda *a, **k: _Answer(health))
    claim = sessions._settings_claim("alice", {"players": 2}, commits=True, creation=False, witness=witness)
    if signed is None:
        assert claim is None
    else:
        assert (game_settings.GUARD_WITNESS in claim["guards"]) is signed


def test_a_creator_that_did_not_sign_the_witness_guard_is_still_joined():
    """B-WITNESS-8: never required of a player (a claim made before the guard existed is no failure for that)."""
    mine = {"sha256": "ab" * 32, "guards": ["commit", "seen", "witness"]}
    older = {**mine, "guards": ["commit", "seen"], "signature": "s" * 128}
    session = {"session_id": "sess_g", "participants": ["a", "b"], "creation": {"creator": "a", "joins": {"a": {"settings": older}}}}
    why = game_settings.creator_problem(session, mine, None)          # the last refusal is the missing key, not the guard
    assert "did not sign the guard" not in why and "no key of a's" in why


def test_a_witness_less_act_of_a_seat_that_signed_the_guard_is_a_failure_and_for_any_other_seat_unverified():
    """B-WITNESS-8: `turn_witness.read` with the guarded seats: FAIL for the guarded seat, unchecked for another seat or
    for none (a 2.1.2 client); a v1 leave of a guarded seat is the one exception (a client that cannot name a head signs it)."""
    chain = [GENESIS, move(1, "a", None)]
    seat = ["", "a"]
    assert turn_witness.read(chain, seat, START, {}, guarded={"a"})[0] == FAIL
    assert turn_witness.read(chain, seat, START, {}, guarded={"b"})[0] == UNCHECKED
    assert turn_witness.read(chain, seat, START, {})[0] == UNCHECKED
    v1_leave = {"sender": leavers.LEAVE_SENDER, "action": leavers.LEAVE, "block_hash": block(2),
                "payload": {"agent_id": "a", "stable_id": "s", "at": "t", "step": 0}}
    assert turn_witness.read([GENESIS, v1_leave], ["", "a"], START, {}, guarded={"a"})[0] == UNCHECKED
    witnessed = move(1, "a", {"prev": START, "seen": 5})
    assert turn_witness.read([GENESIS, witnessed], seat, START, {}, guarded={"a"})[0] == OK


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", F.GAMES)
def test_an_honest_game_of_2_1_3_clients_signs_the_guard_and_reads_ok(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-WITNESS-8, B-VERIFY-12: every seat's claim in a real game carries `witness`, and the three readers still say ok."""
    played = F.honest(relay, module_type)
    session = played.record["session"]
    for p in played.agents:
        assert game_settings.signs_witness(session, p), p
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.OK for k in F.READERS}, {k: v.why for k, v in got.items()}


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", F.GAMES)
def test_acts_stripped_of_their_witness_under_the_signed_guard_fail_in_every_reader(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-WITNESS-8: the 2.1.2-style record (no claim: unverified) turns FAIL when the claims stay: a downgrade."""
    played = F.honest(relay, module_type)
    forged = F.forge(played, relay.chain, F.WITNESS_FIELDS["witness_stripped_under_guard"])
    got = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.FAIL for k in F.READERS}, {k: v.why for k, v in got.items()}
    older = F.forge(played, relay.chain, F.WITNESS_FIELDS["witness_stripped"])
    got = F.read_all(older.rec, older.line, played, monkeypatch, capsys)
    assert all(v.verdict != F.OK for v in got.values()), {k: v.why for k, v in got.items()}
