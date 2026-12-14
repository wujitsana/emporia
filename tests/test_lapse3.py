"""LAPSE-3 (B-DUE-5): a signed lapse read for a table of three or more seats.

Three groups. The first is pure (real Ed25519 keys made in memory, a stand-in game that names its misses, no relay):
every rule of `lapse.read3` as a table of rows, forged and honest, and the cover rule of a phase miss. The second holds each game
with three or more seats to its stance (`LAPSE_3`, `lapse_marks`): Liar's dice and Tesseract v2 read lapses, the auction and
Two Thirds leave the relay's word where it was. The third plays real tables on the test relay: the route (who may keep which
lapse, a refusal for the wrong seat, a repeated one, the same lapse twice), the verifier on the stored record, and the
previous release's checker on a record that carries the new key.

There is no property-testing library in this project's requirements, so the properties are tables over every field a lapse
signs and over every seat of a table (`test_no_change_to_any_signed_field_is_credited`)."""
from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from emporia import due_rounds, identity, lapse, signing, wire
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from emporia.modules import tesseract as T
from emporia.verify import UNCHECKED, clock_end_finding

AT = "2026-12-11T00:00:00+00:00"
SEATS = {"sa": "A", "sb": "B", "sc": "C"}
NAMES = ("A", "B", "C")


def _keys() -> dict[str, Any]:
    out = {}
    for name in (*NAMES, "D"):
        priv = ed25519.Ed25519PrivateKey.generate()
        out[name] = (priv, priv.public_key().public_bytes_raw().hex())
    return out


def _public(keys) -> dict[str, str]:
    return {n: k[1] for n, k in keys.items()}


def _head(i: int) -> str:
    return hashlib.sha256(f"block {i}".encode()).hexdigest()


def _move(who: str, step: int, action: str = "bid", **payload) -> dict[str, Any]:
    return {"sender": who, "stable_id": "s" + who.lower(), "action": action, "step_number": step,
            "payload": payload, "block_hash": _head(step + 1)}


def _log(*moves) -> list[dict[str, Any]]:
    return [{"genesis": True, "block_hash": _head(0)}, *moves]


def _bids() -> list[dict[str, Any]]:
    """A and B moved at steps 0 and 1: the table waits on C at step 2."""
    return _log(_move("A", 0), _move("B", 1))


class _Game:
    """A stand-in game that names the misses it is told to (what `lapse_marks` is for a real one)."""

    def __init__(self, marks):
        self.marks = marks

    def lapse_marks(self, data, players, log):
        return list(self.marks)


@pytest.fixture
def games(monkeypatch):
    """`games(marks)`: the next `lapse.marks_of` finds a game that names `marks`."""
    def install(marks):
        monkeypatch.setattr(due_rounds, "_module_of", lambda session: _Game(marks))
    return install


def _signed(keys, who: str, *, step=2, rnd=0, ending=lapse.TIMEOUT, by: str | None = None, sid="s1", at=AT) -> dict[str, Any]:
    stable = {v: k for k, v in SEATS.items()}.get(who, "sx")
    payload = wire.signed_lapse_payload(sid, stable, ending, step, rnd, at)
    return lapse.entry(who, stable, ending, step, rnd, at, identity.sign_payload(keys[by or who][0], payload))


def _session(entries: dict[str, list[dict[str, Any]]] | None = None, players=NAMES, **meta) -> dict[str, Any]:
    return {"session_id": "s1", "participants": list(players), "module_type": "x:y",
            "state": {"data": {}, "metadata": {**({lapse.KEY3: entries} if entries is not None else {}), **meta}}}


def _read(keys, entries, *, log=None, due=0, held=False, public=None):
    return lapse.read3(_session(entries), _bids() if log is None else log, _public(keys) if public is None else public,
                       SEATS, due=due, held=held)


END_C = [lapse.Mark("C", lapse.END)]


# ── the end of a table: who may sign, what reads ok ────────────────────────────────────────────────────────────


def test_the_seat_the_table_waited_on_signs_its_lapse_and_the_timeout_reads_ok(games):
    """B-DUE-5: the rules name the awaited seat (an END mark); its own lapse at the step the log ends at is credited, and the
    quorum (every named seat signed) lets `owns_timeout` read the end ok when the declared winner is another seat."""
    games(END_C)
    keys = _keys()
    findings, credited, cleared = _read(keys, {"C": [_signed(keys, "C")]})
    assert [f[1] for f in findings] == ["ok"] and set(credited) == {"C", lapse.QUORUM} and not cleared
    declared = {"winner": "B", "outcome_type": "won", "termination": "timeout"}
    assert lapse.owns_timeout(list(NAMES), declared, credited)
    assert not lapse.owns_timeout(list(NAMES), {**declared, "winner": "C"}, credited), "the late seat is not the winner"
    assert not lapse.owns_timeout(list(NAMES), {**declared, "termination": "forfeit"}, credited)
    assert not lapse.owns_timeout(list(NAMES), {**declared, "winner": None, "outcome_type": "draw"}, credited)
    assert not lapse.owns_timeout(list(NAMES), declared, {"C": credited["C"]}), "no quorum entry, no ok"
    assert not lapse.owns_timeout(["A", "B"], declared, credited), "two seats read as they always did"


