"""B-WITNESS-10: a witness's rounds answer the checks that read them and say no more (`emporia.witness_need`).

`seen` and `sights` were the three-second round at which a machine first looked, public for good: a read receipt with a time
on it. Every check of them asks a yes or no, so the signed round is the smallest that gives the same answer. These tests hold
the two sides: the moment is gone, and every verdict (each cheat's too) is the one the exact round gives.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import random
from typing import Any

import pytest

from emporia import beacon_game, due_rounds, rand_client, turn_witness, verify
from emporia.module_sdk import MODULE_REGISTRY, load_bundled_modules
from tests import beacon_forgery as F
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

A, B = "alice", "bob"
T, LIMIT, K = 1000, 60, 20
SPILLWAY, TESSERACT2, BARGAIN = "emporia:spillway:v1", "emporia:tesseract:v2", "emporia:bargain:v2"


def cls_of(kind: str):
    load_bundled_modules()
    return MODULE_REGISTRY[kind]


def table(kind: str) -> dict[str, Any]:
    commits = {p: {"seat": i, "hash": f"{i}" * 64, "beacon_round": T - i, "stable_id": p} for i, p in enumerate((A, B))}
    config = {"rand": {"commits": commits}, "move_time_limit_s": LIMIT, **({"players": 2} if kind == TESSERACT2 else {})}
    state = cls_of(kind)().initial_state([A, B], config)
    return {"session_id": "sess_n", "module_type": kind, "participants": [A, B], "config": config, "creation": {},
            "state": {"data": state.data, "metadata": {}}}


def chained(sess: dict[str, Any], *acts: tuple[str, str, dict[str, Any], int]) -> list[dict[str, Any]]:
    """A log of `(who, action, payload, seen)` with true hashes, each act witnessed on the entry before."""
    log: list[dict[str, Any]] = []
    prev, head = "GENESIS", turn_witness.start_of(sess)
    for i, (who, action, payload, seen) in enumerate(acts):
        pl = {**payload, "witness": {"prev": head, "seen": seen}}
        frame = f"{prev}:{who}:{action}:{json.dumps(pl, sort_keys=True)}:sig{i}"
        prev = head = hashlib.sha256(frame.encode()).hexdigest()
        log.append({"sender": who, "action": action, "payload": pl, "signature": f"sig{i}", "block_hash": prev, "step_number": i})
    return log


def drop(rnd: int) -> dict[str, Any]:
    return {"channel": 1, "round": rnd}


def signed(sess: dict[str, Any], log: list[dict[str, Any]], sights: dict[str, int], seen: int, action: str,
           payload: dict[str, Any]) -> dict[str, Any]:
    """What a client that first read the log's head at `seen` signs, through the one function every act path calls."""
    head = log[-1]["block_hash"] if log else turn_witness.GENESIS
    now = {**sess, "log_head": head}
    rec = {"head_seen": {**sights, turn_witness.head_of_session(now): seen}, turn_witness.GAME: sess["module_type"]}
    return turn_witness.witness_for(rec, now, lambda: 10 ** 6, log=lambda: log, action=action, payload=payload)


def with_act(log, who, action, payload, witness):
    return [*log, {"sender": who, "action": action, "payload": {**payload, "witness": witness}, "block_hash": "e" * 64,
                   "step_number": len(log)}]


def test_a_move_in_time_does_not_say_when_its_signer_looked():
    """B-WITNESS-10, the read receipt: two seats that looked 14 rounds (42 s) apart sign the same witness."""
    sess = table(SPILLWAY)
    log = chained(sess, (A, "drop", drop(1100), T + 5))
    early, late = (signed(sess, log, {}, seen, "drop", drop(1115)) for seen in (T + 6, T + 20))
    assert early == late == {"prev": log[-1]["block_hash"], "seen": T - 1}


