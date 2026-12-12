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

from emporia import beacon, beacon_game, identity, rand_game, signing, turn_witness
from emporia import relay_server as rs
from emporia.beacon_game import needed_round
from emporia.game_kit import leavers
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
    """The act of `agent` handing the relay round `rnd`'s signature `sig` (`POST /sessions/{id}/round`), witnessed as the
    tools do: the log head the table shows now and the newest round read when it was read."""
    sess = relay.client.get(f"/sessions/{sid}", headers={"x-emporia-agent-id": agent}).json()
    witness = turn_witness.witness_for({}, sess)
    assert witness, f"the table shows no log head to witness: {str(sess)[:200]}"
    signature = signing.sign(agent, "round-proof", sid, agent, sign_for or rnd, sig, witness)
    body = {"round": rnd, "beacon_signature": sig, "witness": witness,
            "signature": signature[::-1] if flip else signature}
    return relay.client.post(f"/sessions/{sid}/round", json=body, headers={"x-emporia-agent-id": agent})


def _log(relay, t) -> list[dict]:
    """The game's public signed log as the relay serves it."""
    r = relay.client.get(f"/sessions/{t.sid}/audit", headers={"x-emporia-agent-id": t.agents[0]})
    assert r.status_code == 200, r.text
    return r.json()["chain"]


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
    logged = leavers.round_proof_entries(_log(relay, t))
    assert len(logged) == 1 and logged[0]["payload"]["round"] == rnd and logged[0]["payload"]["agent_id"] == t.agents[1], \
        "the act joins the hash-chained public log"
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
    entry = {"sender": leavers.LEAVE_SENDER, "action": leavers.ROUND_PROOF, "payload": {
        "agent_id": t.agents[0], "round": rnd, "beacon_signature": sig}}
    assert beacon_game.check_record(module, s, None, None, [entry])[0] == beacon_game.FAIL
    forged = {**entry, "payload": {**entry["payload"], "beacon_signature": relay.chain.sig(rnd + 1)}}
    assert beacon_game.lost_round_disproof(module, s, None, [forged]) == "", "not drand's signature of that round"
    other = {**entry, "sender": t.agents[0], "action": "note"}
    assert beacon_game.lost_round_disproof(module, s, None, [other]) == "", "only a round proof of the log counts"


def test_a_void_while_a_players_signed_act_carried_a_newer_round_fails(relay):
    """B-LOST-4: a player handed the relay round R+1 (a verified signature) while the relay said it could not read round
    R: the chain was being read, the relay's void is not an outage, and the record check FAILs."""
    t, rnd, s = _voided_dice(relay, hand=(1, 1))
    module = get_interaction_module(DICE)
    proofs = leavers.round_proof_entries(_log(relay, t))
    assert proofs and proofs[0]["payload"]["round"] > rnd, proofs
    log = _log(relay, t)
    assert beacon_game.lost_round_disproof(module, s, None, []) == "", "a proof only the relay's metadata holds is no evidence"
    why = beacon_game.lost_round_disproof(module, s, None, log)
    assert f"newer than round {rnd}" in why and t.agents[1] in why, why
    assert beacon_game.check_record(module, s, None, None, log)[0] == beacon_game.FAIL


def test_the_verify_script_reads_a_lost_round_void_unverified_though_drand_serves_the_round_now(
        relay, monkeypatch, capsys):
    """B-LOST-3, B-VERIFY-4: `scripts/verify_beacon.py` fetches the claimed-lost round and says when drand published it,
    but that drand serves it now shows nothing about the relay's outage then (an honest relay with a real outage must
    not FAIL): UNVERIFIED, as `verify_game` reads it, whether or not drand serves the round."""
    t, rnd, s = _voided_dice(relay)
    script = F.script_module()
    module = get_interaction_module(DICE)
    monkeypatch.setattr(script, "read_log", lambda *a, **k: None)
    monkeypatch.setattr(beacon, "fetch", lambda r, get, *a, **k: relay.chain.sig(r))
    capsys.readouterr()
    assert script.lost_round_verdict(s, module, None, "http://relay.invalid", False, 0, 0) == 3
    out = capsys.readouterr().out
    assert "FAIL" not in out and f"UNVERIFIED drand published round {rnd} at" in out and "UTC" in out, out
    monkeypatch.setattr(beacon, "fetch", lambda r, get, *a, **k: None)
    assert script.lost_round_verdict(s, module, None, "http://relay.invalid", False, 0, 0) == 3
    assert "UNVERIFIED" in capsys.readouterr().out