def test_the_quorum_is_every_seat_the_rules_name(games):
    """B-DUE-5: with two awaited seats (a simultaneous phase), one lapse credits that seat and no more: the end stays the relay's
    word until both signed."""
    games([lapse.Mark("B", lapse.END), lapse.Mark("C", lapse.END)])
    keys = _keys()
    log = _log(_move("A", 0))
    one = lapse.read3(_session({"C": [_signed(keys, "C", step=1)]}), log, _public(keys), SEATS)
    assert set(one[1]) == {"C"}
    both = lapse.read3(_session({"B": [_signed(keys, "B", step=1)], "C": [_signed(keys, "C", step=1)]}), log, _public(keys), SEATS)
    assert set(both[1]) == {"B", "C", lapse.QUORUM} and both[1][lapse.QUORUM]["seats"] == ["B", "C"]


@pytest.mark.parametrize("what", ["other_key", "wrong_seat", "wrong_round", "stranger", "wrong_stable", "extra_field",
                                  "tampered", "moved", "a_void_here", "replayed_from_another_game", "future_round_named"])
def test_a_forged_or_misplaced_lapse_fails_and_credits_nothing(games, what):
    """B-DUE-5, red team: another key signed it; a seat the rules did not wait on signed it; it names a round the signed data
    does not fix; a stranger signed it; the stable id is another seat's; a field was added or changed after signing; the seat
    has an act at the step it names; a void sits among the timeouts; it was signed for another game. Each is a FAIL."""
    games(END_C)
    keys = _keys()
    ent = _signed(keys, "C")
    log = _bids()
    if what == "other_key":
        ent = _signed(keys, "C", by="A")
    elif what == "wrong_seat":
        ent = _signed(keys, "B", step=2)              # B is not the seat the table waited on
    elif what == "wrong_round":
        ent = _signed(keys, "C", rnd=77)
    elif what == "future_round_named":
        ent = _signed(keys, "C", rnd=10 ** 9)
    elif what == "stranger":
        ent = _signed(keys, "D")
    elif what == "wrong_stable":
        ent = lapse.entry("C", "sa", lapse.TIMEOUT, 2, 0, AT, ent["signature"])
    elif what == "extra_field":
        ent = {**ent, "note": "x"}
    elif what == "tampered":
        ent = {**ent, "step": 3}
    elif what == "moved":
        log = _log(_move("A", 0), _move("B", 1), _move("C", 2))      # C acted at step 2 after all
    elif what == "a_void_here":
        ent = _signed(keys, "C", ending=lapse.VOID, rnd=5)
    elif what == "replayed_from_another_game":
        ent = _signed(keys, "C", sid="another-game")
    who = {"wrong_seat": "B", "stranger": "D"}.get(what, "C")
    findings, credited, cleared = lapse.read3(_session({who: [ent]}), log, _public(keys), SEATS)
    assert [f[1] for f in findings] == ["fail"] and not credited and not cleared, findings


def test_two_lapses_for_one_miss_fail(games):
    """B-DUE-5, red team: a seat's lapse twice for the same round (a replay, or a relay that kept both) is a FAIL, not a quiet
    pass: the relay keeps one per miss (`routes.sessions.lapses.keep_lapse`)."""
    games(END_C)
    keys = _keys()
    first, again = _signed(keys, "C"), _signed(keys, "C", at="2026-12-11T00:00:05+00:00")
    findings, credited, _ = _read(keys, {"C": [first, again]})
    assert [f[1] for f in findings] == ["ok", "fail"] and set(credited) == {"C", lapse.QUORUM}


def test_a_stale_head_a_missing_key_or_a_hold_is_unchecked_and_credits_nothing(games):
    """B-DUE-5: a lapse that names a step the log does not end at (a head read stale), one with no key to check it, and one for a
    table whose due round counts from a hold the relay states, read "unchecked": nothing is credited."""
    games(END_C)
    keys = _keys()
    for kw, entry in (({}, _signed(keys, "C", step=3)), ({"public": {}}, _signed(keys, "C")), ({"held": True}, _signed(keys, "C"))):
        findings, credited, _ = _read(keys, {"C": [entry]}, **kw)
        assert [f[1] for f in findings] == ["unchecked"] and not credited, kw


