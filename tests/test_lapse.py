"""The lapse: the seat that ran out of time signs it (B-DUE-3, B-DUE-4) and a void every seat signed (B-LOST-7).

The first group is pure (real Ed25519 keys made in memory, no relay, no database); the second plays a real table through the
agents' own tools on the test beacon (`tests/beacon_chain.py`) and ends it on the clock; the third checks the relay's route."""
from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia.module_sdk import get_interaction_module
from emporia import due_rounds, identity, lapse, signing, wire
from emporia.mcp_tools import sessions as tools
from emporia.verify import UNCHECKED, clock_end_finding
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

AT = "2026-12-11T00:00:00+00:00"
SEATS = {"sa": "A", "sb": "B"}


def _keys() -> dict[str, Any]:
    out = {}
    for name in ("A", "B", "C"):
        priv = ed25519.Ed25519PrivateKey.generate()
        out[name] = (priv, priv.public_key().public_bytes_raw().hex())
    return out


def _log() -> list[dict[str, Any]]:
    """Two moves, A's at step 0 and B's at step 1: the table waits on A at step 2."""
    return [{"genesis": True},
            {"sender": "A", "stable_id": "sa", "action": "bid", "step_number": 0, "payload": {}},
            {"sender": "B", "stable_id": "sb", "action": "bid", "step_number": 1, "payload": {}}]


def _signed(keys, who: str, stable: str, *, ending=lapse.TIMEOUT, step=2, rnd=0, by: str | None = None) -> dict[str, Any]:
    payload = wire.signed_lapse_payload("s1", stable, ending, step, rnd, AT)
    return lapse.entry(who, stable, ending, step, rnd, AT, identity.sign_payload(keys[by or who][0], payload))


def _session(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"session_id": "s1", "participants": ["A", "B"],
            "state": {"metadata": {lapse.KEY: {e["agent_id"]: e for e in entries}} if entries else {}}}


def _read(keys, *entries, log=None, public=None, due=0, lost=None):
    return lapse.read(_session(*entries), _log() if log is None else log,
                      {n: k[1] for n, k in keys.items()} if public is None else public, SEATS, due=due, lost_rounds=lost)


def test_a_lapse_signed_by_its_seat_at_the_step_the_table_waited_at_is_credited():
    """B-DUE-3: the seat's own signature over this game's lapse, no move of its own at or after the step, the step where the
    log ends and no round named for a table held to the relay's clock: credited, and read as ok."""
    keys = _keys()
    findings, credited = _read(keys, _signed(keys, "A", "sa"))
    assert [f[1] for f in findings] == ["ok"] and set(credited) == {"A"}
    assert lapse.awaited_step(_log()) == 2 and lapse.awaited_step([]) == 0
    assert _read(keys) == ([], {}), "a table that keeps none has nothing to read"


@pytest.mark.parametrize("what", ["other_key", "wrong_round", "moved", "stranger", "wrong_stable", "extra_field", "tampered"])
def test_a_forged_lapse_fails_in_the_reader(what):
    """B-DUE-3: a signature that is not the seat's, a round the signed data does not fix, a seat that did move at or after the
    step it says it was waited on, a seat not at the table, a stable id that is not the seat's, a shape that is not a lapse, and
    a field changed after signing are each a FAIL, never a quiet pass."""
    keys = _keys()
    ent = _signed(keys, "A", "sa")
    if what == "other_key":
        ent = _signed(keys, "A", "sa", by="B")
    elif what == "wrong_round":
        ent = _signed(keys, "A", "sa", rnd=77)
    elif what == "moved":
        ent = _signed(keys, "A", "sa", step=0)          # A moved at step 0
    elif what == "stranger":
        ent = _signed(keys, "C", "sc")
    elif what == "wrong_stable":
        ent = _signed(keys, "A", "sb")
    elif what == "extra_field":
        ent = {**ent, "note": "x"}
    elif what == "tampered":
        ent = {**ent, "step": 3}
    findings, credited = _read(keys, ent)
    assert [f[1] for f in findings] == ["fail"] and credited == {}, findings


