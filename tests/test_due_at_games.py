"""`due_at` of a `your_turn` notice is the deadline the relay enforces, game by game (2.1.4, review B2).

`session_notify.due_at` was `turn_started_at or phase_started_at` plus the limit for every game. Tesseract writes its started-at key
once, at the start of play, so from the first open phase on (and from round 2 on) `due_at` was in the past: the model was told
"under a minute" with up to ten left, and the notice hold was 0. Each game with a clock has a row here: `due_at` against the
deadline the game's own code enforces. No network, no model: every time is a number."""
from datetime import UTC, datetime, timedelta

import pytest

from emporia import rand, rand_game
from emporia.game_kit import clock
from emporia.module_sdk import SessionState, get_interaction_module, load_bundled_modules
from emporia.modules import tesseract as T
from emporia.routes.session_notify import due_at, turn_notice
from tests import test_tesseract_v2 as TV

NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
LIMIT = 90

#: every game that has a move clock, and the started-at key its own code reads (`move_time_up`, `clock.time_left`).
RESTARTED = [("emporia:liars-dice:v1", "turn_started_at"), ("emporia:bargain:v2", "turn_started_at"),
             ("emporia:spillway:v1", "turn_started_at"), ("emporia:spillway:v2", "turn_started_at"),
             ("emporia:cv-auction:v1", "phase_started_at"), ("emporia:two-thirds:v2", "phase_started_at"),
             ("emporia:blotto:v2", "turn_started_at")]


@pytest.mark.parametrize("module_type,key", RESTARTED)
def test_a_game_that_restarts_its_clock_each_turn_has_start_plus_limit_for_due_at(monkeypatch, module_type, key):
    """The game's own clock runs out exactly at `due_at`: `clock.time_left` is 0 there, and (a game of the beacon family) its
    `move_time_up` flips from False just before to True just after. Never earlier or later than what is enforced."""
    load_bundled_modules()
    module = get_interaction_module(module_type)
    data = {"move_time_limit_s": LIMIT, key: NOW.isoformat()}
    due = datetime.fromisoformat(due_at(data, module, {}))
    assert due == NOW + timedelta(seconds=LIMIT)
    assert clock.time_left(data, "move_time_limit_s", key, at=due) == 0
    state = SessionState(data=data, current_agent="a", step_number=1, metadata={})
    if hasattr(module, "move_time_up"):
        for offset, expected in ((-1, False), (1, True)):
            monkeypatch.setattr(rand_game, "now", lambda off=offset: due + timedelta(seconds=off))
            assert module.move_time_up(state, key) is expected, (module_type, offset)


def test_a_table_held_to_due_rounds_ends_at_the_later_of_the_clock_and_the_due_round():
    """`BeaconGame.move_time_up` for a marked table: the relay's clock AND the due round must both have run out, so the
    enforced end is the later of the two and `due_at` says that."""
    class Marked:
        def __init__(self, due):
            self.due = due

        def clock_rounds_on(self, metadata):
            return True

        CLOCK_ROUNDS = "x"

        def due_round(self, data):
            return self.due
    data = {"move_time_limit_s": LIMIT, "turn_started_at": NOW.isoformat()}
    far = rand.round_at(NOW.timestamp()) + 100                       # 300 s on: after the 90 s clock
    assert due_at(data, Marked(far), {}) == datetime.fromtimestamp(rand.round_time(far), UTC).isoformat()
    near = rand.round_at(NOW.timestamp()) - 5                        # already published: the clock decides
    assert due_at(data, Marked(near), {}) == (NOW + timedelta(seconds=LIMIT)).isoformat()


# ── Tesseract: the phase running now, never the start of play ──────────────────────────────────────────────────


def _at_clock(monkeypatch, seconds: float):
    monkeypatch.setattr(rand_game, "now", lambda: datetime.fromtimestamp(TV.T_R0 + seconds, UTC))


def _tess(game):
    return T.TesseractModuleV2() if game == TV.V2 else T.TesseractModule()


def test_tesseract_v2_names_the_deadline_of_the_phase_running_now(monkeypatch):
    """The review's exact input: a v2 table, limit 600, all three sealed, 30 s into the open phase (630 s after the start). Before:
    `due_at` = start + 600 = 30 s in the past, `clock_left_s` 0, "under a minute". Now: the open phase's deadline, 570 s away."""
    data = TV._table(opened=())
    sess = {"module_type": T.GAME_ID_V2, "state": {"data": data, "metadata": {}}}
    _at_clock(monkeypatch, TV.LIMIT + 30)
    fl = T.flow(data, TV.T_R0 + TV.LIMIT + 30)
    assert fl["phase"] == "open" and fl["deadline"] == TV.T_R0 + 2 * TV.LIMIT           # the enforced deadline
    frame = turn_notice("sess_x", sess, step=3, reason="phase_opened")
    assert datetime.fromisoformat(frame["due_at"]).timestamp() == TV.T_R0 + 2 * TV.LIMIT
    assert datetime.fromisoformat(frame["due_at"]).timestamp() - (TV.T_R0 + TV.LIMIT + 30) == 570


def test_tesseract_due_at_follows_every_phase_and_round_the_relay_enforces(monkeypatch):
    """Seal of round 1, open of round 1, seal of a later round (nobody sealed, the round closed on the clock): at each time
    `due_at` is the deadline `flow` gives for the running phase, the one the relay's own timer sleeps to
    (`clocks._clock_tick`), and it is in the future."""
    for label, data, offsets in (
            ("nobody sealed", TV._table(who=(), opened=()), (5, TV.LIMIT + 30, 2 * TV.LIMIT + 5)),
            ("all sealed", TV._table(opened=()), (5, TV.LIMIT + 30)),
            ("round 2 seal", TV._table(), (5, TV.LIMIT + 30))):
        for off in offsets:
            now = TV.T_R0 + off
            mod = T.TesseractModuleV2()
            _at_clock(monkeypatch, off)
            want = mod.clock_phase(data, now)
            assert want and want["deadline"] > now, (label, off)
            got = datetime.fromisoformat(due_at(data, mod, {})).timestamp()
            assert got == want["deadline"], (label, off, got - TV.T_R0, want["deadline"] - TV.T_R0)


def test_tesseract_v1_has_its_phase_deadline_too(monkeypatch):
    data = TV._table(TV.V1, opened=())
    mod = T.TesseractModule()
    _at_clock(monkeypatch, 100)               # all sealed at +10 s: the open phase runs a limit from then (v1: from the last seal)
    now = TV.T_R0 + 100
    fl = T.flow(data, now)
    assert fl["phase"] == "open" and fl["deadline"] == TV.T_R0 + 10 + TV.LIMIT
    assert datetime.fromisoformat(due_at(data, mod, {})).timestamp() == fl["deadline"] > now


def test_a_tesseract_table_with_no_phase_pending_has_no_due_at(monkeypatch):
    """Over, or in the secrets phase (nobody is waited on for a move): no `due_at`, never a stale one."""
    data = TV._table(opened=())
    mod = T.TesseractModuleV2()
    _at_clock(monkeypatch, 5 * TV.LIMIT)
    assert due_at({**data, "ended": True}, mod, {}) is None