def test_a_table_whose_game_names_no_miss_reads_every_lapse_as_bearing_on_nothing(games):
    """B-DUE-5, the N-1 shape: a game that reads no lapse (the auction, Two Thirds) or a game that ended another way names no
    mark, so a lapse in `lapses3` credits nothing, never reads a FAIL, and the clock end stays the relay's word."""
    games([])
    keys = _keys()
    findings, credited, cleared = _read(keys, {"C": [_signed(keys, "C")]})
    assert [f[1] for f in findings] == ["ok"] and not credited and not cleared


def test_a_marked_tables_end_lapse_names_the_round_the_signed_data_fixes(games):
    """B-DUE-5, B-DUE-1: a table held to rounds names its due round; none, or another, is a FAIL, as with two seats."""
    games(END_C)
    keys = _keys()
    assert [f[1] for f in _read(keys, {"C": [_signed(keys, "C", rnd=900)]}, due=900)[0]] == ["ok"]
    assert [f[1] for f in _read(keys, {"C": [_signed(keys, "C", rnd=0)]}, due=900)[0]] == ["fail"]
    assert [f[1] for f in _read(keys, {"C": [_signed(keys, "C", rnd=901)]}, due=900)[0]] == ["fail"]
    assert [f[1] for f in _read(keys, {"C": [_signed(keys, "C", rnd=900)]}, due=0)[0]] == ["fail"]


def test_a_seat_keeps_at_most_the_cap_of_lapses(games):
    games(END_C)
    keys = _keys()
    many = [_signed(keys, "C", rnd=i) for i in range(1, lapse.MAX_PER_SEAT3 + 2)]
    assert [f[1] for f in _read(keys, {"C": many})[0]] == ["fail"]


def test_no_change_to_any_signed_field_is_credited(games):
    """B-DUE-5 property: for an honest lapse, changing ANY one of the fields its signature covers (seat, step, round, time,
    ending, the signature itself) leaves nothing credited, whichever seat of the table signs: the honest entry is the only one
    that credits. Table-driven over every field and every seat."""
    games(END_C)
    keys = _keys()
    honest = _signed(keys, "C")
    assert set(_read(keys, {"C": [honest]})[1]) == {"C", lapse.QUORUM}
    variants = [{**honest, "step": 1}, {**honest, "step": 9}, {**honest, "round": 1}, {**honest, "at": "2026-12-12T00:00:00+00:00"},
                {**honest, "ending": lapse.VOID}, {**honest, "signature": honest["signature"][:-2] + "00"},
                {**honest, "stable_id": "sa"}, {**honest, "agent_id": "B"}]
    for v in variants:
        for who in NAMES:
            _, credited, cleared = _read(keys, {who: [v]})
            assert not credited and not cleared, (who, v)
    for who in ("A", "B"):                       # the same entry under another seat's name, or signed by another seat
        assert not _read(keys, {who: [_signed(keys, who)]})[1], who


# ── a phase of a game that goes on: the cover rule ──────────────────────────────────────────────────────────────

D_SEAL, DRAW = 1000, 1020          # a phase's due round, and the round its draw is read from


def _phase_marks(step=2, after=1, who=("B", "C")):
    return [lapse.Mark(p, lapse.PHASE, D_SEAL, step, after, DRAW) for p in who]


def _witnessed(who: str, step: int, head_i: int, seen: int, **extra) -> dict[str, Any]:
    return _move(who, step, "open", witness={"prev": _head(head_i), "seen": seen, **extra})


def _phase_log(seen=DRAW - 5, head_i=2, by="A") -> list[dict[str, Any]]:
    """A sealed at step 0 (the phase's last act, entry 1); `by` then acted with a witness reading the head at `head_i`."""
    return _log(_move("A", 0, "seal"), _witnessed(by, 1, head_i, seen))


def _phase_read(keys, who, mark_who=("B", "C"), *, log=None, step=1, rnd=D_SEAL):
    return lapse.read3(_session({who: [_signed(keys, who, step=step, rnd=rnd)]}), _phase_log() if log is None else log,
                       _public(keys), SEATS)


def test_a_phase_miss_is_cleared_only_with_another_seats_read_before_the_draw(games):
    """B-DUE-5 (the cover rule): a seat that sealed nothing signs a lapse; it reads ok, and clears the relay's word about who was
    out, only when another seat's act AFTER the phase's last act shows its signer read the log (head at or after that act) before
    the draw round was known. Without that cover a relay and the seat could take a seal out after the draw: "unchecked"."""
    keys = _keys()
    games(_phase_marks(step=1, after=1))
    findings, credited, cleared = _phase_read(keys, "B")
    assert [f[1] for f in findings] == ["ok"] and cleared == {("B", D_SEAL)} and not credited
    # C is silent as well and signs: the only cover is A's, so it clears too
    assert _phase_read(keys, "C")[2] == {("C", D_SEAL)}