def test_a_marked_tables_lapse_must_name_the_round_the_signed_data_fixes():
    """B-DUE-3, B-DUE-1: where a table is held to deadlines in rounds (`due`), the lapse names exactly that round; one that names
    none, or another, is a FAIL; for a table on the relay's clock the round is 0 and a named one is a FAIL."""
    keys = _keys()
    assert [f[1] for f in _read(keys, _signed(keys, "A", "sa", rnd=900), due=900)[0]] == ["ok"]
    assert [f[1] for f in _read(keys, _signed(keys, "A", "sa", rnd=0), due=900)[0]] == ["fail"]
    assert [f[1] for f in _read(keys, _signed(keys, "A", "sa", rnd=901), due=900)[0]] == ["fail"]
    assert [f[1] for f in _read(keys, _signed(keys, "A", "sa", rnd=900), due=0)[0]] == ["fail"]


def test_a_lapse_with_no_key_or_for_another_step_is_unchecked_and_credits_nothing():
    """B-DUE-3: nothing is credited that could not be checked, and a lapse for a step the table did not end waiting at reads
    unchecked (it bears on nothing here)."""
    keys = _keys()
    findings, credited = _read(keys, _signed(keys, "A", "sa"), public={})
    assert [f[1] for f in findings] == ["unchecked"] and credited == {}
    findings, credited = _read(keys, _signed(keys, "A", "sa", step=1))          # no move of A's at step 1 or later
    assert [f[1] for f in findings] == ["unchecked"] and credited == {}


class _Late:
    """A game whose rules end it on the clock against the seat the winner is not."""

    def __init__(self, winner="B"):
        self.winner = winner

    def is_terminal(self, state):
        return True, {"winner": self.winner, "outcome_type": "won", "termination": "timeout"}


def _state() -> dict[str, Any]:
    return {"data": {}, "metadata": {}, "step_number": 0}


def test_a_timeout_reads_ok_only_when_the_timed_out_seat_of_two_signed_its_own_lapse():
    """B-DUE-3: two seats, the declared winner is the rules', and the seat that did not win signed a lapse that was credited:
    nothing is left unchecked. Without it, with the winner's lapse, with a void's, or with three seats, the end stays the
    relay's word (unchecked); a winner the rules do not give is still a FAIL, lapse or not."""
    declared = {"winner": "B", "outcome_type": "won", "termination": "timeout"}
    mine = {"A": {"ending": lapse.TIMEOUT}}
    assert clock_end_finding(_Late(), _state(), declared, ["A", "B"], mine) is None
    assert clock_end_finding(_Late(), _state(), declared, ["A", "B"])[0] == UNCHECKED
    assert clock_end_finding(_Late(), _state(), declared, ["A", "B"], {})[0] == UNCHECKED
    assert clock_end_finding(_Late(), _state(), declared, ["A", "B"], {"B": {"ending": lapse.TIMEOUT}})[0] == UNCHECKED
    assert clock_end_finding(_Late(), _state(), declared, ["A", "B"], {"A": {"ending": lapse.VOID}})[0] == UNCHECKED
    assert clock_end_finding(_Late(), _state(), declared, ["A", "B", "C"], mine)[0] == UNCHECKED
    other = {"winner": "A", "outcome_type": "won", "termination": "timeout"}
    assert clock_end_finding(_Late(), _state(), other, ["A", "B"], {"B": {"ending": lapse.TIMEOUT}})[0] == "fail"
    assert clock_end_finding(_Late(), _state(), other, ["A", "B"], mine)[0] == "fail"
    assert lapse.timed_out_seat(["A", "B"], {**declared, "termination": "forfeit"}) == ""
    assert lapse.timed_out_seat(["A", "B"], {**declared, "winner": None, "outcome_type": "draw"}) == ""


def test_a_void_every_seat_signed_reads_as_agreed_and_a_missing_seat_or_another_round_does_not():
    """B-LOST-7: the pure reading (`lapse.void_agreed`): every seat's credited lapse of ending void names a round the record's
    void states. The verifiers read it through `beacon_game.void_agreed_by_all` (`tests/test_agreed_voids.py`)."""
    both = {"A": {"ending": lapse.VOID, "round": 9}, "B": {"ending": lapse.VOID, "round": 9}}
    assert lapse.void_agreed(["A", "B"], both, [9])
    assert not lapse.void_agreed(["A", "B"], {"A": both["A"]}, [9])
    assert not lapse.void_agreed(["A", "B"], both, [10]) and not lapse.void_agreed(["A", "B"], both, [])
    assert not lapse.void_agreed(["A", "B"], {**both, "B": {"ending": lapse.TIMEOUT, "round": 9}}, [9])
    keys = _keys()
    session = _session(_signed(keys, "A", "sa", ending=lapse.VOID, step=0, rnd=9),
                       _signed(keys, "B", "sb", ending=lapse.VOID, step=0, rnd=9))
    findings, credited = lapse.read(session, _log(), {n: k[1] for n, k in keys.items()}, SEATS, lost_rounds=[9])
    assert [f[1] for f in findings] == ["ok", "ok"] and lapse.void_agreed(["A", "B"], credited, [9])
    findings, credited = lapse.read(session, _log(), {n: k[1] for n, k in keys.items()}, SEATS, lost_rounds=[])
    assert credited == {} and lapse.void_agreed(["A", "B"], credited, [9]) is False