def test_the_verify_script_fails_a_lost_round_void_only_where_the_record_or_its_log_holds_the_round(
        relay, monkeypatch, capsys):
    """B-LOST-3, B-VERIFY-4: the script calls `beacon_game.lost_round_disproof`, the function `verify` uses: a record
    carrying the round's true signature, or a round proof in the signed log, FAILs in the script as in `check_record`."""
    t, rnd, s = _voided_dice(relay)
    script = F.script_module()
    module = get_interaction_module(DICE)
    monkeypatch.setattr(beacon, "fetch", lambda r, get, *a, **k: None)
    carried = copy.deepcopy(s)
    carried["state"]["data"].setdefault("rand", {})["beacon_sig"] = relay.chain.sig(rnd)
    monkeypatch.setattr(script, "read_log", lambda *a, **k: None)
    assert script.lost_round_verdict(carried, module, None, "http://relay.invalid", False, 0, 0) == 1
    assert "FAIL" in capsys.readouterr().out
    entry = {"sender": leavers.LEAVE_SENDER, "action": leavers.ROUND_PROOF, "payload": {
        "agent_id": t.agents[0], "round": rnd, "beacon_signature": relay.chain.sig(rnd)}}
    monkeypatch.setattr(script, "read_log", lambda *a, **k: [entry])
    assert script.lost_round_verdict(s, module, None, "http://relay.invalid", False, 0, 0) == 1
    assert f"FAIL the relay ended this game as a void because it could not read drand round {rnd}" in capsys.readouterr().out


def test_a_round_proof_is_not_a_move_and_its_signature_is_checked_like_a_leaves(relay):
    """B-LOST-4: the logged act is skipped by every move check (`leavers.not_a_move`: step numbers, signed moves, the stored
    moves) and has its own: it must be its player's signature over the signed payload and carry drand's true signature.
    Another player's name, a changed round or a signature that is not drand's FAILs."""
    t, rnd = _held_dice(relay)
    assert _hand(relay, t.sid, t.agents[1], rnd, relay.chain.sig(rnd)).status_code == 200
    log, s = _log(relay, t), relay.raw(t.sid, t.agents[0])
    entry = leavers.round_proof_entries(log)[0]
    assert leavers.not_a_move(entry) and leavers.moves_only(log) == \
        [e for e in log if e is not entry and not leavers.is_confirm(e)]       # (the seats' confirmations are no moves)
    assert beacon_game.step_problem(log) == "", "no step of its own"
    keys = {a: identity.get_public_key_hex(a) for a in t.agents}
    seats = {signing.stable_of(a): a for a in t.agents}
    assert [f[1] for f in leavers.check_round_proofs(s, log, keys, seats)] == ["ok"]

    def changed(**fields):
        return [{**e, "payload": {**e["payload"], **fields}} if e is entry else e for e in log]
    assert [f[1] for f in leavers.check_round_proofs(s, changed(round=rnd + 1), keys, seats)] == ["fail"]
    assert [f[1] for f in leavers.check_round_proofs(s, changed(agent_id=t.agents[0]), keys, seats)] == ["fail"]
    assert [f[1] for f in leavers.check_round_proofs(s, changed(beacon_signature=relay.chain.sig(rnd + 1)), keys,
                                                     seats)] == ["fail"]


def test_a_client_that_can_read_the_round_hands_it_to_a_relay_that_cannot_with_no_agent_step(relay, monkeypatch):
    """B-LOST-4: a player's read of a table the relay holds for a round it cannot read (`beacon_hold` in the served
    state) while this machine reads that round from drand, signs and sends the round proof by itself, once, and only to
    a relay whose /health says `round_proofs`."""
    from emporia.mcp_tools import sessions as client
    gate = _blind(monkeypatch, relay.chain)           # the relay alone cannot read; drand answers this machine
    t = relay.table(BC.GAMES[DICE]).open()
    rnd = _table_round(relay.raw(t.sid, t.agents[0]))
    relay.chain.to_round(rnd, after=60.0)
    relay.sweep()
    assert gate["until"] and "beacon_hold" in _stored(t.sid)["state"]["metadata"]
    monkeypatch.setattr(client, "_TAKES_ROUND_PROOFS", {rs_base: False for rs_base in [client.ms._base()]})
    t.tool(t.agents[1], "get_session", t.sid)
    assert not leavers.round_proof_entries(_log(relay, t)), "a relay that does not say it takes them is not sent one"
    monkeypatch.setattr(client, "_TAKES_ROUND_PROOFS", {})
    t.tool(t.agents[1], "get_session", t.sid)
    t.tool(t.agents[1], "get_session", t.sid)
    sent = leavers.round_proof_entries(_log(relay, t))
    assert [(e["payload"]["agent_id"], e["payload"]["round"]) for e in sent] == [(t.agents[1], rnd)], \
        "handed over by the read itself, once"