@pytest.mark.parametrize("why", ["read_too_late", "read_a_head_before_the_last_act", "no_witness", "no_act_after",
                                 "the_missing_seats_own_act", "a_seat_missing_the_same_round", "wrong_step", "no_log"])
def test_a_phase_miss_without_its_cover_reads_unchecked_and_clears_nothing(games, why):
    """B-DUE-5, red team: the cover must come from another seat, after the phase's last act, from a head that holds it, at a
    round that precedes the draw; a stale step names a head the log does not show. Each of these is "unchecked"."""
    keys = _keys()
    games(_phase_marks(step=1, after=1))
    log, step, who = _phase_log(), 1, "B"
    if why == "read_too_late":
        log = _phase_log(seen=DRAW - 1)                 # `covers` needs a round before the draw (one margin round)
    elif why == "read_a_head_before_the_last_act":
        log = _phase_log(head_i=0)                      # the genesis head: it does not hold the phase's last act
    elif why == "no_witness":
        log = _log(_move("A", 0, "seal"), _move("A", 1, "open"))
    elif why == "no_act_after":
        log = _log(_move("A", 0, "seal"))
    elif why == "the_missing_seats_own_act":
        log = _phase_log(by="B")                        # B's own read cannot cover B's absence
    elif why == "a_seat_missing_the_same_round":
        log = _phase_log(by="C")                        # C also missed this round: it cannot cover B, or itself
    elif why == "wrong_step":
        step = 4
    elif why == "no_log":
        log = None
    findings, credited, cleared = lapse.read3(_session({who: [_signed(keys, who, step=step, rnd=D_SEAL)]}), log, _public(keys),
                                              SEATS)
    assert [f[1] for f in findings] == ["unchecked"] and not cleared and not credited, findings


def test_a_phase_lapse_for_a_round_the_seat_did_not_miss_fails(games):
    """B-DUE-5, red team: a seat with misses of its own signs for a round that is none of them (the round of a miss it did not
    have): FAIL, whether the seat has no miss at all or only an END one at another round."""
    keys = _keys()
    games(_phase_marks(step=1, after=1, who=("B",)))
    assert [f[1] for f in _phase_read(keys, "C")[0]] == ["fail"]            # C missed nothing
    assert [f[1] for f in _phase_read(keys, "B", rnd=D_SEAL + 1)[0]] == ["fail"]


# ── the verifier's reading of a timeout, and the relay's word a game subtracts from ─────────────────────────────


class _Late:
    def is_terminal(self, state):
        return True, {"winner": "B", "outcome_type": "won", "termination": "timeout"}


def test_clock_end_finding_reads_a_three_seat_timeout_ok_only_with_the_quorum():
    """B-DUE-5: with three seats the end on time reads "ok" with the credited quorum; without it, with a quorum that names the
    winner, or with a winner the rules do not give, nothing changes from before ("unverified" or FAIL)."""
    declared = {"winner": "B", "outcome_type": "won", "termination": "timeout"}
    state = {"data": {}, "metadata": {}, "step_number": 0}
    quorum = {lapse.QUORUM: {"ending": lapse.TIMEOUT, "seats": ["C"]}, "C": {"ending": lapse.TIMEOUT}}
    assert clock_end_finding(_Late(), state, declared, list(NAMES), quorum) is None
    assert clock_end_finding(_Late(), state, declared, list(NAMES))[0] == UNCHECKED
    assert clock_end_finding(_Late(), state, declared, list(NAMES), {"C": {"ending": lapse.TIMEOUT}})[0] == UNCHECKED
    named = {lapse.QUORUM: {"ending": lapse.TIMEOUT, "seats": ["B"]}}
    assert clock_end_finding(_Late(), state, declared, list(NAMES), named)[0] == UNCHECKED
    other = {**declared, "winner": "A"}
    assert clock_end_finding(_Late(), state, other, list(NAMES), quorum)[0] == "fail"


def _v2_table() -> dict[str, Any]:
    from tests import test_tesseract_v2 as TV
    return TV._table(who=("a",), opened=("a",))


