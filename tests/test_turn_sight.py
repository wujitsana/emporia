"""A turn's round has a second witness: the client that waited (beacon audit F1).

A Spillway drop names the round the next gate is drawn from, a Tesseract seal the round of the epoch's pulses. The
relay takes such a round only 3 rounds ahead of its clock, and nothing else said so: a relay working with a player
could record the move late, with a round picked among those already public. A client that read the game while the
turn was still open now holds the time it saw that, and a round already public at that sight is a STOP (advice
where the round was only near, or this machine's own clock cannot be vouched for). Client only: nothing is sent, no
new field is read."""
import hashlib
from datetime import UTC, datetime

import pytest

from emporia import rand, rand_client, round_gate
from emporia.modules import spillway as SP
from emporia.modules.spillway import SpillwayModule
from emporia.modules.tesseract import TesseractModule

T = 1_800_000_000.0
CUR = rand.round_at(T)
SID = "sess_turns"
FLAGS = {"error", "unsafe_draw", "unverified_draw", "void"}


def ON_TIME() -> float:
    """This machine's clock is not ahead of drand's."""
    return 0.0


@pytest.fixture(autouse=True)
def real_rules(monkeypatch):
    monkeypatch.setattr(rand, "MIN_TURN_LEAD_ROUNDS", 3)


def _sig(rnd: int) -> str:
    return hashlib.sha512(f"test-beacon-{rnd}".encode()).hexdigest()[:96]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat()


def _a_round_that_puts_a_first() -> int:
    """The table's round: long published, and one whose draw has `a` move first (the client draws the opening and
    the first mover again from the round, so a state that says otherwise is a STOP of its own)."""
    rnd = CUR - 40
    while SP.first(SID, bytes.fromhex(_sig(rnd)), ["a", "me"]) != "a":
        rnd -= 1
    return rnd


D = _a_round_that_puts_a_first()


# ── the sight itself ─────────────────────────────────────────────────────────────────────────────────────────

def _open(key="move 2"):
    return {"open": key, "named": {}}


def test_a_turn_seen_open_when_its_round_was_already_published_is_a_stop():
    rec: dict = {}
    assert rand_client.turn_sight(rec, _open(), T, ON_TIME) == {} and rec["turn_open"] == {"move 2": T}
    made = {"open": None, "named": {"move 2": CUR}}              # recorded late: the round was public at T
    view = rand_client.turn_sight(rec, made, T + 40, ON_TIME)
    assert "STOP" in view["error"] and "move 2" in view["unsafe_draw"] and str(CUR) in view["unsafe_draw"]
    assert "named after the draw could be known" in view["unsafe_draw"]
    again = rand_client.turn_sight(rec, {"open": "move 4", "named": {"move 2": CUR}}, T + 90, ON_TIME)
    assert again == view, "a game refused stays refused on every later read"
    assert rand_client.turn_sight(rec, None, T + 95, lambda: 60.0) == view, "whatever the clock measures later"


def test_an_honest_turn_raises_no_flag_and_is_forgotten():
    rec: dict = {}
    rand_client.turn_sight(rec, _open(), T, ON_TIME)
    rand_client.turn_sight(rec, _open(), T + 6, ON_TIME)
    asked = []
    made = {"open": None, "named": {"move 2": rand.client_turn_round(T + 7)}}     # moved a second after the last sight
    assert rand_client.turn_sight(rec, made, T + 20, lambda: asked.append(1) or 0.0) == {}
    assert rec["turn_open"] == {} and not asked, "drand is asked about this clock only when a turn reads as late"


def test_a_round_near_the_sight_is_advice_and_only_a_round_public_at_the_sight_is_a_stop():
    """The relay asks 3 rounds ahead of its clock when it takes the move; the state this client stamped was a moment
    old, so one round is allowed for that with no word. Nearer, but not public at the sight: advice. Public: STOP."""
    stop, advice = {"error", "unsafe_draw"}, {"unverified_draw"}
    for ahead, want in ((3, set()), (2, set()), (1, advice), (0, stop), (-6, stop)):
        rec: dict = {}
        rand_client.turn_sight(rec, _open(), T, ON_TIME)
        view = rand_client.turn_sight(rec, {"open": None, "named": {"move 2": CUR + ahead}}, T + 30, ON_TIME)
        assert FLAGS & set(view) == want, (ahead, view)
        assert rec["turn_open"] == {}, "judged once, whatever the answer"
    assert round_gate.TURN_TOLERANCE_ROUNDS == 1


def test_the_latest_sight_of_the_open_turn_is_the_one_that_binds():
    rec: dict = {}
    rand_client.turn_sight(rec, _open(), T, ON_TIME)
    rand_client.turn_sight(rec, _open(), T + 30, ON_TIME)                 # still open half a minute later
    view = rand_client.turn_sight(rec, {"open": None, "named": {"move 2": CUR + 6}}, T + 60, ON_TIME)
    assert "STOP" in view["error"], "in time for the first look, already public at the second"


