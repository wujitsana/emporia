"""What the relay does while a drand round is out of its reach, on the real round rules (`beacon_chain`).

* B-HOLD-3: every game that waits on a round ends when the last one lands, by the path the sweep takes.
* B-HOLD-5: a hold and the lost-round end apply only to a round the relay itself needs.
* B-LOST-3: a lost-round void is disproved by a record that carries the round, and `scripts/verify_beacon.py` asks
  drand for it.
* B-LOST-4: a player hands the relay a round's signature in a signed act; a void that act disproves fails.

`relay_only` below is `beacon_game.needed_round(..., relay_only=True)`: the rounds the relay itself needs, as the hold and
the void read them.
"""

# ruff: noqa: F811  (the `relay` and `wakes` fixtures are imported and asked for by name)

from __future__ import annotations

import asyncio
import copy
import json
import time
from datetime import UTC, datetime

from emporia import beacon, beacon_game, rand_game, signing
from emporia import relay_server as rs
from emporia.beacon_game import needed_round
from emporia.module_sdk import SessionState, get_interaction_module
from emporia.routes import beacon as beacon_route
from emporia.routes import sessions
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.test_beacon_contract import BARGAIN, DICE, _table_round, relay, wakes  # noqa: F401  (the fixtures)


def _stored(sid: str) -> dict:
    s = rs.load_session(sid)
    assert s is not None
    return s


def _blind(monkeypatch, chain) -> dict:
    """The relay alone cannot read a round: drand (what the players read) serves it. `gate["until"]` is the chain's
    time from which the relay reads again (never, to begin with)."""
    real = beacon_route.signature
    gate = {"until": float("inf")}
    monkeypatch.setattr(beacon_route, "signature", lambda rnd: None if chain.true() < gate["until"] else real(rnd))
    return gate


def _hand(relay, sid: str, agent: str, rnd: int, sig: str, *, sign_for: int | None = None, flip: bool = False):
    """The act of `agent` handing the relay round `rnd`'s signature `sig` (`POST /sessions/{id}/round`)."""
    at = datetime.fromtimestamp(time.time(), UTC).isoformat()
    signature = signing.sign(agent, "round-proof", sid, agent, sign_for or rnd, sig, at)
    body = {"round": rnd, "beacon_signature": sig, "at": at, "signature": signature[::-1] if flip else signature}
    return relay.client.post(f"/sessions/{sid}/round", json=body, headers={"x-emporia-agent-id": agent})


def _held_dice(relay):
    """A Liar's dice table whose round the relay cannot read (published, withheld by the chain), held by a sweep."""
    t = relay.table(BC.GAMES[DICE]).open()
    rnd = _table_round(relay.raw(t.sid, t.agents[0]))
    relay.chain.withhold(rnd)
    relay.chain.to_round(rnd, after=60.0)
    relay.sweep()
    assert "beacon_hold" in _stored(t.sid)["state"]["metadata"], "held for a round the relay needs from the start"
    return t, rnd


def _voided_dice(relay, hand: tuple[int, int] | None = None):
    """A Liar's dice table the relay ended as a void for a round it could not read, after `hand` (a player's index and
    how many rounds past the lost one) was handed over before the end."""
    t, rnd = _held_dice(relay)
    if hand:
        who, over = t.agents[hand[0]], rnd + hand[1]
        got = _hand(relay, t.sid, who, over, relay.chain.sig(over))
        assert got.status_code == 200, got.text
    relay.chain.to_round(rnd, after=rand_game.BEACON_GIVE_UP_S + 120.0)
    relay.sweep()
    relay.sweep()
    s = relay.raw(t.sid, t.agents[0])
    assert s["status"] == "completed" and "beacon_lost" in json.dumps(s), "the round stayed out of reach: the void"
    return t, rnd, s


# ── B-HOLD-5 ────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_hands_round_is_the_relays_to_wait_for_only_once_it_has_to_settle(relay):
    """B-HOLD-5: Bargain's hands come from the table's round, which each player reads itself. The seats are woken for
    it when it lands (`needed_round`), but the hold and the lost-round end read only the rounds the relay needs to go on
    (`relay_only`): none while the play goes on, the table's round once the play has ended."""
    t = relay.table(BC.GAMES[BARGAIN]).open()
    rnd = _table_round(relay.raw(t.sid, t.agents[0]))
    module = get_interaction_module(BARGAIN)
    state = SessionState.from_dict(_stored(t.sid)["state"])
    assert needed_round(module, state) == rnd, "the seats are told when it lands"
    assert needed_round(module, state, relay_only=True) is None, "the relay needs it only to settle"
    ended = SessionState(data={**state.data, "ended": {"how": "accepted", "by": t.agents[0]}},
                         current_agent=state.current_agent, step_number=state.step_number, metadata=state.metadata)
    assert needed_round(module, ended, relay_only=True) == rnd, "once the play has ended the relay reads it to settle"


