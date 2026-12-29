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


# ── a seat that signed the guard never sends an act without a witness (B-WITNESS-8) ─────────────────────────────

class _Store:
    """This client's record of a game, as `turn_witness.fill` opens it."""

    def __init__(self, **rec: Any) -> None:
        self.rec = rec

    def __call__(self):
        from contextlib import nullcontext
        return nullcontext(self.rec)


def _cls():
    from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
    load_bundled_modules()
    return MODULE_REGISTRY["emporia:spillway:v1"]


def test_a_seat_that_signed_the_guard_does_not_ask_health_and_sends_nothing_it_cannot_witness():
    """B-WITNESS-8: the obligation is the seat's own record of its signed claim: a /health that fails (or says no) at move
    time changes nothing for it, and with no head to name the act is not made, with a plain reason."""
    head = block(7)
    store = _Store(head_seen={head: 90}, **{turn_witness.OWED: True})

    def down():
        raise OSError("relay unreachable")
    payload = {"channel": 2, "round": 120}
    got = turn_witness.fill(_cls(), "drop", payload, {"log_head": head}, store, down, lambda: 96)
    assert got["witness"]["prev"] == head and got["witness"]["seen"] == 90
    with pytest.raises(turn_witness.Unwitnessed, match="Nothing was sent"):
        turn_witness.fill(_cls(), "drop", payload, {}, store, down, lambda: 96)       # no head shown: not sent


def test_a_seat_with_no_local_flag_but_its_claim_served_with_the_guard_sends_nothing_it_cannot_witness():
    """B-WITNESS-8: a record that was lost (a restore, another machine) forgets the flag; the session as served carrying this
    seat's own claim with the guard adds the obligation, so no bare act is sent. A served guard only adds: nobody else's
    claim, and a claim without the guard, add nothing."""
    head = block(7)
    claim = {"sha256": "ab" * 32, "guards": ["commit", "seen", "witness"], "signature": "s" * 128}
    sess = {"log_head": head, "creation": {"joins": {"me": {"settings": claim}, "you": {"settings": claim}}}}
    lost = _Store(head_seen={head: 90})                      # no `witness_owed` in the record
    payload = {"channel": 2, "round": 120}
    got = turn_witness.fill(_cls(), "drop", payload, sess, lost, lambda: False, lambda: 96, me="me")
    assert got["witness"]["prev"] == head                    # /health said no, the served claim says yes
    with pytest.raises(turn_witness.Unwitnessed, match="Nothing was sent"):
        turn_witness.fill(_cls(), "drop", payload, {**sess, "log_head": ""}, lost, lambda: False, lambda: 96, me="me")
    assert turn_witness.owes(lost, sess, "me") and not turn_witness.owes(lost, sess, "them")
    bare = {**sess, "creation": {"joins": {"me": {"settings": {**claim, "guards": ["commit", "seen"]}}}}}
    assert not turn_witness.owes(lost, bare, "me") and not turn_witness.owes(lost)


def test_a_seat_that_did_not_sign_the_guard_behaves_as_before():
    """B-WITNESS-8, B-N1-4: no guard in the record: a relay that takes no witness gets none, no head means a bare act, a
    relay that takes one gets one."""
    head = block(7)
    payload = {"channel": 2, "round": 120}
    plain = _Store(head_seen={head: 90})
    assert turn_witness.fill(_cls(), "drop", payload, {"log_head": head}, plain, lambda: False, lambda: 96) == payload
    assert turn_witness.fill(_cls(), "drop", payload, {}, plain, lambda: True, lambda: 96) == payload
    assert "witness" in turn_witness.fill(_cls(), "drop", payload, {"log_head": head}, plain, lambda: True, lambda: 96)


def test_the_guard_is_owed_from_the_clients_own_claim_and_not_from_what_a_relay_serves():
    """B-WITNESS-8: `note_claim` sets it from the claim this client signs, and clears it when the join is not taken."""
    store = _Store()
    turn_witness.note_claim(store, {"guards": ["commit", "seen"]}, "emporia:tesseract:v2")
    assert not turn_witness.owes(store)
    turn_witness.note_claim(store, {"guards": ["commit", "seen", "witness"]}, "emporia:tesseract:v2")
    assert turn_witness.owes(store)
    turn_witness.note_claim(store, {"guards": ["witness"]}, "emporia:tesseract:v2", False)
    assert not turn_witness.owes(store)


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", F.GAMES)
def test_a_game_of_guarded_seats_with_health_down_and_a_head_read_that_fails_once_reads_ok(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """B-WITNESS-8, B-VERIFY-12: after the claims are signed, /health says no witness at every move and a move's first head
    read fails now and then: each such move is read again and signed with its witness, so no act is witness-less and the
    game reads ok in all three readers."""
    t = relay.table(F.BC.GAMES[module_type]).open()
    monkeypatch.setattr(turn_witness, "takes", lambda get: False)
    real, calls = turn_witness.witness_for, {"n": 0}

    def flaky(*args, **kwargs):
        if len(args) == 4 and not args[3] and not kwargs:         # a move's own head read (`fill`)
            calls["n"] += 1
            if calls["n"] % 4 == 2:
                return None
        return real(*args, **kwargs)
    monkeypatch.setattr(turn_witness, "witness_for", flaky)
    assert t.deal().play()["status"] == "completed"
    played = F.played_from(relay, t)
    for p in played.agents:
        assert game_settings.signs_witness(played.record["session"], p), p
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {k: v.verdict for k, v in got.items()} == {k: F.OK for k in F.READERS}, {k: v.why for k, v in got.items()}