def test_tesseract_subtracts_a_cleared_miss_from_the_relays_word():
    """B-DUE-5, B-TURN-6: a v2 round that closed with two seats that sealed nothing is the relay's word for who was out; each seat
    whose own lapse is cleared leaves that sentence, and with both cleared nothing is left."""
    from tests import test_tesseract_v2 as TV
    mod, data = T.TesseractModuleV2(), _v2_table()
    ep = T.flow(data, T.INF)["epochs"][0]
    assert ep["silent"] == ["b", "c"] and ep["seal_round"] == TV.D_SEAL
    assert "sealed nothing" in mod.relay_word_problem(data, {})
    one = mod.relay_word_problem(data, {}, frozenset({("b", TV.D_SEAL)}))
    assert "c in round 1" in one and "b in round 1" not in one
    both = frozenset({("b", TV.D_SEAL), ("c", TV.D_SEAL)})
    assert " in round 1" not in mod.relay_word_problem(data, {}, both), "round 1 is cleared"
    # (the fixture is read at INF: rounds 2 to 5 closed with nobody sealing, which no seat's lapse covers: the relay's word stays)
    assert "round 2" in mod.relay_word_problem(data, {}, both)
    every = frozenset((p, e["seal_round"]) for e in T.flow(data, T.INF)["epochs"] for p in e["silent"]) | frozenset(
        (p, e["open_round"]) for e in T.flow(data, T.INF)["epochs"] for p in e["late"])
    assert mod.relay_word_problem(data, {}, every) == ""
    assert "sealed nothing" in mod.relay_word_problem(data, {}, frozenset({("b", TV.D_SEAL + 1)})), "another round clears nothing"


# ── the relay keeps what the reader reads (B1) ──────────────────────────────────────────────────────────────────

class _LogGame:
    """A game whose marks depend on the log, as Tesseract v2's do: a phase nobody acted in is named only WITHOUT the log."""

    def lapse_marks(self, data, players, log):
        out = [lapse.Mark("C", lapse.PHASE, D_SEAL, 1, 1, DRAW), lapse.Mark("C", lapse.END)]
        if log is None:
            out.append(lapse.Mark("C", lapse.PHASE, D_SEAL + 10, -1, -1, DRAW))
        return out


def test_the_relay_refuses_what_the_reader_would_fail_or_leave_unchecked_with_three_seats(monkeypatch):
    """B-DUE-5, B1: the relay reads the marks with the signed log, as the verifier does, and keeps only a lapse the reader would
    credit: a round the signed data does not fix (any, for an end), a step that is not the log's, a phase nobody acted in (the
    reader says "unchecked": no cover is possible, never FAIL), a seat the rules did not wait on. The honest one is kept.
    Red before: the relay read the marks without the log and kept a lapse for every phase round (a lapse the reader FAILed)."""
    monkeypatch.setattr(due_rounds, "_module_of", lambda session: _LogGame())
    keys, log = _keys(), _phase_log()
    seats = SEATS

    def both(**kw):
        ent = _signed(keys, "C", **kw)
        sess = _session({"C": [ent]})
        refused = lapse.refusal(sess, log, ent, seats)
        found = lapse.read3(sess, log, _public(keys), seats)[0]
        return refused, [f[1] for f in found]
    assert both(step=2, rnd=0) == ("", ["ok"]), "the honest end lapse is kept and read ok"
    refused, status = both(step=1, rnd=D_SEAL + 10)
    assert refused and status == ["unchecked"], "a phase nobody acted in: not FAIL, and the relay does not keep it"
    refused, status = both(step=2, rnd=77)
    assert refused and status == ["fail"], "an end lapse naming a round the data does not fix"
    refused, status = both(step=0, rnd=0)
    assert refused and status[0] in ("fail", "unchecked"), "a step at or before the seat's own move, or a stale one"
    refused, status = both(step=9, rnd=0)
    assert refused and status == ["unchecked"], "a stale step"
    refused, status = both(step=1, rnd=D_SEAL)
    assert (refused, status) == ("", ["ok"]), "the honest phase lapse, covered by A's later read: kept"
    ent = _signed(keys, "B", step=2)
    assert lapse.refusal(_session({"B": [ent]}), log, ent, seats), "a seat the rules did not wait on"