def test_a_liars_dice_table_is_held_for_the_round_the_relay_needs_at_once(relay):
    """B-HOLD-5: a game whose play needs the draw from the start (Liar's dice: who bids first) is still held."""
    t = relay.table(BC.GAMES[DICE]).open()
    rnd = _table_round(relay.raw(t.sid, t.agents[0]))
    state = SessionState.from_dict(_stored(t.sid)["state"])
    assert needed_round(get_interaction_module(DICE), state, relay_only=True) == rnd


# ── B-HOLD-3 ────────────────────────────────────────────────────────────────────────────────────────────────

def test_a_game_that_is_not_clocked_by_phases_ends_when_its_last_round_lands_by_the_wake_on_the_sweeps_path(
        relay, wakes, monkeypatch):
    """B-HOLD-3: a Bargain table whose last reveal came before the relay could read the table's round (the players
    read it from drand; the relay alone was cut off) is ended by its own wake the moment the relay reads it, with no
    deadline sweep, through `_end_on_time`, the function the sweep calls. (Before: only a Tesseract table had the wake.)"""
    chain = relay.chain
    gate = _blind(monkeypatch, chain)
    t = relay.table(BC.GAMES[BARGAIN]).open().deal()
    t.play(until=lambda t: bool(BC.data_of(t.state()).get("ended")))
    wakes.close()                                          # (the wakes of the play so far: not this case's)
    gate["until"] = chain.true() + 900.0
    for p in BC._unrevealed(t, BC.data_of(t.state())):
        assert t.move(p, "submit_action", t.sid, "reveal", {}, BC.WHY), t.last
    assert _stored(t.sid)["status"] == "active", "every secret is in, and the relay cannot read the round"
    asked: list[str] = []
    real = sessions._end_on_time

    async def spy(module, s):
        asked.append(s["session_id"])
        return await real(module, s)
    monkeypatch.setattr(sessions, "_end_on_time", spy)
    wakes.run(t.sid)                                       # the relay's own wake, and no sweep
    assert t.sid in asked, "the wake looks at the table as the sweep does"
    assert _stored(t.sid)["status"] == "completed", "the game ended when its last round landed"


def test_a_wait_a_restart_lost_is_started_again_by_the_sweep(relay, wakes):
    """B-HOLD-3: the sweep is the lazy twin of the wake: a held table whose wake is gone (a restart) gets it back."""
    t, rnd = _held_dice(relay)
    wakes.close()
    sessions._ROUND_WATCH.pop(t.sid, None)
    relay.sweep()
    names = [c.cr_code.co_name for c in wakes.waiting if c.cr_frame is not None
             and c.cr_frame.f_locals.get("session_id") == t.sid]
    assert "_end_when_read" in names, names


# ── B-LOST-4: a player hands the relay a round ──────────────────────────────────────────────────────────────

def test_a_round_a_player_hands_the_relay_is_kept_with_its_signed_act_and_the_table_reads_it(relay):
    """B-LOST-4: a Liar's dice table held for a round the relay cannot read goes on once a player hands it the round's
    signature in a signed act: the relay checks both signatures, keeps the act in `metadata.round_proofs` and reads the
    round from then on, so no void follows for it."""
    t, rnd = _held_dice(relay)
    sig = relay.chain.sig(rnd)
    got = _hand(relay, t.sid, t.agents[1], rnd, sig)
    assert got.status_code == 200 and got.json()["status"] == "stored", got.text
    proofs = _stored(t.sid)["state"]["metadata"]["round_proofs"]
    assert [(p["agent_id"], p["round"], p["beacon_signature"]) for p in proofs] == [(t.agents[1], rnd, sig)]
    assert _hand(relay, t.sid, t.agents[1], rnd, sig).json()["status"] == "known", "once"
    assert beacon_route.signature(rnd) == sig
    state = SessionState.from_dict(_stored(t.sid)["state"])
    assert asyncio.run(sessions._round_out(get_interaction_module(DICE), state, relay_only=True)) is None, \
        "the table no longer waits on a round"
    relay.chain.to_round(rnd, after=rand_game.BEACON_GIVE_UP_S + 120.0)
    relay.sweep()
    assert "beacon_lost" not in json.dumps(_stored(t.sid)["state"]["metadata"].get("clock_end")), \
        "a round a player held is not voided as out of reach"