def test_a_client_signs_a_lapse_only_when_the_miss_was_its_own():
    """B-DUE-4: the client's guard (`mcp_tools.sessions.lapse_problem`): the game is finished, the clock ended it against THIS
    seat in a game of two, the seat's own record shows it first read the head the table waited on early enough
    (`CLIENT_TURN_LEAD_ROUNDS` before the end, counted from the move limit), and a seat shown its turn late, or with no record,
    signs nothing (the end stays unverified, which is the truth)."""
    sess = {"status": "completed", "participants": ["A", "B"],
            "outcome": {"winner": "B", "outcome_type": "won", "termination": "timeout"},
            "state": {"data": {"move_time_limit_s": 600}, "metadata": {}}}
    now, rec = 10_000, {"attempts": []}

    def problem(s=sess, who="A", seen=now - 200, **kw):
        return tools.lapse_problem(s, who, seen, now, kw.get("rec", rec), kw.get("step", 2), kw.get("receipts", []))
    assert problem() == ""                                                       # k = 200 rounds, read at the start
    assert problem(seen=now - 180) == ""                                         # 20 rounds of the limit gone: still its own
    assert "too late" in problem(seen=now - 100)                                 # shown its turn with 100 rounds gone
    assert "no record" in problem(seen=None)
    assert problem(who="B")                                                      # the winner signs none
    assert problem({**sess, "status": "active"})
    assert problem({**sess, "participants": ["A", "B", "C"]})
    assert problem({**sess, "outcome": {**sess["outcome"], "termination": "forfeit"}})


@pytest.mark.parametrize("limit", [30, 60, 63, 90, 600])
def test_a_client_signs_a_lapse_only_after_a_real_part_of_the_limit_whatever_the_limit(limit):
    """B-DUE-4: at a move limit of 60 s or less the guard used to need `k - 20` rounds, 0 or less, so a relay that handed the turn
    and ended the game on its clock at once got the seat to sign and the timeout read "ok". Now (`rand.client_lapse_wait`) the
    wait is always 1 or more and at least two thirds of the limit: a turn handed 0 rounds ago signs nothing, one handed the whole
    limit ago does."""
    from emporia import clock_rounds, rand
    sess = {"status": "completed", "participants": ["A", "B"],
            "outcome": {"winner": "B", "outcome_type": "won", "termination": "timeout"},
            "state": {"data": {"move_time_limit_s": limit}, "metadata": {}}}
    now, k = 10_000, clock_rounds.k_rounds(limit)
    wait = rand.client_lapse_wait(k)
    assert 1 <= wait <= k and 3 * wait >= 2 * k, (limit, k, wait)

    def problem(seen):
        return tools.lapse_problem(sess, "A", seen, now, {"attempts": []}, 2, [])
    assert "too late" in problem(now), "handed at once and ended at once: no lapse"
    assert "too late" in problem(now - (wait - 1))
    assert problem(now - wait) == "" and problem(now - k) == ""


def test_the_wait_is_measured_to_the_round_the_end_was_first_seen_and_a_frame_sent_again_moves_nothing():
    """P-1 (review of int-219): a relay that hands the turn and ends the game on its clock at once, then sends `session_completed`
    again 14 rounds (42 s) later at a 60 s limit, must not get the seat to sign: the wait is counted to the round the end was
    FIRST seen (`turn_witness.note_end`, once per game), never to the frame now. With no such round the seat signs nothing. An end
    first seen a whole limit after the turn still signs."""
    from emporia import clock_rounds, rand, turn_witness as tw
    sess = {"status": "completed", "participants": ["A", "B"],
            "outcome": {"winner": "B", "outcome_type": "won", "termination": "timeout"},
            "state": {"data": {"move_time_limit_s": 60}, "metadata": {}}}
    wait = rand.client_lapse_wait(clock_rounds.k_rounds(60))
    handed = 10_000
    rec: dict[str, Any] = {"attempts": []}
    assert tw.note_end(rec, lambda: handed) == handed                     # the end, first seen in the round of the turn
    assert tw.note_end(rec, lambda: handed + wait) == handed, "a frame sent again never advances it"
    assert "too late" in tools.lapse_problem(sess, "A", handed, rec[tw.END_SEEN], rec, 2, [])
    assert "no record" in tools.lapse_problem(sess, "A", handed, None, rec, 2, [])
    honest: dict[str, Any] = {"attempts": []}
    tw.note_end(honest, lambda: handed + wait)
    assert tools.lapse_problem(sess, "A", handed, honest[tw.END_SEEN], honest, 2, []) == ""
    assert tw.note_end(None) is None


