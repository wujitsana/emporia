"""A lost-round void every seat signed reads "ok" (B-LOST-7), on the real round rules (`beacon_chain`).

The relay's own void stays "unverified" (B-LOST-2); a void for a round the record or a signed log entry carries FAILs
whoever signed (B-LOST-3); the client signs its agreement only for a round it cannot read itself (B-LOST-4 hands such a
round over instead).
"""

# ruff: noqa: F811  (the `relay` fixture is imported and asked for by name)

from __future__ import annotations

import copy
from typing import Any

from emporia import beacon_game, clock_loss, lapse, signing
from emporia.game_kit import leavers
from emporia.mcp_tools import sessions as tools
from emporia.module_sdk import get_interaction_module
from tests import beacon_forgery as F
from tests.test_beacon_contract import DICE, relay, wakes  # noqa: F401  (the fixtures)
from tests.test_beacon_relay_waits import _log, _voided_dice


def _body(relay, t, who: str, rnd: int, *, ending: str = lapse.VOID) -> dict[str, Any]:
    step = lapse.awaited_step(_log(relay, t))
    from datetime import UTC, datetime      # (imported here: the test chain's clock replaces the module's name, not the top import's; as tests/test_lapse.py)
    at = datetime.now(UTC).isoformat()
    return {"ending": ending, "step": step, "round": rnd, "at": at,
            "signature": signing.sign(who, "lapse", t.sid, who, ending, step, rnd, at)}


def _sign_all(relay, t, rnd: int, *, who: list[str] | None = None, named: int | None = None) -> None:
    for a in who if who is not None else t.agents:
        got = relay.client.post(f"/sessions/{t.sid}/lapse", json=_body(relay, t, a, named or rnd),
                                headers={"x-emporia-agent-id": a})
        assert got.status_code == 200 and got.json()["status"] == "stored", got.text


def _rand_status(record: dict[str, Any]) -> str:
    from emporia.verify import verify_game
    return next(f["status"] for f in verify_game(**record)["findings"] if f["check"] == "rand")


def _readings(relay, t) -> list[F.Reading]:
    played = F.played_from(relay, t)
    out = [F.read_game(played.record)]
    if played.line is not None:
        out.append(F.read_line(played.line))
    return out


def test_a_void_every_seat_signed_reads_ok_in_every_reader_and_the_relays_own_void_stays_unverified(relay):
    """B-LOST-7: the two seats' own lapses of ending void for the lost round make the void "ok" (`verify`, the exported line,
    the record check); before them, and with only one seat's, it is the relay's word ("unverified", B-LOST-2)."""
    t, rnd, _ = _voided_dice(relay)
    for reading in _readings(relay, t):
        assert reading.verdict == F.UNVERIFIED, reading
    _sign_all(relay, t, rnd, who=[t.agents[0]])
    for reading in _readings(relay, t):
        assert reading.verdict == F.UNVERIFIED, ("one seat is missing", reading)
    _sign_all(relay, t, rnd, who=[t.agents[1]])
    played = F.played_from(relay, t)
    assert _rand_status(played.record) == "ok"
    for reading in _readings(relay, t):
        assert reading.verdict == F.OK, reading
    keys = played.record["public_keys"]
    assert beacon_game.void_agreed_by_all(played.record["session"], keys, played.record["log"])
    status, _why = beacon_game.check_record(get_interaction_module(DICE), played.record["session"], keys,
                                            played.record["relay_verdict"], played.record["log"])
    assert status == beacon_game.OK


def test_a_lapse_that_names_another_round_or_a_forged_signature_does_not_make_the_void_agreed(relay):
    """B-LOST-7: a lapse for another round agrees to nothing here (the void stays "unverified"); a signature that is not the
    seat's is a forged lapse and FAILs, as B-DUE-3 reads it, and is never counted."""
    t, rnd, _ = _voided_dice(relay)
    _sign_all(relay, t, rnd, named=rnd + 1)
    played = F.played_from(relay, t)
    assert not beacon_game.void_agreed_by_all(played.record["session"], played.record["public_keys"], played.record["log"])
    for reading in _readings(relay, t):
        assert reading.verdict == F.UNVERIFIED, reading
    t2, rnd2, _ = _voided_dice(relay)
    _sign_all(relay, t2, rnd2)
    forged = F.played_from(relay, t2)
    kept = forged.record["session"]["state"]["metadata"][lapse.KEY]
    kept[t2.agents[1]] = {**kept[t2.agents[1]], "signature": kept[t2.agents[1]]["signature"][::-1]}
    assert not beacon_game.void_agreed_by_all(forged.record["session"], forged.record["public_keys"], forged.record["log"])
    assert F.read_game(forged.record).verdict == F.FAIL


def test_a_void_for_a_round_the_record_or_a_seats_log_carries_fails_even_when_every_seat_signed(relay):
    """B-LOST-3, B-LOST-7: the disproof is read first. All seats signed, and the record carries the round's true signature, or a
    signed round proof of the log does: FAIL, never "ok"."""
    t, rnd, s = _voided_dice(relay)
    _sign_all(relay, t, rnd)
    played = F.played_from(relay, t)
    module = get_interaction_module(DICE)
    keys, session = played.record["public_keys"], played.record["session"]
    assert beacon_game.void_agreed_by_all(session, keys, played.record["log"])
    entry = {"sender": leavers.LEAVE_SENDER, "action": leavers.ROUND_PROOF, "payload": {
        "agent_id": t.agents[0], "round": rnd, "beacon_signature": relay.chain.sig(rnd)}}
    status, _ = beacon_game.check_record(module, session, keys, played.record["relay_verdict"],
                                         [*played.record["log"], entry])
    assert status == beacon_game.FAIL
    carried = copy.deepcopy(played)
    carried.record["session"]["state"].setdefault("data", {}).setdefault("rand", {})["beacon_sig"] = relay.chain.sig(rnd)
    assert F.read_game(carried.record).verdict == F.FAIL