def test_tesseract_v2_a_lapse_for_a_round_nobody_sealed_in_is_unchecked_and_the_relay_keeps_none():
    """B1, the review's exact input: three seats; round 1: a and b seal, a opens (c silent, b late); rounds 2 to 5: nobody seals.
    Without the log the rules name c's seal of every round; with it, round 1's only. A lapse of c for round 2's seal is read
    "unchecked" (no cover can exist: the spec's "no cover: unchecked"), not FAIL, and the relay refuses it (409) as it refuses what
    it would FAIL. Red before: the relay answered "" (kept it) and the reader FAILed "the rules name no act of that seat's"."""
    from tests import test_tesseract_v2 as TV
    mod = T.TesseractModuleV2()
    data = TV._table(who=("a", "b"), opened=("a",))
    players = ["a", "b", "c"]
    log = _log(_move("a", 0, "seal", epoch=1), _move("b", 1, "seal", epoch=1), _move("a", 2, "open", epoch=1))
    r2 = next(m.round for m in mod.lapse_marks(data, players, None) if m.seat == "c" and m.epoch == 2)
    assert not any(m.round == r2 for m in mod.lapse_marks(data, players, log)), "the log drops round 2's marks"
    keys = {n.lower(): k for n, k in _keys().items()}
    seats = {"sa": "a", "sb": "b", "sc": "c"}
    def signed(rnd):
        payload = wire.signed_lapse_payload("s1", "sc", lapse.TIMEOUT, 3, rnd, AT)
        return lapse.entry("c", "sc", lapse.TIMEOUT, 3, rnd, AT, identity.sign_payload(keys["c"][0], payload))
    ent = signed(r2)
    sess = {"session_id": "s1", "participants": players, "module_type": T.GAME_ID_V2,
            "state": {"data": data, "metadata": {lapse.KEY3: {"c": [ent]}}}}
    found = lapse.read3(sess, log, {n: k[1] for n, k in keys.items()}, seats)[0]
    assert [f[1] for f in found] == ["unchecked"], found
    assert "no act of any seat in that phase" in found[0][2]
    assert lapse.refusal(sess, log, ent, seats)
    wrong = signed(r2 + 1)       # a round no mark names: FAIL, refused as well
    sess["state"]["metadata"][lapse.KEY3] = {"c": [wrong]}
    assert [f[1] for f in lapse.read3(sess, log, {n: k[1] for n, k in keys.items()}, seats)[0]] == ["fail"]
    assert lapse.refusal(sess, log, wrong, seats)


def test_no_agent_id_can_be_the_reserved_quorum_key():
    """B-DUE-5 (review gap): `credited["*"]` is the quorum; an agent id must never be able to equal it (the id charset excludes it)."""
    from emporia import agent_registry
    assert lapse.QUORUM == "*" and not agent_registry._AGENT_ID_RE.match(lapse.QUORUM)
    assert not agent_registry._AGENT_ID_RE.match("a*b")


# ── the contract of each game with three or more seats ───────────────────────────────────────────────────────────

#: Every beacon game that seats three or more, and whether it reads a lapse. A new game must take a stance HERE.
READS = {"emporia:liars-dice:v1": True, "emporia:tesseract:v1": True, "emporia:tesseract:v2": True,
         "emporia:cv-auction:v1": False}      # (Two Thirds is a pick game with no draw: not seated here, it declares nothing)


def test_every_game_with_three_or_more_seats_takes_a_stance():
    """B-DUE-5: a game declares `LAPSE_3` (reads lapses of tables of three or more) and a game that does not names no mark."""
    load_bundled_modules()
    seated = {t: cls for t, cls in MODULE_REGISTRY.items()
              if getattr(cls, "USES_RAND", False) and getattr(cls, "MAX_PARTICIPANTS", 2) >= 3}
    assert set(seated) == set(READS), f"a game with three or more seats has no stance in READS (or one is gone): {set(seated) ^ set(READS)}"
    for t, cls in seated.items():
        assert cls.LAPSE_3 is READS[t], t
        if not cls.LAPSE_3:
            assert cls().lapse_marks({"seats": list(NAMES)}, list(NAMES), None) == [], t


def test_tesseract_v2_names_each_missed_seal_and_open_with_its_step_and_place():
    """B-DUE-5: for v2 the marks are fixed by signed data: a silent seat's seal due before `seal_round`, a seat that sealed and
    did not open its open due before `open_round`, the draw the cover must precede, and with the log the step and place of the
    phase's last act. v1 (the relay's clock) names none; a phase nobody acted in names none."""
    from tests import test_tesseract_v2 as TV
    mod = T.TesseractModuleV2()
    data = TV._table(who=("a", "b"), opened=("a",))                 # c sealed nothing; b sealed and did not open
    log = _log(_move("a", 0, "seal", epoch=1), _move("b", 1, "seal", epoch=1), _move("a", 2, "open", epoch=1))
    assert [(m.seat, m.kind, m.round, m.step, m.after, m.draw) for m in mod.lapse_marks(data, ["a", "b", "c"], log)] == [
        ("c", lapse.PHASE, TV.D_SEAL, 2, 2, TV.DRAW), ("b", lapse.PHASE, TV.D_OPEN, 3, 3, TV.DRAW)]
    # (without a log every round the fixture shows closed is named, rounds 2 to 5 included: nobody acted in them)
    assert [(m.seat, m.step, m.after) for m in mod.lapse_marks(data, ["a", "b", "c"], None) if m.epoch == 1] == [
        ("c", -1, -1), ("b", -1, -1)]
    assert mod.lapse_marks(data, ["a", "b", "c"], _log()) == [], "nobody acted in the phase: nothing could cover it"
    assert mod.lapse_marks(data, ["a", "b"], log) == [], "two seats are not read"
    v1 = TV._table(TV.V1, who=("a",), opened=("a",))
    assert T.TesseractModule().lapse_marks(v1, ["a", "b", "c"], None) == []