def test_a_seat_that_tried_to_act_or_holds_a_receipt_or_keeps_no_record_signs_no_lapse():
    """B-DUE-4: the rule that keeps a relay's censorship from reading as "the miss was its own". The client writes every act it
    ATTEMPTED (`turn_witness.note_attempt`, before the request goes out, whatever the answer). It signs a lapse only when its
    record holds no attempt of a move, a reveal or a leave at or after the step the table waited on, it holds no receipt at or
    after it, and its record and receipts are there to be read. A record with no `attempts` list (never kept, or unreadable) and
    an entry that is not one refuse; earlier attempts, a confirmation and a round proof do not."""
    from emporia import turn_witness as tw
    step = 2
    never = {"attempts": [{"step": 0, "kind": "move", "at": 1.0}, {"step": 1, "kind": "move", "at": 2.0},
                          {"step": 99, "kind": "confirm", "at": 3.0}, {"step": 99, "kind": "round-proof", "at": 3.0}]}
    assert tw.attempt_problem(never, step, [{"step_number": 0}, {"step_number": 1}]) == ""       # truly never acted
    assert tw.attempt_problem({"attempts": []}, step, []) == ""
    for kind in tw.ACT_KINDS:                                    # an act the relay refused, dropped or never answered
        assert tw.attempt_problem({"attempts": [{"step": 2, "kind": kind, "at": 1.0}]}, step, [])
    assert tw.attempt_problem({"attempts": [{"step": 5, "kind": "move", "at": 1.0}]}, step, [])
    assert tw.attempt_problem(never, step, [{"step_number": 2}])                                 # a receipt at the step
    assert tw.attempt_problem(never, step, [{"step_number": 7}]) and tw.attempt_problem(never, step, [{"oops": 1}])
    assert tw.attempt_problem(None, step, []) and tw.attempt_problem({}, step, [])               # no record: no lapse
    assert tw.attempt_problem({"attempts": ["x"]}, step, []) and tw.attempt_problem({"attempts": "x"}, step, [])


def test_every_attempt_is_kept_before_the_request_and_a_first_read_starts_the_record():
    """B-DUE-4: `note_attempt` appends `{step, kind, at}` to the game's record (an unknown step blocks every lapse), keeps the
    last 64, and never raises; the first read of the table (`note_head`) starts the list, so a seat that never acted has one."""
    from emporia import turn_witness as tw
    saved: dict = {}

    class Store:
        def __enter__(self):
            return saved

        def __exit__(self, *a):
            return False
    tw.note_attempt(Store, "move", 3, now=5.0)
    tw.note_attempt(Store, "leave", None, now=6.0)
    assert saved["attempts"] == [{"step": 3, "kind": "move", "at": 5.0}, {"step": tw.UNKNOWN_STEP, "kind": "leave", "at": 6.0}]
    for n in range(100):
        tw.note_attempt(Store, "confirm", n, now=float(n))
    assert len(saved["attempts"]) == 64
    tw.note_attempt(lambda: (_ for _ in ()).throw(OSError("unwritable")), "move", 1)       # never raises
    fresh: dict = {}
    tw.note_head(fresh, "ab" * 32, lambda: 10)
    assert fresh["attempts"] == [] and tw.attempt_problem(fresh, 2, []) == ""


# ── a real table ended on the clock ──────────────────────────────────────────────────────────────────────────

