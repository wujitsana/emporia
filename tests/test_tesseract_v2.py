"""Tesseract v2 (`emporia:tesseract:v2`): no relay time picks a draw (B-TURN-5, B-TURN-6, B-HOLD-2).

Two parts. The first reads the round rules on stored actions alone (`flow`, the gates, the record check's own
refusals): the drand round of a round of play is the latest round any seal or open names, plus a pad fixed by the
table's move limit when a seat did not seal or did not open, whatever times the relay wrote down. The second plays real
tables on the test beacon (`tests/beacon_chain.py`): an honest v2 table (a silent seat too) reads ok in every reader,
and the red team's H1 forgery (the relay's times moved, everything rederived) changes nothing a draw rests on, while a
changed open round fails.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emporia import rand, rand_game
from emporia.game_kit import offered
from emporia.module_sdk import MODULE_REGISTRY, SessionAction, SessionState, load_bundled_modules
from emporia.modules import tesseract as T
from tests import beacon_chain as BC
from tests import beacon_forgery as F
from tests import test_beacon_properties as P
from tests.beacon_forgery import relay, warm  # noqa: F401  (the fixtures)

V1, V2 = T.GAME_ID, T.GAME_ID_V2
SEATS = ["a", "b", "c"]
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


def _data(game: str, seals: dict, opens: dict, **extra: Any) -> dict[str, Any]:
    return {"game": game, "seats": list(SEATS), "move_time_limit_s": 600, "reveal_window_s": 600,
            "phase_started_at": _at(0), "rand": {"round": 100, "reveals": {}}, "seals": {"1": seals}, "opens": {"1": opens},
            **extra}


def _seal(rnd: int, at: float = 10) -> dict[str, Any]:
    return {"commitment": "x", "round": rnd, "at": _at(at)}


def _open(rnd: int | None, at: float = 20) -> dict[str, Any]:
    return {"move": {"push": {}}, "nonce": "n", "at": _at(at), **({} if rnd is None else {"round": rnd})}


def _full(game: str = V2, **kw: Any) -> dict[str, Any]:
    seals = {p: _seal(110 + i) for i, p in enumerate(SEATS)}
    opens = {p: _open(None if game == V1 else 120 + 10 * i) for i, p in enumerate(SEATS)}
    return _data(game, seals, opens, **kw)


def _round_of(data: dict[str, Any]) -> int:
    return T.flow(data, T.INF)["epochs"][0]["round"]


# ── the round rules ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_v2_round_draws_from_the_latest_round_any_seal_or_open_names():
    """B-TURN-6: the round's draw is the latest round any seal or open names, so no open can follow it honestly."""
    assert _round_of(_full()) == 140, "the last open's round, after every seal and every other open"
    seals = {p: _seal(150 + i) for i, p in enumerate(SEATS)}
    assert _round_of(_data(V2, seals, {p: _open(125) for p in SEATS})) == 152, "a seal later than every open"


def test_a_v1_round_reads_the_seals_only_as_2_1_2_does():
    assert _round_of(_full(V1)) == 112


def test_a_v2_round_with_a_seat_that_did_not_act_adds_a_pad_fixed_by_the_limit_and_nothing_else():
    seals = {p: _seal(110 + i) for i, p in enumerate(SEATS)}
    pad = T.pad_rounds(600)
    assert pad == 2 * 600 // rand.PERIOD_S + rand.MIN_TURN_LEAD_ROUNDS
    opened = {p: _open(125) for p in SEATS[:2]}
    assert _round_of(_data(V2, seals, opened)) == 125 + pad, "sealed and did not open"
    assert _round_of(_data(V2, {p: s for p, s in seals.items() if p != "c"}, {})) == 111 + pad, "never sealed"
    assert _round_of(_data(V2, {}, {})) == 100 + pad, "nobody sealed: the round before it"
    assert T.pad_rounds(300) < pad, "the pad follows the table's own limit"


@pytest.mark.parametrize("silent", [False, True])
def test_the_relays_times_never_move_a_v2_draw(silent):
    """B-TURN-5 (H1): every time the relay wrote (a phase start, a seal's or an open's `at`, a wait mark in `data`) is
    changed by hours either way; the round of the draw is the same."""
    def table(shift: float) -> dict[str, Any]:
        seals = {p: _seal(110 + i, 10 + shift) for i, p in enumerate(SEATS) if not (silent and p == "c")}
        opens = {p: _open(125 + i, 20 + shift) for i, p in enumerate(SEATS) if p in seals}
        return _data(V2, seals, opens, phase_started_at=_at(shift), beacon_wait={"100": 1e9 + shift, "125": 1e9})
    rounds = {_round_of(table(s)) for s in (0, 3600, -3600, 86400)}
    assert len(rounds) == 1, rounds


