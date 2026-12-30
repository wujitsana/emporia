"""Tesseract v2 (`emporia:tesseract:v2`): no relay time picks a draw, and nobody acts after any draw is public
(B-TURN-5, B-TURN-6, B-HOLD-2).

Two parts. The first reads the round rules on stored actions alone (`flow`, the gates, the record check's own
refusals): every phase ends at a drand round the rules fix from the round before it and the table's move limit
(`round_deadlines`), a round's draw is the round after the opens' deadline, the same whoever acted, and no time the
relay wrote down is read. The second plays real tables on the test beacon (`tests/beacon_chain.py`): the v2 table is
one of the suite's games (`BC.GAMES`), so the forger, metamorphic and property suites run on it; here an honest v2 table
(a silent seat too) reads ok in every reader, and the red team's H1 forgery (the relay's times moved) changes nothing.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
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
R0 = rand.round_at(datetime(2026, 1, 1, tzinfo=UTC).timestamp())
T_R0 = rand.round_time(R0)
LIMIT = 600
K = LIMIT // rand.PERIOD_S                 # a phase, in drand rounds
D_SEAL, D_OPEN, DRAW = R0 + K, R0 + 2 * K, R0 + 2 * K + T.V2_DRAW_LEAD_ROUNDS


def _at(seconds: float) -> str:
    return datetime.fromtimestamp(T_R0 + seconds, UTC).isoformat()


def _data(game: str, seals: dict, opens: dict, **extra: Any) -> dict[str, Any]:
    return {"game": game, "seats": list(SEATS), "move_time_limit_s": LIMIT, "reveal_window_s": 600,
            "phase_started_at": _at(0), "rand": {"round": R0, "reveals": {}}, "seals": {"1": seals}, "opens": {"1": opens},
            **extra}


def _seal(game: str, at: float = 10) -> dict[str, Any]:
    return {"commitment": "x", "at": _at(at), **({} if game == V2 else {"round": R0 + 10})}


def _open(at: float = 20) -> dict[str, Any]:
    return {"move": {"push": {}}, "nonce": "n", "at": _at(at)}


def _table(game: str = V2, who: tuple[str, ...] = tuple(SEATS), opened: tuple[str, ...] = tuple(SEATS), shift: float = 0,
           **extra: Any) -> dict[str, Any]:
    return _data(game, {p: _seal(game, 10 + shift) for p in who}, {p: _open(20 + shift) for p in opened if p in who},
                 **extra)


def _first(data: dict[str, Any]) -> dict[str, Any]:
    return T.flow(data, T.INF)["epochs"][0]


# ── the round rules ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_v2_rounds_deadlines_and_draw_come_from_the_round_before_and_the_limit_alone():
    assert T.round_deadlines(R0, LIMIT) == (D_SEAL, D_OPEN, DRAW)
    assert T.round_deadlines(R0, 601) == (R0 + 201, R0 + 402, R0 + 402 + T.V2_DRAW_LEAD_ROUNDS), "a phase is whole rounds, rounded up"
    ep = _first(_table())
    assert (ep["seal_round"], ep["open_round"], ep["round"]) == (D_SEAL, D_OPEN, DRAW)
    nxt = T.flow({**_table(), "seals": {"1": _table()["seals"]["1"], "2": {}}}, T.INF)
    assert nxt["epochs"][1]["prev_round"] == DRAW and nxt["epochs"][1]["seal_round"] == DRAW + K


@pytest.mark.parametrize("who,opened", [(tuple(SEATS), tuple(SEATS)), (tuple(SEATS[:2]), tuple(SEATS[:2])),
                                        (tuple(SEATS), tuple(SEATS[:1])), ((), ())])
def test_the_round_of_a_v2_draw_is_the_same_whoever_acted(who, opened):
    """B-TURN-5: a seat that did not seal, a seat that sealed and did not open, nobody at all: the same draw round, so no
    seat's choice to be silent moves it."""
    assert _first(_table(who=who, opened=opened))["round"] == DRAW


@pytest.mark.parametrize("who", [tuple(SEATS), tuple(SEATS[:2])])
def test_the_relays_times_never_move_a_v2_draw(who):
    """B-TURN-5 (H1): every time the relay wrote (a phase start, a seal's or an open's `at`, a wait mark in `data` or
    in the metadata's read copy) is changed by hours either way; the round of the draw is the same."""
    rounds = set()
    for shift in (0, 3600, -3600, 86400):
        data = _table(who=who, opened=who, shift=shift, phase_started_at=_at(shift), beacon_wait={str(R0): 1e9 + shift})
        data = rand_game.ruled(data, {"beacon_wait": {str(R0): 1e9 + shift, str(DRAW): 1e9}})
        rounds.add(_first(data)["round"])
    assert rounds == {DRAW}, rounds