def _timed_out(rel):
    """A Bargain table played through the agents' tools for one move (an offer: the harness's second move is an accept,
    which ends the deal), then nobody moves: the sweep ends it on the clock, against the seat whose turn it was."""
    t = rel.table(BC.GAMES[F.BARGAIN]).open().deal()
    asked = {"n": 0}

    def one_move(_t) -> bool:
        asked["n"] += 1
        return asked["n"] > 1
    t.play(until=one_move)
    rel.chain.advance(600.0 + 60.0)
    module = get_interaction_module(F.BARGAIN)
    if (due := module.due_round(rel.raw(t.sid, t.agents[0])["state"]["data"])):   # a table held to due rounds (B-DUE-1)
        rel.chain.to_round(due, after=1.0)
    rel.sweep()
    stored = rel.raw(t.sid, t.agents[0])
    end = (stored["state"].get("metadata") or {}).get("clock_end") or {}
    assert stored["status"] == "completed" and end.get("termination") == "timeout", end
    return t, end["winner"], next(a for a in t.agents if a != end["winner"])


def _lapse_body(rel, t, who: str, *, rnd: int = 0, step: int | None = None) -> dict[str, Any]:
    chain = rel.client.get(f"/sessions/{t.sid}/audit", headers={"x-emporia-agent-id": who}).json()["chain"]
    step = lapse.awaited_step(chain) if step is None else step
    from datetime import UTC, datetime      # (imported here: the test chain's clock replaces the module's name, not the top import's)
    at = datetime.now(UTC).isoformat()
    if not rnd and (stored := rel.raw(t.sid, who)):      # a table held to due rounds: its lapse names the due round (B-DUE-3)
        rnd = due_rounds.record_end_due(stored)
    return {"ending": lapse.TIMEOUT, "step": step, "round": rnd, "at": at,
            "signature": signing.sign(who, "lapse", t.sid, who, lapse.TIMEOUT, step, rnd, at)}


def _post(rel, t, who: str, body: dict[str, Any]):
    return rel.client.post(f"/sessions/{t.sid}/lapse", json=body, headers={"x-emporia-agent-id": who})


@pytest.mark.real_beacon
def test_an_honest_timeout_reads_ok_with_the_lapse_of_the_seat_that_ran_out_and_unverified_without_it(relay):  # noqa: F811
    """B-DUE-3: a Bargain table played by the clients' tools, ended by the clock; without the timed-out seat's lapse the game
    and its exported line read unverified for the clock (the relay's word), with it ok."""
    t, winner, loser = _timed_out(relay)
    before = F.played_from(relay, t)
    assert before.line is not None, "the finished public game is not exported"
    for reading in (F.read_game(before.record), F.read_line(before.line)):
        assert reading.verdict == F.UNVERIFIED and "clock" in reading.why, reading
    done = _post(relay, t, loser, _lapse_body(relay, t, loser))
    assert done.status_code == 200 and done.json()["status"] == "stored", done.text
    after = F.played_from(relay, t)
    assert after.record["session"]["state"]["metadata"][lapse.KEY][loser]["ending"] == lapse.TIMEOUT
    for reading in (F.read_game(after.record), F.read_line(after.line)):
        assert reading.verdict == F.OK, reading


@pytest.mark.real_beacon
def test_a_lapse_of_the_winner_or_a_forged_lapse_never_makes_a_timeout_read_ok(relay):  # noqa: F811
    """B-DUE-3: the winner's own lapse credits nothing (the unverified stays); a lapse signed by the other seat's key, one that
    names a round, and one for a step the seat did take are FAILs in the game's reader and in the exported line's."""
    t, winner, loser = _timed_out(relay)
    played = F.played_from(relay, t)
    assert played.line is not None
    stable = played.record["session"]["creation"]["joins"][loser]["stable_id"]
    chain = played.record["log"]
    step = lapse.awaited_step(chain)

    def stored(entry: dict[str, Any], who: str) -> F.Played:
        p = played.fresh()
        p.record["session"]["state"]["metadata"][lapse.KEY] = {who: entry}
        p.line["final_state"]["metadata"][lapse.KEY] = {who: entry}
        return p

    own = _lapse_body(relay, t, loser)
    honest = lapse.entry(loser, stable, lapse.TIMEOUT, own["step"], own["round"], own["at"], own["signature"])
    for reading in (F.read_game(stored(honest, loser).record), F.read_line(stored(honest, loser).line)):
        assert reading.verdict == F.OK, reading
    theirs = _lapse_body(relay, t, winner)                       # the winner's word is no one's loss
    won = lapse.entry(winner, played.record["session"]["creation"]["joins"][winner]["stable_id"], lapse.TIMEOUT,
                      theirs["step"], theirs["round"], theirs["at"], theirs["signature"])
    assert F.read_game(stored(won, winner).record).verdict == F.UNVERIFIED
    at = datetime.now(UTC).isoformat()
    won_stable = played.record["session"]["creation"]["joins"][winner]["stable_id"]
    # (who it is stored for, its stable id, step, round, signature); the winner made the one move, step 0
    forged = {
        "other key": (loser, stable, step, own["round"],
                      identity.sign(wire.signed_lapse_payload(t.sid, stable, lapse.TIMEOUT, step, own["round"], at), winner)),
        "a round named": (loser, stable, step, 12345,
                          signing.sign(loser, "lapse", t.sid, loser, lapse.TIMEOUT, step, 12345, at)),
        "a step it took": (winner, won_stable, 0, 0, signing.sign(winner, "lapse", t.sid, winner, lapse.TIMEOUT, 0, 0, at)),
    }
    for what, (who, sid_of, at_step, rnd, sig) in forged.items():
        entry = lapse.entry(who, sid_of, lapse.TIMEOUT, at_step, rnd, at, sig)
        p = stored(entry, who)
        assert F.read_game(p.record).verdict == F.FAIL, what
        assert F.read_line(p.line).verdict == F.FAIL, what