def test_a_machine_whose_clock_runs_ahead_or_cannot_ask_drand_gets_advice_not_a_stop():
    for ahead, word in ((20.0, "runs about 20 s ahead"), (None, "could not compare its clock")):
        rec: dict = {}
        rand_client.turn_sight(rec, _open(), T, lambda a=ahead: a)
        view = rand_client.turn_sight(rec, {"open": None, "named": {"move 2": CUR + 1}}, T + 40, lambda a=ahead: a)
        assert "error" not in view and "unsafe_draw" not in view, view
        assert word in view["unverified_draw"] and "Play is allowed" in view["unverified_note"]
        assert rec["unverified_draw"] == view["unverified_draw"], "kept in the secret record for the operator"
    rec = {}
    rand_client.turn_sight(rec, _open(), T, lambda: 3.0)       # measured a round ahead: the sight is taken back by it
    assert "STOP" in rand_client.turn_sight(rec, {"open": None, "named": {"move 2": CUR - 1}}, T + 40, lambda: 3.0)["error"]


def test_a_client_that_did_not_look_while_the_turn_was_open_learns_nothing():
    rec: dict = {}
    assert rand_client.turn_sight(rec, {"open": None, "named": {"move 2": CUR - 30}}, T, ON_TIME) == {}
    assert "turn_open" not in rec
    assert rand_client.turn_sight(rec, None, T, ON_TIME) == {} and rand_client.turn_sight(rec, "x", T, ON_TIME) == {}
    assert rand_client.turn_sight({"turn_open": "junk"}, _open(), T, ON_TIME) == {}


# ── what the two games tell the client ───────────────────────────────────────────────────────────────────────

def _spillway(moves=()):
    """A Spillway state as any relay stores it (nothing a later release added): `a` and `me`, `a` to move first, with
    the opening the table's round gives."""
    rounds = {D: _sig(D), **{m["round"]: _sig(m["round"]) for m in moves}}
    data = {"seats": ["a", "me"], "drops": 7, "move_time_limit_s": 600, "opening": None, "moves": list(moves),
            "rand": {"scope": SID, "round": D, "beacon_sig": _sig(D), "beacons": {str(r): s for r, s in rounds.items()},
                     "commits": {"a": {"hash": "h-a", "beacon_round": D, "seat": 0},
                                 "me": {"hash": "h-me", "beacon_round": D, "seat": 1}}}}
    data["opening"] = SP._opening_for(data, bytes.fromhex(_sig(D)))
    assert data["opening"]["first"] == "a"
    return data


def _move(n, by, channel, rnd, at=T):
    return {"n": n, "by": by, "channel": channel, "row": 1, "gate": None, "round": rnd, "at": _iso(at)}


def test_spillway_watches_the_other_players_moves_and_never_its_own():
    m = SpillwayModule()
    assert m.turn_watch(_spillway(), "me", T) == {"open": "move 1", "named": {}}
    assert m.turn_watch(_spillway(), "a", T) == {"open": None, "named": {}}, "its own turn is not watched"
    after = _spillway([_move(1, "a", 3, CUR + 5), _move(2, "me", 4, CUR + 12)])
    assert m.turn_watch(after, "me", T) == {"open": "move 3", "named": {"move 1": CUR + 5}}
    assert m.turn_watch(after, "a", T) == {"open": None, "named": {"move 2": CUR + 12}}
    assert m.turn_watch({}, "me", T) is None and m.turn_watch({"seats": ["a", "me"], "rand": {}}, "me", T) is None
    ended = {**after, "ended": {"how": "four", "winner": "a"}}
    assert m.turn_watch(ended, "me", T)["open"] is None, "a game that is over waits on nobody"


def _tesseract(seals=None, opens=None, started=T - 30, limit=600):
    return {"seats": ["a", "b", "me"], "players": 3, "move_time_limit_s": limit, "reveal_window_s": 600,
            "phase_started_at": _iso(started), "seals": seals or {}, "opens": opens or {},
            "rand": {"scope": SID, "round": D, "beacon_sig": _sig(D), "beacons": {}, "reveals": {}}}


def _seal(rnd, at):
    return {"commitment": "c" * 64, "round": rnd, "at": _iso(at)}


def test_tesseract_watches_a_seal_phase_until_every_seat_has_sealed():
    m = TesseractModule()
    key = "the seals of round 1"
    assert m.turn_watch(_tesseract(), "me", T) == {"open": key, "named": {}}
    one = _tesseract({"1": {"a": _seal(CUR + 5, T)}})
    assert m.turn_watch(one, "me", T + 1) == {"open": key, "named": {}}, "b has not sealed: the round is not fixed"
    only_me = _tesseract({"1": {"a": _seal(CUR + 5, T), "b": _seal(CUR + 6, T + 1)}})
    assert m.turn_watch(only_me, "me", T + 2) == {"open": None, "named": {}}, "waiting on this player alone: no watch"
    full = _tesseract({"1": {"a": _seal(CUR + 5, T), "b": _seal(CUR + 9, T + 10), "me": _seal(CUR + 6, T + 2)}})
    assert m.turn_watch(full, "me", T + 11) == {"open": None, "named": {key: CUR + 9}}, "the latest round named"
    assert m.turn_watch({}, "me", T) is None and m.turn_watch({**full, "voided": {"by": "a"}}, "me", T) is None