def test_a_v2_phase_ends_at_its_deadline_round_and_a_phase_in_progress_names_it():
    seal = T.flow(_data(V2, {}, {}), T_R0 + 30)
    assert seal["phase"] == "seal" and seal["deadline_round"] == D_SEAL and seal["deadline"] == rand.round_time(D_SEAL)
    sealed = _table(opened=())
    open_ = T.flow(sealed, T_R0 + 30)
    assert open_["phase"] == "open" and open_["deadline_round"] == D_OPEN and open_["pending"] == SEATS
    after = T.flow(sealed, rand.round_time(D_OPEN))
    assert after["epochs"][0]["late"] == SEATS, "the open deadline round is published: late"
    silent = T.flow(_table(who=("a",), opened=("a",)), rand.round_time(D_SEAL))
    assert silent["epochs"][0]["silent"] == ["b", "c"] and silent["phase"] in ("seal", "open")


def test_v1_is_as_2_1_2_reads_it(monkeypatch):
    """B-TURN-5, B-TURN-6: the seals only, and a silent round from the relay's deadline: the reason a v1 record with a silent seat reads
    "unverified" (`relay_word_problem`)."""
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)     # the real rule (conftest loosens it outside the real beacon)
    full = {p: _seal(V1) for p in SEATS}
    assert _first(_data(V1, full, {p: _open() for p in SEATS}))["round"] == R0 + 10
    seals = {p: _seal(V1) for p in SEATS[:2]}
    data = rand_game.ruled(_data(V1, seals, {p: _open() for p in seals}), {"seal_round": "deadline"})
    assert _first(data)["round"] != _first({**data, "phase_started_at": _at(7200)})["round"]
    assert "sealed nothing" in T.TesseractModule().relay_word_problem(data, {})
    why = T.TesseractModuleV2().relay_word_problem({**data, "game": V2}, {})
    assert "sealed nothing" in why and "c in round 1" in why, "v2 says which seat and round (B-TURN-6)"
    every = _table(V2)
    for key in ("seals", "opens"):            # every round, not only the first (later rounds are silent otherwise)
        every[key] = {str(e): every[key]["1"] for e in range(1, T.EPOCHS + 1)}
    assert T.TesseractModuleV2().relay_word_problem(every, {}) == "", "every seat acted: nothing to say"
    late = T.TesseractModuleV2().relay_word_problem(_table(V2, opened=("a", "b")), {})
    assert "sealed and did not open" in late and "c in round 1" in late, late


def test_the_v2_draw_is_ten_rounds_after_the_open_deadline():
    """B-TURN-5: the draw lead is one named constant, long enough for another seat to sign that the opens were closed."""
    assert T.V2_DRAW_LEAD_ROUNDS == 10 and DRAW - D_OPEN == 10
    assert f"round B + {T.V2_DRAW_LEAD_ROUNDS} " in T.TesseractModuleV2.RULES and "B + 3" not in T.TesseractModuleV2.RULES


def test_a_wait_mark_is_read_from_the_metadata_never_from_the_data():
    """B-HOLD-2: the mark is the relay's fact: noted in `metadata`, never in `data`, and a mark in `data` is not read."""
    data = {"phase_started_at": _at(0), "beacon_wait": {"100": 5e9}}
    assert rand_game.wait_mark(data, 100) == 0.0, "a mark kept in the stored data is ignored"
    ruled = rand_game.ruled(data, {"beacon_wait": {"100": 7.0}})
    assert rand_game.wait_mark(ruled, 100) == 7.0
    d, m = rand_game.note_wait({"phase_started_at": _at(0)}, {}, 100, 9.0, None)
    assert "beacon_wait" not in d and m["beacon_wait"] == {"100": 9.0}


# ── the gates ───────────────────────────────────────────────────────────────────────────────────────────────


def _state(game: str, sealed: bool) -> SessionState:
    data = _table(game, opened=()) if sealed else _data(game, {}, {})
    data["seals"] = {"1": {p: {**s, "commitment": "a" * 64} for p, s in data["seals"]["1"].items()}} if sealed else {}
    data["rand"] = {"round": R0, "scope": "s", "beacon_sig": "00", "beacons": {}, "reveals": {}, "commits": {}}
    return SessionState(data=data, current_agent="a", step_number=3, metadata={"participants": SEATS})