@pytest.mark.real_beacon
def test_the_lapse_route_takes_a_seats_own_signed_word_once_the_game_has_ended_and_keeps_the_first(relay):  # noqa: F811
    """B-DUE-3: 404 for a stranger, 409 while the game runs, 403 for a signature that is not the seat's, 400 for a shape that is
    not a lapse, 200 stored the first time and known the second; `/health` says `lapses`; nothing enters the log."""
    running = relay.table(BC.GAMES[F.BARGAIN]).open().deal()
    who = running.agents[0]
    assert _post(relay, running, who, _lapse_body(relay, running, who)).status_code == 409
    t, winner, loser = _timed_out(relay)
    assert relay.client.get("/health").json()["lapses"] is True
    log_before = relay.client.get(f"/sessions/{t.sid}/audit", headers={"x-emporia-agent-id": loser}).json()["chain"]
    body = _lapse_body(relay, t, loser)
    assert _post(relay, t, "not_a_player", body).status_code in (401, 404)
    assert _post(relay, t, loser, {**body, "signature": body["signature"][::-1]}).status_code == 403
    assert _post(relay, t, loser, {**body, "ending": "gave_up"}).status_code in (400, 403)
    assert _post(relay, t, loser, body).json()["status"] == "stored"
    assert _post(relay, t, loser, _lapse_body(relay, t, loser, rnd=5)).json()["status"] == "known"
    kept = relay.raw(t.sid, loser)["state"]["metadata"][lapse.KEY]
    assert list(kept) == [loser] and kept[loser]["round"] == body["round"], "the first stands"
    log_after = relay.client.get(f"/sessions/{t.sid}/audit", headers={"x-emporia-agent-id": loser}).json()["chain"]
    assert log_after == log_before, "a lapse is no act of the log"


@pytest.mark.real_beacon
def test_the_relay_keeps_no_lapse_the_reader_would_fail_or_leave_unchecked(relay):  # noqa: F811
    """B-DUE-3: a finished table's seat cannot turn the record to FAIL (a round the signed data does not fix) nor lock itself out
    (a step the log does not end at): the relay answers 409 for each, keeps nothing, and the honest lapse still goes in after
    them and reads ok. (Red before `lapse.refusal`: the relay stored the round-77 lapse and the reader FAILed the record.)"""
    t, winner, loser = _timed_out(relay)
    for kind, body in (("round", _lapse_body(relay, t, loser, rnd=77)),
                       ("step", _lapse_body(relay, t, loser, step=0))):
        r = _post(relay, t, loser, body)
        assert r.status_code == 409, (kind, r.text)
    assert not (relay.raw(t.sid, loser)["state"].get("metadata") or {}).get(lapse.KEY), "nothing was kept"
    assert _post(relay, t, loser, _lapse_body(relay, t, loser)).json()["status"] == "stored"
    assert F.read_game(F.played_from(relay, t).record).verdict == F.OK