# ── real tables on the test relay ────────────────────────────────────────────────────────────────────────────────

from tests.test_n1_matrix import (
    _exported_line, _hdr, _record, dice_clock, prev, run_prev)

__all__ = ["prev"]


def _post_lapse(client, sid, who, *, step=None, rnd=0, ending="timeout", at=None, sign_as=None):
    at = at or datetime.now(UTC).isoformat()
    if step is None:
        step = lapse.awaited_step(client.get(f"/sessions/{sid}/audit", headers=_hdr(who)).json()["chain"])
    sig = signing.sign(sign_as or who, "lapse", sid, sign_as or who, ending, step, rnd, at)
    return client.post(f"/sessions/{sid}/lapse", json={"ending": ending, "step": step, "round": rnd, "at": at, "signature": sig},
                       headers=_hdr(who))


def _awaited(client, sid, agents):
    rec = _record(client, sid, agents)
    marks = lapse.marks_of(rec["session"], rec["log"])
    assert [m.kind for m in marks] == [lapse.END], marks
    return marks[0].seat, rec


def test_the_relay_keeps_the_awaited_seats_lapse_apart_and_refuses_every_other(client, monkeypatch):
    """B-DUE-5 route: `/health` says `lapse3`; the seat the table waited on is kept under `lapses3` (a list), never `lapses`; the
    same lapse again is "known"; another for the same round is refused; a seat the table did not wait on is refused for what it
    says (409), and so is a lapse signed with another seat's key (403); nothing enters the log."""
    assert client.get("/health").json()["lapse3"] is True
    sid, agents = dice_clock(client, monkeypatch)
    late, before = _awaited(client, sid, agents)
    other = next(a for a in agents if a != late)
    assert _post_lapse(client, sid, other).status_code == 409, "a seat the rules did not wait on"
    assert _post_lapse(client, sid, late, sign_as=other).status_code == 403, "another seat's key"
    assert _post_lapse(client, sid, late, rnd=77).status_code == 409, "a round the signed data does not fix (red before 2.1.4: kept)"
    assert _post_lapse(client, sid, late, step=0).status_code == 409, "a step the log does not end at"
    at = datetime.now(UTC).isoformat()
    first = _post_lapse(client, sid, late, at=at)
    assert first.status_code == 200 and first.json()["status"] == "stored", first.text
    assert _post_lapse(client, sid, late, at=at).json()["status"] == "known"
    again = _post_lapse(client, sid, late, at=datetime.now(UTC).isoformat())
    assert again.status_code == 409, "a second lapse for the same miss"
    after = _record(client, sid, agents)
    meta = after["session"]["state"]["metadata"]
    assert list(meta[lapse.KEY3]) == [late] and len(meta[lapse.KEY3][late]) == 1 and lapse.KEY not in meta
    assert after["log"] == before["log"], "a lapse is never in the chain"


def test_a_three_seat_timeout_reads_ok_in_the_verifier_with_the_awaited_seats_lapse(client, monkeypatch):
    """B-DUE-5 contract, Liar's dice: the end on the clock is "unverified" until the seat the table waited on signs, then the
    lapse reads ok, nothing fails, and `clock_end_finding` has nothing left for the relay's word; a lapse of another seat, put in
    the record by hand, is a FAIL."""
    from emporia import beacon, verify
    from emporia.beacon_game import seats_by_stable_id
    from emporia.modules.liars_dice import LiarsDiceModule
    from tests.test_spillway import _fake_or_real
    monkeypatch.setattr(beacon, "verify", _fake_or_real)      # the verifier checks the stored round's signature: the suite's made-up ones pass
    sid, agents = dice_clock(client, monkeypatch)
    late, rec = _awaited(client, sid, agents)
    state, declared = rec["session"]["state"], (rec["session"].get("outcome") or rec["session"]["state"]["metadata"]["clock_end"])
    assert declared["termination"] == "timeout" and declared["winner"] != late
    assert clock_end_finding(LiarsDiceModule(), state, declared, rec["session"]["participants"])[0] == UNCHECKED
    assert _post_lapse(client, sid, late).status_code == 200
    rec = _record(client, sid, agents)
    report = verify.verify_game(**rec)
    assert any(f["check"] == "lapse" and f["status"] == "ok" for f in report["findings"]), report["findings"]
    assert not any(f["status"] == "fail" for f in report["findings"]), report["findings"]
    _, credited = lapse.read(rec["session"], rec["log"], rec["public_keys"], seats_by_stable_id(rec["session"]))
    assert lapse.QUORUM in credited
    assert clock_end_finding(LiarsDiceModule(), rec["session"]["state"], declared, rec["session"]["participants"], credited) is None
    forged = copy.deepcopy(rec)
    other = next(a for a in agents if a != late)
    forged["session"]["state"]["metadata"][lapse.KEY3][other] = [forged["session"]["state"]["metadata"][lapse.KEY3].pop(late)[0]]
    assert any(f["check"] == "lapse" and f["status"] == "fail" for f in verify.verify_game(**forged)["findings"])