def test_a_lapse_is_no_act_of_the_log_so_a_record_without_one_reads_as_it_did_before(relay):
    """B-LOST-7: the void lapse lives in `state.metadata.lapses` only: the signed log a 2.1.2 checker reads is the same
    before and after, and a record that carries none (what a 2.1.2 relay serves) reads "unverified" as before."""
    t, rnd, _ = _voided_dice(relay)
    before = _log(relay, t)
    plain = F.played_from(relay, t)
    assert lapse.KEY not in (plain.record["session"]["state"].get("metadata") or {})
    for reading in _readings(relay, t):
        assert reading.verdict == F.UNVERIFIED, reading
    _sign_all(relay, t, rnd)
    assert _log(relay, t) == before, "a lapse is no act of the log"
    assert F.played_from(relay, t).record["session"]["creation"] == plain.record["session"]["creation"]


# ── the client's guard: it signs only for a round it cannot read itself ─────────────────────────────────────


def test_the_client_signs_a_void_lapse_only_for_a_lost_round_it_cannot_read_and_never_for_one_it_holds(relay):
    """B-LOST-7, B-LOST-4: `void_problem` is "" only for a finished game of this seat that ended as a void for one lost round,
    when the record and the log carry no such round, drand serves this machine no signature for it, and drand does answer for a
    recent round (a dead network is no evidence). A round this machine reads is the seat's to hand over (B-LOST-4), never to sign
    away."""
    t, rnd, s = _voided_dice(relay)
    me, log, now = t.agents[0], _log(relay, t), rnd + 5_000
    sig = relay.chain.sig

    def drand(*, serves=(), recent=True):
        return lambda r: sig(r) if (r in serves or (recent and r == now - tools._DRAND_PROBE_BACK)) else None

    assert tools.void_round(s) == rnd
    assert tools.void_problem(s, me, log, drand(), now) == "", "drand answers for a recent round and not for the lost one"
    assert "reads drand round" in tools.void_problem(s, me, log, drand(serves=(rnd,)), now), "a round it holds is handed over"
    assert "cannot reach drand" in tools.void_problem(s, me, log, drand(recent=False), now), "no network: nothing signed"
    held = {"sender": leavers.LEAVE_SENDER, "action": leavers.ROUND_PROOF, "payload": {
        "agent_id": t.agents[1], "round": rnd + 1, "beacon_signature": sig(rnd + 1)}}
    assert "not out of reach" in tools.void_problem(s, me, [*log, held], drand(), now), "a seat's signed act carries it"
    carried = copy.deepcopy(s)
    carried["state"].setdefault("data", {}).setdefault("rand", {})["beacon_sig"] = sig(rnd)
    assert "not out of reach" in tools.void_problem(carried, me, log, drand(), now), "the record carries it"
    assert tools.void_problem(s, "stranger", log, drand(), now), "not at this table"
    assert tools.void_problem({**s, "status": "active"}, me, log, drand(), now), "not finished"
    assert tools.void_problem(s, me, None, drand(), now), "the signed log cannot be read"
    asked = copy.deepcopy(s)
    asked["outcome"] = {**(s.get("outcome") or {}), "voided_by": me}
    asked["state"]["metadata"]["clock_end"] = {**(s["state"]["metadata"].get("clock_end") or {}), "voided_by": me}
    assert tools.void_problem(asked, me, log, drand(), now), "a void a player asked for is not a lost round"
    timeout = {**s, "outcome": {"winner": t.agents[1], "outcome_type": "won", "termination": "timeout"}}
    timeout["state"] = {**s["state"], "metadata": {k: v for k, v in s["state"]["metadata"].items() if k != "clock_end"}}
    assert tools.void_round(timeout) == 0 and tools.void_problem(timeout, me, log, drand(), now)


def test_the_bridge_asks_for_a_void_lapse_only_on_a_lost_round_void_frame():
    """B-LOST-7: `clock_loss.lost_round_void` names a `session_completed` frame whose outcome is a void for a lost drand round
    no player asked for; any other frame, a timeout (that is B-DUE-4's), a void a player asked for or a malformed round is
    not one."""
    good = {"type": "session_completed", "session_id": "abc-123",
            "outcome": {"termination": "void", "beacon_lost": 77, "winner": None, "outcome_type": "draw"}}
    assert clock_loss.lost_round_void(good) == {"session_id": "abc-123", "module": ""}
    assert clock_loss.lost_round_void({**good, "type": "your_turn"}) is None
    assert clock_loss.lost_round_void({**good, "outcome": {**good["outcome"], "termination": "timeout"}}) is None
    assert clock_loss.lost_round_void({**good, "outcome": {**good["outcome"], "voided_by": "A"}}) is None
    for bad in (0, True, "77", None):
        assert clock_loss.lost_round_void({**good, "outcome": {**good["outcome"], "beacon_lost": bad}}) is None
    assert clock_loss.lost_round_void({**good, "session_id": "../x"}) is None
    assert clock_loss.note(good, "A", home="/nonexistent") is False, "a void is no clock loss for the notices"