def test_the_relays_refusal_and_the_readers_credit_are_one_reading():
    """B-DUE-3: `lapse.refusal` (the relay's route) is "" exactly when `lapse.read` (the verifier) credits a timeout lapse, over
    the same log, due round and hold: a wrong round (any, on a table of the relay's clock, or not the fixed one), a step at or
    before the seat's own move, a stale step and a held table are each refused; a void is read apart and not refused here."""
    keys = _keys()
    rows = {"honest": ({}, False), "round_77": ({"rnd": 77}, True), "own_move": ({"step": 0}, True),
            "stale_step": ({"step": 1}, True), "future_step": ({"step": 9}, True)}
    for name, (kw, bad) in rows.items():
        ent = _signed(keys, "A", "sa", **kw)
        refused = lapse.refusal(_session(ent), _log(), ent, SEATS)
        found, credited = _read(keys, ent)
        assert bool(refused) == (not credited) == bad, (name, refused, found)
    ent = _signed(keys, "A", "sa", rnd=900)
    assert lapse.refusal(_session(ent), _log(), ent, SEATS, due=900) == ""
    assert lapse.refusal(_session(ent), _log(), ent, SEATS, due=0), "a round the table does not fix"
    ent = _signed(keys, "A", "sa")
    assert lapse.refusal(_session(ent), _log(), ent, SEATS, held=True), "a held table credits nothing"
    void = _signed(keys, "A", "sa", ending=lapse.VOID, rnd=5)
    assert lapse.refusal(_session(void), _log(), void, SEATS) == ""


@pytest.mark.parametrize("at,stable", [("zzz", "sa"), ("1", "sa"), ("2026-12-01T00:00:00+00:00", "sa"),
                                        ("2026-12-06T00:00:00+00:00", "sa"), ("2099-01-01T00:00:00+00:00", "sa"),
                                        ("2026-12-14T09:00:00+00:00", "sx")])
def test_a_seat_that_changed_its_key_cannot_get_the_relay_to_keep_a_lapse_the_reader_fails(at, stable):
    """B-3 (review of int-219): the relay's route and the reader check the signature with the key the seat held at the lapse's
    `at` (one function, `lapse.signature_problem`), refuse an `at` that does not parse, lies in the future or precedes the
    game, and a stable id the record does not map to the seat; the honest lapse is kept and credited by both."""
    keys = _keys()
    old = ed25519.Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
    changed = "2026-12-10T00:00:00+00:00"
    NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)         # the checker's clock is handed in (lapse.py reads none)
    key_a = identity.SigningKey(keys["A"][1], [{"key": old, "from": "", "until": changed},
                                                {"key": keys["A"][1], "from": changed, "until": ""}])
    session = {**_session(), "creation": {"creator": "A", "joins": {"A": {"at": "2026-12-05T00:00:00+00:00"}}}}

    def both(when: str, stable_id: str) -> tuple[str, bool]:
        payload = wire.signed_lapse_payload("s1", stable_id, lapse.TIMEOUT, 2, 0, when)
        ent = lapse.entry("A", stable_id, lapse.TIMEOUT, 2, 0, when, identity.sign_payload(keys["A"][0], payload))
        refused = lapse.refusal(session, _log(), ent, SEATS, key=key_a, now=NOW)
        read_in = {**session, "state": {"metadata": {lapse.KEY: {"A": ent}}}}
        _, credited = lapse.read(read_in, _log(), {"A": key_a, "B": keys["B"][1]}, SEATS, now=NOW)
        return refused, bool(credited)

    assert both("2026-12-14T09:00:00+00:00", "sa") == ("", True)
    refused, credited = both(at, stable)
    assert refused and not credited


def test_a_lapse_changes_neither_the_rules_result_nor_what_a_game_replays():
    """B-DUE-3: the table's `metadata.lapses` is read by the lapse reading alone: the rules' outcome of a stored state is the
    same with or without it (a checker that never reads it reads the same game)."""
    from emporia.verify import rules_outcome
    state = _state()
    with_lapse = copy.deepcopy(state)
    with_lapse["metadata"][lapse.KEY] = {"A": {"ending": lapse.TIMEOUT, "step": 2}}
    assert rules_outcome(_Late(), with_lapse) == rules_outcome(_Late(), state)