@pytest.mark.parametrize("kind", [SPILLWAY, TESSERACT2, BARGAIN])
def test_every_verdict_is_the_one_the_exact_rounds_give(kind, monkeypatch):
    """B-WITNESS-10. Every reading a seat can have, over many logs: the witness finding and the due-round finding (a move in time, a late
    one, one made after its own round, one that covers and one that does not) are the same words' verdicts as before."""
    monkeypatch.setattr(due_rounds, "marked_session", lambda module, session: bool(module.CLOCK_ROUNDS))
    rng, sess, module = random.Random(7), table(kind), cls_of(kind)()
    got: set[tuple[Any, bool]] = set()
    for _ in range(400):
        acts, rnd = [], T
        for i in range(rng.randint(1, 5)):
            rnd += rng.randint(3, K)
            pl = {SPILLWAY: drop(rnd), TESSERACT2: {"commitment": "c", "epoch": 1 + i // 2},
                  BARGAIN: {"keep": {"silk": 1}}}[kind]
            acts.append(((A, B)[i % 2], {SPILLWAY: "drop", TESSERACT2: "seal", BARGAIN: "offer"}[kind], pl, T + 1))
        *before, (who, action, pl, _seen) = acts
        log = chained(sess, *before)
        seen = rng.randint(T - 5, T + 2 * K * len(acts))
        sights = {e["block_hash"]: rng.randint(T - 5, seen) for e in log[:-1]}
        need = signed(sess, log, sights, seen, action, pl)
        exact = {"prev": need["prev"], "seen": seen, **({"sights": sights} if sights and kind != BARGAIN else {})}
        assert need["seen"] <= seen and all(r <= sights[h] for h, r in need.get("sights", {}).items()), "never a round not read"
        verdicts = []
        for w in (exact, need):
            full = with_act(log, who, action, pl, w)
            found = beacon_game.witness_finding(module, sess, full)
            verdicts.append((found and found[0], bool(due_rounds.late_problem(module, sess, full))))
        assert verdicts[0] == verdicts[1], (seen, sights, need, log)
        got.add(verdicts[0])
    assert len(got) > 1, "the logs held both honest and caught acts"


def test_a_move_a_relay_took_late_is_still_not_covered():
    """B-TURN-4: the relay holds A's drop until round 1010 is public. B looks after: what it signs covers nothing."""
    sess = table(SPILLWAY)
    log = chained(sess, (A, "drop", drop(1010), T + 1))
    for seen, want in ((1008, beacon_game.OK), (1009, beacon_game.UNCHECKED), (1050, beacon_game.UNCHECKED)):
        w = signed(sess, log, {}, seen, "drop", drop(1100))
        full = with_act(log, B, "drop", drop(1100), w)
        full = with_act(full, A, "drop", drop(1200), {"prev": "e" * 64, "seen": T + 60})
        assert beacon_game.witness_finding(cls_of(SPILLWAY)(), sess, full)[0] == want, (seen, w)


def test_an_act_past_its_deadline_keeps_its_exact_round():
    """How late an act is decides whether a hold the relay states explains it (B-HOLD-2), so a late one is not rounded."""
    sess = table(BARGAIN)
    assert signed(sess, [], {}, T + K - 1, "offer", {"keep": {}})["seen"] == T - 1
    assert signed(sess, [], {}, T + K + 7, "offer", {"keep": {}})["seen"] == T + K + 7


@pytest.mark.parametrize("lie", ["round", "limit", "log", "commits", "no log", "bare first act", "a second start",
                                 "a start that is the head", "a move cut elsewhere",
                                 "game: spillway", "game: bargain", "game: tesseract", "game: blotto", "game: unnoted"])
def test_a_relay_that_shows_a_false_table_gets_the_exact_round(lie):
    """The attack this form could open: the relay took A's drop late and shows B a later round (or limit, or table), so that
    B's client would sign "read in time". The rounds are read only from what `prev` fixes, so B signs what it read."""
    sess, log = table(SPILLWAY), None
    log = chained(sess, (A, "drop", drop(1010), T + 1), (B, "drop", drop(1030), T + 2), (A, "drop", drop(1040), T + 12))
    shown, view = copy.deepcopy(sess), copy.deepcopy(log)
    if lie == "round":
        view[2]["payload"]["round"] = 5000
    elif lie == "limit":
        shown["config"]["move_time_limit_s"] = 43200
    elif lie == "log":
        view = view[:2]
    elif lie == "commits":
        shown["config"]["rand"]["commits"][A]["beacon_round"] = 5000
    elif lie == "no log":
        view = None
    elif lie.startswith("game"):
        shown["module_type"] = {"spillway": "emporia:spillway:v2", "bargain": BARGAIN, "tesseract": TESSERACT2, "blotto": "emporia:blotto:v2",
                                "unnoted": SPILLWAY}[lie.removeprefix("game: ")]
    elif lie == "a second start":
        view = [*chained(sess, (A, "drop", drop(1500), T + 1)), {"genesis": True, "block_hash": "GENESIS"}, *log]
    elif lie == "a move cut elsewhere":          # the same bytes, split so that the move names no round
        log = chained(sess, (A, "drop", drop(1010), T + 1), (A, "drop", {**drop(1040), "box": "x:{}:y"}, T + 12))
        view = copy.deepcopy(log)
        act, rest = f"drop:{json.dumps(log[1]['payload'], sort_keys=True)}:sig1".split(":{}:", 1)
        view[1].update(action=act, payload={}, signature=rest)
        assert verify.verify_chain_entries(view)[0], "its hashes hold"
    elif lie == "a start that is the head":
        view = [{"genesis": True, "block_hash": log[-1]["block_hash"]}]
    else:
        view = chained(sess, (A, "drop", drop(1010), T + 1))
        view[0]["payload"].pop("witness")
        F.rechain(view)
        log = view
    now = {**shown, "log_head": log[-1]["block_hash"]}
    rec = {"head_seen": {log[-1]["block_hash"]: 1045}, **({} if lie == "game: unnoted" else {turn_witness.GAME: SPILLWAY})}
    w = turn_witness.witness_for(rec, now, lambda: 10 ** 6, log=lambda: view, action="drop", payload=drop(1100))
    assert w["seen"] == 1045


@pytest.mark.parametrize("told", ["emporia:spillway:v2", BARGAIN, TESSERACT2, "emporia:liars-dice:v1"])
@pytest.mark.parametrize("action, payload", [("", None), ("drop", {"channel": 2})])
def test_a_creator_that_signed_another_type_for_this_client_gains_nothing(told, action, payload):
    """Creator and relay together: the table is a Spillway v1, and B was told and signed for another game from its first
    join. A's drop named round 1010 and B first read it at 1015: nothing B signs (a move, a leave) may cover it."""
    sess = table(SPILLWAY)
    log = chained(sess, (A, "drop", drop(1010), T + 1))
    now = {**sess, "module_type": told, "log_head": log[-1]["block_hash"]}
    rec = {"head_seen": {log[-1]["block_hash"]: 1015}, turn_witness.GAME: told}
    w = turn_witness.witness_for(rec, now, lambda: 10 ** 6, log=lambda: log, action=action, payload=payload)
    assert not turn_witness.covers(w["seen"], 1010)
    full = with_act(log, B, action or "leave", payload or {}, w)
    full = with_act(full, A, "drop", drop(1200), {"prev": "e" * 64, "seen": T + 60})
    assert beacon_game.witness_finding(cls_of(SPILLWAY)(), sess, full)[0] == beacon_game.UNCHECKED


def test_a_tesseract_told_as_its_other_version_covers_no_late_act():
    """The two versions take the same acts, and only the second names a round by its epoch."""
    sess = table(TESSERACT2)
    log = chained(sess, (A, "seal", {"commitment": "c", "epoch": 1}, T + 1))
    named = cls_of(TESSERACT2)().witness_named(sess["state"]["data"], log)[0]
    now = {**sess, "module_type": "emporia:tesseract:v1", "log_head": log[-1]["block_hash"]}
    rec = {"head_seen": {log[-1]["block_hash"]: named + 5}, turn_witness.GAME: "emporia:tesseract:v1"}
    for action, payload in (("", None), ("seal", {"commitment": "d", "epoch": 1})):
        w = turn_witness.witness_for(rec, now, lambda: 10 ** 6, log=lambda: log, action=action, payload=payload)
        assert not turn_witness.covers(w["seen"], named), (action, w)


def _kept(rec):
    return lambda: contextlib.nullcontext(rec)


@pytest.mark.parametrize("path", ["joined twice", "refused, then joined", "the secret of a lost join taken back"])
def test_a_game_signed_for_as_two_types_is_known_as_neither(path):
    """The relay shows a seated player its table as another game (its creator signs that too) and has it join again: the
    first type is not replaced, and no refusal or restored record takes the doubt back."""
    claim, rec = {"guards": ["witness"], "sha256": "a" * 64}, {"hash": "1" * 64, "s": "2" * 64}
    before = copy.deepcopy(rec)
    turn_witness.note_claim(_kept(rec), claim, SPILLWAY)
    assert rec[turn_witness.GAME] == SPILLWAY
    if path != "joined twice":
        rand_client.shelve(rec, before)
        turn_witness.note_claim(_kept(rec), claim, SPILLWAY, False)
        assert rec[turn_witness.GAME] == SPILLWAY and not turn_witness.owed(rec)
    rec.update({"hash": "3" * 64, "s": "4" * 64})
    turn_witness.note_claim(_kept(rec), claim, BARGAIN)
    if path.startswith("the secret"):
        assert rand_client.claim_spare(rec, {"hash": "1" * 64}) and rec["s"] == "2" * 64
    assert rec[turn_witness.GAME] == ""
    turn_witness.note_claim(_kept(rec), claim, SPILLWAY)
    assert rec[turn_witness.GAME] == "", "for good"
    for served in (SPILLWAY, BARGAIN, ""):
        assert turn_witness._sight_read({"module_type": served}, rec) == (None, True, True)


def test_a_sight_of_a_block_the_log_does_not_hold_stays_as_evidence():
    """A relay that swapped an entry after this machine read it: the head it read then is still named, and FAILs."""
    sess = table(SPILLWAY)
    log = chained(sess, (A, "drop", drop(1010), T + 1))
    w = signed(sess, log, {"d" * 64: T + 3}, T + 4, "drop", drop(1100))
    assert w["sights"] == {"d" * 64: T + 3}
    assert beacon_game.witness_finding(cls_of(SPILLWAY)(), sess, with_act(log, B, "drop", drop(1100), w))[0] == beacon_game.FAIL


@pytest.mark.real_beacon
@pytest.mark.parametrize("module_type", [g for g in F.GAMES if g != F.BLOTTO])
def test_a_played_game_says_no_moment_and_reads_ok_everywhere(relay, monkeypatch, capsys, module_type):  # noqa: F811
    """A whole game through the tools on the test relay: every round signed is one an act names, which a check of this
    game or of another it could be taken for asks about, or 1: public numbers, never the moment."""
    played = F.honest(relay, module_type)
    sess, log = played.record["session"], played.record["log"]
    module = F.module_of(module_type)
    named = {*module.witness_named(sess["state"]["data"], log).values(),
             *(e["payload"]["round"] for e in log if isinstance((e.get("payload") or {}).get("round"), int))}
    asked = {1, *(r - 1 for r in {sess["state"]["data"]["rand"]["round"], *named})}
    said = {r for e in log if (w := turn_witness.of(e)) for _h, r in turn_witness.readings(w)}
    assert said and said <= asked, (said - asked, asked)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert {v.verdict for v in got.values()} == {F.OK}, got