def test_a_seal_phase_the_clock_closed_is_not_held_to_the_sight():
    """A seat that never seals: the epoch's round rests on seals made long before (or on the deadline), so a client
    that saw the phase open late must not read that as a round named late."""
    m = TesseractModule()
    started = T - 600
    silent = _tesseract({"1": {"a": _seal(rand.round_at(started) + 5, started + 1),
                               "me": _seal(rand.round_at(started) + 6, started + 2)}}, started=started, limit=600)
    key = "the seals of round 1"
    assert m.turn_watch(silent, "me", T - 5) == {"open": key, "named": {}}        # b still has five seconds
    rec: dict = {}
    assert rand_client.turn_sight(rec, m.turn_watch(silent, "me", T - 5), T - 5, ON_TIME) == {}
    closed = m.turn_watch(silent, "me", T + 5)                                    # the deadline passed: b is silent
    assert closed is not None and key not in closed["named"]
    assert rand_client.turn_sight(rec, closed, T + 5, ON_TIME) == {}, "no STOP for a seat that simply did not seal"


def test_a_full_seal_set_naming_a_round_already_public_at_a_sight_is_a_stop():
    m = TesseractModule()
    rec: dict = {}
    waiting = _tesseract({"1": {"a": _seal(CUR - 20, T - 80), "me": _seal(CUR - 19, T - 78)}}, started=T - 90)
    assert rand_client.turn_sight(rec, m.turn_watch(waiting, "me", T), T, ON_TIME) == {}
    # b's seal appears, recorded with a time long ago and a round that was public when this client last looked
    late = _tesseract({"1": {"a": _seal(CUR - 20, T - 80), "me": _seal(CUR - 19, T - 78), "b": _seal(CUR - 3, T - 20)}},
                      started=T - 90)
    view = rand_client.turn_sight(rec, m.turn_watch(late, "me", T + 30), T + 30, ON_TIME)
    assert "STOP" in view["error"] and "the seals of round 1" in view["unsafe_draw"]
    honest = _tesseract({"1": {"a": _seal(CUR - 20, T - 80), "me": _seal(CUR - 19, T - 78), "b": _seal(CUR + 6, T + 2)}},
                        started=T - 90)
    rec2: dict = {}
    rand_client.turn_sight(rec2, m.turn_watch(waiting, "me", T), T, ON_TIME)
    assert rand_client.turn_sight(rec2, m.turn_watch(honest, "me", T + 30), T + 30, ON_TIME) == {}


# ── through the view a player's tools read ───────────────────────────────────────────────────────────────────

def _view(data, rec, at, ahead=ON_TIME):
    sess = {"session_id": SID, "module_type": "emporia:spillway:v1", "participants": ["a", "me"], "config": {},
            "status": "active", "state": {"data": data}}
    return rand_client.private_view(sess, "me", rec, now=at, fetch=lambda rnd, base=None: _sig(rnd), clock_ahead=ahead)


def _rec():
    return {"s": "11" * 32, "nonce": "22" * 32, "seat": 1, "hash": "h-me", "seen_all_at": rand.round_time(D) - 60}


def test_a_spillway_move_recorded_late_stops_the_player_who_was_watching():
    """The scenario: `a` is to move, `me` reads the game at T, and later a move by `a` shows up naming a round that
    was already published at T (the relay held the turn open and recorded the drop with an earlier time)."""
    rec = _rec()
    first = _view(_spillway(), rec, T)
    assert not FLAGS & set(first) and first["to_move"] == "a" and rec["turn_open"] == {"move 1": T}
    late = _spillway([_move(1, "a", 3, CUR - 1, at=T - 10)])
    view = _view(late, rec, T + 40)
    assert "STOP" in view["error"] and "move 1" in view["unsafe_draw"] and "board" not in view, view
    assert "STOP" in _view(late, rec, T + 90)["error"]


def test_an_honest_spillway_game_reads_as_before():
    rec = _rec()
    _view(_spillway(), rec, T)
    played = _spillway([_move(1, "a", 3, rand.client_turn_round(T + 3), at=T + 3)])
    view = _view(played, rec, T + 30)
    assert not FLAGS & set(view) and view["to_move"] == "me" and rec["turn_open"] == {}
    mine = _spillway([*played["moves"], _move(2, "me", 4, rand.client_turn_round(T + 31), at=T + 31)])
    view = _view(mine, rec, T + 32)
    assert not FLAGS & set(view) and rec["turn_open"] == {"move 3": T + 32}


def test_a_fast_clock_turns_the_stop_into_advice_in_the_view():
    rec = _rec()
    _view(_spillway(), rec, T, ahead=lambda: 30.0)
    view = _view(_spillway([_move(1, "a", 3, CUR + 1, at=T - 10)]), rec, T + 40, ahead=lambda: 30.0)
    assert "error" not in view and "unsafe_draw" not in view and "runs about 30 s ahead" in view["unverified_draw"]
    assert view["to_move"] == "me", "the game is played"