def test_v1_still_takes_a_silent_rounds_draw_from_the_deadline_and_says_it_is_the_relays_word():
    seals = {p: _seal(110 + i) for i, p in enumerate(SEATS[:2])}
    data = rand_game.ruled(_data(V1, seals, {p: _open(None) for p in seals}), {"seal_round": "deadline"})
    early, late = _round_of(data), _round_of({**data, "phase_started_at": _at(7200)})
    assert early != late, "v1: the relay's phase start moved the draw (the reason its record reads unverified)"
    assert "sealed nothing" in T.TesseractModule().relay_word_problem(data, {})
    assert T.TesseractModuleV2().relay_word_problem({**data, "game": V2}, {}) == ""


def test_a_wait_mark_is_read_from_the_metadata_never_from_the_data():
    """B-HOLD-2: the mark is the relay's fact: noted in `metadata`, never in `data`, and a mark in `data` is not read."""
    data = {"phase_started_at": _at(0), "beacon_wait": {"100": 5e9}}
    assert rand_game.wait_mark(data, 100) == 0.0, "a mark kept in the stored data is ignored"
    ruled = rand_game.ruled(data, {"beacon_wait": {"100": 7.0}})
    assert rand_game.wait_mark(ruled, 100) == 7.0
    d, m = rand_game.note_wait({"phase_started_at": _at(0)}, {}, 100, 9.0, None)
    assert "beacon_wait" not in d and m["beacon_wait"] == {"100": 9.0}


# ── the gates ───────────────────────────────────────────────────────────────────────────────────────────────


def _state(game: str, now: datetime) -> SessionState:
    data = _data(game, {p: {"commitment": "x" * 64, "round": 110, "at": _at(5)} for p in SEATS}, {}, phase="open", epoch=1)
    data["rand"] = {"round": 100, "scope": "s", "beacon_sig": "00", "beacons": {}, "reveals": {}, "commits": {}}
    return SessionState(data=data, current_agent="a", step_number=3, metadata={"participants": SEATS})


def test_an_open_of_a_v2_table_names_a_round_inside_the_relays_window(monkeypatch):
    load_bundled_modules()
    mod = MODULE_REGISTRY[V2]()
    now = T0 + timedelta(seconds=40)
    monkeypatch.setattr(T.clock, "now", lambda: now)
    monkeypatch.setattr(rand_game, "now", lambda: now)
    monkeypatch.setattr(T, "_sig", lambda data, rnd: b"\x01")
    monkeypatch.setattr(T.commit_reveal, "matches", lambda *a: True)
    state = _state(V2, now)
    ts = now.timestamp()
    ahead = rand.round_at(ts) + rand.CLIENT_TURN_LEAD_ROUNDS

    def ask(payload: dict[str, Any]):
        return mod.validate_action(state, SessionAction(agent_id="a", action_type="open", payload=payload))
    base = {"move": {"push": {}}, "nonce": "n", "epoch": 1}
    assert ask(base)[0] is False, "a v2 open without a round is refused"
    ok, why = ask({**base, "round": rand.round_at(ts) - 1})
    assert not ok and "round" in why, "a round already public cannot be named by an open"
    ok, why = ask({**base, "round": ahead + rand.MAX_TURN_LEAD_ROUNDS})
    assert not ok, "nor one too far ahead"
    assert ask({**base, "round": ahead}) == (True, ""), "five rounds ahead is what the tools name"
    v1 = MODULE_REGISTRY[V1]()
    assert v1.validate_action(_state(V1, now), SessionAction(agent_id="a", action_type="open",
                                                               payload={**base, "round": ahead}))[0] is False


def test_the_record_check_refuses_a_table_that_states_the_other_rules():
    load_bundled_modules()
    data = _full(V2)
    why = MODULE_REGISTRY[V1]().rand_problem(data, list(SEATS), None)
    assert "rules" in why and V2 in why, why
    why = MODULE_REGISTRY[V2]().rand_problem(_full(V1), list(SEATS), None)
    assert "rules" in why, why