def _ask(monkeypatch, game: str, action: str, payload: dict[str, Any], at: float, sealed: bool):
    load_bundled_modules()
    now = datetime.fromtimestamp(T_R0 + at, UTC)
    monkeypatch.setattr(T.clock, "now", lambda: now)
    monkeypatch.setattr(rand_game, "now", lambda: now)
    monkeypatch.setattr(T, "_sig", lambda data, rnd: b"\x01")
    monkeypatch.setattr(T.commit_reveal, "matches", lambda *a: True)
    mod = MODULE_REGISTRY[game]()
    return mod.validate_action(_state(game, sealed), SessionAction(agent_id="a", action_type=action, payload=payload))


def test_a_v2_seal_and_open_are_taken_only_before_their_deadline_round_is_published(monkeypatch):
    """B-TURN-6: a move is refused once its phase's deadline round is published, and the draw is a round after the last
    open's deadline: a seat that acts in time cannot know it."""
    seal = {"commitment": "a" * 64, "epoch": 1}
    assert _ask(monkeypatch, V2, "seal", seal, 60, False) == (True, "")
    assert not _ask(monkeypatch, V2, "seal", seal, rand.round_time(D_SEAL) - T_R0 + 1, False)[0]
    move = {"move": {"push": {}}, "nonce": "n" * 32, "epoch": 1}
    assert _ask(monkeypatch, V2, "open", move, 60, True) == (True, "")
    ok, why = _ask(monkeypatch, V2, "open", move, rand.round_time(D_OPEN) - T_R0 + 1, True)
    assert not ok, why
    assert rand.round_time(DRAW) > rand.round_time(D_OPEN), "the draw is public only after the last open was due"


def test_a_v2_seal_names_no_round_and_a_v1_seal_must(monkeypatch):
    assert not _ask(monkeypatch, V2, "seal", {"commitment": "a" * 64, "epoch": 1, "round": DRAW}, 60, False)[0]
    assert not _ask(monkeypatch, V1, "seal", {"commitment": "a" * 64, "epoch": 1}, 60, False)[0]


# ── the record check ────────────────────────────────────────────────────────────────────────────────────────


def test_the_record_check_refuses_a_table_that_states_the_other_rules_or_a_move_after_its_deadline():
    load_bundled_modules()
    why = MODULE_REGISTRY[V1]().rand_problem(_table(V2), list(SEATS), None)
    assert "rules" in why and V2 in why, why
    assert "rules" in MODULE_REGISTRY[V2]().rand_problem(_table(V1), list(SEATS), None)
    assert "names a drand round" in MODULE_REGISTRY[V2]().rand_problem(
        _data(V2, {p: {**_seal(V2), "commitment": p, "round": DRAW} for p in SEATS}, {}), list(SEATS), None)
    late = _table(V2, opened=())
    for p, seal in late["seals"]["1"].items():
        seal["commitment"] = p
    late["seals"]["1"]["b"]["at"] = _at(rand.round_time(D_SEAL) - T_R0 + 30)
    assert "after drand round" in MODULE_REGISTRY[V2]().rand_problem(late, list(SEATS), None)


def test_the_client_watches_a_v2_phase_for_a_move_made_after_its_deadline_round():
    """The sight (`rand_client.turn_sight`) names the deadline round of the seals and of the opens."""
    load_bundled_modules()
    mod = MODULE_REGISTRY[V2]()
    waiting = mod.turn_watch(_data(V2, {"b": _seal(V2)}, {}), "a", T_R0 + 30)
    assert waiting == {"open": "the seals of round 1", "named": {}}, waiting
    done = mod.turn_watch(_data(V2, {p: _seal(V2) for p in SEATS}, {"b": _open()}), "a", T_R0 + 30)
    assert done == {"open": "the opens of round 1", "named": {"the seals of round 1": D_SEAL}}, done
    full = mod.turn_watch(_table(V2), "a", rand.round_time(DRAW) + 5)
    assert full["named"]["the seals of round 1"] == D_SEAL and full["named"]["the opens of round 1"] == D_OPEN