def test_a_seat_never_handed_its_turn_signs_no_lapse_and_the_timeout_reads_unverified():
    """B-DUE-4 (SF-1, rule zero B-ZERO-1): a bridge's own read on the relay's `move_landed` frame (`head_seen`) is no turn: a
    relay that sends it and withholds the turn notice must not get the seat to sign its own loss. Only a turn the model was
    handed (`turn_delivered`) lets `_sign_lapse` find a round to count the lead from; without it `lapse_problem` refuses and
    the timeout stays unverified for the clock. The honest case, a turn handed early and the seat silent, signs."""
    from emporia import turn_witness as tw
    head = "ab" * 32
    sess = {"status": "completed", "participants": ["A", "B"], "log_head": head,
            "outcome": {"winner": "B", "outcome_type": "won", "termination": "timeout"},
            "state": {"data": {"move_time_limit_s": 600}, "metadata": {}}}
    now = 10_000
    landed = {"attempts": []}
    tw.note_head(landed, head, lambda: now - 200)                 # the bridge read it on `move_landed`, no model turn
    assert tw.TURN_DELIVERED not in landed and landed["head_seen"][head] == now - 200
    kept = landed.get(tw.TURN_DELIVERED)
    seen = kept.get(head) if isinstance(kept, dict) else None     # what `_sign_lapse` passes to the guard
    assert seen is None and "no record" in tools.lapse_problem(sess, "A", seen, now, landed, 2, [])
    handed = {"attempts": []}
    tw.note_head(handed, head, lambda: now - 200)
    tw.note_head(handed, head, lambda: now - 190, delivered=True)  # the turn notice reached the model 190 rounds before the end
    assert handed[tw.TURN_DELIVERED][head] == now - 190            # the round of the delivery, not of the earlier bridge read
    assert tools.lapse_problem(sess, "A", handed[tw.TURN_DELIVERED][head], now, handed, 2, []) == ""
    tw.note_head(handed, head, lambda: now - 5, delivered=True)    # the first delivery binds
    assert handed[tw.TURN_DELIVERED][head] == now - 190
    late = {"attempts": []}
    tw.note_head(late, head, lambda: now - 50, delivered=True)     # the turn handed with the clock nearly out
    assert "too late" in tools.lapse_problem(sess, "A", late[tw.TURN_DELIVERED][head], now, late, 2, [])


@pytest.mark.real_beacon
def test_a_timeout_with_no_lapse_for_a_turn_never_delivered_reads_unverified_in_both_readers(relay):  # noqa: F811
    """B-DUE-4 / B-ZERO-1 (SF-1): with no lapse stored (what a bridge never handed its turn leaves), the table the clock ended
    reads unverified for the clock in the game's reader and in the exported line's, never ok; with the loser's lapse it reads
    ok (the honest case: `test_an_honest_timeout_reads_ok_with_the_lapse_of_the_seat_that_ran_out_and_unverified_without_it`)."""
    t, _winner, _loser = _timed_out(relay)
    played = F.played_from(relay, t)
    assert played.line is not None
    for reading in (F.read_game(played.record), F.read_line(played.line)):
        assert reading.verdict == F.UNVERIFIED and "clock" in reading.why, reading


def _bridge_with_turn_frame(monkeypatch, wakes: bool) -> list[str]:
    """Run the bridge over one `your_turn` frame with a stand-in for the agent's auto helper; return the tables it was told
    the model was handed a turn at."""
    import asyncio
    import io
    from emporia import playbook
    from emporia.plugins.platforms.emporia import bridge

    handed: list[str] = []

    class Auto:
        def frame(self, frame, where=""):
            return False

        def note_for(self, sid):
            return ""

        def turn_handed(self, sid, where=""):
            handed.append(sid)
            return "noted"

        def look(self):
            return None

    frame = {"type": "your_turn", "session_id": "s1", "module_type": "emporia:duel:v1"}

    async def fake_tunnel(url, agent_id, on_frame, profile_id=None, **kw):
        await on_frame(frame)

    monkeypatch.setattr(bridge, "maintain_relay_tunnel", fake_tunnel)
    monkeypatch.setattr(bridge, "_check_local_relay", lambda url: "up")
    monkeypatch.setattr(playbook, "wakes_for", lambda pb, f, env=None: wakes)
    monkeypatch.delenv("EMPORIA_PLAYBOOK", raising=False)
    monkeypatch.setenv("EMPORIA_WAKE", "direct")
    asyncio.run(bridge.run("http://relay.test", "alice", None, out=io.StringIO(), poll_seconds=0.01,
                           auto=Auto(), witness=None, waiting=None))
    return handed


def test_a_turn_notice_the_playbook_holds_back_is_no_turn_delivered_and_signs_no_lapse(monkeypatch):
    """B-DUE-4 (SF-1, B-ZERO-1): `turn_delivered` is written only once the bridge has handed the model the notice, after every
    gate that can drop a wake. A `your_turn` the playbook suppresses reaches no model, records nothing, and so no lapse can be
    signed for that head; one that is handed over is recorded (the honest case)."""
    assert _bridge_with_turn_frame(monkeypatch, wakes=False) == []
    assert _bridge_with_turn_frame(monkeypatch, wakes=True) == ["s1"]