def test_a_game_that_ended_another_way_names_no_miss(client, monkeypatch):
    """B-DUE-5 contract, Liar's dice: a game played to its end has no awaited seat (no mark), so the relay refuses a lapse of any
    seat for it."""
    from tests import test_games_pack as GP
    sid, agents = GP._game(client, "emporia:liars-dice:v1", 3)
    order = GP._order(sid)
    assert GP._act(client, sid, order[0], "bid", {"quantity": 1, "face": 2}).status_code == 200
    assert GP._act(client, sid, order[1], "liar").status_code == 200
    for w in agents:
        assert GP._reveal(client, sid, w).status_code == 200
    rec = _record(client, sid, agents)
    assert lapse.marks_of(rec["session"], rec["log"]) == []
    assert all(_post_lapse(client, sid, a).status_code == 409 for a in agents)


def test_the_previous_release_reads_a_record_that_keeps_three_seat_lapses_as_it_did_without_them(client, monkeypatch, prev):
    """B-DUE-5, B-N1-4: the lapses are in `state.metadata.lapses3`, a key the 2.1.2 checker never reads, and nowhere in the
    chain: its verdict, its failures and its result for the game and for the exported line are what they were without them."""
    sid, agents = dice_clock(client, monkeypatch)
    late, before = _awaited(client, sid, agents)
    old_before = run_prev(prev, "game", record=before)
    assert _post_lapse(client, sid, late).status_code == 200
    after = _record(client, sid, agents)
    assert lapse.KEY3 in after["session"]["state"]["metadata"] and after["log"] == before["log"]
    old_after = run_prev(prev, "game", record=after)
    assert not old_after["failed"] and old_after["verdict"] == old_before["verdict"], old_after["failed"]
    assert (old_after["terminal"], old_after["outcome"]) == (old_before["terminal"], old_before["outcome"])
    line = _exported_line(client, "emporia:liars-dice:v1", sid)
    assert line is not None
    checked = run_prev(prev, "line", line=line, relay_key=line["referee"]["relay_public_key"])
    assert checked["verdict"] != "fail" and not checked["failed"], checked["failed"]


# ── the client ─────────────────────────────────────────────────────────────────────────────────────────────────


def _finished(games_marks):
    return {"status": "completed", "participants": list(NAMES), "module_type": "x:y",
            "outcome": {"winner": "B", "outcome_type": "won", "termination": "timeout"},
            "state": {"data": {"move_time_limit_s": 60}, "metadata": {}}}


def test_a_client_signs_a_three_seat_lapse_only_for_the_act_the_rules_name(games):
    """B-DUE-5, B-DUE-4: the client's guard names the seat the table waited on (not "the one that did not win"), needs the log, and
    keeps every other condition of the two-seat guard (a miss of its own: its model was handed its turn long enough before)."""
    from emporia.mcp_tools.sessions import lapse_problem
    games(END_C)
    sess = _finished(END_C)
    log = _bids()
    rec = {turn_witnessing: [] for turn_witnessing in ("attempts",)}
    now, seen = 10_000, 1_000
    assert lapse_problem(sess, "C", seen, now, rec, 2, [], log) == ""
    assert "waiting on this seat" in lapse_problem(sess, "A", seen, now, rec, 2, [], log), "not the awaited seat"
    assert "waiting on this seat" in lapse_problem(sess, "C", seen, now, rec, 2, [], None), "no log, no lapse"
    assert "waiting on this seat" in lapse_problem({**sess, "outcome": {**sess["outcome"], "termination": "forfeit"}}, "C", seen,
                                                   now, rec, 2, [], log)
    assert "too late" in lapse_problem(sess, "C", now - 5, now, rec, 2, [], log), "a turn shown late is not its own miss"
    tried = {"attempts": [{"step": 2, "kind": "move", "at": 1.0}]}
    assert lapse_problem(sess, "C", seen, now, tried, 2, [], log), "an attempt blocks the lapse"
    games([])
    assert "waiting on this seat" in lapse_problem(sess, "C", seen, now, rec, 2, [], log), "a game that names no miss"