def test_v2_is_the_default_tesseract_and_v1_is_opt_in():
    load_bundled_modules()
    assert V1 in MODULE_REGISTRY and V2 in MODULE_REGISTRY and not MODULE_REGISTRY[V1].RETIRED_FOR
    assert offered.short(V2) == "tesseract" and offered.short(V1) == "tesseract-v1"
    assert "tesseract" in offered.parse({})[0] and "tesseract-v1" not in offered.parse({})[0]
    assert "tesseract-v1" in offered.parse({"EMPORIA_GAMES": "default,tesseract-v1"})[0]
    assert offered.parse({})[0] - {"duel"} == {"lore", "tesseract", "blotto", "bargain", "spillway", "liars-dice", "measure"}  # (duel: the suite's own game)
    assert offered.module_of("tesseract") == V2 and offered.module_of("tesseract-v1") == V1
    assert MODULE_REGISTRY[V2].USES_RAND and MODULE_REGISTRY[V2].DRAWS.turn is None


# ── real tables on the test beacon ──────────────────────────────────────────────────────────────────────────


def _play_v2(rl, silent: bool = False) -> F.Played:
    """A v2 table played to its end by the driver; with `silent`, its last seat never seals."""
    t = rl.table(BC.GAMES[V2]).open().deal()
    rng = random.Random("v2")
    mute = {t.agents[-1]} if silent else set()
    waits = 0
    for _ in range(1500):
        s = t.state()
        if BC.over(s):
            return F.played_from(rl, t)
        if P._tess_step(t, rng, mute):
            waits = 0
            continue
        waits += 1
        assert waits < 600, f"the schedule is stuck: {t.last}"
        if silent and waits % 4 == 3:
            d = BC.data_of(s)
            t.chain.advance(int(d["reveal_window_s"] if d.get("phase") == "secrets" else d["move_time_limit_s"]) + 30)     # one phase's clock, not two
            t.sweep()
        else:
            t.wait()
    raise AssertionError("not over after 1500 steps")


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


@pytest.mark.real_beacon
@pytest.mark.parametrize("silent", [False, True])
def test_an_honest_v2_table_reads_ok_and_the_relays_clock_moved_changes_nothing_the_draws_rest_on(
        relay, monkeypatch, capsys, silent):  # noqa: F811
    """B-TURN-5, B-TURN-6, B-ZERO-1: the table (one seat sealing nothing when `silent`) reads ok in `verify_game` and
    `verify_line`, never "unverified" for the relay's clock; with the relay's times moved by an hour (the H1 attack, with
    nothing to rederive) the readings are the same."""
    monkeypatch.setenv("EMPORIA_GAMES", "default")
    played = _play_v2(relay, silent)
    got = F.read_all(played.record, played.line, played, monkeypatch, capsys)
    want = F.UNVERIFIED if silent else F.OK     # a seat that sealed nothing is the relay's word (B-TURN-6)
    assert got["game"].verdict == want, got["game"].why
    assert got["line"].verdict == want, got["line"].why
    assert got["script"].verdict != F.FAIL, got["script"].why
    data = played.record["session"]["state"]["data"]
    assert data["game"] == V2 and "beacon_wait" not in data
    assert all("round" not in x for by in (*data["seals"].values(), *data["opens"].values()) for x in by.values())
    moved = F.forge(played, relay.chain, F.Field("relay_clock", _clock_of_the_table))
    assert F.changed(played, moved)
    again = F.read_all(moved.rec, moved.line, played, monkeypatch, capsys)
    assert again["game"].verdict == want and again["line"].verdict == want, (again["game"].why, again["line"].why)


def test_the_newer_rules_default_to_five_minutes_and_say_how_long_a_table_takes():
    """v2 runs every round's whole clock, so its default is shorter than v1's, which a 2.1.2 client counts on (12-22)."""
    config = {"rand": {"scope": "s", "commits": {p: {"seat": i, "beacon_round": R0} for i, p in enumerate("abc")}}}
    limits = {c.MODULE_TYPE: c().initial_state(["a", "b", "c"], config).data["move_time_limit_s"]
              for c in (T.TesseractModule, T.TesseractModuleV2)}
    assert limits == {T.GAME_ID: 600, T.GAME_ID_V2: 300}
    last = R0
    for _ in range(T.EPOCHS):
        last = T.round_deadlines(last, 300)[2]
    assert 50 * 60 < rand.round_time(last) - rand.round_time(R0) < 55 * 60
    for text in (T.TesseractModuleV2.RULES, T.TesseractModuleV2.HOW_TO_PLAY):
        assert "55 minutes" in text and "default 600) per phase" not in text and "default 600 s; a table" not in text
    assert "55 minutes" not in T.TesseractModule.RULES + T.TesseractModule.HOW_TO_PLAY