def test_v2_is_registered_beside_v1_and_is_opt_in():
    load_bundled_modules()
    assert V1 in MODULE_REGISTRY and V2 in MODULE_REGISTRY and not MODULE_REGISTRY[V1].RETIRED_FOR
    assert offered.short(V1) == "tesseract" and offered.short(V2) == "tesseract-v2"
    assert "tesseract" in offered.parse({})[0] and "tesseract-v2" not in offered.parse({})[0]
    assert "tesseract-v2" in offered.parse({"EMPORIA_GAMES": "default,tesseract-v2"})[0]
    assert offered.module_of("tesseract") == V1 and offered.module_of("tesseract-v2") == V2


# ── real tables on the test beacon ──────────────────────────────────────────────────────────────────────────

V2_GAME = BC.Game(V2, 3, {"players": 3}, BC._step_tesseract,
                  lambda t, a: t.tool(a, "commit_move", t.sid, {"push": {}}, BC.WHY), turn_draws=True, everyone_moves=True)


def _play_v2(rl, silent: bool = False) -> F.Played:
    """A v2 table played to its end by the driver; with `silent`, its last seat never seals."""
    t = rl.table(V2_GAME).open().deal()
    rng = random.Random("v2")
    mute = {t.agents[-1]} if silent else set()
    waits = 0
    for _ in range(900):
        s = t.state()
        if BC.over(s):
            return F.played_from(rl, t)
        if P._tess_step(t, rng, mute):
            waits = 0
            continue
        waits += 1
        assert waits < 80, f"the schedule is stuck: {t.last}"
        if silent and waits % 4 == 3:
            d = BC.data_of(s)
            t.chain.advance(max(int(d.get("move_time_limit_s") or 600), int(d.get("reveal_window_s") or 600)) + 30)
            t.sweep()
        else:
            t.wait()
    raise AssertionError("not over after 900 steps")


def _clock_of_the_table(f: F.Forge) -> None:
    """H1: every relay-written time a Tesseract draw could be computed from, moved by an hour."""
    moved = 0
    for s in f.sides:
        d = s.data
        if "phase_started_at" in d:
            d["phase_started_at"] = F.shifted(d["phase_started_at"], 3600)
            moved += 1
        if isinstance(d.get("beacon_wait"), dict):
            d["beacon_wait"] = {k: 1.0 for k in d["beacon_wait"]}
    if not moved:
        raise F.Cannot("the state carries no phase start to move")


def _open_round(f: F.Forge) -> None:
    for s in f.sides:
        rec = s.data["opens"]["1"][f.victim]
        rec["round"] = new = int(rec["round"]) + 1
        s.log_entry("open", f.victim, lambda e: str((e.get("payload") or {}).get("epoch")) == "1")["payload"]["round"] = new
        s.data["rand"].setdefault("beacons", {})[str(new)] = f.chain.sig(new)


@pytest.mark.real_beacon
@pytest.mark.parametrize("silent", [False, True])
def test_an_honest_v2_table_reads_ok_and_the_relays_clock_moved_changes_nothing_the_draws_rest_on(
        relay, monkeypatch, capsys, silent):  # noqa: F811
    """B-TURN-5, B-TURN-6, B-ZERO-1: the table (one seat sealing nothing when `silent`) reads ok in `verify_game` and
    `verify_line`, never "unverified" for the relay's clock; with the relay's times moved by an hour (the H1 attack, with
    nothing to rederive) the readings are the same; with an open's round changed (a signed field) they fail."""
    monkeypatch.setenv("EMPORIA_GAMES", "default,tesseract-v2")
    played = _play_v2(relay, silent)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    assert got["game"].verdict == F.OK, got["game"].why
    assert got["line"].verdict == F.OK, got["line"].why
    assert got["script"].verdict != F.FAIL, got["script"].why
    data = played.record["session"]["state"]["data"]
    assert data["game"] == V2 and "beacon_wait" not in data
    assert all("round" in o for by in data["opens"].values() for o in by.values()), "every open names a round"
    moved = F.forge(played, relay.chain, F.Field("relay_clock", _clock_of_the_table))
    assert F.changed(played, moved)
    again = F.read_all(moved.rec, moved.line, played, monkeypatch, capsys)
    assert again["game"].verdict == F.OK and again["line"].verdict == F.OK, (again["game"].why, again["line"].why)
    forged = F.forge(played, relay.chain, F.Field("open_round", _open_round))
    bad = F.read_all(forged.rec, forged.line, played, monkeypatch, capsys)
    assert bad["game"].verdict != F.OK and bad["line"].verdict != F.OK, (bad["game"].why, bad["line"].why)