def test_a_round_that_is_not_drands_or_an_act_that_is_not_the_players_is_refused(relay):
    """B-LOST-4: the relay stores nothing it has not checked: the round's signature against the chain's key, the act
    against the player's key, the player against the table."""
    t, rnd = _held_dice(relay)
    other = relay.chain.sig(rnd + 7)
    assert _hand(relay, t.sid, t.agents[0], rnd, other).status_code == 400, "another round's signature"
    assert _hand(relay, t.sid, t.agents[0], rnd, relay.chain.sig(rnd), flip=True).status_code == 403, "an act not its own"
    assert _hand(relay, t.sid, t.agents[0], rnd, relay.chain.sig(rnd), sign_for=rnd + 1).status_code == 403, \
        "an act signed for another round"
    stranger = relay.table(BC.GAMES[DICE]).agents[0]
    assert _hand(relay, t.sid, stranger, rnd, relay.chain.sig(rnd)).status_code in (403, 404), "not at this table"
    assert "round_proofs" not in _stored(t.sid)["state"]["metadata"]


def test_the_relay_says_it_takes_a_round_from_a_player(relay):
    """B-LOST-4: a client sends the act only to a relay whose /health says `round_proofs` (a 2.1.2 relay has no such
    route and does not say it)."""
    assert relay.client.get("/health").json().get("round_proofs") is True


# ── B-LOST-3 / B-LOST-4: a void that a signature disproves ──────────────────────────────────────────────────

def test_an_honest_lost_round_void_reads_unverified_and_is_disproved_by_nothing(relay):
    """B-LOST-3: with nothing in the record or the log that carries the round, the void stays the relay's word."""
    t, rnd, s = _voided_dice(relay)
    module = get_interaction_module(DICE)
    assert beacon_game.lost_round_disproof(module, s, None, []) == ""
    status, why = beacon_game.check_record(module, s, None, None, [])
    assert status == beacon_game.UNCHECKED and "relay's word" in why, (status, why)


def test_a_void_for_a_round_the_record_or_a_signed_log_entry_carries_fails(relay):
    """B-LOST-3: a lost-round void FAILs when the record carries the round's true signature, or when a signed entry
    of the log does; a signature that is not drand's proves nothing."""
    t, rnd, s = _voided_dice(relay)
    module = get_interaction_module(DICE)
    sig = relay.chain.sig(rnd)
    carried = copy.deepcopy(s)
    carried["state"]["data"].setdefault("rand", {})["beacon_sig"] = sig
    why = beacon_game.lost_round_disproof(module, carried, None, [])
    assert f"drand round {rnd}" in why and "not out of reach" in why, why
    assert beacon_game.check_record(module, carried, None, None, [])[0] == beacon_game.FAIL
    entry = {"sender": t.agents[0], "action": "note", "payload": {"round": rnd, "beacon_signature": sig}}
    assert beacon_game.check_record(module, s, None, None, [entry])[0] == beacon_game.FAIL
    forged = {**entry, "payload": {"round": rnd, "beacon_signature": relay.chain.sig(rnd + 1)}}
    assert beacon_game.lost_round_disproof(module, s, None, [forged]) == "", "not drand's signature of that round"


def test_a_void_while_a_players_signed_act_carried_a_newer_round_fails(relay):
    """B-LOST-4: a player handed the relay round R+1 (a verified signature) while the relay said it could not read round
    R: the chain was being read, the relay's void is not an outage, and the record check FAILs."""
    t, rnd, s = _voided_dice(relay, hand=(1, 1))
    module = get_interaction_module(DICE)
    proofs = (s["state"].get("metadata") or {}).get("round_proofs") or []
    assert proofs and proofs[0]["round"] > rnd, proofs
    why = beacon_game.lost_round_disproof(module, s, None, [])
    assert f"newer than round {rnd}" in why and t.agents[1] in why, why
    assert beacon_game.check_record(module, s, None, None, [])[0] == beacon_game.FAIL


def test_the_verify_script_asks_drand_for_a_round_the_relay_called_lost_and_says_when_it_serves_it(
        relay, monkeypatch, capsys):
    """B-LOST-3: `scripts/verify_beacon.py` fetches the claimed-lost round: a round drand serves is a FAIL that names
    its publication time; one drand does not serve either leaves the void the relay's word (unverified)."""
    t, rnd, s = _voided_dice(relay)
    script = F.script_module()
    module = get_interaction_module(DICE)
    monkeypatch.setattr(script, "read_log", lambda *a, **k: None)
    monkeypatch.setattr(beacon, "fetch", lambda r, get, *a, **k: relay.chain.sig(r))
    capsys.readouterr()
    assert script.lost_round_verdict(s, module, None, "http://relay.invalid", False, 0, 0) == 1
    out = capsys.readouterr().out
    assert f"FAIL drand serves round {rnd}" in out and "published" in out and "UTC" in out, out
    monkeypatch.setattr(beacon, "fetch", lambda r, get, *a, **k: None)
    assert script.lost_round_verdict(s, module, None, "http://relay.invalid", False, 0, 0) == 3
    assert "UNVERIFIED" in capsys.readouterr().out
